import base64
import json

import httpx
import pytest

import dlpc_mcp.jupyter as jupyter
from dlpc_mcp.errors import InvalidInput
from jupyter_fakes import Proxy, make


class Files(Proxy):
    def __call__(self, req):
        path = req.url.path.removeprefix("/notebook/J5/")
        if not path.startswith("api/contents"):
            return super().__call__(req)
        self.requests.append(req)
        name = path.removeprefix("api/contents").strip("/")
        if req.method == "PUT":
            self.files[name] = base64.b64decode(json.loads(req.content)["content"])
            return httpx.Response(201, json={})
        if name == "":
            rows = [{"name": n, "path": n, "type": "file", "size": len(v)} for n, v in self.files.items()]
            return httpx.Response(200, json={"type": "directory", "content": rows})
        if name not in self.files:
            return httpx.Response(404)
        body = {"type": "file", "name": name, "size": len(self.files[name]), "content": None}
        if req.url.params.get("content") != "0":
            body["content"] = base64.b64encode(self.files[name]).decode()
            body["format"] = "base64"
        return httpx.Response(200, json=body)


async def test_list_files():
    proxy = Files()
    proxy.files["a.txt"] = b"abc"
    assert await make(proxy).list_files() == [{"name": "a.txt", "path": "a.txt", "type": "file", "size": 3}]


async def test_upload_roundtrip_base64(tmp_path):
    proxy = Files()
    src = tmp_path / "s.bin"
    src.write_bytes(b"\x00\xff")
    client = make(proxy)
    assert await client.upload(src, "/한글 파일#1.bin") == {"path": "한글 파일#1.bin", "bytes": 2}
    [put] = proxy.of("PUT", ".bin")
    assert json.loads(put.content)["format"] == "base64" and b"%ED%95%9C" in put.url.raw_path
    assert put.headers["x-xsrftoken"] == "XS"
    dst = tmp_path / "d.bin"
    assert (await client.download("한글 파일#1.bin", dst))["bytes"] == 2
    assert dst.read_bytes() == b"\x00\xff"


async def test_upload_does_not_overwrite_by_default(tmp_path):
    proxy = Files()
    proxy.files["a"] = b"old"
    src = tmp_path / "s"
    src.write_bytes(b"new")
    with pytest.raises(InvalidInput):
        await make(proxy).upload(src, "a")
    assert proxy.of("PUT", "/a") == []
    await make(proxy).upload(src, "a", overwrite=True)
    assert proxy.files["a"] == b"new"


@pytest.mark.parametrize("make_path", [lambda t: t / "none", lambda t: t])
async def test_upload_missing_or_directory_sends_nothing(tmp_path, make_path):
    proxy = Files()
    with pytest.raises(InvalidInput):
        await make(proxy).upload(make_path(tmp_path), "a")
    assert proxy.requests == []


async def test_upload_too_large_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(jupyter, "MAX_FILE_BYTES", 3)
    src = tmp_path / "s"
    src.write_bytes(b"1234")
    proxy = Files()
    with pytest.raises(InvalidInput):
        await make(proxy).upload(src, "a")
    assert proxy.requests == []


async def test_download_does_not_overwrite_by_default(tmp_path):
    proxy = Files()
    proxy.files["a"] = b"remote"
    dst = tmp_path / "d"
    dst.write_bytes(b"local")
    with pytest.raises(InvalidInput):
        await make(proxy).download("a", dst)
    assert dst.read_bytes() == b"local" and proxy.requests == []


async def test_download_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(jupyter, "MAX_FILE_BYTES", 3)
    proxy = Files()
    proxy.files["a"] = b"1234"
    with pytest.raises(InvalidInput):
        await make(proxy).download("a", tmp_path / "d")
    assert not (tmp_path / "d").exists()


@pytest.mark.parametrize("bad", ["../etc/passwd", "a/../../b"])
async def test_rejects_parent_segments(bad, tmp_path):
    proxy = Files()
    with pytest.raises(InvalidInput):
        await make(proxy).list_files(bad)
    assert proxy.requests == []
