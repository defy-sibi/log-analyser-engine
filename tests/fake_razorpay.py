"""A local stand-in for Razorpay's Payment Links API, including the page where the buyer pays."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

KEY, SECRET = "rzp_test_key", "rzp_secret"


class FakeRazorpay:
    def __init__(self):
        self.links: dict[str, dict] = {}
        self.refunds: list[dict] = []
        self.down = False
        fake, auth = self, "Basic " + base64.b64encode(f"{KEY}:{SECRET}".encode()).decode()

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

            def refuse(self):
                if fake.down:
                    self.reply(503, {})
                elif self.headers["Authorization"] != auth:
                    self.reply(401, {"error": {"code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}})
                else:
                    return False
                return True

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not self.refuse():
                    self.reply(*fake.create(body))

            def do_GET(self):
                if self.path.startswith("/pay/"):
                    return self.reply(302, {}, {"Location": fake.pay(self.path.split("/")[2])})
                if self.path.startswith("/v1/refunds?"):
                    q = parse_qs(urlsplit(self.path).query)
                    skip, count = int(q["skip"][0]), int(q["count"][0])
                    if not self.refuse():
                        self.reply(200, {"items": fake.refunds[skip:skip + count]})
                elif not self.refuse():
                    link = fake.links.get(self.path.split("/")[-1])
                    self.reply(200, link) if link else self.reply(400, {"error": {
                        "code": "BAD_REQUEST_ERROR", "description": "The id provided does not exist"}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def create(self, body):
        ok = (isinstance(body["amount"], int) and body["amount"] >= 100 and len(body["reference_id"]) <= 40
              and body["expire_by"] >= time.time() + 15 * 60 and body["callback_method"] == "get")
        if not ok:
            return 400, {"error": {"code": "BAD_REQUEST_ERROR", "description": "bad field"}}
        lid = f"plink_{len(self.links) + 1}"
        self.links[lid] = {**body, "id": lid, "short_url": f"{self.url}/pay/{lid}", "status": "created",
                           "amount_paid": 0, "payments": None}
        return 200, self.links[lid]

    def refund(self, payment_id, amount, status="processed"):
        self.refunds.insert(0, {"id": f"rfnd_{len(self.refunds) + 1}", "payment_id": payment_id, "amount": amount,
                                "status": status, "created_at": int(time.time())})

    def pay(self, lid, captured=True) -> str:
        """The buyer pays. Returns where Razorpay sends them next."""
        link, pid = self.links[lid], f"pay_{lid}"
        if captured:
            link.update(status="paid", amount_paid=link["amount"],
                        payments=[{"payment_id": pid, "amount": link["amount"], "method": "upi", "status": "captured"}])
        parts = [lid, link["reference_id"], "paid", pid]
        names = ("payment_link_id", "payment_link_reference_id", "payment_link_status", "payment_id")
        q = {f"razorpay_{k}": v for k, v in zip(names, parts)}
        q["razorpay_signature"] = hmac.new(SECRET.encode(), "|".join(parts).encode(), hashlib.sha256).hexdigest()
        return f"{link['callback_url']}?{urlencode(q)}"
