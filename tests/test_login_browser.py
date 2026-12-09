from playwright.async_api import Error

from dlpc_mcp.auth import _launch


class Chromium:
    def __init__(self, missing_chrome):
        self.calls, self.missing_chrome = [], missing_chrome

    async def launch(self, **kw):
        self.calls.append(kw)
        if self.missing_chrome and kw.get("channel") == "chrome":
            raise Error("Chromium distribution 'chrome' is not found")
        return kw


class P:
    def __init__(self, missing):
        self.chromium = Chromium(missing)


async def test_uses_installed_chrome_first():
    assert await _launch(P(False)) == {"channel": "chrome", "headless": False}


async def test_falls_back_to_bundled_chromium():
    assert await _launch(P(True)) == {"headless": False}
