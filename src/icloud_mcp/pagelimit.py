"""A cap on what the web pages read of a request body."""
from __future__ import annotations

from typing import Any

from mcp.server.transport_security import RequestBodyLimitMiddleware

_PAGE_BODY_BYTES = 256 * 1024


class PageBodyLimit:
    """Caps what the web pages (sign-in, approvals, settings) read into memory, since most are reached before signing in. /mcp has
    its own limit, and a file upload (/files/<token>, /dashboard/attach/<id>/file) is checked by its route before it is read."""

    def __init__(self, app: Any) -> None:
        self.app, self.limited = app, RequestBodyLimitMiddleware(app, _PAGE_BODY_BYTES)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        own = path.rstrip("/") == "/mcp" or path.startswith("/files/") or (path.startswith("/dashboard/attach/") and path.endswith("/file"))
        await (self.app if own or scope.get("method") in ("GET", "HEAD") else self.limited)(scope, receive, send)
