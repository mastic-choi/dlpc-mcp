import stat

import pytest

from dlpc_mcp.auth import load_cookies, save_session
from dlpc_mcp.errors import LoginRequired


def cookie(name, domain, value="v", path="/"):
    return {"name": name, "value": value, "domain": domain, "path": path}


def test_save_session_keeps_only_dlpc_cookies_with_0600(tmp_path):
    p = tmp_path / "c" / "session.json"
    save_session([cookie("sessionid", "dlpc.cs.kookmin.ac.kr"),
                  cookie("other", "kconnect.cs.kookmin.ac.kr"),
                  cookie("evil", "dlpc.cs.kookmin.ac.kr.example.com")], p)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert [c.name for c in load_cookies(p).jar] == ["sessionid"]


def test_load_without_file_requires_login(tmp_path):
    with pytest.raises(LoginRequired):
        load_cookies(tmp_path / "none.json")


def test_load_corrupt_file_requires_login(tmp_path):
    p = tmp_path / "session.json"
    p.write_text("{not json")
    with pytest.raises(LoginRequired):
        load_cookies(p)
