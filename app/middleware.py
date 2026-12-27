"""Request hardening: body size limits, origin checks and response headers."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings

IMPORT_PATH = "/api/campaigns/import"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
}


def error_response(status: int, code: str, message: str, **details: Any) -> JSONResponse:
    error = {"code": code, "message": message, **details}
    return JSONResponse({"error": error}, status_code=status)


class SecurityMiddleware:
    """Plain ASGI middleware, so uploads and downloads stream without buffering."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope["path"]

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if not path.startswith("/static/"):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        headers = Headers(scope=scope)
        if scope["method"] not in SAFE_METHODS:
            if headers.get("origin", "").lower() != self.settings.public_origin:
                response = error_response(
                    403,
                    "bad_origin",
                    f"Requests must come from {self.settings.public_origin}",
                )
                await response(scope, receive, send_with_headers)
                return

        limit = (
            self.settings.max_upload_bytes
            if path == IMPORT_PATH
            else self.settings.max_json_body_bytes
        )
        declared = headers.get("content-length", "")
        if declared.isdecimal() and int(declared) > limit:
            response = error_response(413, "payload_too_large", "The request is too large")
            await response(scope, receive, send_with_headers)
            return

        received = 0

        async def limited_receive() -> Message:
            # Content-Length can be absent, so count what actually arrives too.
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "The request is too large")
            return message

        await self.app(scope, limited_receive, send_with_headers)
