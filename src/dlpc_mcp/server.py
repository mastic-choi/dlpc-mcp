import asyncio
import contextlib
import dataclasses
import datetime
import functools
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .api import FRAMEWORKS, DlpcClient, summarize
from .auth import login_interactive
from .errors import DlpcError, NotRunning, UnsupportedServer
from .jupyter import JupyterClient


def _jupyter(client, job_id: int) -> JupyterClient:
    return JupyterClient(client.http, job_id)


async def wait_ready(client, job_id: int, wait_seconds: float, ping, interval: float = 5.0) -> dict:
    """서버가 준비될 때까지 기다린다. 어떤 경우에도 서버를 끄거나 다시 만들지 않는다."""
    deadline = asyncio.get_running_loop().time() + wait_seconds
    while True:
        job = await client.get_job(job_id)
        server = summarize(job)
        ready = server["status"] == "running" and (server["application"] != "jupyter" or await ping(job_id))
        if ready or job.get("isError") or asyncio.get_running_loop().time() >= deadline:
            return {"ready": ready, "server": server,
                    "events": [] if ready else await client.list_events(job_id)}
        await asyncio.sleep(interval)


def _runtime(task: dict, status: str | None) -> dict:
    """실행이 시작된 시각과 지금까지 켜져 있던 시간. DLPC API는 최대 실행 시간이나 자동 종료 조건을 알려 주지 않는다."""
    note = "DLPC API가 최대 실행 시간이나 자동 종료 조건을 제공하지 않아 알 수 없습니다. 관리자에게 확인하세요."
    started = task.get("runningTime")
    info: dict[str, Any] = {"running_since": started, "running_for_seconds": None, "limits": note}
    if started and status == "running":
        try:
            began = datetime.datetime.fromisoformat(started)
            if began.tzinfo is None:  # 시간대가 없으면 DLPC 표기(KST)로 본다
                began = began.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
            info["running_for_seconds"] = max(0, int((datetime.datetime.now(datetime.timezone.utc) - began).total_seconds()))
        except (ValueError, TypeError):
            pass
    return info


RULES = """국민대학교 딥러닝 프라이빗 클라우드(DLPC)의 노트북 서버를 다룹니다.
학교 공용 서비스이므로 다음을 지키세요.
- 교육과 연구 목적으로만 쓰고, 계정은 본인만 씁니다.
- 큰 파일(모델, 데이터, checkpoint)은 upload_file/download_file로 옮기지 말고 서버에서 직접 받거나 내보냅니다
  (git clone, huggingface-cli download, wget, gdown).
- 관리자가 허용했다고 확인되기 전에는 code tunnel, reverse SSH, cloudflared 같은 외부 중계 연결을 만들지 않습니다.
- 토큰과 비밀번호를 코드, 명령, 도구 입력, Git에 넣지 않습니다.
- Hugging Face: 서버의 기본 HF_ENDPOINT는 학교 mirror(http://repo.ai.gato:8090, 암호화 없음)라 비공개 저장소에
  접근할 수 없고, 기본 HF_HOME은 SHARED 폴더라 거기에 로그인하면 token이 남에게 보일 수 있습니다. token이 필요하면
  사용자가 서버 터미널에서 직접 다음처럼 로그인하게 안내하고, 이후 비공개 저장소를 쓸 때도 같은 두 변수를 지정합니다:
  HF_ENDPOINT=https://huggingface.co HF_TOKEN_PATH="$HOME/.cache/huggingface/token" hf auth login
- 오래 걸리는 작업은 background=true로 실행해 출력을 파일에 남기고, 중간에 끊겨도 이어서 돌 수 있게 결과를 저장합니다.
  foreground 명령은 시간 초과나 중단 때 nohup으로 띄운 작업까지 함께 종료되므로 nohup은 거절됩니다.
  진행 상황과 종료 여부는 job_status로 봅니다 (wait_seconds로 끝날 때까지 기다릴 수 있음).
- 서버 저장소의 파일은 사라질 수 있으므로 코드와 결과는 Git 등에 백업합니다."""


