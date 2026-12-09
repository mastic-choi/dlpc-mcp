"""DLPC 노트북 서버(/notebook/J{id})의 Jupyter API."""
import asyncio
import base64
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx
import websockets

from .api import LOGIN_HOST
from .auth import BASE_URL
from .errors import ApiError, DlpcError, InvalidInput, LoginRequired, NotFound, NotRunning, UnexpectedResponse

MAX_OUTPUT = 20000
MAX_FILE_BYTES = 10 * 1024 * 1024
_TOO_BIG = ("파일이 너무 큽니다 (한도 10MB). 큰 파일은 JupyterLab 경로로 옮기지 말고 run_command로 서버에서 직접 "
            "받으세요 (git clone, huggingface-cli download, wget, gdown)")
_EXIT = re.compile(r"exit code: (-?\d+)\s*$")
# 서버 이미지의 distutils-precedence.pth가 python을 실행할 때마다 내는 무해한 오류 문구
_DISTUTILS_NOISE = re.compile(r"Error processing line 1 of [^\n]*distutils-precedence\.pth:\n\n(?:[ \t][^\n]*\n)+"
                              r"[\w.]*Error: [^\n]*\n\nRemainder of file ignored\n?")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass
class ExecResult:
    status: Literal["ok", "error", "timeout"]
    output: str
    truncated: bool
    kernel: str


# 명령 위치(줄·;·&·|·( 뒤, 변수 지정 뒤)의 nohup만 찾는다. echo nohup, grep nohup 같은 인자는 제외한다.
_NOHUP = re.compile(r"(?:^|[;&|(\n]|\$\()\s*(?:\w+=\S*\s+)*nohup(?![\w.-])")
_SETSID = re.compile(r"(?<![\w./-])setsid(?![\w.-])")
_NOHUP_HELP = ("foreground 명령에서는 nohup으로 띄운 작업도 시간 초과나 중단 때 함께 종료됩니다. "
               "오래 걸리는 작업은 background=true로 실행하세요 (로그 경로를 돌려주고 job_status로 확인할 수 있습니다). "
               "직접 띄우려면 `setsid cmd > log 2>&1 < /dev/null &`처럼 새 세션과 출력 redirect를 쓰세요.")

# 커널 셸이 물려주는 환경 중 일반 스크립트를 깨는 값을 정리한다.
_ENV = """\
def _dlpc_env():
    import os, sys
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    if "backend_inline" in env.get("MPLBACKEND", ""):
        del env["MPLBACKEND"]  # inline 백엔드는 커널 밖 스크립트에서 import 오류를 낸다
    return env
"""

_FOREGROUND = """\
def _dlpc_run(command):
    import os, signal, subprocess
    env = _dlpc_env()
    p = subprocess.Popen(["/bin/bash", "-c", command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, env=env, text=True, errors="replace", start_new_session=True)
    try:
        for line in p.stdout:
            print(line, end="", flush=True)
        print("\\nexit code:", p.wait())
    except BaseException:
        os.killpg(p.pid, signal.SIGKILL)
        raise
"""

_BACKGROUND = """\
def _dlpc_run(command):
    import os, subprocess, time, uuid
    env = _dlpc_env()
    folder = os.path.expanduser("~/.dlpc-mcp/logs")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:6] + ".log")
    script = "(\\n" + command + "\\n)\\necho \\"exit code: $?\\""
    with open(path, "wb") as log:
        p = subprocess.Popen(["/bin/bash", "-c", script], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, env=env, start_new_session=True)
    print("pid:", p.pid)
    print("log:", path)
"""


def build_command_code(command: str, background: bool) -> str:
    """셸 명령을 선택한 커널의 Python 환경에서 실행하는 코드를 만든다."""
    return f"{_ENV}\n{_BACKGROUND if background else _FOREGROUND}\n_dlpc_run({command!r})\n"


