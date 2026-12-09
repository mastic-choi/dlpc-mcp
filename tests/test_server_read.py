import json

from mcp import Client

from dlpc_mcp.errors import LoginRequired
from dlpc_mcp.server import build_server

JOB = {"id": 1, "name": "n", "status": "stopped", "cpuCores": 2, "gpuCores": 0, "latestTask": 9, "environs": []}


class FakeHttp:
    closed = False

    async def aclose(self):
        self.closed = True


class FakeClient:
    def __init__(self):
        self.http = FakeHttp()

    async def list_jobs(self):
        return [JOB]

    async def get_job(self, job_id):
        return JOB

    async def get_task(self, task_id):
        return {"status": "stopped"}

    async def list_events(self, job_id, limit=10):
        return [{"status": "대기"}]


async def call(server, name, args=None):
    async with Client(server) as c:
        return await c.call_tool(name, args or {})


async def test_list_servers_returns_summaries():
    r = await call(build_server(client_factory=FakeClient), "list_servers")
    assert not r.is_error
    assert json.loads(r.content[0].text)["servers"][0]["id"] == 1


async def test_get_server_includes_task_and_events():
    r = await call(build_server(client_factory=FakeClient), "get_server", {"server_id": 1})
    data = json.loads(r.content[0].text)
    assert set(data) == {"server", "task_status", "running_since", "running_for_seconds", "limits", "events"}
    assert data["task_status"] == "stopped" and data["running_for_seconds"] is None
    assert "관리자" in data["limits"]


async def test_get_server_shows_how_long_it_has_been_running():
    running = {**JOB, "status": "running"}

    class Running(FakeClient):
        async def get_job(self, job_id):
            return running

        async def get_task(self, task_id):
            return {"status": "running", "runningTime": "2020-01-01T00:00:00+09:00"}

    data = json.loads((await call(build_server(client_factory=Running), "get_server", {"server_id": 1})).content[0].text)
    assert data["running_since"].startswith("2020") and data["running_for_seconds"] > 86400 * 365


async def test_login_required_is_reported_in_korean():
    def factory():
        raise LoginRequired()

    r = await call(build_server(client_factory=factory), "list_servers")
    assert r.is_error
    assert "login" in r.content[0].text and "로그인" in r.content[0].text


async def test_login_resets_cached_client():
    made, logins = [], []

    def factory():
        made.append(FakeClient())
        return made[-1]

    async def login():
        logins.append(1)

    server = build_server(client_factory=factory, login=login)
    async with Client(server) as c:
        await c.call_tool("list_servers", {})
        await c.call_tool("list_servers", {})
        assert len(made) == 1
        r = await c.call_tool("login", {})
        assert not r.is_error and logins == [1]
        assert made[0].http.closed
        await c.call_tool("list_servers", {})
    assert len(made) == 2
