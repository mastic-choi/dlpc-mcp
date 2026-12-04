import json
import os
from pathlib import Path

import httpx

from .errors import LoginRequired

HOST = "dlpc.cs.kookmin.ac.kr"
BASE_URL = f"https://{HOST}"
SESSION_PATH = Path.home() / ".config" / "dlpc-mcp" / "session.json"


def save_session(cookies: list[dict], path: Path = SESSION_PATH) -> None:
    """DLPC 호스트의 쿠키만 소유자 전용 파일에 저장한다."""
    kept = [
        {"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c.get("path", "/")}
        for c in cookies
        if c.get("domain", "").lstrip(".") == HOST
    ]
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"cookies": kept}, f)


def load_cookies(path: Path = SESSION_PATH) -> httpx.Cookies:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["cookies"]
        jar = httpx.Cookies()
        for c in rows:
            jar.set(c["name"], c["value"], domain=c["domain"].lstrip("."), path=c["path"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise LoginRequired() from None
    return jar
