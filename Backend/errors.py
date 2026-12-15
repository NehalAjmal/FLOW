# errors.py
# Every error goes out in the contract's shape (frontend/CONTRACT_NOTES.md):
#   {"error": {"code": "...", "message": "..."}, "detail": ...}
# The app branches on `code` (invalid_credentials, mfa_invalid,
# llm_consent_required, rate_limited, not_found). `detail` is kept so the
# agent and older code that read it still work.
import re

from fastapi import Request
from fastapi.exceptions import HTTPException as FastAPIHTTPException
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_CODE = re.compile(r"^[a-z][a-z0-9_]{2,60}$")      # details that are already codes, e.g. "invite_used"

BY_STATUS = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
             409: "conflict", 422: "invalid", 429: "rate_limited"}


def code_for(status: int, detail, path: str) -> str:
    if isinstance(detail, str) and _CODE.match(detail):
        return detail
    if status == 401 and path.endswith("/auth/login"):
        return "invalid_credentials"
    if status == 401 and path.endswith("/auth/mfa/verify"):
        return "mfa_invalid"
    return BY_STATUS.get(status, f"http_{status}")


async def http_error(request: Request, exc: StarletteHTTPException):
    detail = exc.detail
    message = detail if isinstance(detail, str) else "Request failed"
    body = {"error": {"code": code_for(exc.status_code, detail, request.url.path), "message": message},
            "detail": detail}
    return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))


def install(app) -> None:
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(FastAPIHTTPException, http_error)
