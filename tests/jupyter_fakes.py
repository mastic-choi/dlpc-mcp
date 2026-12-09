import asyncio
import json

import httpx

from dlpc_mcp.auth import BASE_URL
from dlpc_mcp.jupyter import JupyterClient

SPECS = {"default": "python3", "kernelspecs": {"python3": {}, "pytorch-2.14.0-cuda13.3-py3.12": {}}}


class Proxy:
    """/notebook/J5 를 흉내 내는 MockTransport 핸들러."""

    def __init__(self, status=None):
        self.status, self.requests, self.kernels, self.created = status, [], set(), []
        self.files = {}

    def __call__(self, req):
        self.requests.append(req)
        path = req.url.path.removeprefix("/notebook/J5/")
        if self.status:
            return httpx.Response(self.status)
        if path == "lab":
            return httpx.Response(200, html="<html>", headers={
                "set-cookie": "_xsrf=XS; Path=/notebook/J5/"})
        if path == "api/status":
            return httpx.Response(200, json={})
        if path == "api/kernelspecs":
            return httpx.Response(200, json=SPECS)
        if path == "api/kernels" and req.method == "POST":
            kid = f"k{len(self.created) + 1}"
            self.created.append(json.loads(req.content)["name"])
            self.kernels.add(kid)
            return httpx.Response(201, json={"id": kid})
        if path.endswith("/interrupt"):
            return httpx.Response(204)
        if path.startswith("api/kernels/"):
            kid = path.split("/")[-1]
            if kid not in self.kernels:
                return httpx.Response(404)
            if req.method == "DELETE":
                self.kernels.discard(kid)
                return httpx.Response(204)
            return httpx.Response(200, json={"id": kid})
        return httpx.Response(404)

    def of(self, method, suffix):
        return [r for r in self.requests if r.method == method and r.url.path.endswith(suffix)]


class Socket:
    """execute_request를 받으면 준비한 (종류, 내용) 목록을 돌려준다."""

    def __init__(self, replies, hang=False):
        self.replies, self.hang, self.queue = replies, hang, asyncio.Queue()
        self.connects = []

    def __call__(self, url, **kw):
        self.connects.append((url, kw))
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def _put(self, kind, content, parent):
        self.queue.put_nowait(json.dumps(
            {"header": {"msg_type": kind}, "parent_header": {"msg_id": parent}, "content": content}))

    async def send(self, raw):
        m = json.loads(raw)
        mid = m["header"]["msg_id"]
        if m["header"]["msg_type"] == "kernel_info_request":
            self._put("kernel_info_reply", {}, mid)
            return
        self.code = m["content"]["code"]
        self.queue.put_nowait(b"binary")
        self._put("stream", {"text": "남의 출력"}, "someone-else")
        for kind, content in self.replies:
            self._put(kind, content, mid)
        if not self.hang:
            self._put("execute_reply", {"status": "error" if any(k == "error" for k, _ in self.replies) else "ok"}, mid)
            self._put("status", {"execution_state": "idle"}, mid)

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.queue.get()


def make(proxy, socket=None):
    http = httpx.AsyncClient(base_url=BASE_URL, transport=httpx.MockTransport(proxy),
                             cookies={"sessionid": "SECRET123"})
    return JupyterClient(http, 5, ws_connect=socket or Socket([]))
