import json
import re
from pathlib import Path

import httpx

from .auth import BASE_URL, SESSION_PATH, load_cookies
from .errors import ApiError, InvalidInput, LoginRequired, NotFound, UnexpectedResponse

LOGIN_HOST = "kconnect.cs.kookmin.ac.kr"
CPU_CHOICES = (1, 2, 3, 4, 6, 8, 12, 16, 20, 24, 32, 40, 48, 56, 64)
FRAMEWORKS = ("pytorch", "tensorflow")
MAX_GPU = 12
_UNSTABLE = ("devel", ".dev", "nightly", "-dev", "latest")
_TAG = re.compile(r"^([\d.]+)(?:-cuda([\d.]+))?-ubuntu([\d.]+)$")


def _detail(resp: httpx.Response) -> tuple[str, str]:
    """DLPC의 JSON 오류에서 (code, message)만 꺼낸다. 원문 본문은 노출하지 않는다."""
    try:
        d = resp.json()["detail"]
    except (ValueError, KeyError, TypeError):
        return "", resp.reason_phrase
    if isinstance(d, dict):
        return str(d.get("code", "")), str(d.get("message") or d.get("code") or resp.reason_phrase)
    return "", str(d)


def _version(text: str | None) -> tuple[int, ...]:
    return tuple(int(part) for part in (text or "").split(".") if part)


def summarize(job: dict) -> dict:
    env = {e.get("name"): e.get("value") for e in job.get("environs") or []}
    return {
        "id": job.get("id"),
        "name": job.get("name"),
        "status": job.get("status"),
        "cpu": job.get("cpuCores"),
        "gpu": job.get("gpuCores"),
        "image": env.get("container-image"),
        "application": env.get("start-application") or "jupyter",
    }