def build_server(client_factory=DlpcClient.from_session, login=login_interactive,
                 ping=None, poll_interval: float = 5.0, jupyter_factory=_jupyter) -> MCPServer:
    state: dict[str, Any] = {}
    notebooks: dict[int, Any] = {}

    async def close_notebooks() -> None:
        while notebooks:
            _, notebook = notebooks.popitem()
            await notebook.close()

    @contextlib.asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await close_notebooks()

    mcp = MCPServer("dlpc", instructions=RULES,
                    lifespan=lifespan)

    def client():
        if "client" not in state:
            state["client"] = client_factory()
        return state["client"]

    def notebook(job_id: int):
        if job_id not in notebooks:
            notebooks[job_id] = jupyter_factory(client(), job_id)
        return notebooks[job_id]

    async def default_ping(job_id: int) -> bool:
        return await notebook(job_id).ping()

    async def usable(server_id: int) -> tuple[Any, str | None]:
        """실행 중인 Jupyter Lab 서버인지 확인하고 (클라이언트, 프레임워크)를 돌려준다."""
        server = summarize(await client().get_job(server_id))
        if server["status"] != "running":
            raise NotRunning(f"서버 {server_id}가 꺼져 있거나 준비 중입니다 (상태: {server['status']}).")
        if server["application"] != "jupyter":
            raise UnsupportedServer(f"'{server['application']}' 방식 서버의 실행과 파일 작업은 지원하지 않습니다.")
        family = (server["image"] or "").split(":")[0].split("/")[-1]
        return notebook(server_id), family if family in FRAMEWORKS else None

    def tool(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except DlpcError as e:
                raise ToolError(str(e)) from None

        mcp.tool()(wrapper)
        return fn

    do_login = login

    @tool
    async def login() -> dict[str, Any]:
        """브라우저 창을 열어 DLPC(K-CONNECT)에 직접 로그인합니다. 비밀번호는 저장하지 않습니다."""
        await do_login()
        await close_notebooks()
        if old := state.pop("client", None):
            await old.http.aclose()
        return {"logged_in": True}

    @tool
    async def list_servers() -> dict[str, Any]:
        """DLPC 노트북 서버 목록(id, 이름, 상태, CPU, GPU, 이미지, 실행 방식)을 봅니다."""
        return {"servers": [summarize(j) for j in await client().list_jobs()]}

    @tool
    async def get_server(server_id: int) -> dict[str, Any]:
        """서버 하나의 상세 정보, 최근 작업 상태, 최근 이벤트를 봅니다."""
        job = await client().get_job(server_id)
        task = await client().get_task(job["latestTask"]) if job.get("latestTask") else {}
        return {"server": summarize(job), "task_status": task.get("status"),
                **_runtime(task, job.get("status")),
                "events": await client().list_events(server_id)}

    @tool
    async def create_server(framework: Literal["pytorch", "tensorflow"], cpu: int, gpu: int,
                            name: str | None = None, wait_seconds: int = 600) -> dict[str, Any]:
        """개인용 Jupyter Lab 서버를 새로 만들고 준비될 때까지 기다립니다.
        gpu를 1 이상으로 만들면 끌 때까지 GPU 자원을 점유합니다. 자동으로 끄지 않습니다."""
        job = await client().create_job(framework, cpu, gpu, name)
        return {"server_id": job["id"], **await waited(job["id"], wait_seconds)}

    @tool
    async def start_server(server_id: int, wait_seconds: int = 600) -> dict[str, Any]:
        """정지된 서버를 켜고 준비될 때까지 기다립니다 (몇 분 걸릴 수 있음).
        켜 두는 동안 GPU 자원을 점유합니다. 이미 켜져 있거나 정지 상태가 아니면 아무것도 보내지 않습니다."""
        result = await client().start(server_id)
        if not result["sent"]:
            return {**result, "message": "정지 상태가 아니므로 켜기 요청을 보내지 않았습니다."}
        return {"sent": True, **await waited(server_id, wait_seconds)}

    @tool
    async def stop_server(server_id: int) -> dict[str, Any]:
        """서버를 끕니다. 실행 중인 작업(백그라운드 작업 포함)이 사라집니다. 끄기 전에 필요한 결과를
        Git 등에 백업했는지 확인하세요. 서버를 삭제하지는 않습니다."""
        result = await client().stop(server_id)
        reply = {"sent": result["sent"], "previous_status": result["status"]}
        try:
            reply["server"] = summarize(await client().get_job(server_id))
        except DlpcError as e:
            reply["error"] = f"끄기 요청은 처리됐지만 이후 상태 확인에 실패했습니다: {e}"
        return reply

    async def waited(server_id: int, wait_seconds: int) -> dict[str, Any]:
        try:
            return await wait_ready(client(), server_id, wait_seconds, ping or default_ping, poll_interval)
        except DlpcError as e:
            return {"ready": False, "error": f"요청은 보냈지만 상태 확인에 실패했습니다: {e}"}

    @tool
    async def run_code(server_id: int, code: str, kernel: str | None = None,
                       timeout_seconds: int = 300) -> dict[str, Any]:
        """실행 중인 서버의 커널에서 Python 코드를 실행합니다. 변수는 호출 사이에 유지됩니다.
        kernel을 비우면 이미지의 프레임워크 커널을 씁니다. 첫 import torch는 수십 초 걸릴 수 있습니다."""
        notebook_, family = await usable(server_id)
        return dataclasses.asdict(await notebook_.execute(
            code, kernel=kernel, framework=family, timeout=timeout_seconds))

    @tool
    async def run_command(server_id: int, command: str, background: bool = False,
                          timeout_seconds: int = 300) -> dict[str, Any]:
        """실행 중인 서버에서 셸 명령(bash)을 실행합니다. 오래 걸리는 학습은 background=true로 실행하세요.
        그러면 PID와 로그 파일 경로를 바로 돌려주며, 진행 상황은 job_status로 확인합니다.
        로그 마지막의 'exit code: N'이 성공 여부입니다.
        주의: foreground 명령은 시간 초과나 중단 때 nohup/&로 띄운 하위 작업까지 모두 종료됩니다.
        그래서 foreground의 nohup은 거절하며, 오래 걸리는 작업은 반드시 background=true를 쓰세요.
        셸에는 MPLBACKEND=inline이 넘어가지 않습니다.
        관리자 허용 없이 code tunnel, reverse SSH, cloudflared 같은 외부 중계 연결을 만들지 마세요.
        명령에 토큰이나 비밀번호를 넣지 마세요."""
        notebook_, family = await usable(server_id)
        return dataclasses.asdict(await notebook_.run_command(
            command, background=background, framework=family, timeout=timeout_seconds))

    @tool
    async def job_status(server_id: int, log_path: str, pid: int | None = None,
                         wait_seconds: int = 0, tail_lines: int = 30) -> dict[str, Any]:
        """background=true로 띄운 작업의 상태를 봅니다. log_path(와 가능하면 pid)를 주면 state
        (running/finished/dead/unknown/missing), exit_code, 로그 끝부분을 돌려줍니다.
        finished는 로그 끝의 'exit code: N'이 보인 경우, dead는 pid가 없어졌는데 종료 기록이 없는 경우입니다.
        wait_seconds를 주면 작업이 끝날 때까지 최대 그 시간(최대 900초)만큼 기다립니다."""
        notebook_, family = await usable(server_id)
        return await notebook_.job_status(log_path, pid, min(max(wait_seconds, 0), 900),
                                          min(max(tail_lines, 1), 200), framework=family)

    @tool
    async def list_files(server_id: int, path: str = "") -> dict[str, Any]:
        """서버의 파일 목록을 봅니다. 경로는 홈 디렉터리 기준입니다."""
        notebook_, _ = await usable(server_id)
        return {"files": await notebook_.list_files(path)}

    @tool
    async def upload_file(server_id: int, local_path: str, remote_path: str,
                          overwrite: bool = False) -> dict[str, Any]:
        """내 컴퓨터의 파일(절대 경로)을 서버로 올립니다 (최대 10MB). 없는 상위 폴더는 자동으로 만듭니다.
        overwrite=false면 기존 파일을 덮어쓰지 않습니다.
        큰 파일은 run_command로 서버에서 직접 받으세요."""
        notebook_, _ = await usable(server_id)
        return await notebook_.upload(local_path, remote_path, overwrite)

    @tool
    async def download_file(server_id: int, remote_path: str, local_path: str,
                            overwrite: bool = False) -> dict[str, Any]:
        """서버의 파일을 내 컴퓨터(절대 경로)로 내려받습니다 (최대 10MB). overwrite=false면 기존 파일을 덮어쓰지 않습니다.
        큰 파일은 Git이나 Hugging Face 등으로 서버에서 직접 내보내세요."""
        notebook_, _ = await usable(server_id)
        return await notebook_.download(remote_path, local_path, overwrite)

    return mcp


def main() -> None:
    build_server().run("stdio")