_STATUS = """\
def _dlpc_status(log, pid, wait, tail):
    import json, os, re, time
    path = os.path.expanduser(log)

    def alive(n):
        if os.path.isdir("/proc/self"):  # 끝났지만 아직 회수되지 않은 좀비는 살아 있는 것으로 보지 않는다
            try:
                with open(f"/proc/{n}/stat") as f:
                    return f.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
            except OSError:
                return False
        try:
            os.kill(n, 0)
            return True
        except OSError:
            return False

    deadline = time.time() + wait
    while True:
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                f.seek(max(0, size - 65536))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            print(json.dumps({"state": "missing", "exit_code": None, "tail": "", "log_bytes": 0}))
            return
        m = re.search(r"exit code: (-?\\d+)\\s*$", text)
        running = alive(pid) if pid is not None else None
        if m or running is False or time.time() >= deadline:
            break
        time.sleep(min(2, max(0.1, deadline - time.time())))
    lines = text.splitlines()[-tail:]
    state = "finished" if m else "dead" if running is False else "running" if running else "unknown"
    print(json.dumps({"state": state, "exit_code": int(m.group(1)) if m else None,
                      "tail": "\\n".join(lines), "log_bytes": size}, ensure_ascii=False))
"""


def build_status_code(log: str, pid: int | None, wait_seconds: float, tail_lines: int) -> str:
    """백그라운드 작업의 로그를 읽어 상태를 JSON 한 줄로 출력하는 코드를 만든다."""
    return f"{_STATUS}\n_dlpc_status({log!r}, {pid!r}, {float(wait_seconds)!r}, {int(tail_lines)!r})\n"


def _local(path: Path) -> Path:
    """상대 경로는 MCP 프로세스의 폴더 기준이 되어 엉뚱한 파일을 가리키므로 받지 않는다."""
    expanded = Path(path).expanduser()
    if not expanded.is_absolute():
        raise InvalidInput(f"내 컴퓨터의 파일은 절대 경로로 지정하세요: {path}")
    return expanded


def _remote(path: str) -> tuple[str, str]:
    """홈 기준 원격 경로를 (정리한 경로, URL 경로)로 바꾼다."""
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise InvalidInput("원격 경로에는 '..'을 쓸 수 없습니다.")
    if any(p.startswith(".") for p in parts):
        raise InvalidInput("숨김 경로(.으로 시작)는 노트북 서버의 파일 API가 막습니다. run_command로 다루세요.")
    return "/".join(parts), "/".join(["api/contents", *(quote(p, safe="") for p in parts)])


class _Output:
    """뒷부분을 우선 남기는 출력 모음."""

    def __init__(self):
        self.text, self.dropped, self.code_sent = "", 0, False

    def add(self, text: str) -> None:
        self.text += _ANSI.sub("", text)
        extra = len(self.text) - MAX_OUTPUT
        if extra > 0:
            self.text = self.text[extra:]
            self.dropped += extra

    def result(self, status, kernel: str) -> ExecResult:
        text = _DISTUTILS_NOISE.sub("", self.text)
        text = f"[앞부분 {self.dropped}자 생략]\n{text}" if self.dropped else text
        return ExecResult(status, text, bool(self.dropped), kernel)


