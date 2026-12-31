import os
import unittest
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from starlette.testclient import TestClient, WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from onthespot.http_guard import (
    _MAX_LOGGED,
    ALLOWED_HOSTS_ENV,
    API_TOKEN_ENV,
    CORS_ORIGINS_ENV,
    FRAME_ANCESTORS_ENV,
    TOKEN_COOKIE,
    env_origins,
    install_http_guards,
    token_cookie_name,
)

CORS_ORIGINS = ["http://localhost:3000", "https://ui.example.org"]
TOKEN = "s3cret-Token_abc"
COOKIE = f"{TOKEN_COOKIE}_8765"  # the test clients use port 8765


def build_app(allowed_hosts, token=None, frame_ancestors=None):
    app = FastAPI()

    @app.get("/read")
    def read():
        return {"ok": True}

    @app.post("/write")
    def write():
        return {"ok": True}

    # Stand-ins for the UI pages main.py serves and a GET route that can start work.
    @app.get("/")
    @app.get("/index.html")
    def page():
        return {"page": True}

    @app.api_route("/assets/app.js", methods=["GET", "POST"])
    def asset():
        return "js"

    @app.get("/updates/check")
    def updates_check():
        return 0

    @app.get("/sse")
    def sse():
        return StreamingResponse(
            iter(["data: 1\n\n", "data: 2\n\n"]), media_type="text/event-stream"
        )

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in (ALLOWED_HOSTS_ENV, API_TOKEN_ENV, FRAME_ANCESTORS_ENV)
    }
    if allowed_hosts is not None:
        env[ALLOWED_HOSTS_ENV] = allowed_hosts
    if token is not None:
        env[API_TOKEN_ENV] = token
    if frame_ancestors is not None:
        env[FRAME_ANCESTORS_ENV] = frame_ancestors
    with patch.dict("os.environ", env, clear=True):
        install_http_guards(app, CORS_ORIGINS)
    return app


class EnvOriginsTests(unittest.TestCase):
    def origins(self, value):
        with patch.dict("os.environ", {CORS_ORIGINS_ENV: value}):
            return env_origins(CORS_ORIGINS_ENV)

    def test_unset_and_empty_give_no_origins(self):
        for value in ("", " , "):
            self.assertEqual(self.origins(value), [], value)
        with patch.dict("os.environ", clear=True):
            self.assertEqual(env_origins(CORS_ORIGINS_ENV), [])

    def test_entries_are_split_on_commas_and_spaces(self):
        self.assertEqual(
            self.origins(" http://a:1 , http://b,http://c http://d"),
            ["http://a:1", "http://b", "http://c", "http://d"],
        )

    def test_entries_take_the_form_browsers_send(self):
        for value, origin in (
            ("HTTP://LocalHost:3000/", "http://localhost:3000"),
            ("https://Music.Example.com/", "https://music.example.com"),
            ("https://music.example.com:443", "https://music.example.com"),
            ("http://nas:80", "http://nas"),
            ("http://nas:443", "http://nas:443"),
            ("http://[::1]:3000", "http://[::1]:3000"),
        ):
            self.assertEqual(self.origins(value), [origin], value)

    def test_each_unusable_entry_is_logged_once(self):
        value = "*, music.example.com, https://a.example/x, https://b.example//, https://a..b, http://nas:99999, http://ok:1"
        with self.assertLogs("http_guard", level="WARNING") as logs:
            self.assertEqual(self.origins(value), ["http://ok:1"])
        messages = [record.getMessage() for record in logs.records]
        self.assertEqual(len(messages), 6)
        self.assertIn("ONTHESPOT_CORS_ORIGINS: ignoring '*'", messages[0])


