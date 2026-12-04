import functools
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .api import DlpcClient, summarize
from .auth import login_interactive
from .errors import DlpcError


def build_server(client_factory=DlpcClient.from_session, login=login_interactive) -> MCPServer:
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

    return mcp


def main() -> None:
    build_server().run("stdio")
