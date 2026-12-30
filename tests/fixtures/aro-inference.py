"""Disposable HTTPS inference fixture. Use only randomly generated test values."""
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        headers = self.headers.get_all("Authorization", [])
        token = headers[0][7:] if len(headers) == 1 and headers[0].startswith("Bearer ") else ""
        expected = Path("/fixture/bearer.sha256").read_text().strip()
        allowed = bool(token) and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected)
        print("accepted" if allowed else "denied", flush=True)
        if not allowed:
            self.send_error(401)
            return
        payload = json.dumps({"id": "synthetic", "object": "chat.completion", "model": "pilot/model",
                              "choices": [{"index": 0, "finish_reason": "stop",
                                           "message": {"role": "assistant", "content": "ok"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tls/tls.crt", "/tls/tls.key")
    with ThreadingHTTPServer(("0.0.0.0", 8443), Fixture) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.serve_forever()
