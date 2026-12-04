import json

from mcp import Client

from dlpc_mcp.errors import ApiError
from dlpc_mcp.server import build_server, wait_ready


class Fake:
    def __init__(self, status="connecting", is_error=False, fail_reads=False):
        self.status, self.is_error, self.fail_reads, self.calls = status, is_error, fail_reads, []

    async def get_job(self, job_id):
        if self.fail_reads:
            raise ApiError(502, "bad gateway")
        return {"id": job_id, "status": self.status, "isError": self.is_error, "environs": []}

    async def list_events(self, job_id, limit=10):
        return [{"status": "초기화중"}]

    async def create_job(self, framework, cpu, gpu, name=None):
        self.calls.append("create")
        return {"id": 99}

    async def start(self, job_id):
        self.calls.append("start")
        return {"sent": False, "status": self.status}

    async def stop(self, job_id):
        self.calls.append("stop")
        return {"sent": True, "status": self.status}


async def yes(job_id):
    return True


async def no(job_id):
    return False


async def test_wait_ready_timeout_does_not_stop():
    fake = Fake("connecting")
    r = await wait_ready(fake, 7, 0.02, yes, interval=0.005)
    assert r["ready"] is False and r["events"] and fake.calls == []


async def test_wait_ready_returns_early_on_error():
    r = await wait_ready(Fake(is_error=True), 7, 600, yes, interval=0.005)
    assert r["ready"] is False


async def test_wait_ready_needs_jupyter_ping():
    assert (await wait_ready(Fake("running"), 7, 0.02, no, interval=0.005))["ready"] is False
    assert (await wait_ready(Fake("running"), 7, 0.02, yes, interval=0.005))["ready"] is True


async def call(fake, name, args):
    server = build_server(client_factory=lambda: fake, ping=yes, poll_interval=0.005)
    async with Client(server) as c:
        r = await c.call_tool(name, args)
        assert not r.is_error, r.content[0].text
        return json.loads(r.content[0].text)


async def test_create_server_requires_gpu():
    async with Client(build_server(client_factory=Fake)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert {"framework", "cpu", "gpu"} <= set(tools["create_server"].input_schema["required"])
    assert "GPU" in tools["create_server"].description
    assert "실행 중인 작업" in tools["stop_server"].description


async def test_create_returns_id_even_when_waiting_fails():
    fake = Fake(fail_reads=True)
    data = await call(fake, "create_server", {"framework": "pytorch", "cpu": 2, "gpu": 0, "wait_seconds": 1})
    assert data["server_id"] == 99 and data["ready"] is False and "502" in data["error"]
    assert fake.calls == ["create"]


async def test_start_server_reports_status_without_waiting_when_not_sent():
    data = await call(Fake("running"), "start_server", {"server_id": 7})
    assert data["sent"] is False and data["status"] == "running"


async def test_stop_server():
    fake = Fake("running")
    assert (await call(fake, "stop_server", {"server_id": 7}))["sent"] is True
    assert fake.calls == ["stop"]
