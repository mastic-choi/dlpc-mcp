import asyncio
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


async def login_interactive(path: Path = SESSION_PATH, timeout_seconds: float = 300) -> None:
    """브라우저 창을 열어 사용자가 직접 로그인하게 하고, 성공하면 DLPC 쿠키를 저장한다."""
    from playwright.async_api import Error, async_playwright

    try:
        async with async_playwright() as p:
            browser = await _launch(p)
            try:
                context = await browser.new_context()
                page = await context.new_page()
                await page.goto(BASE_URL + "/jobs/dashboard")
                deadline = asyncio.get_running_loop().time() + timeout_seconds
                while asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(3)
                    if page.is_closed():
                        break
                    if await _logged_in(context):
                        save_session(await context.cookies(), path)
                        return
            finally:
                await browser.close()
    except Error as e:
        if "Executable doesn't exist" in str(e):
            raise LoginRequired(
                "로그인용 브라우저가 없습니다. `uv run playwright install chromium`을 실행하세요.") from None
        raise LoginRequired("로그인 창이 닫혔거나 열 수 없습니다. login 도구로 다시 시도하세요.") from None
    raise LoginRequired("로그인이 확인되지 않았습니다 (창을 닫았거나 시간 초과). login 도구로 다시 시도하세요.")


async def _logged_in(context) -> bool:
    resp = await context.request.get(BASE_URL + "/api/v1/user/0/", max_redirects=0)
    if resp.status != 200:
        return False
    try:
        return (await resp.json())["id"] > 0
    except (ValueError, KeyError, TypeError):
        return False


async def _launch(p):
    """설치된 Chrome을 먼저 쓰고, 없으면 Playwright의 Chromium을 쓴다."""
    from playwright.async_api import Error

    try:
        return await p.chromium.launch(channel="chrome", headless=False)
    except Error:
        return await p.chromium.launch(headless=False)
