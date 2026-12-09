import json

from mcp import Client

from dlpc_mcp.jupyter import ExecResult
from dlpc_mcp.server import build_server


class Api:
    def __init__(self, status="running", app="jupyter"):
        self.status, self.app = status, app

    async def get_job(self, job_id):
        return {"id": job_id, "status": self.status, "environs": [
            {"name": "container-image", "value": "dlpc/pytorch:2.14.0-cuda13.3-ubuntu24.04"},
            {"name": "start-application", "value": self.app}]}


class Jupyter:
    def __init__(self, made):
        self.calls, self.closed = [], False
        made.append(self)

    async def execute(self, code, **kw):
        self.calls.append((code, kw))
        return ExecResult("ok", "out", False, "k")

    async def run_command(self, command, **kw):
        self.calls.append((command, kw))
        return ExecResult("error", "exit code: 1", False, "k")

    async def job_status(self, log, pid=None, wait_seconds=0, tail_lines=30, framework=None):
        self.calls.append((log, {"pid": pid, "wait": wait_seconds, "tail": tail_lines, "framework": framework}))
        return {"state": "running", "exit_code": None, "tail": "t", "log_bytes": 1}

    async def list_files(self, path=""):
        return [{"name": "a"}]

    async def upload(self, local, remote, overwrite=False):
        return {"path": remote, "bytes": 1}

    async def download(self, remote, local, overwrite=False):
        return {"path": str(local), "bytes": 1}

    async def close(self):
        self.closed = True


def server(api, made):
    return build_server(client_factory=lambda: api, jupyter_factory=lambda client, job_id: Jupyter(made))


async def test_all_tools_listed():
    async with Client(build_server(client_factory=Api)) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {"login", "list_servers", "get_server", "create_server", "start_server", "stop_server",
                     "run_code", "run_command", "job_status", "list_files", "upload_file", "download_file"}


async def test_exec_on_stopped_server_is_rejected():
    made = []
    async with Client(server(Api("stopped"), made)) as c:
        r = await c.call_tool("run_code", {"server_id": 1, "code": "1"})
    assert r.is_error and "꺼져" in r.content[0].text and made == []


async def test_exec_on_jupyter_hub_server_is_unsupported():
    made = []
    async with Client(server(Api(app="jupyter-hub"), made)) as c:
        r = await c.call_tool("list_files", {"server_id": 1})
    assert r.is_error and "지원하지 않" in r.content[0].text and made == []


async def test_tools_pass_through_and_framework_comes_from_image():
    made = []
    async with Client(server(Api(), made)) as c:
        r = await c.call_tool("run_code", {"server_id": 1, "code": "1"})
        assert json.loads(r.content[0].text)["output"] == "out"
        r = await c.call_tool("run_command", {"server_id": 1, "command": "false", "background": True})
        assert json.loads(r.content[0].text)["status"] == "error"
        for name, args in [("list_files", {}), ("upload_file", {"local_path": "l", "remote_path": "r"}),
                           ("download_file", {"remote_path": "r", "local_path": "l"})]:
            r = await c.call_tool(name, {"server_id": 1, **args})
            assert not r.is_error, r.content[0].text
    [j] = made
    assert j.calls[0][1]["framework"] == "pytorch" and j.calls[1][1] == {
        "background": True, "framework": "pytorch", "timeout": 300}


async def test_kernels_closed_on_shutdown():
    made = []
    async with Client(server(Api(), made)) as c:
        await c.call_tool("run_code", {"server_id": 1, "code": "1"})
        assert made[0].closed is False
    assert made[0].closed is True


async def test_job_status_clamps_wait_and_passes_framework():
    made = []
    async with Client(server(Api(), made)) as c:
        r = await c.call_tool("job_status", {"server_id": 1, "log_path": "a.log", "pid": 7, "wait_seconds": 99999})
    assert not r.is_error and json.loads(r.content[0].text)["state"] == "running"
    assert made[0].calls[0] == ("a.log", {"pid": 7, "wait": 900, "tail": 30, "framework": "pytorch"})


async def test_rules_cover_hf_and_background_guidance():
    from dlpc_mcp.server import RULES
    assert "HF_TOKEN_PATH" in RULES and "https://huggingface.co" in RULES and "job_status" in RULES
    assert "huggingface-cli login" not in RULES
