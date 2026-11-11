import os
import unittest
from unittest.mock import patch

from _support import TEST_ROOT  # noqa: F401
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from starlette.testclient import TestClient, WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from onthespot.http_guard import ALLOWED_HOSTS_ENV, install_http_guards

CORS_ORIGINS = ["http://localhost:3000", "https://ui.example.org"]


def build_app(allowed_hosts):
    app = FastAPI()

    @app.get("/read")
    def read():
        return {"ok": True}

    @app.post("/write")
    def write():
        return {"ok": True}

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
    env = {k: v for k, v in os.environ.items() if k != ALLOWED_HOSTS_ENV}
    if allowed_hosts is not None:
        env[ALLOWED_HOSTS_ENV] = allowed_hosts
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
        response = self.client.get("/sse", headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "data: 1\n\ndata: 2\n\n")

    def test_foreign_origin_post_gets_403(self):
        self.assertEqual(self.post("https://evil.example"), 403)

    def test_null_origin_post_gets_403(self):
        self.assertEqual(self.post("null"), 403)

    def test_malformed_origin_post_gets_403(self):
        self.assertEqual(self.post("http://[::1"), 403)

    def test_allowed_host_origin_on_other_port_passes(self):
        self.assertEqual(self.post("http://localhost:5173"), 200)
        self.assertEqual(self.post("http://127.0.0.1"), 200)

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


if __name__ == "__main__":
    unittest.main()
