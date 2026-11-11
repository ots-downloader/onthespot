"""Opt-in Host and Origin checks against DNS rebinding and cross-site requests.

Both checks switch on only when ONTHESPOT_ALLOWED_HOSTS holds a comma-separated
list of host names (no ports), e.g. ``127.0.0.1,localhost``.  With the variable
unset or empty nothing is installed, so reverse-proxy setups that rewrite Host
keep working unchanged.  An Origin passes only if it is in the CORS list or names
an allowed host on the same host:port as the request's own Host header.
With the same switch, a request whose Sec-Fetch-Site says another site started
it is refused too, since a plain cross-site GET (an image tag, a link) carries
no Origin and some GET routes change state.  Only a top-level page load of the
UI ("/", "/index.html") or "/auth" may come from another site, so a link to the
app still opens it.  No Sec-Fetch-Site header (curl, old browsers) passes.

The token gate switches on only when ONTHESPOT_API_TOKEN is set and non-empty.
The desktop launcher sets it to a fresh random URL-safe token on each start.
The cookie's name holds the port (see token_cookie_name), so two instances on
different ports keep separate cookies.  Known limit: cookies are not scoped by
port, so a program that serves a page on another loopback port and gets the
user to open it receives the token cookie.
The gate is aimed at other sites and at local users who cannot do that.
"""

import os
import secrets
from collections.abc import Iterable
from urllib.parse import parse_qs, urlsplit

from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import cookie_parser
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_HOSTS_ENV = "ONTHESPOT_ALLOWED_HOSTS"
API_TOKEN_ENV = "ONTHESPOT_API_TOKEN"
TOKEN_COOKIE = "onthespot_token"  # prefix; the full name ends in _<port>
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}
_TOKEN_REFUSED = "Not signed in. Open OnTheSpot from the OnTheSpot launcher."
_OTHER_SITE = frozenset({b"cross-site", b"same-site"})
_PAGES = frozenset({"/", "/index.html", "/auth"})  # see main.py's web-ui mount


def token_cookie_name(scope: Scope) -> str:
    """Return the token cookie's name for this request: ``onthespot_token_<port>``.

    Cookies ignore ports, so two instances on one host with one fixed name would
    overwrite each other's cookie and sign each other's tabs out.  The port comes
    from the Host header, the address the browser used and the one its cookie jar
    sees, not from ``scope["server"]``, the socket the server listens on: behind a
    proxy or a Docker port mapping the two differ, and two containers can share
    one inner port behind different outer ones.  A Host without a port gives the
    scheme's default port.  The Host check, when on, has already vetted the header;
    either way only the token value, never the name, lets a request through.
    """
    host = next((v for k, v in scope["headers"] if k == b"host"), b"")
    try:
        port = urlsplit("//" + host.decode("latin-1")).port
    except ValueError:
        port = None
    return f"{TOKEN_COOKIE}_{port or _DEFAULT_PORTS.get(scope.get('scheme'), 0)}"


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

    def _origin_allowed(self, origin: str, scope: Scope) -> bool:
        """Pass CORS-listed origins, else only the request's own allowed host:port."""
        if origin in self.allowed_origins:
            return True
        host = next((v for k, v in scope["headers"] if k == b"host"), b"")
        try:
            # hostname is lower-cased, with IPv6 brackets dropped; .port may raise.
            own, sent = urlsplit("//" + host.decode("latin-1")), urlsplit(origin)
            return (
                sent.hostname in self.allowed_hosts
                and sent.hostname == own.hostname
                and (sent.port or _DEFAULT_PORTS.get(sent.scheme))
                == (own.port or _DEFAULT_PORTS.get(scope.get("scheme")))
            )
        except ValueError:
            return False

    def _other_site_refused(self, scope: Scope) -> bool:
        """Refuse an http request another site started, unless it opens a UI page.

        A cross-origin fetch from a CORS-listed origin sends Origin and passes.
        """
        headers = dict(scope["headers"])
        if headers.get(b"sec-fetch-site") not in _OTHER_SITE:
            return False
        if (
            scope["method"] == "GET"
            and scope["path"] in _PAGES
            and headers.get(b"sec-fetch-mode") == b"navigate"
            and headers.get(b"sec-fetch-dest") == b"document"
        ):
            return False
        origin = headers.get(b"origin")
        return origin is None or not self._origin_allowed(
            origin.decode("latin-1"), scope
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "http" and self._other_site_refused(scope):
            await PlainTextResponse("Cross-site request refused", status_code=403)(
                scope, receive, send
            )
            return
        if kind == "websocket" or (
            kind == "http" and scope["method"] not in _SAFE_METHODS
        ):
            origin = next((v for k, v in scope["headers"] if k == b"origin"), None)
            if origin is not None and not self._origin_allowed(
                origin.decode("latin-1"), scope
            ):
                if kind == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse("Origin not allowed", status_code=403)(
                        scope, receive, send
                    )
                return
        await self.app(scope, receive, send)


class TokenGateMiddleware:
    """Require the launcher's per-start token on every request except ``/auth``.

    ``GET /auth?t=<token>`` swaps the token for an HttpOnly, SameSite=Strict
    session cookie and redirects to ``/`` so the token leaves the address bar.
    Every other http request and WebSocket handshake must carry that cookie.
    Pure ASGI for the same reason as OriginCheckMiddleware.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

    def _matches(self, value: str | None) -> bool:
        return value is not None and secrets.compare_digest(value.encode(), self.token)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if kind == "http" and scope["path"] == "/auth":
            query = parse_qs(scope["query_string"].decode("latin-1"))
            if self._matches(query.get("t", [None])[0]):
                response = RedirectResponse("/", status_code=303)
                response.set_cookie(
                    token_cookie_name(scope),
                    self.token.decode(),
                    httponly=True,
                    samesite="strict",
                    path="/",
                )
                response.headers["Cache-Control"] = "no-store"
                response.headers["Referrer-Policy"] = "no-referrer"
            else:
                response = PlainTextResponse(_TOKEN_REFUSED, status_code=401)
            await response(scope, receive, send)
            return
        raw = "; ".join(
            v.decode("latin-1") for k, v in scope["headers"] if k == b"cookie"
        )
        if self._matches(cookie_parser(raw).get(token_cookie_name(scope))):
            await self.app(scope, receive, send)
        elif kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await PlainTextResponse(_TOKEN_REFUSED, status_code=401)(
                scope, receive, send
            )


def install_http_guards(app, cors_origins: Iterable[str]) -> None:
    """Add the opt-in Host allowlist, Origin check and token gate.

    Call after every other ``add_middleware``: Starlette runs the last-added
    middleware first, so the Host check sees each request before anything else,
    then the Origin check, then the token gate, ahead of CORS and the routes.
    """
    token = os.environ.get(API_TOKEN_ENV, "")
    if token:
        app.add_middleware(TokenGateMiddleware, token=token)
    raw = os.environ.get(ALLOWED_HOSTS_ENV, "")
    hosts = [host.strip().lower() for host in raw.split(",") if host.strip()]
    if not hosts:
        return
    app.add_middleware(
        OriginCheckMiddleware, allowed_hosts=hosts, allowed_origins=cors_origins
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
