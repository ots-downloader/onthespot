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
    ALLOWED_HOSTS_ENV,
    API_TOKEN_ENV,
    TOKEN_COOKIE,
    install_http_guards,
    token_cookie_name,
)

CORS_ORIGINS = ["http://localhost:3000", "https://ui.example.org"]
TOKEN = "s3cret-Token_abc"
COOKIE = f"{TOKEN_COOKIE}_8765"  # the test clients use port 8765


def build_app(allowed_hosts, token=None):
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
        if k not in (ALLOWED_HOSTS_ENV, API_TOKEN_ENV)
    }
    if allowed_hosts is not None:
        env[ALLOWED_HOSTS_ENV] = allowed_hosts
    if token is not None:
        env[API_TOKEN_ENV] = token
    with patch.dict("os.environ", env, clear=True):
        install_http_guards(app, CORS_ORIGINS)
    return app


class GuardsOffTests(unittest.TestCase):
    def check_open(self, allowed_hosts):
        client = TestClient(build_app(allowed_hosts), base_url="http://evil.example")
        self.assertEqual(client.get("/read").status_code, 200)
        self.assertEqual(
            client.post(
                "/write", headers={"Origin": "https://evil.example"}
            ).status_code,
            200,
        )
        with client.websocket_connect(
            "/ws", headers={"Origin": "https://evil.example"}
        ) as ws:
            self.assertEqual(ws.receive_text(), "hi")

    def test_unset_lets_any_host_and_origin_through(self):
        self.check_open(None)

    def test_blank_value_lets_any_host_and_origin_through(self):
        self.check_open(" , ")


class GuardsOnTests(unittest.TestCase):
    def setUp(self):
        self.app = build_app(" 127.0.0.1 , localhost ,")
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765")

    def post(self, origin=None):
        headers = {} if origin is None else {"Origin": origin}
        return self.client.post("/write", headers=headers).status_code

    def test_allowed_host_passes(self):
        self.assertEqual(self.client.get("/read").status_code, 200)
        self.assertEqual(
            self.client.get("/read", headers={"Host": "localhost:9000"}).status_code,
            200,
        )

    def test_foreign_host_gets_400(self):
        self.assertEqual(
            self.client.get(
                "/read", headers={"Host": "rebind.evil.example"}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/write", headers={"Host": "rebind.evil.example:8765"}
            ).status_code,
            400,
        )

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

    def test_foreign_origin_post_gets_403(self):
        self.assertEqual(self.post("https://evil.example"), 403)

    def test_null_origin_post_gets_403(self):
        self.assertEqual(self.post("null"), 403)

    def test_malformed_origin_post_gets_403(self):
        self.assertEqual(self.post("http://[::1"), 403)

    def test_allowed_host_origin_on_other_port_gets_403(self):
        self.assertEqual(self.post("http://127.0.0.1:5173"), 403)
        self.assertEqual(self.post("http://127.0.0.1"), 403)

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

    def test_missing_origin_passes(self):
        self.assertEqual(self.post(), 200)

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
    """Sec-Fetch-Site rule; on only when ONTHESPOT_ALLOWED_HOSTS is set."""

    def setUp(self):
        self.client = TestClient(
            build_app("127.0.0.1,localhost"), base_url="http://127.0.0.1:8765"
        )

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

    def test_guard_off_ignores_fetch_metadata(self):
        for hosts in (None, " , "):
            client = TestClient(build_app(hosts), base_url="http://127.0.0.1:8765")
            headers = fetch_meta("cross-site", IMAGE)
            self.assertEqual(
                client.get("/updates/check", headers=headers).status_code, 200
            )
            self.assertEqual(client.post("/write", headers=headers).status_code, 200)


class TokenGateOffTests(unittest.TestCase):
    def test_unset_or_empty_token_installs_no_gate(self):
        for token in (None, ""):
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
            self.assertIn("launcher", response.text)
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
    ALLOWED_HOSTS = "127.0.0.1,localhost"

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