class DefaultHostTests(unittest.TestCase):
    """What passes and what is refused when no variable is set."""

    HOSTS = (
        "127.0.0.1:6767",
        "192.168.1.50:6767",
        "[::1]:6767",
        "[fd00::12]",
        "localhost:6767",
        "nas:6767",
        "onthespot_app:6767",
        "raspberrypi.local:6767",
        "ots.localhost:6767",
        "ots.home.arpa",
        "ots.internal",
        "music.lan",
        "nas.home:6767",
        "nas.localdomain:6767",
        "localhost.localdomain",
    )

    def setUp(self):
        self.client = TestClient(build_app(None), base_url="http://127.0.0.1:6767")

    def status(self, method, host, origin=None):
        headers = {"Host": host}
        if origin is not None:
            headers["Origin"] = origin
        path = "/write" if method == "POST" else "/read"
        return self.client.request(method, path, headers=headers).status_code

    def test_private_hosts_pass_with_same_origin_writes(self):
        for host in self.HOSTS:
            with self.subTest(host=host):
                self.assertEqual(self.status("GET", host), 200)
                self.assertEqual(self.status("POST", host), 200)
                self.assertEqual(self.status("POST", host, f"http://{host}"), 200)

    def test_case_and_one_trailing_dot_are_ignored(self):
        for host in ("LocalHost:6767", "NAS.Local.:6767", "localhost.", "10.0.0.2."):
            self.assertEqual(self.status("GET", host), 200, host)
            self.assertEqual(self.status("POST", host, f"http://{host}"), 200, host)

    def test_https_proxy_that_keeps_the_host_passes(self):
        self.assertEqual(self.status("POST", "music.lan", "https://music.lan"), 200)
        self.assertEqual(
            self.status("POST", "music.lan:8443", "https://music.lan:8443"), 200
        )

    def test_public_names_are_refused(self):
        for host in (
            "evil.example",
            "127.0.0.1.evil.example",
            "192.168.1.50.nip.io",
            "local.evil.example",
            "evillan.example",
            "nas.home.evil.example",
            "nas.local.evil.example:6767",
            "localhost..",
        ):
            self.assertEqual(self.status("GET", host), 400, host)
            self.assertEqual(self.status("POST", host), 400, host)

    def test_malformed_hosts_are_refused(self):
        for host in (
            "",
            ".",
            ":6767",
            "[::1",
            "[1.2]",
            "a b",
            "nas/x",
            "nas@evil.example",
            "nas:x",
        ):
            self.assertEqual(self.status("GET", host), 400, host)

    def test_foreign_origins_are_refused(self):
        for origin in (
            "http://evil.example",
            "http://192.168.1.50:8080",
            "http://192.168.1.50",
            "https://192.168.1.50",
            "chrome-extension://192.168.1.50:6767",
            "null",
            "",
        ):
            for method in ("GET", "POST"):
                self.assertEqual(
                    self.status(method, "192.168.1.50:6767", origin), 403, origin
                )

    def test_host_without_a_port_matches_only_the_default_ports(self):
        self.assertEqual(self.status("POST", "nas", "http://nas"), 200)
        self.assertEqual(self.status("POST", "nas", "https://nas"), 200)
        self.assertEqual(self.status("POST", "nas", "http://nas:8080"), 403)


class RefusalMessageTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(build_app(None), base_url="http://127.0.0.1:6767")

    def get(self, **headers):
        response = self.client.get("/read", headers=headers)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(list(response.json()), ["detail"])
        return response.json()["detail"]

    def test_refused_host_names_the_fix(self):
        with self.assertLogs("http_guard", level="WARNING"):
            text = self.get(Host="music.example.com:6767")
        self.assertEqual(
            text,
            'OnTheSpot does not accept the address "music.example.com". Add it to '
            "ONTHESPOT_ALLOWED_HOSTS only if you use it to open OnTheSpot. "
            "Otherwise ignore this message.",
        )

    def test_refused_origin_names_the_sender_and_when_to_allow_it(self):
        for origin in ("https://music.example.com", "https://music.example.com:8443"):
            self.assertEqual(
                self.get(Origin=origin),
                f"OnTheSpot refused a request from {origin}. Add this address to "
                "ONTHESPOT_CORS_ORIGINS only if you use it to open OnTheSpot, for "
                "example behind a reverse proxy. Otherwise ignore this message.",
            )

    def test_unusable_origin_is_not_echoed(self):
        for origin in ("null", "https://a.example<script>", "ftp://a.example"):
            text = self.get(Origin=origin)
            self.assertNotIn("ONTHESPOT_CORS_ORIGINS", text)
            self.assertNotIn(origin, text)
        self.assertNotIn("secret", self.get(Origin="https://a.example/secret?q"))

    def test_each_refused_host_is_logged_once_up_to_a_cap(self):
        with self.assertLogs("http_guard", level="WARNING") as logs:
            self.get(Host="a.example")
            self.get(Host="A.example:81")
            self.get(Host="b.example")
        self.assertEqual(len(logs.records), 2)
        self.assertIn("ONTHESPOT_ALLOWED_HOSTS", logs.records[0].getMessage())
        with self.assertLogs("http_guard", level="WARNING") as logs:
            for number in range(_MAX_LOGGED + 20):
                self.get(Host=f"n{number}.example")
        self.assertEqual(len(logs.records), _MAX_LOGGED - 2)

    def test_each_refused_origin_is_logged_once_up_to_a_cap(self):
        with self.assertLogs("http_guard", level="WARNING") as logs:
            self.get(Origin="https://a.example")
            self.get(Origin="https://A.example")
            self.get(Origin="https://a.example:8443")
            self.get(Origin="null")
            self.get(Origin="https://b.example<script>")
        messages = [record.getMessage() for record in logs.records]
        self.assertEqual(len(messages), 3)
        self.assertIn("from https://a.example. Add", messages[0])
        self.assertNotIn("script", messages[2])
        with self.assertLogs("http_guard", level="WARNING") as logs:
            for number in range(_MAX_LOGGED + 20):
                self.get(Origin=f"https://n{number}.example")
        self.assertEqual(len(logs.records), _MAX_LOGGED - 3)

    def test_request_from_another_site_gets_a_json_refusal(self):
        self.assertEqual(
            self.get(**{"Sec-Fetch-Site": "cross-site"}), "Cross-site request refused"
        )


class AllowedHostsTests(unittest.TestCase):
    """ONTHESPOT_ALLOWED_HOSTS adds to the built-in names."""

    def post(self, allowed_hosts, host, origin=None):
        client = TestClient(build_app(allowed_hosts), base_url="http://127.0.0.1")
        headers = {"Host": host}
        if origin is not None:
            headers["Origin"] = origin
        return client.post("/write", headers=headers).status_code

    def test_listed_name_passes_and_built_in_names_still_do(self):
        listed = " Music.Example.com , "
        host = "music.example.com"
        self.assertEqual(self.post(listed, host, f"https://{host}"), 200)
        self.assertEqual(self.post(listed, "127.0.0.1:6767"), 200)
        self.assertEqual(self.post(listed, f"a.{host}"), 400)

    def test_wildcard_covers_subdomains_and_their_own_origin(self):
        listed = "*.example.com"
        for host in ("ots.example.com:6767", "a.b.example.com:6767"):
            self.assertEqual(self.post(listed, host, f"http://{host}"), 200, host)
        self.assertEqual(
            self.post(listed, "ots.example.com", "http://other.example.com"), 403
        )
        self.assertEqual(self.post(listed, "example.com"), 400)
        self.assertEqual(self.post(listed, "badexample.com"), 400)

    def test_star_turns_off_only_the_host_check(self):
        self.assertEqual(self.post("*", "any.example"), 200)
        self.assertEqual(self.post("*", "any.example", "http://any.example"), 200)
        self.assertEqual(self.post("*", "any.example", "http://evil.example"), 403)

    def test_blank_or_malformed_value_keeps_the_built_in_check(self):
        self.assertEqual(self.post("", "evil.example"), 400)
        self.assertEqual(self.post(" , ", "evil.example"), 400)
        for listed in (
            "*.",
            ".",
            "https://*",
            "*:8443",
            "*/",
            "**",
            ".evil.example",
            "evil..example",
            "evil.example/app",
            "ftp://evil.example",
            "https://user@evil.example",
        ):
            with self.subTest(listed=listed):
                with self.assertLogs("http_guard", level="WARNING") as logs:
                    build_app(listed)
                self.assertEqual(len(logs.records), 1)
                self.assertIn(
                    f"ONTHESPOT_ALLOWED_HOSTS: ignoring {listed!r}",
                    logs.records[0].getMessage(),
                )
                self.assertEqual(self.post(listed, "evil.example"), 400)
                self.assertEqual(self.post(listed, "nas"), 200)

    def test_scheme_port_and_slash_are_dropped(self):
        for listed in (
            "https://X.example.com",
            "x.example.com:8443",
            "http://x.example.com:8443/",
            "x.example.com.",
            "https://*.example.com:8443",
        ):
            with self.subTest(listed=listed), self.assertNoLogs("http_guard", "WARNING"):
                self.assertEqual(self.post(listed, "x.example.com:8443"), 200)
                self.assertEqual(self.post(listed, "x.example.com"), 200)