class JupyterClient:
    def __init__(self, http: httpx.AsyncClient, job_id: int, ws_connect=websockets.connect):
        self.http, self.job_id, self.ws_connect = http, int(job_id), ws_connect
        self.base = f"/notebook/J{self.job_id}"
        self._kernels: dict[str, str] = {}
        self._lock = asyncio.Lock()

    def _xsrf(self) -> str | None:
        for cookie in self.http.cookies.jar:
            if cookie.name == "_xsrf" and cookie.path.rstrip("/").startswith(self.base):
                return cookie.value.strip('"')
        return None

    async def _send(self, method: str, url: str, **kw) -> httpx.Response:
        try:
            return await self.http.request(method, url, **kw)
        except httpx.HTTPError as e:
            raise ApiError(0, f"노트북 서버 연결에 실패했습니다 ({type(e).__name__})") from None

    def _check(self, resp: httpx.Response, path: str) -> httpx.Response:
        if resp.url.host == LOGIN_HOST:
            raise LoginRequired()
        if resp.is_redirect:
            location = resp.headers.get("location", "")
            if LOGIN_HOST in location or "login" in location:
                raise LoginRequired()
            raise UnexpectedResponse(f"노트북 서버가 예상하지 않은 이동을 요청했습니다: {path}")
        if resp.status_code in (401, 403):
            raise LoginRequired("노트북 서버 접근이 거부됐습니다. login 도구로 다시 로그인하세요.")
        if resp.status_code in (500, 502, 503, 504):
            error = NotRunning(f"노트북 서버가 아직 준비되지 않았거나 꺼져 있습니다 (HTTP {resp.status_code}).")
            error.status = resp.status_code
            raise error
        if resp.status_code == 404:
            raise NotFound(f"노트북 서버에서 찾을 수 없습니다: {path}")
        if not resp.is_success:
            raise ApiError(resp.status_code, resp.reason_phrase)
        return resp

    async def _refresh_xsrf(self) -> None:
        self._check(await self._send("GET", f"{self.base}/lab", follow_redirects=True), "lab")

    async def request(self, method: str, path: str, **kw) -> httpx.Response:
        """`/notebook/J{id}/` 아래를 호출한다. 쓰기 요청은 재시도하지 않는다."""
        headers = dict(kw.pop("headers", None) or {})
        if method.upper() != "GET":
            if not self._xsrf():
                await self._refresh_xsrf()
            headers["X-XSRFToken"] = self._xsrf() or ""
            headers["Origin"] = BASE_URL
            headers["Referer"] = f"{BASE_URL}{self.base}/lab"
        resp = await self._send(method, f"{self.base}/{path}", headers=headers, follow_redirects=False, **kw)
        return self._check(resp, path)

    async def _json(self, method: str, path: str, **kw):
        try:
            return (await self.request(method, path, **kw)).json()
        except ValueError:
            raise UnexpectedResponse(f"노트북 서버 응답이 JSON이 아닙니다: {path}") from None

    async def ping(self) -> bool:
        try:
            await self.request("GET", "api/status")
        except LoginRequired:
            raise
        except DlpcError:
            return False
        return True

    async def _select_kernel(self, requested: str | None, framework: str | None) -> str:
        data = await self._json("GET", "api/kernelspecs")
        try:
            specs, default = list(data["kernelspecs"]), data["default"]
        except (KeyError, TypeError):
            raise UnexpectedResponse("커널 목록 형태가 예상과 다릅니다.") from None
        if requested:
            if requested not in specs:
                raise InvalidInput(f"커널 '{requested}'이 없습니다. 사용 가능: {', '.join(specs)}")
            return requested
        if framework:
            for name in specs:
                if name.startswith(framework):
                    return name
        return default

    async def _kernel_id(self, name: str) -> str:
        kernel = self._kernels.get(name)
        if kernel:
            try:
                await self.request("GET", f"api/kernels/{kernel}")
                return kernel
            except NotFound:
                del self._kernels[name]
        await self._refresh_xsrf()  # 서버가 다시 켜졌으면 이전 토큰은 쓸 수 없다
        data = await self._json("POST", "api/kernels", json={"name": name})
        self._kernels[name] = data["id"]
        return data["id"]

    async def execute(self, code: str, *, kernel: str | None = None, framework: str | None = None,
                      timeout: float = 300) -> ExecResult:
        async with self._lock:
            name = await self._select_kernel(kernel, framework)
            kernel_id = await self._kernel_id(name)
            output = _Output()
            try:
                async with asyncio.timeout(timeout):
                    status = await self._run(kernel_id, code, output)
            except TimeoutError:
                if not output.code_sent:
                    raise ApiError(0, "시간 안에 커널에 연결하지 못해 코드를 실행하지 않았습니다.") from None
                try:
                    await self.request("POST", f"api/kernels/{kernel_id}/interrupt")
                    output.add(f"\n[{timeout:g}초 시간 초과: 커널을 중단했습니다]")
                except DlpcError as e:
                    output.add(f"\n[{timeout:g}초 시간 초과: 커널 중단에도 실패했습니다: {e}]")
                status = "timeout"
            return output.result(status, name)

    async def _run(self, kernel_id: str, code: str, output: _Output) -> str:
        session, info_id, exec_id = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
        path = f"{self.base}/api/kernels/{kernel_id}/channels?session_id={session}"
        cookie = self.http.build_request("GET", path).headers.get("cookie", "")

        def message(kind: str, content: dict, msg_id: str) -> str:
            header = {"msg_id": msg_id, "msg_type": kind, "username": "dlpc-mcp",
                      "session": session, "version": "5.3"}
            return json.dumps({"header": header, "parent_header": {}, "metadata": {},
                               "channel": "shell", "content": content})

        status, idle, sent = None, False, False
        try:
            async with self.ws_connect(BASE_URL.replace("https", "wss", 1) + path, origin=BASE_URL,
                                       additional_headers={"Cookie": cookie}, max_size=None) as ws:
                await ws.send(message("kernel_info_request", {}, info_id))
                async for raw in ws:
                    if not isinstance(raw, str):
                        continue
                    m = json.loads(raw)
                    kind = m.get("msg_type") or m["header"]["msg_type"]
                    parent = (m.get("parent_header") or {}).get("msg_id")
                    content = m.get("content") or {}
                    if kind == "kernel_info_reply" and parent == info_id and not sent:
                        sent = output.code_sent = True
                        await ws.send(message("execute_request", {
                            "code": code, "silent": False, "store_history": True,
                            "user_expressions": {}, "allow_stdin": False, "stop_on_error": True}, exec_id))
                    if parent != exec_id:
                        continue
                    if kind == "stream":
                        output.add(content.get("text", ""))
                    elif kind in ("execute_result", "display_data"):
                        data = content.get("data") or {}
                        rich = [k for k in data if not k.startswith("text/")]
                        if rich:
                            output.add(f"[{', '.join(rich)} 출력 생략]")
                        else:
                            output.add(data.get("text/plain", ""))
                    elif kind == "error":
                        output.add("\n".join(content.get("traceback") or
                                             [f"{content.get('ename')}: {content.get('evalue')}"]))
                    elif kind == "execute_reply":
                        status = "ok" if content.get("status") == "ok" else "error"
                    elif kind == "status" and content.get("execution_state") == "idle":
                        idle = True
                    if status and idle:
                        return status
        except (OSError, websockets.WebSocketException) as e:
            if isinstance(e, TimeoutError):
                raise
            if not sent:
                raise ApiError(0, f"커널 연결에 실패했습니다 ({type(e).__name__})") from None
        if status:
            return status
        output.add("\n[커널 연결이 끊어졌습니다. 코드가 끝까지 실행됐는지 알 수 없습니다]")
        return "error"

    async def run_command(self, command: str, *, background: bool = False, framework: str | None = None,
                          timeout: float = 300) -> ExecResult:
        if not background and _NOHUP.search(command) and not _SETSID.search(command):
            raise InvalidInput(_NOHUP_HELP)
        result = await self.execute(build_command_code(command, background), framework=framework, timeout=timeout)
        if result.status == "ok" and not background:
            exit_code = _EXIT.search(result.output)
            if not exit_code or exit_code.group(1) != "0":
                result.status = "error"
        return result

    async def job_status(self, log: str, pid: int | None = None, wait_seconds: float = 0,
                         tail_lines: int = 30, framework: str | None = None, poll_interval: float = 5.0) -> dict:
        """백그라운드 작업 로그를 읽는다. wait_seconds > 0이면 끝나거나 그 시간이 될 때까지 poll_interval마다 다시 읽는다."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        while True:
            # 한 번에 한 번씩만 읽고 매번 락을 놓아, 기다리는 동안 다른 실행이 막히지 않게 한다.
            status = await self._status_once(log, pid, max(1, tail_lines), framework)
            if status["state"] in ("finished", "dead", "missing") or loop.time() >= deadline:
                return status
            await asyncio.sleep(max(0.0, min(poll_interval, deadline - loop.time())))

    async def _status_once(self, log: str, pid: int | None, tail_lines: int, framework: str | None) -> dict:
        result = await self.execute(build_status_code(log, pid, 0, tail_lines), framework=framework, timeout=60)
        if result.status != "ok":
            raise ApiError(0, f"작업 상태를 읽지 못했습니다: {result.output[-300:]}")
        try:
            return json.loads(result.output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise ApiError(0, "작업 상태 응답을 해석하지 못했습니다.") from None

    async def list_files(self, path: str = "") -> list[dict]:
        clean, url = _remote(path)
        data = await self._json("GET", url)
        if data.get("type") != "directory":
            raise InvalidInput(f"디렉터리가 아닙니다: {clean}")
        return [{k: row.get(k) for k in ("name", "path", "type", "size")} for row in data.get("content") or []]

    async def upload(self, local: Path, remote: str, overwrite: bool = False) -> dict:
        local = _local(local)
        clean, url = _remote(remote)
        if not clean:
            raise InvalidInput("원격 파일 경로를 지정하세요.")
        if not local.is_file():
            raise InvalidInput(f"올릴 파일이 없거나 파일이 아닙니다: {local}")
        if local.stat().st_size > MAX_FILE_BYTES:
            raise InvalidInput(f"{_TOO_BIG}: {local}")
        if not overwrite:
            try:
                await self.request("GET", url, params={"content": "0"})
            except NotFound:
                pass
            else:
                raise InvalidInput(f"이미 있는 파일입니다. 덮어쓰려면 overwrite=true: {clean}")
        data = local.read_bytes()
        await self._refresh_xsrf()
        await self._make_parents(clean)
        try:
            await self.request("PUT", url, timeout=300, json={
                "type": "file", "format": "base64", "content": base64.b64encode(data).decode()})
        except NotRunning as e:
            await self._explain_failed_write(clean, e, certain_not_written=False)
        return {"path": clean, "bytes": len(data)}

    async def _make_parents(self, clean: str) -> None:
        """없는 상위 폴더를 위에서부터 만든다. 이미 있으면 아무것도 하지 않는다."""
        parts = clean.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            folder = "/".join(parts[:i])
            url = "/".join(["api/contents", *(quote(p, safe="") for p in parts[:i])])
            try:
                await self.request("GET", url, params={"content": "0"})
            except NotFound:
                try:
                    await self.request("PUT", url, json={"type": "directory"})
                except NotRunning as e:
                    await self._explain_failed_write(folder, e, certain_not_written=True)

    async def _explain_failed_write(self, target: str, error: NotRunning, certain_not_written: bool):
        """쓰기가 서버 오류(HTTP 5xx)로 끝났을 때 원인을 구분해 알린다. 서버가 살아 있으면 꺼짐으로 오해하지 않게 하고,
        게이트웨이 오류(502/503/504)는 저장 여부를 알 수 없다고 알린다."""
        if not await self.ping():
            raise error from None
        status = getattr(error, "status", 500)
        if status == 500 or certain_not_written:
            raise ApiError(status, f"노트북 서버는 응답 중이지만 '{target}' 저장을 거부했습니다. "
                                   "경로, 쓰기 권한, 디스크 용량을 확인하세요.") from None
        raise ApiError(status, f"'{target}' 저장 요청이 HTTP {status}로 끝나 저장됐는지 알 수 없습니다. "
                               "list_files로 확인한 뒤 필요하면 overwrite=true로 다시 시도하세요.") from None

    async def download(self, remote: str, local: Path, overwrite: bool = False) -> dict:
        local = _local(local)
        clean, url = _remote(remote)
        if local.is_dir():
            raise InvalidInput(f"저장할 위치는 파일 경로여야 합니다: {local}")
        if local.exists() and not overwrite:
            raise InvalidInput(f"이미 있는 파일입니다. 덮어쓰려면 overwrite=true: {local}")
        info = await self._json("GET", url, params={"content": "0"})
        if info.get("type") == "directory":
            raise InvalidInput(f"디렉터리는 내려받을 수 없습니다: {clean}")
        if (info.get("size") or 0) > MAX_FILE_BYTES:
            raise InvalidInput(f"{_TOO_BIG}: {clean}")
        body = await self._json("GET", url, timeout=300, params={"type": "file", "format": "base64", "content": "1"})
        try:
            data = base64.b64decode(body["content"])
        except (KeyError, TypeError, ValueError):
            raise UnexpectedResponse(f"파일 내용을 읽지 못했습니다: {clean}") from None
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(data)
        return {"path": str(local), "bytes": len(data)}

    async def close(self) -> None:
        """이 객체가 만든 커널만 삭제한다."""
        for name, kernel_id in list(self._kernels.items()):
            try:
                await self.request("DELETE", f"api/kernels/{kernel_id}")
            except DlpcError:
                pass
            del self._kernels[name]
