"""Opt-in Host and Origin checks against DNS rebinding and cross-site requests.

Both checks switch on only when ONTHESPOT_ALLOWED_HOSTS holds a comma-separated
list of host names (no ports), e.g. ``127.0.0.1,localhost``.  With the variable
unset or empty nothing is installed, so reverse-proxy setups that rewrite Host
keep working unchanged.
"""

import os
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_HOSTS_ENV = "ONTHESPOT_ALLOWED_HOSTS"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class OriginCheckMiddleware:
    """Refuse state-changing requests and WebSocket handshakes from foreign origins.

    Pure ASGI rather than BaseHTTPMiddleware: it only inspects the scope and
    either answers 403 or passes the untouched receive/send through, so
    streaming responses such as SSE are never buffered or wrapped.
    """

    def __init__(
        self, app: ASGIApp, allowed_hosts: Iterable[str], allowed_origins: Iterable[str]
    ) -> None:
        self.app = app
        self.allowed_hosts = frozenset(allowed_hosts)
        self.allowed_origins = frozenset(allowed_origins)

    def _origin_allowed(self, origin: str) -> bool:
        if origin in self.allowed_origins:
            return True
        try:
            # hostname is lower-cased, with port and IPv6 brackets dropped.
            host = urlsplit(origin).hostname
        except ValueError:
            return False
        return host in self.allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "websocket" or (
            kind == "http" and scope["method"] not in _SAFE_METHODS
        ):
            origin = next((v for k, v in scope["headers"] if k == b"origin"), None)
            if origin is not None and not self._origin_allowed(
                origin.decode("latin-1")
            ):
                if kind == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse("Origin not allowed", status_code=403)(
                        scope, receive, send
                    )
                return
        await self.app(scope, receive, send)


def install_http_guards(app, cors_origins: Iterable[str]) -> None:
    """Add the Host allowlist and Origin check when ONTHESPOT_ALLOWED_HOSTS is set.

    Call after every other ``add_middleware``: Starlette runs the last-added
    middleware first, so the Host check sees each request before anything else,
    and the Origin check runs next, ahead of CORS and the routes.
    """
    raw = os.environ.get(ALLOWED_HOSTS_ENV, "")
    hosts = [host.strip().lower() for host in raw.split(",") if host.strip()]
    if not hosts:
        return
    app.add_middleware(
        OriginCheckMiddleware, allowed_hosts=hosts, allowed_origins=cors_origins
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