class DlpcClient:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http

    @classmethod
    def from_session(cls, path: Path = SESSION_PATH) -> "DlpcClient":
        return cls(httpx.AsyncClient(base_url=BASE_URL, cookies=load_cookies(path), timeout=30))

    async def request(self, method: str, path: str, **kw) -> httpx.Response:
        """`/api/v1` 아래를 호출한다. 리다이렉트를 따라가지 않고 재시도하지 않는다."""
        headers = dict(kw.pop("headers", None) or {})
        headers.setdefault("Accept", "application/json")
        if method.upper() != "GET":
            token = next((c.value for c in self.http.cookies.jar if c.name == "csrftoken"), None)
            if token:
                headers["X-CSRFToken"] = token
            headers["Origin"] = BASE_URL
            headers["Referer"] = BASE_URL + "/"
        try:
            resp = await self.http.request(
                method, "/api/v1" + path, headers=headers, follow_redirects=False, **kw)
        except httpx.HTTPError as e:
            never_sent = isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            if method.upper() == "GET" or never_sent:
                raise ApiError(0, f"연결에 실패했습니다 ({type(e).__name__})") from None
            raise ApiError(0, f"요청을 보낸 뒤 응답을 받지 못해 결과를 알 수 없습니다 ({type(e).__name__}). "
                              "다시 시도하기 전에 list_servers나 get_server로 상태를 확인하세요.") from None
        if resp.is_redirect and LOGIN_HOST in resp.headers.get("location", ""):
            raise LoginRequired()
        if resp.status_code in (401, 403):
            code, message = _detail(resp)
            if code == "not_authenticated" or resp.status_code == 401:
                raise LoginRequired()
            raise ApiError(resp.status_code, message)
        if resp.status_code == 404:
            raise NotFound(f"DLPC에서 찾을 수 없습니다: {path}")
        if not resp.is_success:
            raise ApiError(resp.status_code, _detail(resp)[1])
        return resp

    async def _get_json(self, path: str, **kw) -> dict:
        resp = await self.request("GET", path, **kw)
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise UnexpectedResponse(f"DLPC 응답 형태가 예상과 다릅니다 (API 변경 가능성): {path}")
        return data

    async def _results(self, path: str, params: dict) -> tuple[list, int]:
        data = await self._get_json(path, params=params)
        rows = data.get("results")
        if not isinstance(rows, list):
            raise UnexpectedResponse(f"DLPC 응답에 results가 없습니다 (API 변경 가능성): {path}")
        return rows, data.get("total", len(rows))

    async def me(self) -> dict:
        return await self._get_json("/user/0/")

    async def list_jobs(self) -> list[dict]:
        jobs: list[dict] = []
        page = 1
        while True:
            rows, total = await self._results("/job/", {"pgsz": 100, "page": page})
            jobs.extend(rows)
            if not rows or len(jobs) >= total:
                return jobs
            page += 1

    async def get_job(self, job_id: int) -> dict:
        return await self._get_json(f"/job/{int(job_id)}/")

    async def get_task(self, task_id: int) -> dict:
        return await self._get_json(f"/task/{int(task_id)}/")

    async def list_events(self, job_id: int, limit: int = 10) -> list[dict]:
        rows, _ = await self._results(f"/job/{int(job_id)}/event/", {"pgsz": limit})
        events = []
        for e in rows[:limit]:
            message = e.get("message")
            try:
                message = json.loads(message)["message"]
            except (ValueError, KeyError, TypeError):
                pass
            events.append({"time": e.get("created"), "status": e.get("status"),
                           "message": message, "error": bool(e.get("flagError"))})
        return events

    async def latest_tag(self, framework: str) -> str:
        """CUDA가 있는 가장 새로운 안정 버전 태그를 고른다."""
        data = await self._get_json(f"/docker/dlpc/{framework}/tags")
        candidates = []
        for tag in data.get("tags") or []:
            match = _TAG.match(tag)
            if match and not any(word in tag for word in _UNSTABLE):
                version, cuda, ubuntu = match.groups()
                candidates.append(((cuda is not None, _version(version), _version(cuda), _version(ubuntu)), tag))
        if not candidates:
            raise UnexpectedResponse(f"{framework} 이미지 태그를 찾지 못했습니다 (API 변경 가능성).")
        return max(candidates)[1]

    async def create_job(self, framework: str, cpu: int, gpu: int, name: str | None = None) -> dict:
        if framework not in FRAMEWORKS:
            raise InvalidInput(f"framework는 {', '.join(FRAMEWORKS)} 중 하나여야 합니다.")
        if cpu not in CPU_CHOICES:
            raise InvalidInput(f"cpu는 {', '.join(map(str, CPU_CHOICES))} 중 하나여야 합니다.")
        if not 0 <= gpu <= MAX_GPU:
            raise InvalidInput(f"gpu는 0에서 {MAX_GPU} 사이여야 합니다.")
        tag = await self.latest_tag(framework)
        body = {"style": "interactive", "cpuCores": cpu, "gpuCores": gpu, "filesystems": [],
                "environs": [{"name": "container-image", "value": f"dlpc/{framework}:{tag}"}]}
        if name:
            body["name"] = name
        resp = await self.request("POST", "/job/", json=body)
        try:
            job = resp.json()
            int(job["id"])
        except (ValueError, KeyError, TypeError):
            raise UnexpectedResponse(
                "생성 요청은 받아들여졌지만 응답에 서버 id가 없습니다. 다시 생성하기 전에 list_servers로 확인하세요.") from None
        return job

    async def restart_job(self, job_id: int) -> None:
        await self.request("POST", f"/job/{int(job_id)}/restart/", json={})

    async def delete_job(self, job_id: int) -> None:
        """서버를 중단한다. 삭제(숨기기) 옵션은 절대 보내지 않는다."""
        await self.request("DELETE", f"/job/{int(job_id)}/")

    async def start(self, job_id: int) -> dict:
        status = (await self.get_job(job_id)).get("status")
        if status != "stopped":
            return {"sent": False, "status": status}
        await self.restart_job(job_id)
        return {"sent": True, "status": status}

    async def stop(self, job_id: int) -> dict:
        status = (await self.get_job(job_id)).get("status")
        if status == "stopped":
            return {"sent": False, "status": status}
        await self.delete_job(job_id)
        return {"sent": True, "status": status}