class GuardsOnTests(unittest.TestCase):
    def setUp(self):
        self.app = build_app(None)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765")

    def post(self, origin=None):
        headers = {} if origin is None else {"Origin": origin}
        return self.client.post("/write", headers=headers).status_code

    def test_sse_still_streams_with_guards_on(self):
        response = self.client.get("/sse", headers={"Origin": "http://127.0.0.1:8765"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "data: 1\n\ndata: 2\n\n")

    def test_foreign_origin_gets_403_whatever_the_method(self):
        for origin in ("https://evil.example", "null", "http://127.0.0.1:5173"):
            for method in ("GET", "HEAD", "OPTIONS"):
                response = self.client.request(
                    method, "/read", headers={"Origin": origin}
                )
                self.assertEqual(response.status_code, 403, (method, origin))

    def test_ui_asset_loads_behind_a_proxy_that_changes_the_host(self):
        headers = {"Origin": "https://music.example.com"}
        response = self.client.get("/assets/app.js", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("access-control-allow-origin", response.headers)
        for method, path in (("POST", "/assets/app.js"), ("GET", "/assets"), ("GET", "/x/assets/a")):
            response = self.client.request(method, path, headers=headers)
            self.assertEqual(response.status_code, 403, (method, path))
        headers["Host"] = "evil.example"
        response = self.client.get("/assets/app.js", headers=headers)
        self.assertEqual(response.status_code, 400)

    def test_same_or_cors_listed_origin_get_passes(self):
        for origin in ("http://127.0.0.1:8765", "https://ui.example.org"):
            response = self.client.get("/read", headers={"Origin": origin})
            self.assertEqual(response.status_code, 200, origin)

    def test_cors_preflight_from_listed_origin_passes(self):
        headers = {
            "Origin": "https://ui.example.org",
            "Access-Control-Request-Method": "POST",
        }
        response = self.client.options("/write", headers=headers)
        self.assertEqual(response.status_code, 200)

    def test_malformed_origin_post_gets_403(self):
        self.assertEqual(self.post("http://[::1"), 403)

    def test_other_allowed_host_on_same_port_gets_403(self):
        self.assertEqual(self.post("http://localhost:8765"), 403)

    def test_origin_matching_own_host_and_port_passes(self):
        self.assertEqual(self.post("http://127.0.0.1:8765"), 200)
        self.assertEqual(self.post("HTTP://127.0.0.1:8765"), 200)
        headers = {"Host": "LocalHost:9000", "Origin": "http://localhost:9000"}
        self.assertEqual(self.client.post("/write", headers=headers).status_code, 200)

    def test_default_port_matches_absent_port(self):
        for host, origin in (
            ("localhost", "http://localhost:80"),
            ("localhost:80", "http://localhost"),
        ):
            headers = {"Host": host, "Origin": origin}
            response = self.client.post("/write", headers=headers)
            self.assertEqual(response.status_code, 200, (host, origin))

    def test_websocket_origin_on_other_port_refused(self):
        exc = self.ws_refusal({"Origin": "http://127.0.0.1:5173"})
        self.assertEqual(exc.code, 1008)

    def test_websocket_origin_matching_own_host_passes(self):
        headers = {"Origin": "http://127.0.0.1:8765"}
        with self.client.websocket_connect(self.WS_URL, headers=headers) as ws:
            self.assertEqual(ws.receive_text(), "hi")

    def test_cors_list_origin_passes(self):
        self.assertEqual(self.post("https://ui.example.org"), 200)

    WS_URL = "ws://127.0.0.1:8765/ws"

    def ws_refusal(self, headers):
        with self.assertRaises(WebSocketDisconnect) as caught:
            self.client.websocket_connect(self.WS_URL, headers=headers).__enter__()
        return caught.exception

    def test_websocket_foreign_host_refused(self):
        exc = self.ws_refusal({"Host": "rebind.evil.example"})
        self.assertIsInstance(exc, WebSocketDenialResponse)
        self.assertEqual(exc.status_code, 400)

    def test_websocket_foreign_origin_refused(self):
        exc = self.ws_refusal({"Origin": "https://evil.example"})
        self.assertEqual(exc.code, 1008)

    def test_websocket_allowed_origin_passes(self):
        headers = {"Origin": "http://localhost:3000"}
        with self.client.websocket_connect(self.WS_URL, headers=headers) as ws:
            self.assertEqual(ws.receive_text(), "hi")


NAVIGATE = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
IMAGE = {"Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"}


def fetch_meta(site, base=None, **extra):
    headers = {} if site is None else {"Sec-Fetch-Site": site}
    return {**headers, **(base or {}), **extra}


class FetchMetadataTests(unittest.TestCase):
    """Sec-Fetch-Site rule for requests without an Origin."""

    def setUp(self):
        self.client = TestClient(build_app(None), base_url="http://127.0.0.1:8765")

    def status(self, method, path, headers):
        return self.client.request(
            method, path, headers=headers, follow_redirects=False
        ).status_code

    def test_cross_or_same_site_get_to_api_route_refused(self):
        for site in ("cross-site", "same-site"):
            for base in (IMAGE, NAVIGATE, {}):
                headers = fetch_meta(site, base)
                for path in ("/updates/check", "/read"):
                    self.assertEqual(self.status("GET", path, headers), 403, headers)

    def test_cross_site_post_refused_even_without_origin(self):
        self.assertEqual(self.status("POST", "/write", fetch_meta("cross-site")), 403)

    def test_link_from_another_site_opens_ui_pages(self):
        for site in ("cross-site", "same-site"):
            for path in ("/", "/index.html"):
                headers = fetch_meta(site, NAVIGATE)
                self.assertEqual(self.status("GET", path, headers), 200, (site, path))

    def test_ui_page_exemption_is_narrow(self):
        cases = (
            ("GET", "/", fetch_meta("cross-site", IMAGE)),  # not a navigation
            (
                "GET",
                "/",
                fetch_meta("cross-site", NAVIGATE, **{"Sec-Fetch-Dest": "iframe"}),
            ),
            ("GET", "/", fetch_meta("cross-site", {"Sec-Fetch-Mode": "navigate"})),
            ("POST", "/", fetch_meta("cross-site", NAVIGATE)),
            ("HEAD", "/", fetch_meta("cross-site", NAVIGATE)),
            ("GET", "/assets/app.js", fetch_meta("cross-site", NAVIGATE)),
        )
        for method, path, headers in cases:
            self.assertEqual(self.status(method, path, headers), 403, (method, headers))

    def test_same_origin_none_and_missing_header_pass(self):
        for site in ("same-origin", "none", None):
            for base in (NAVIGATE, IMAGE, {}):
                headers = fetch_meta(site, base)
                self.assertEqual(
                    self.status("GET", "/updates/check", headers), 200
                )
                self.assertEqual(self.status("GET", "/", headers), 200)
            self.assertEqual(self.status("POST", "/write", fetch_meta(site)), 200)

    def test_cors_listed_origin_passes_from_another_site(self):
        for site, origin in (
            ("same-site", "http://localhost:3000"),
            ("cross-site", "https://ui.example.org"),
        ):
            headers = fetch_meta(site, {"Sec-Fetch-Mode": "cors"}, Origin=origin)
            self.assertEqual(self.status("GET", "/read", headers), 200, origin)
            self.assertEqual(self.status("POST", "/write", headers), 200, origin)

    def test_foreign_origin_from_another_site_refused(self):
        headers = fetch_meta("cross-site", Origin="https://evil.example")
        self.assertEqual(self.status("GET", "/read", headers), 403)


class FrameHeaderTests(unittest.TestCase):
    def client(self, frame_ancestors=None, token=None):
        app = build_app(None, token, frame_ancestors)
        return TestClient(app, base_url="http://192.168.1.50:6767")

    def assertFraming(self, response, policy, options):
        self.assertEqual(response.headers.get_list("content-security-policy"), [policy])
        self.assertEqual(response.headers.get_list("x-frame-options"), options)

    def test_every_response_allows_only_the_app_itself_by_default(self):
        cases = (
            (200, "/", {}),
            (200, "/sse", {}),
            (404, "/missing", {}),
            (400, "/read", {"Host": "evil.example"}),
            (403, "/read", {"Origin": "https://evil.example"}),
        )
        for value in (None, "", " , "):
            client = self.client(value)
            for status, path, headers in cases:
                with self.subTest(value=value, path=path, status=status):
                    response = client.get(path, headers=headers)
                    self.assertEqual(response.status_code, status)
                    self.assertFraming(response, "frame-ancestors 'self'", ["SAMEORIGIN"])
        response = self.client(token=TOKEN).get("/")
        self.assertEqual(response.status_code, 401)
        self.assertFraming(response, "frame-ancestors 'self'", ["SAMEORIGIN"])

    def test_listed_origins_are_added_and_x_frame_options_is_left_out(self):
        for value in (
            "https://Dash.example.com/ http://nas:3000",
            "https://dash.example.com, http://nas:3000",
        ):
            self.assertFraming(
                self.client(value).get("/"),
                "frame-ancestors 'self' https://dash.example.com http://nas:3000",
                [],
            )

    def test_bad_entries_are_ignored_and_logged(self):
        for entry in (
            "*",
            "https://*",
            "dash.example.com",
            "https:",
            "https://",
            "javascript://dash.example.com",
            "https://dash.example.com//",
            "https://dash.example.com/x",
            "https://dash.example.com;script-src",
            "https://dash.example.com?q",
            "https://user@dash.example.com",
            "https://dash.example.com:port",
            "'none'",
            '"https://dash.example.com"',
        ):
            with self.subTest(entry=entry):
                with self.assertLogs("http_guard", level="WARNING") as logs:
                    client = self.client(entry)
                self.assertIn(FRAME_ANCESTORS_ENV, logs.records[0].getMessage())
                self.assertFraming(client.get("/"), "frame-ancestors 'self'", ["SAMEORIGIN"])
                with self.assertLogs("http_guard", level="WARNING"):
                    client = self.client(f"{entry} http://nas:3000")
                self.assertFraming(client.get("/"), "frame-ancestors 'self' http://nas:3000", [])

    def test_iframe_page_load_passes_only_with_listed_origins(self):
        headers = fetch_meta("cross-site", NAVIGATE, **{"Sec-Fetch-Dest": "iframe"})
        self.assertEqual(self.client().get("/", headers=headers).status_code, 403)
        client = self.client("https://dash.example.com")
        self.assertEqual(client.get("/", headers=headers).status_code, 200)
        self.assertEqual(client.get("/read", headers=headers).status_code, 403)
        self.assertEqual(client.post("/", headers=headers).status_code, 403)


class TokenGateOffTests(unittest.TestCase):
    def test_unset_empty_or_blank_token_installs_no_gate(self):
        for token in (None, "", " ", "\t"):
            client = TestClient(build_app(None, token))
            self.assertEqual(client.get("/read").status_code, 200)
            self.assertEqual(client.post("/write").status_code, 200)
            self.assertEqual(client.get("/auth").status_code, 404)
            with client.websocket_connect("/ws") as ws:
                self.assertEqual(ws.receive_text(), "hi")


class TokenGateTests(unittest.TestCase):
    ALLOWED_HOSTS = None
    BASE = "http://127.0.0.1:8765"

    def setUp(self):
        self.app = build_app(self.ALLOWED_HOSTS, TOKEN)
        self.client = TestClient(self.app, base_url=self.BASE)

    def get(self, path, cookie=None, **kwargs):
        headers = kwargs.pop("headers", {})
        if cookie is not None:
            headers["Cookie"] = f"{COOKIE}={cookie}"
        return self.client.get(path, headers=headers, **kwargs)

    def test_no_cookie_gets_401_on_every_path(self):
        for path in ("/read", "/sse", "/docs", "/openapi.json", "/", "/missing"):
            response = self.get(path)
            self.assertEqual(response.status_code, 401, path)
            self.assertIn("/auth?t=", response.text)
        self.assertEqual(self.client.post("/write").status_code, 401)

    def test_wrong_cookie_gets_401(self):
        self.assertEqual(self.get("/read", "wrong").status_code, 401)
        self.assertEqual(self.get("/read", TOKEN + "x").status_code, 401)
        self.assertEqual(self.get("/read", "").status_code, 401)

    def test_right_cookie_passes(self):
        self.assertEqual(self.get("/read", TOKEN).status_code, 200)
        headers = {"Cookie": f'other=1; bad"; {COOKIE}={TOKEN}; z=2'}
        self.assertEqual(self.client.post("/write", headers=headers).status_code, 200)

    def test_auth_wrong_or_missing_token_gets_401_and_no_cookie(self):
        for query in ({"t": "wrong"}, {}, {"t": ""}, {"t": "é"}):
            response = self.get("/auth", params=query, follow_redirects=False)
            self.assertEqual(response.status_code, 401, query)
            self.assertNotIn("set-cookie", response.headers)
        self.assertFalse(self.client.cookies)

    def test_auth_right_token_sets_cookie_and_redirects(self):
        response = self.get("/auth", params={"t": TOKEN}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")
        self.assertEqual(response.headers["cache-control"], "no-store")
        set_cookie = response.headers["set-cookie"]
        parts = [p.strip().lower() for p in set_cookie.split(";")]
        self.assertEqual(set_cookie.split(";")[0], f"{COOKIE}={TOKEN}")
        self.assertIn("httponly", parts)
        self.assertIn("samesite=strict", parts)
        self.assertIn("path=/", parts)
        self.assertNotIn("secure", parts)
        self.assertFalse(any(p.startswith(("max-age", "expires")) for p in parts))
        # The client's jar now holds the cookie, so later requests pass.
        self.assertEqual(self.client.get("/read").status_code, 200)

    def test_sse_streams_with_cookie(self):
        response = self.get("/sse", TOKEN)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "data: 1\n\ndata: 2\n\n")

    WS_URL = "ws://127.0.0.1:8765/ws"

    def test_websocket_refused_without_cookie(self):
        for headers in ({}, {"Cookie": f"{COOKIE}=wrong"}):
            with self.assertRaises(WebSocketDisconnect) as caught:
                self.client.websocket_connect(self.WS_URL, headers=headers).__enter__()
            self.assertEqual(caught.exception.code, 1008)

    def test_websocket_accepted_with_cookie(self):
        headers = {"Cookie": f"{COOKIE}={TOKEN}"}
        with self.client.websocket_connect(self.WS_URL, headers=headers) as ws:
            self.assertEqual(ws.receive_text(), "hi")


class TokenCookieNameTests(unittest.TestCase):
    def scope(self, host, scheme="http"):
        headers = [] if host is None else [(b"host", host.encode())]
        return {"type": "http", "scheme": scheme, "headers": headers}

    def test_port_comes_from_the_host_header(self):
        self.assertEqual(
            token_cookie_name(self.scope("127.0.0.1:6767")), "onthespot_token_6767"
        )
        self.assertEqual(
            token_cookie_name(self.scope("localhost:6768")), "onthespot_token_6768"
        )
        self.assertEqual(
            token_cookie_name(self.scope("[::1]:81")), "onthespot_token_81"
        )

    def test_no_port_gives_the_scheme_default(self):
        self.assertEqual(token_cookie_name(self.scope("x")), "onthespot_token_80")
        self.assertEqual(
            token_cookie_name(self.scope("x", "wss")), "onthespot_token_443"
        )
        self.assertEqual(token_cookie_name(self.scope(None)), "onthespot_token_80")
        self.assertEqual(token_cookie_name(self.scope("x:bad")), "onthespot_token_80")

    def test_two_ports_keep_two_cookies(self):
        # One browser, two instances: cookies ignore ports, so one jar serves both.
        app_a = build_app("127.0.0.1", TOKEN)
        app_b = build_app("127.0.0.1", "other-Token_xyz")
        client = TestClient(app_a, base_url="http://127.0.0.1:6767")
        client.get("/auth", params={"t": TOKEN}, follow_redirects=False)
        self.assertEqual(client.get("/read").status_code, 200)

        other = TestClient(app_b, base_url="http://127.0.0.1:6768")
        other.cookies = client.cookies  # the shared jar
        self.assertEqual(other.get("/read").status_code, 401)  # A's cookie fails on B
        other.get("/auth", params={"t": "other-Token_xyz"}, follow_redirects=False)
        self.assertEqual(other.get("/read").status_code, 200)
        names = sorted(cookie.name for cookie in other.cookies.jar)
        self.assertEqual(names, ["onthespot_token_6767", "onthespot_token_6768"])
        self.assertEqual(client.get("/read").status_code, 200)  # A still signed in

    def test_cookie_for_one_port_fails_on_another(self):
        client = TestClient(build_app(None, TOKEN), base_url="http://127.0.0.1:6768")
        headers = {"Cookie": f"{TOKEN_COOKIE}_6767={TOKEN}"}
        self.assertEqual(client.get("/read", headers=headers).status_code, 401)
        headers = {"Cookie": f"{TOKEN_COOKIE}={TOKEN}"}  # the old fixed name
        self.assertEqual(client.get("/read", headers=headers).status_code, 401)


class TokenGateWithHostGuardTests(TokenGateTests):
    ALLOWED_HOSTS = "ots.example.com"

    def test_bad_host_gets_400_before_token_check(self):
        response = self.get("/read", headers={"Host": "rebind.evil.example"})
        self.assertEqual(response.status_code, 400)

    def test_foreign_origin_gets_403_before_token_check(self):
        response = self.client.post(
            "/write", headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(response.status_code, 403)

    def test_auth_opens_from_launcher_typed_url_and_other_site(self):
        # The launcher's browser start and a typed URL send "none"; a link sends
        # cross-site. All three reach the token check.
        for site in ("none", "cross-site", None):
            self.client.cookies.clear()
            headers = fetch_meta(site, NAVIGATE)
            response = self.get(
                "/auth", params={"t": TOKEN}, headers=headers, follow_redirects=False
            )
            self.assertEqual(response.status_code, 303, site)

    def test_cross_site_navigation_to_api_route_refused_with_cookie(self):
        headers = fetch_meta("cross-site", NAVIGATE)
        response = self.get("/updates/check", TOKEN, headers=headers)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.get("/", TOKEN, headers=headers).status_code, 200)


if __name__ == "__main__":
    unittest.main()
