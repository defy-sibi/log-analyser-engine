"""A local stand-in for PayPal's Orders API, including the page where the buyer approves."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakePayPal:
    def __init__(self):
        self.orders: dict[str, dict] = {}
        self.capture_calls = 0
        self.capture_status = "COMPLETED"
        self.capture_error: tuple[int, str] | None = None
        self.drop_capture_reply = False  # charge the buyer, then fail before answering
        self.captured_value: str | None = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body, headers=None):
                data = json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Type": "application/json", "Content-Length": str(len(data)), **(headers or {})}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/v1/oauth2/token":
                    ok = self.headers["Authorization"].startswith("Basic ") and raw == b"grant_type=client_credentials"
                    return self.reply(200, {"access_token": "T", "expires_in": 3600}) if ok else self.reply(401, {})
                if self.headers["Authorization"] != "Bearer T" or not self.headers["PayPal-Request-Id"]:
                    return self.reply(401, {"name": "AUTHENTICATION_FAILURE"})
                if self.path == "/v2/checkout/orders":
                    return self.reply(*fake.create(json.loads(raw)))
                return self.reply(*fake.capture(self.path.split("/")[4]))

            def do_GET(self):
                if self.path.startswith("/approve/"):
                    oid = self.path.split("/")[2]
                    return self.reply(302, {}, {"Location": fake.approve(oid)})
                order = fake.orders.get(self.path.split("/")[-1])
                return self.reply(200, order) if order else self.reply(404, {"name": "RESOURCE_NOT_FOUND"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def create(self, body):
        oid = f"ORDER{len(self.orders) + 1}"
        self.orders[oid] = {**body, "id": oid, "status": "PAYER_ACTION_REQUIRED",
                            "links": [{"rel": "payer-action", "href": f"{self.url}/approve/{oid}"}]}
        return 200, self.orders[oid]

    def approve(self, oid) -> str:
        self.orders[oid]["status"] = "APPROVED"
        ctx = self.orders[oid]["payment_source"]["paypal"]["experience_context"]
        return f"{ctx['return_url']}?token={oid}&PayerID=P"

    def capture(self, oid):
        self.capture_calls += 1
        order = self.orders[oid]
        if self.capture_error:
            status, issue = self.capture_error
            return status, {"name": "UNPROCESSABLE_ENTITY", "details": [{"issue": issue}]}
        if order["status"] != "APPROVED":
            return 422, {"details": [{"issue": "ORDER_ALREADY_CAPTURED"}]}
        order["status"] = "COMPLETED"
        unit = order["purchase_units"][0]
        amount = {**unit["amount"], "value": self.captured_value or unit["amount"]["value"]}
        unit["payments"] = {"captures": [{"id": f"CAP-{oid}", "status": self.capture_status, "amount": amount}]}
        return (500, {}) if self.drop_capture_reply else (201, order)
