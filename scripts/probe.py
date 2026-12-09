"""브라우저 밖에서 DLPC에 접근되는지 확인하는 수동 점검. 쿠키 값은 출력하지 않는다.

사용: uv run python scripts/probe.py read <id> | exec <id> | create | stop <id>
create와 stop은 실제 자원을 만들거나 중단한다.
"""
import asyncio
import json
import sys
import uuid

import websockets

from dlpc_mcp.api import DlpcClient
from dlpc_mcp.auth import BASE_URL


async def read(c, job_id):
    job = await c.get_job(job_id)
    env = {e["name"]: e["value"] for e in job["environs"]}
    task = await c.get_task(job["latestTask"])
    print("job", job["status"], "task", task["status"], "cpu", job["cpuCores"], "gpu", job["gpuCores"])
    print("environs", env, "isError", job["isError"])
    for e in await c.list_events(job_id, 3):
        print("event", e["time"][11:19], e["status"])


async def create(c):
    body = {"style": "interactive", "cpuCores": 2, "gpuCores": 0, "name": "dlpc-mcp-probe",
            "environs": [{"name": "container-image", "value": "dlpc/pytorch:2.14.0-cuda13.3-ubuntu24.04"}],
            "filesystems": []}
    resp = await c.request("POST", "/job/", json=body)
    job = resp.json()
    print("create", resp.status_code, "id", job.get("id"), "status", job.get("status"), "keys", sorted(job))


async def stop(c, job_id):
    resp = await c.request("DELETE", f"/job/{job_id}/")
    print("delete", resp.status_code)
    await read(c, job_id)


def xsrf_of(c, job_id):
    for cookie in c.http.cookies.jar:
        if cookie.name == "_xsrf" and cookie.path.startswith(f"/notebook/J{job_id}"):
            return cookie.value.strip('"'), cookie.path
    return None, None


async def execute(c, job_id):
    base = f"/notebook/J{job_id}"
    r = await c.http.get(base + "/api/status", follow_redirects=False)
    print("status before lab", r.status_code)
    r = await c.http.get(base + "/lab", follow_redirects=True)
    token, path = xsrf_of(c, job_id)
    print("lab", r.status_code, "history", [h.status_code for h in r.history], "xsrf", bool(token), "path", path)
    r = await c.http.get(base + "/api/status")
    print("api/status", r.status_code)
    headers = {"X-XSRFToken": token or "", "Origin": BASE_URL, "Referer": BASE_URL + base + "/lab"}
    r = await c.http.post(base + "/api/kernels", json={"name": "python3"}, headers=headers)
    print("create kernel", r.status_code)
    kernel = r.json()["id"]
    try:
        session, msg_id = uuid.uuid4().hex, uuid.uuid4().hex
        ws_path = f"{base}/api/kernels/{kernel}/channels?session_id={session}"
        cookie = c.http.build_request("GET", ws_path).headers.get("cookie", "")
        url = BASE_URL.replace("https", "wss") + ws_path
        async with websockets.connect(url, origin=BASE_URL, additional_headers={"Cookie": cookie},
                                      max_size=None) as ws:
            def message(kind, content, mid):
                return json.dumps({"header": {"msg_id": mid, "msg_type": kind, "username": "probe",
                                              "session": session, "version": "5.3"},
                                   "parent_header": {}, "metadata": {}, "channel": "shell",
                                   "content": content})

            await ws.send(message("kernel_info_request", {}, "info"))
            sent = False
            async with asyncio.timeout(90):
                async for raw in ws:
                    if not isinstance(raw, str):
                        print("binary frame")
                        continue
                    m = json.loads(raw)
                    kind = m.get("msg_type") or m["header"]["msg_type"]
                    parent = m.get("parent_header", {}).get("msg_id")
                    if kind == "kernel_info_reply" and not sent:
                        sent = True
                        print("kernel ready; subprotocol", ws.subprotocol)
                        await ws.send(message("execute_request", {"code": "print(1)", "silent": False,
                                      "store_history": False, "user_expressions": {}, "allow_stdin": False}, msg_id))
                    if parent == msg_id and kind == "stream":
                        print("output", repr(m["content"]["text"]))
                    if parent == msg_id and kind == "execute_reply":
                        print("reply", m["content"]["status"])
                        break
    finally:
        r = await c.http.delete(f"{base}/api/kernels/{kernel}", headers=headers)
        print("delete kernel", r.status_code)


async def main():
    command, *args = sys.argv[1:]
    c = DlpcClient.from_session()
    fn = {"read": read, "exec": execute, "create": create, "stop": stop}[command]
    await fn(c, *map(int, args))


asyncio.run(main())
