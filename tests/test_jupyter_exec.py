import pytest

from dlpc_mcp.errors import InvalidInput, LoginRequired, NotRunning
from dlpc_mcp.jupyter import MAX_OUTPUT
from jupyter_fakes import Proxy, Socket, make

STREAM = ("stream", {"text": "hi\n"})


async def test_execute_collects_stream_and_result():
    sock = Socket([STREAM, ("execute_result", {"data": {"text/plain": "42"}})])
    r = await make(Proxy(), sock).execute("print('hi'); 42")
    assert (r.status, r.output, r.truncated, r.kernel) == ("ok", "hi\n42", False, "python3")
    assert sock.code == "print('hi'); 42"
    url, kw = sock.connects[0]
    assert url.startswith("wss://dlpc.cs.kookmin.ac.kr/notebook/J5/api/kernels/k1/channels")
    assert "sessionid=SECRET123" in kw["additional_headers"]["Cookie"]


async def test_ignores_messages_of_other_requests():
    r = await make(Proxy(), Socket([STREAM])).execute("x")
    assert r.output == "hi\n"


async def test_images_are_noted():
    r = await make(Proxy(), Socket([("display_data", {"data": {"image/png": "AAAA"}})])).execute("x")
    assert "image/png" in r.output and "AAAA" not in r.output


async def test_error_traceback_is_ansi_free():
    sock = Socket([("error", {"ename": "E", "evalue": "v", "traceback": ["\x1b[0;31mE\x1b[0m: v"]})])
    r = await make(Proxy(), sock).execute("x")
    assert r.status == "error" and "E: v" in r.output and "\x1b[" not in r.output


async def test_long_output_keeps_tail():
    sock = Socket([("stream", {"text": "a" * MAX_OUTPUT}), ("stream", {"text": "b" * MAX_OUTPUT * 2 + "END"})])
    r = await make(Proxy(), sock).execute("x")
    assert r.truncated and len(r.output) <= MAX_OUTPUT + 100 and r.output.endswith("END")


async def test_timeout_interrupts_and_keeps_partial_output():
    proxy = Proxy()
    r = await make(proxy, Socket([STREAM], hang=True)).execute("x", timeout=0.05)
    assert r.status == "timeout" and "hi" in r.output
    assert len(proxy.of("POST", "/k1/interrupt")) == 1


@pytest.mark.parametrize("kw,expected", [
    (dict(framework="pytorch"), "pytorch-2.14.0-cuda13.3-py3.12"),
    (dict(), "python3"),
    (dict(framework="tensorflow"), "python3"),
    (dict(kernel="python3", framework="pytorch"), "python3"),
])
async def test_kernel_choice(kw, expected):
    assert (await make(Proxy()).execute("x", **kw)).kernel == expected


async def test_unknown_kernel_is_rejected():
    proxy = Proxy()
    with pytest.raises(InvalidInput):
        await make(proxy).execute("x", kernel="zsh")
    assert proxy.created == []


async def test_reuses_kernel_and_recreates_if_gone():
    proxy = Proxy()
    client = make(proxy)
    await client.execute("x")
    await client.execute("x")
    assert len(proxy.created) == 1
    proxy.kernels.clear()
    await client.execute("x")
    assert len(proxy.created) == 2


async def test_close_deletes_only_own_kernels():
    proxy = Proxy()
    proxy.kernels.add("someone")
    client = make(proxy)
    await client.execute("x")
    await client.close()
    assert proxy.kernels == {"someone"}
    assert [r.url.path for r in proxy.requests if r.method == "DELETE"] == ["/notebook/J5/api/kernels/k1"]


@pytest.mark.parametrize("code,exc", [(500, NotRunning), (503, NotRunning), (403, LoginRequired)])
async def test_proxy_errors(code, exc):
    with pytest.raises(exc):
        await make(Proxy(status=code)).execute("x")


async def test_ping():
    assert await make(Proxy()).ping() is True
    assert await make(Proxy(status=500)).ping() is False


async def test_writes_send_xsrf_header():
    proxy = Proxy()
    await make(proxy).execute("x")
    [create] = proxy.of("POST", "/api/kernels")
    assert create.headers["x-xsrftoken"] == "XS"


async def test_xsrf_cookie_of_another_server_is_not_used():
    client = make(Proxy())
    client.http.cookies.set("_xsrf", "OTHER", domain="dlpc.cs.kookmin.ac.kr", path="/notebook/J55/")
    assert client._xsrf() is None
