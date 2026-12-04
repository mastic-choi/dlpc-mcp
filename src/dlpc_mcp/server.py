import asyncio
import functools
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .api import DlpcClient, summarize
from .auth import login_interactive
from .errors import DlpcError


async def _always(job_id: int) -> bool:
    return True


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


def build_server(client_factory=DlpcClient.from_session, login=login_interactive,
                 ping=_always, poll_interval: float = 5.0) -> MCPServer:
    mcp = MCPServer("dlpc", instructions="국민대학교 딥러닝 프라이빗 클라우드(DLPC)의 노트북 서버를 다룹니다.")
    state: dict[str, Any] = {}

    def client():
        if "client" not in state:
            state["client"] = client_factory()
        return state["client"]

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
        state.pop("client", None)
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
        """서버를 끕니다. 실행 중인 작업(백그라운드 작업 포함)이 사라집니다. 서버를 삭제하지는 않습니다."""
        result = await client().stop(server_id)
        server = summarize(await client().get_job(server_id))
        return {"sent": result["sent"], "previous_status": result["status"], "server": server}

    async def waited(server_id: int, wait_seconds: int) -> dict[str, Any]:
        try:
            return await wait_ready(client(), server_id, wait_seconds, ping, poll_interval)
        except DlpcError as e:
            return {"ready": False, "error": f"요청은 보냈지만 상태 확인에 실패했습니다: {e}"}

    return mcp


def main() -> None:
    build_server().run("stdio")
