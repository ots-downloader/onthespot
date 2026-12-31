"""Host, Origin and framing rules against other websites, and a token gate.

The Host and Origin checks are always on.  A Host header passes if it holds an
IP address, ``localhost``, a name with no dot (``nas``, a Docker service name)
or a name under a suffix kept for private networks (see _HOME_SUFFIXES).  A DNS
rebinding page must send a public DNS name that its owner controls as the Host,
and none of those forms can be one.  ONTHESPOT_ALLOWED_HOSTS adds more names, as
a list split on commas or spaces, where a scheme or a port is ignored;
``*.example.com`` covers every name that ends in ``.example.com``, and ``*``
turns the Host check off.

A request with an Origin header, whatever its method, passes only if the Origin
has the same host and port as the request's own Host header or is in the CORS
list (ONTHESPOT_CORS_ORIGINS).  A request without one is refused if its
Sec-Fetch-Site says another site started it, since a plain cross-site GET (an
image tag, a link) carries no Origin.  Only a top-level page load of the UI
("/", "/index.html") or "/auth" may come from another site, so a link to the app
still opens it (or, with ONTHESPOT_FRAME_ANCESTORS set, shows it in an iframe).
A request with neither header passes: curl, scripts, and a
cross-site GET to a plain-http LAN address, where browsers leave out
Sec-Fetch-Site.  So a GET route must not change state.

The UI's own script and style files (GET under /assets/) skip the Origin rule.
Browsers may send an Origin for them even on the same site, so without this a
proxy that changes the Host would leave a blank page in place of the UI, which
shows the refusal and its fix.  They are the same public files on every install.

Every response also tells the browser who may show the app in a frame: only the
app itself, plus the origins in ONTHESPOT_FRAME_ANCESTORS.  Starlette's own plain
"Internal Server Error" for an unhandled exception is made outside all
middleware and goes without.

The token gate switches on only when ONTHESPOT_API_TOKEN is set and non-empty.
The desktop launcher sets it to a fresh random URL-safe token on each start.
The cookie's name holds the port (see token_cookie_name), so two instances on
different ports keep separate cookies.  Known limit: cookies are not scoped by
port, so a program that serves a page on another loopback port and gets the
user to open it receives the token cookie.
The gate is aimed at other sites and at local users who cannot do that.
"""

import os
import re
import secrets
from collections.abc import Collection, Iterable
from ipaddress import ip_address
from urllib.parse import parse_qs, urlsplit

from starlette.requests import cookie_parser
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .runtimedata import get_logger

logger = get_logger("http_guard")

ALLOWED_HOSTS_ENV = "ONTHESPOT_ALLOWED_HOSTS"
CORS_ORIGINS_ENV = "ONTHESPOT_CORS_ORIGINS"
FRAME_ANCESTORS_ENV = "ONTHESPOT_FRAME_ANCESTORS"
API_TOKEN_ENV = "ONTHESPOT_API_TOKEN"
TOKEN_COOKIE = "onthespot_token"  # prefix; the full name ends in _<port>
_DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}
_TOKEN_REFUSED = "Not signed in. Open /auth?t=YOUR-TOKEN at this address once in this browser."
_OTHER_SITE = frozenset({b"cross-site", b"same-site"})
_HOME_SUFFIXES = (".local", ".localhost", ".localdomain", ".home.arpa", ".home", ".internal", ".lan")
_HOST = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]{1,254})(?::(\d{0,5}))?")
_MAX_LOGGED = 100
_PAGES = frozenset({"/", "/index.html", "/auth"})  # see main.py's web-ui mount
_ASSETS = "/assets/"  # Vite's output folder for the UI's script and style files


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


def _env_list(name: str) -> list[str]:
    """Return the entries of a comma- or space-separated environment variable."""
    return os.environ.get(name, "").replace(",", " ").split()


def _split_host(value: str) -> tuple[str, int | None] | None:
    """Split ``host[:port]`` into a lower-case name and a port, None if malformed.

    One trailing dot is dropped and an IPv6 address keeps its brackets.
    """
    match = _HOST.fullmatch(value)
    if match is None:
        return None
    name = match[1].lower().removesuffix(".")
    if name.startswith("["):
        try:
            name = f"[{ip_address(name[1:-1])}]"
        except ValueError:
            return None
    return (name, int(match[2]) if match[2] else None) if name else None


