import json

import httpx
import pytest

from dlpc_mcp.errors import ApiError, InvalidInput, UnexpectedResponse
from helpers import make_client


class Api:
    def __init__(self, status="running", delete_status=204, tags=()):
        self.status, self.delete_status, self.tags, self.requests = status, delete_status, list(tags), []

    def __call__(self, req):
        self.requests.append(req)
        path = req.url.path
        if req.method == "DELETE":
            return httpx.Response(self.delete_status)
        if path.endswith("/tags"):
            return httpx.Response(200, json={"tags": self.tags})
        if req.method == "POST" and path == "/api/v1/job/":
            return httpx.Response(201, json={"id": 99, "status": "pending"})
        if req.method == "POST":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"id": 7, "status": self.status})

    def writes(self):
        return [r for r in self.requests if r.method != "GET"]


async def test_stop_sends_plain_delete():
    api = Api("running")
    assert (await make_client(api).stop(7))["sent"] is True
    [req] = api.writes()
    assert req.method == "DELETE" and req.url.path == "/api/v1/job/7/"
    assert "xdeletemethod" not in (str(req.url) + str(req.headers) + req.content.decode()).lower()
    assert "x-delete-method" not in str(req.headers).lower()
    assert req.headers["x-csrftoken"] == "tok"


async def test_stop_on_stopped_sends_nothing():
    api = Api("stopped")
    assert await make_client(api).stop(7) == {"sent": False, "status": "stopped"}
    assert api.writes() == []


@pytest.mark.parametrize("status", ["running", "connecting", "failed", "something-new"])
async def test_start_only_restarts_stopped(status):
    api = Api(status)
    assert await make_client(api).start(7) == {"sent": False, "status": status}
    assert api.writes() == []


async def test_start_stopped_posts_restart_once():
    api = Api("stopped")
    assert (await make_client(api).start(7))["sent"] is True
    [req] = api.writes()
    assert req.url.path == "/api/v1/job/7/restart/" and json.loads(req.content) == {}


async def test_write_is_not_retried():
    api = Api("running", delete_status=500)
    with pytest.raises(ApiError):
        await make_client(api).stop(7)
    assert len(api.writes()) == 1


async def test_latest_tag_prefers_newest_stable_cuda():
    api = Api(tags=["2.9.1-cuda13.0-ubuntu24.04", "2.14.0-ubuntu24.04", "2.14.0-cuda13.2-ubuntu24.04",
                    "2.14.0-cuda13.3-ubuntu22.04", "2.14.0-cuda13.3-ubuntu24.04",
                    "2.15.0.dev-cuda13.3-ubuntu24.04", "latest-cuda"])
    assert await make_client(api).latest_tag("pytorch") == "2.14.0-cuda13.3-ubuntu24.04"
    assert api.requests[0].url.path == "/api/v1/docker/dlpc/pytorch/tags"


async def test_latest_tag_without_candidates():
    with pytest.raises(UnexpectedResponse):
        await make_client(Api(tags=["latest"])).latest_tag("pytorch")


@pytest.mark.parametrize("name", [None, "x"])
async def test_create_body(name):
    api = Api(tags=["2.14.0-cuda13.3-ubuntu24.04"])
    job = await make_client(api).create_job("pytorch", cpu=2, gpu=0, name=name)
    assert job["id"] == 99
    [req] = api.writes()
    expected = {"style": "interactive", "cpuCores": 2, "gpuCores": 0, "filesystems": [],
                "environs": [{"name": "container-image", "value": "dlpc/pytorch:2.14.0-cuda13.3-ubuntu24.04"}]}
    if name:
        expected["name"] = name
    assert json.loads(req.content) == expected


@pytest.mark.parametrize("kw", [dict(framework="caffe", cpu=2, gpu=0), dict(framework="pytorch", cpu=5, gpu=0),
                                dict(framework="pytorch", cpu=2, gpu=-1), dict(framework="pytorch", cpu=2, gpu=13)])
async def test_create_rejects_bad_input_without_request(kw):
    api = Api()
    with pytest.raises(InvalidInput):
        await make_client(api).create_job(**kw)
    assert api.requests == []
