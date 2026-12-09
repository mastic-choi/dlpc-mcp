import json

import httpx
import pytest
from mcp import Client

import dlpc_mcp.jupyter as jupyter
from dlpc_mcp.errors import ApiError, InvalidInput
from dlpc_mcp.server import build_server
from helpers import make_client
from jupyter_fakes import Proxy, make


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError])
async def test_write_with_unknown_outcome_says_check_before_retry(error):
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"tags": ["2.14.0-cuda13.3-ubuntu24.04"]})
        raise error("x")

    with pytest.raises(ApiError) as e:
        await make_client(handler).create_job("pytorch", cpu=2, gpu=1)
    assert "알 수 없" in str(e.value) and "list_servers" in str(e.value)


async def test_write_that_never_connected_is_a_plain_failure():
    def handler(req):
        raise httpx.ConnectError("x")

    with pytest.raises(ApiError) as e:
        await make_client(handler).delete_job(1)
    assert "알 수 없" not in str(e.value)


async def test_stop_server_stays_successful_when_status_read_fails():
    class Fake:
        async def stop(self, job_id):
            return {"sent": True, "status": "running"}

        async def get_job(self, job_id):
            raise ApiError(502, "bad gateway")

    async with Client(build_server(client_factory=Fake)) as c:
        r = await c.call_tool("stop_server", {"server_id": 1})
    assert not r.is_error, r.content[0].text
    data = json.loads(r.content[0].text)
    assert data["sent"] is True and "502" in data["error"]


async def test_handshake_timeout_is_not_reported_as_run():
    class Stuck:
        def __call__(self, url, **kw):
            return self

        async def __aenter__(self):
            raise TimeoutError

        async def __aexit__(self, *exc):
            return False

    proxy = Proxy()
    with pytest.raises(ApiError) as e:
        await make(proxy, Stuck()).execute("x", timeout=5)
    assert "실행하지 않았" in str(e.value)
    assert proxy.of("POST", "/interrupt") == []


@pytest.mark.parametrize("method,args", [("upload", ("rel.txt", "a")), ("download", ("a", "rel.txt"))])
async def test_relative_local_path_is_rejected(method, args):
    proxy = Proxy()
    with pytest.raises(InvalidInput) as e:
        await getattr(make(proxy), method)(*args)
    assert "절대 경로" in str(e.value) and proxy.requests == []


async def test_file_limit_points_to_direct_download(tmp_path):
    assert jupyter.MAX_FILE_BYTES == 10 * 1024 * 1024
    big = tmp_path / "big"
    with big.open("wb") as f:
        f.truncate(jupyter.MAX_FILE_BYTES + 1)
    proxy = Proxy()
    with pytest.raises(InvalidInput) as e:
        await make(proxy).upload(big, "big")
    assert "git clone" in str(e.value) and proxy.requests == []


async def test_dlpc_usage_rules_are_told_to_the_model():
    server = build_server()
    for word in ("cloudflared", "huggingface-cli", "git clone", "토큰"):
        assert word in server.instructions
    async with Client(server) as c:
        tools = {t.name: t.description for t in (await c.list_tools()).tools}
    assert "cloudflared" in tools["run_command"]
    assert "백업" in tools["stop_server"]
    assert "10MB" in tools["upload_file"] and "10MB" in tools["download_file"]