def _request_host(scope: Scope) -> tuple[str, int | None] | None:
    """Return the request's own Host header, split."""
    host = next((v for k, v in scope["headers"] if k == b"host"), b"")
    return _split_host(host.decode("latin-1"))


def _split_origin(origin: str) -> tuple[str, str, int | None] | None:
    """Split an http(s) Origin into scheme, name and explicit port, else None."""
    try:
        parts = urlsplit(origin)
    except ValueError:
        return None
    host = _split_host(parts.netloc)
    if parts.scheme not in ("http", "https") or host is None:
        return None
    return (parts.scheme, *host)


def _join_origin(scheme: str, name: str, port: int | None) -> str:
    """Return ``scheme://name[:port]``."""
    return f"{scheme}://{name}" + (f":{port}" if port else "")


def env_origins(name: str) -> list[str]:
    """Return the origins in an environment variable as browsers send them; log bad entries.

    That form is lower case, with no default port.  Apart from one slash at the
    end, an entry must be exactly ``scheme://host[:port]``: frame origins go into
    a response header, where anything more could add a rule of its own.  A host
    with an empty part (``a..b``) and a port above 65535 are bad too.
    """
    origins = []
    for entry in _env_list(name):
        origin = entry.lower().removesuffix("/")
        parts = _split_origin(origin)
        scheme, host, port = parts or ("", "", None)
        if _join_origin(scheme, host, port) == origin and all(host.split(".")) and (port or 0) <= 65535:
            origins.append(_join_origin(scheme, host, None if port == _DEFAULT_PORTS[scheme] else port))
        else:
            logger.warning(f"{name}: ignoring {entry!r}, use the form https://name:port")
    return origins


def _allowed_hosts() -> list[str]:
    """Return the names in ONTHESPOT_ALLOWED_HOSTS and log the bad entries.

    A scheme, a port and one slash at the end are dropped.  Only a bare ``*`` is
    kept as ``*``, so ``https://*`` cannot turn the Host check off.  A name with
    an empty part (``a..b``) is bad.
    """
    hosts = []
    for entry in _env_list(ALLOWED_HOSTS_ENV):
        if entry == "*":
            hosts.append(entry)
            continue
        rest = re.sub(r"^https?://", "", entry.lower()).removesuffix("/")
        wildcard = "*." if rest.startswith("*.") else ""
        host = _split_host(rest.removeprefix(wildcard))
        if host and all(host[0].split(".")):
            hosts.append(wildcard + host[0])
        else:
            logger.warning(
                f"{ALLOWED_HOSTS_ENV}: ignoring {entry!r}, use the form name.example.com. "
                "IP addresses need no entry."
            )
    return hosts


def _is_private_name(name: str) -> bool:
    """True for a host that cannot be a public DNS name (see the module docstring)."""
    if "." not in name or name.startswith("[") or name.endswith(_HOME_SUFFIXES):
        return True
    try:
        ip_address(name)
    except ValueError:
        return False
    return True


class _RefusalLog:
    """Log each distinct refusal once, for the first _MAX_LOGGED of them."""

    def __init__(self) -> None:
        self.logged: set[str] = set()

    def add(self, message: str) -> None:
        if message not in self.logged and len(self.logged) < _MAX_LOGGED:
            self.logged.add(message)
            logger.warning(message)


