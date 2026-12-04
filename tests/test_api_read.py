import httpx
import pytest

from dlpc_mcp.api import summarize
from dlpc_mcp.errors import ApiError, LoginRequired, NotFound, UnexpectedResponse
from helpers import make_client


@pytest.mark.parametrize("resp", [
    httpx.Response(302, headers={"location": "https://kconnect.cs.kookmin.ac.kr/account/signin"}),
    httpx.Response(403, json={"detail": {"code": "not_authenticated"}}),
    httpx.Response(401, json={"detail": {"code": "not_authenticated"}}),
])
async def test_expired_session_is_login_required(resp):
    with pytest.raises(LoginRequired):
        await make_client(lambda r: resp).get_job(1)


async def test_other_403_is_api_error():
    client = make_client(lambda r: httpx.Response(403, json={"detail": {"code": "no_license", "message": "라이선스 없음"}}))
    with pytest.raises(ApiError) as e:
        await client.get_job(1)
    assert e.value.status == 403 and "라이선스 없음" in str(e.value)


async def test_http_errors_are_distinguished():
    with pytest.raises(NotFound):
        await make_client(lambda r: httpx.Response(404)).get_job(1)
    with pytest.raises(ApiError) as e:
        await make_client(lambda r: httpx.Response(500)).get_job(1)
    assert e.value.status == 500
    with pytest.raises(UnexpectedResponse):
        await make_client(lambda r: httpx.Response(200, html="<html>")).get_job(1)


async def test_list_jobs_reads_all_pages():
    def handler(req):
        page = int(req.url.params["page"])
        rows = {1: [{"id": 1}, {"id": 2}], 2: [{"id": 3}]}[page]
        return httpx.Response(200, json={"total": 3, "results": rows})

    assert [j["id"] for j in await make_client(handler).list_jobs()] == [1, 2, 3]


async def test_list_jobs_unexpected_shape():
    with pytest.raises(UnexpectedResponse):
        await make_client(lambda r: httpx.Response(200, json=[1])).list_jobs()


async def test_list_events_decodes_message():
    row = {"created": "t", "status": "대기", "flagError": False,
           "message": '{"source": {}, "message": "컨테이너를 준비합니다."}'}
    client = make_client(lambda r: httpx.Response(200, json={"total": 1, "results": [row]}))
    assert await client.list_events(1) == [
        {"time": "t", "status": "대기", "message": "컨테이너를 준비합니다.", "error": False}]


def test_summarize():
    s = summarize({"id": 1, "name": "n", "status": "running", "cpuCores": 2, "gpuCores": 1,
                   "environs": [{"name": "container-image", "value": "dlpc/pytorch:2.14.0-cuda13.3-ubuntu24.04"}]})
    assert s == {"id": 1, "name": "n", "status": "running", "cpu": 2, "gpu": 1,
                 "image": "dlpc/pytorch:2.14.0-cuda13.3-ubuntu24.04", "application": "jupyter"}


async def test_errors_never_contain_cookie_values():
    with pytest.raises(ApiError) as e:
        await make_client(lambda r: httpx.Response(500, text="boom SECRET123")).get_job(1)
    assert "SECRET123" not in str(e.value)


async def test_transport_failure_is_api_error():
    def handler(req):
        raise httpx.ConnectError("down")

    with pytest.raises(ApiError):
        await make_client(handler).get_job(1)
