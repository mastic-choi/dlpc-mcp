import httpx

from dlpc_mcp.api import DlpcClient
from dlpc_mcp.auth import BASE_URL


def make_client(handler, cookies=None):
    jar = httpx.Cookies()
    for name, value in (cookies or {"csrftoken": "tok", "sessionid": "SECRET123"}).items():
        jar.set(name, value, domain="dlpc.cs.kookmin.ac.kr", path="/")
    http = httpx.AsyncClient(base_url=BASE_URL, cookies=jar, transport=httpx.MockTransport(handler))
    return DlpcClient(http)