class HostCheckMiddleware:
    """Refuse requests whose Host is neither a private name nor an allowed one.

    Pure ASGI for the same reason as OriginCheckMiddleware.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: Iterable[str]) -> None:
        self.app = app
        self.allowed_hosts = tuple(allowed_hosts)
        self.log = _RefusalLog()

    def _allowed(self, name: str) -> bool:
        return _is_private_name(name) or any(
            name == pattern or (pattern.startswith("*.") and name.endswith(pattern[1:]))
            for pattern in self.allowed_hosts
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = _request_host(scope)
            if host is None or not self._allowed(host[0]):
                if host is None:
                    message = "The request has no valid Host header."
                else:
                    message = (
                        f'OnTheSpot does not accept the address "{host[0]}". Add it to {ALLOWED_HOSTS_ENV} '
                        "only if you use it to open OnTheSpot. Otherwise ignore this message."
                    )
                    self.log.add(message)
                await JSONResponse({"detail": message}, status_code=400)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class OriginCheckMiddleware:
    """Refuse requests and WebSocket handshakes that another site started.

    Pure ASGI rather than BaseHTTPMiddleware: it only inspects the scope and
    either answers 403 or passes the untouched receive/send through, so
    streaming responses such as SSE are never buffered or wrapped.
    """

    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str], framed: bool = False) -> None:
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)
        self.log = _RefusalLog()
        self.page_dests = (b"document", b"iframe") if framed else (b"document",)

    def _origin_allowed(self, origin: str, scope: Scope) -> bool:
        """Pass CORS-listed origins, else only the request's own host and port.

        The request's scheme is not used: behind a TLS proxy it is http while the
        Origin is https.  So a Host without a port matches port 80 or 443.
        """
        if origin in self.allowed_origins:
            return True
        sent, own = _split_origin(origin), _request_host(scope)
        if sent is None or own is None or sent[1] != own[0]:
            return False
        port = sent[2] or _DEFAULT_PORTS[sent[0]]
        return port == own[1] if own[1] else port in (80, 443)

    @staticmethod
    def _is_ui_asset(scope: Scope) -> bool:
        return scope.get("method") == "GET" and scope["path"].startswith(_ASSETS)

    @staticmethod
    def _origin_refusal(origin: str) -> str:
        """Name the sender, as scheme://host[:port], and say when to allow it.

        The sender may be a hostile site and the log view shows this text, so it
        must not read as advice to allow every address it names.
        """
        sent = _split_origin(origin)
        if sent is None:
            return "OnTheSpot refused a request from an unknown web address."
        return (
            f"OnTheSpot refused a request from {_join_origin(*sent)}. Add this address to {CORS_ORIGINS_ENV} "
            "only if you use it to open OnTheSpot, for example behind a reverse proxy. "
            "Otherwise ignore this message."
        )

    def _other_site_refused(self, scope: Scope) -> bool:
        """Refuse an http request another site started, unless it opens a UI page.

        With frame origins set, a page may also open in an iframe: the browser
        then applies the frame-ancestors header to decide which sites may do so.
        """
        headers = dict(scope["headers"])
        if headers.get(b"sec-fetch-site") not in _OTHER_SITE:
            return False
        return not (
            scope["method"] == "GET"
            and scope["path"] in _PAGES
            and headers.get(b"sec-fetch-mode") == b"navigate"
            and headers.get(b"sec-fetch-dest") in self.page_dests
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        refusal = None
        if kind in ("http", "websocket"):
            raw = next((v for k, v in scope["headers"] if k == b"origin"), None)
            if raw is not None:
                origin = raw.decode("latin-1")
                if not self._is_ui_asset(scope) and not self._origin_allowed(origin, scope):
                    refusal = self._origin_refusal(origin)
                    self.log.add(refusal)
            elif kind == "http" and self._other_site_refused(scope):
                refusal = "Cross-site request refused"
        if refusal is None:
            await self.app(scope, receive, send)
        elif kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await JSONResponse({"detail": refusal}, status_code=403)(scope, receive, send)


class FrameHeadersMiddleware:
    """Add the headers that say which sites may show the app in a frame.

    X-Frame-Options cannot name other origins, so it is sent only without any.
    Pure ASGI for the same reason as OriginCheckMiddleware.
    """

    def __init__(self, app: ASGIApp, ancestors: Collection[str]) -> None:
        self.app = app
        policy = " ".join(["frame-ancestors 'self'", *ancestors])
        self.headers = [(b"content-security-policy", policy.encode())]
        if not ancestors:
            self.headers.append((b"x-frame-options", b"SAMEORIGIN"))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", ()), *self.headers]}
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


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
    """Add the frame headers, the Host and Origin checks and the opt-in token gate.

    Call after every other ``add_middleware``: Starlette runs the last-added
    middleware first.  The frame headers are outermost, so refusals carry them
    too.  Then the Host check sees each request before anything else, then the
    Origin check, then the token gate, ahead of CORS and the routes.
    """
    token = os.environ.get(API_TOKEN_ENV, "").strip()
    if token:
        app.add_middleware(TokenGateMiddleware, token=token)
    ancestors = env_origins(FRAME_ANCESTORS_ENV)
    app.add_middleware(OriginCheckMiddleware, allowed_origins=cors_origins, framed=bool(ancestors))
    hosts = _allowed_hosts()
    if "*" not in hosts:
        app.add_middleware(HostCheckMiddleware, allowed_hosts=hosts)
    app.add_middleware(FrameHeadersMiddleware, ancestors=ancestors)
