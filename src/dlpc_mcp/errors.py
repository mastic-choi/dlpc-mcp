class DlpcError(Exception):
    """DLPC 작업에서 사용자에게 알릴 수 있는 오류."""


class LoginRequired(DlpcError):
    def __init__(self, detail: str = "로그인이 필요합니다. login 도구로 다시 로그인하세요."):
        super().__init__(detail)


class NotFound(DlpcError):
    pass


class NotRunning(DlpcError):
    pass


class UnsupportedServer(DlpcError):
    pass


class InvalidInput(DlpcError):
    pass


class UnexpectedResponse(DlpcError):
    pass


class ApiError(DlpcError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"DLPC 요청이 실패했습니다 (HTTP {status}): {detail}")
        self.status = status
        self.detail = detail
