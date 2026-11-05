"""Expected application failures with messages safe for API and tool responses."""

from fastapi import Request
from fastapi.responses import JSONResponse

from .logging_config import logger


class AppError(Exception):
    def __init__(self, detail: str, *, status_code: int = 502) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


class ToolBudgetExceeded(AppError):
    """The agent could not submit findings after its bounded read budget."""

    def __init__(self) -> None:
        super().__init__("Agent could not finish within its read-tool budget.")


async def app_error_handler(request: Request, error: AppError) -> JSONResponse:
    logger.warning("application.error", extra={"fields": {
        "status_code": error.status_code,
    }})
    return JSONResponse(status_code=error.status_code, content={"detail": error.detail})
