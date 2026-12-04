"""DLPC 노트북 서버(/notebook/J{id})의 Jupyter API."""
import asyncio
import json
import re
import uuid
from dataclasses import dataclass
from typing import Literal

import httpx
import websockets

from .api import LOGIN_HOST
from .auth import BASE_URL
from .errors import ApiError, DlpcError, InvalidInput, LoginRequired, NotFound, NotRunning, UnexpectedResponse

MAX_OUTPUT = 20000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass
class ExecResult:
    status: Literal["ok", "error", "timeout"]
    output: str
    truncated: bool
    kernel: str


class _Output:
    """뒷부분을 우선 남기는 출력 모음."""

    def __init__(self):
        self.text, self.dropped = "", 0

    def add(self, text: str) -> None:
        self.text += _ANSI.sub("", text)
        extra = len(self.text) - MAX_OUTPUT
        if extra > 0:
            self.text = self.text[extra:]
            self.dropped += extra

    def result(self, status, kernel: str) -> ExecResult:
        text = f"[앞부분 {self.dropped}자 생략]\n{self.text}" if self.dropped else self.text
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
            raise NotRunning(f"노트북 서버가 아직 준비되지 않았거나 꺼져 있습니다 (HTTP {resp.status_code}).")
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
                        sent = True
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

    async def close(self) -> None:
        """이 객체가 만든 커널만 삭제한다."""
        for name, kernel_id in list(self._kernels.items()):
            try:
                await self.request("DELETE", f"api/kernels/{kernel_id}")
            except DlpcError:
                pass
            del self._kernels[name]
