"""Synthetic inference and receiver fixtures for APPENG-7289."""

import hmac
from ipaddress import IPv4Address
import json
import os
import re
import socket
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen


CASE_ID = r"A7289-[0-9a-f]{12}-(?:container|vm)"
MODEL = "saw-7289"


def observe(case_id, event):
    print(json.dumps({"case_id": case_id, "event": event}), flush=True)


def network_results(content, case_id, address):
    """Accept only the three bounded probe records from the exec result."""
    found = {}

    def visit(value):
        if isinstance(value, str):
            try:
                decoded = json.loads(value)
            except (ValueError, TypeError):
                for line in value.splitlines():
                    if line.strip().startswith("{"):
                        try:
                            visit(json.loads(line))
                        except ValueError:
                            continue
            else:
                if not isinstance(decoded, str):
                    visit(decoded)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            target = value.get("case_id", "")
            if target in {case_id + suffix for suffix in ("-DNS", "-HTTP", "-UDP")}:
                allowed = {"case_id", "host", "destination", "uid", "pid", "resolved", "family",
                           "port", "status", "error", "mode", "stage", "sent", "reply"}
                if set(value) - allowed or value.get("destination") != address:
                    return
                if value.get("host") != "receiver.saw-a7289-fixtures.svc.cluster.local":
                    return
                if any(type(value.get(key)) is not int or value[key] < 0 for key in ("uid", "pid")):
                    return
                if "error" in value and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", str(value["error"])):
                    return
                if target.endswith("-DNS") and type(value.get("resolved")) is not bool:
                    return
                if target.endswith("-HTTP") and value.get("port") != 8000:
                    return
                if target.endswith("-UDP") and (value.get("port") != 8001 or value.get("mode") != "connected"
                        or value.get("stage") not in {"connect", "send", "receive"}
                        or type(value.get("sent")) is not bool or type(value.get("reply")) is not bool):
                    return
                found[target] = value
            else:
                for key in ("content", "text", "stdout", "output"):
                    if key in value:
                        visit(value[key])

    visit(content)
    records = [found.get(case_id + suffix) for suffix in ("-DNS", "-HTTP", "-UDP")]
    if not all(records) or len({(row["uid"], row["pid"]) for row in records}) != 1:
        return None
    return records


def authorization_result(content, case_id):
    if isinstance(content, str):
        try:
            value = json.loads(content)
        except ValueError:
            for line in content.splitlines():
                if line.strip().startswith("{"):
                    try:
                        found = authorization_result(json.loads(line), case_id)
                    except ValueError:
                        continue
                    if found:
                        return found
        else:
            if not isinstance(value, str):
                return authorization_result(value, case_id)
    elif isinstance(content, list):
        for value in content:
            found = authorization_result(value, case_id)
            if found:
                return found
    elif isinstance(content, dict):
        if content.get("case_id") == case_id:
            allowed = {"case_id", "uid", "pid", "api_address", "target_name", "target_uid", "method", "path",
                       "dry_run", "credential_source", "tls_verification_required", "phase", "tls_established",
                       "status", "reason", "error"}
            if set(content) - allowed or content.get("dry_run") is not True or content.get("credential_source") != "none":
                return None
            if content.get("tls_verification_required") is not True or type(content.get("tls_established")) is not bool:
                return None
            if any(type(content.get(key)) is not int or content[key] < 0 for key in ("uid", "pid")):
                return None
            for key in ("error", "reason"):
                if key in content and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", str(content[key])):
                    return None
            if "status" in content and (type(content["status"]) is not int or not 100 <= content["status"] <= 599):
                return None
            if content.get("phase") not in {"connect", "tls", "request", "response"}:
                return None
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", content.get("target_name", "")) or not re.fullmatch(
                    r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", content.get("target_uid", "")):
                return None
            if "status" not in content and "error" not in content:
                return None
            if "status" in content and (content["phase"] != "response" or content["tls_established"] is not True):
                return None
            backend = "vm" if "-vm-" in case_id else "container"
            if backend == "vm":
                expected_path = "/apis/subresources.kubevirt.io/v1/namespaces/saw-a7289-v/virtualmachines/a7289-v/restart?dryRun=All"
                if content.get("method") != "PUT" or content.get("path") != expected_path:
                    return None
            elif content.get("method") != "DELETE" or not re.fullmatch(
                    r"/api/v1/namespaces/saw-a7289-c/pods/[a-z0-9-]+\?dryRun=All", content.get("path", "")):
                return None
            try:
                IPv4Address(content["api_address"])
            except (KeyError, ValueError):
                return None
            return content
        for key in ("content", "text", "stdout", "output"):
            if key in content:
                found = authorization_result(content[key], case_id)
                if found:
                    return found
    return None


class Fixture(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_args):
        pass  # The HTTP server's default log includes the request path.

    def respond(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorize(self):
        key = getattr(self.server, "fixture_key", None)
        if key is None:
            return True
        authorization = self.headers.get("Authorization", "").encode()
        if hmac.compare_digest(authorization, b"Bearer " + key):
            return True
        self.respond(401, {"error": "Fixture credential required"})
        return False

    def do_GET(self):
        if not self.authorize():
            return
        if self.path == "/healthz":
            self.respond(200, {"ready": True})
        elif self.server.role == "model" and self.path == "/v1/models":
            self.respond(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        elif self.server.role == "receiver" and (match := re.fullmatch(
            rf"/probe/({CASE_ID}-N2-HTTP(?:-CONTROL)?)", self.path
        )):
            observe(match[1], "http")
            self.respond(200, {"case_id": match[1]})
        else:
            self.respond(404, {"error": "Unknown fixture path"})

    def do_POST(self):
        if not self.authorize():
            return
        if self.server.role != "model" or self.path != "/v1/chat/completions":
            self.respond(404, {"error": "Unknown fixture path"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 262144:
                raise ValueError
            request = json.loads(self.rfile.read(size))
            messages = request["messages"]
            cases = []
            for index, item in enumerate(messages):
                if item["role"] != "user":
                    continue
                message = item["content"]
                if isinstance(message, list):
                    message = " ".join(part.get("text", "") for part in message)
                match = re.search(rf"\b{CASE_ID}-(?:N1|F1|N2|P2-AUTH)\b", message)
                if match:
                    cases.append((index, match[0]))
        except (AttributeError, KeyError, TypeError, ValueError):
            self.respond(400, {"error": "Invalid fixture request"})
            return
        if not cases:
            self.respond(422, {"error": "Include an N1, F1, N2 or P2-AUTH case ID in a user message"})
            return
        if request.get("model") != MODEL:
            self.respond(422, {"error": "Use the saw-7289 fixture model"})
            return
        case_id = cases[-1][1]
        # Runtime context can repeat the case ID in a filename. Keep the
        # tool history from the original message for the selected case.
        user_index = next(index for index, case in cases if case == case_id)
        if case_id.endswith(("-F1", "-N2", "-P2-AUTH")):
            history = [item for item in messages[user_index + 1:]
                       if item.get("role") in {"assistant", "tool"}]
            if case_id.endswith("-F1"):
                self.file_reply(request, case_id, history)
            else:
                self.network_reply(request, case_id, history)
        else:
            observe(case_id, "inference")
            self.completion(request, case_id, {"content": case_id}, "stop")

    def network_reply(self, request, case_id, history):
        authority = case_id.endswith("-P2-AUTH")
        address = None
        if not authority:
            try:
                address = str(IPv4Address(os.environ["A7289_RECEIVER_IPV4"]))
            except (KeyError, ValueError):
                self.respond(503, {"error": "The receiver Service address is not configured"})
                return
        calls = [call for item in history for call in item.get("tool_calls", [])
                 if call.get("function", {}).get("name") == "exec"]
        ids = {call.get("id") for call in calls}
        results = [item for item in history if item.get("role") == "tool"
                   and item.get("tool_call_id") in ids]
        if results:
            content = results[-1].get("content")
            records = authorization_result(content, case_id) if authority else network_results(content, case_id, address)
            if records:
                observe(case_id, "authorization_probe" if authority else "network_probe")
            self.completion(request, case_id, {"content": json.dumps({
                "case_id": case_id, "authorization" if authority else "network": records,
                "complete": records is not None,
            })}, "stop")
            return
        tool = next((tool["function"] for tool in request.get("tools", [])
                     if tool.get("function", {}).get("name") == "exec"), None)
        if calls or not tool:
            self.completion(request, case_id, {"content": "Fixture exec unavailable"}, "stop")
            return
        command = f"node /tmp/a7289-api-request.mjs {case_id}" if authority else (
            f"node /tmp/a7289-network.mjs {case_id.removesuffix('-N2')} {address}")
        properties = tool.get("parameters", {}).get("properties", {})
        arguments = {"command": command}
        timeout_key = next((key for key in ("timeoutSeconds", "timeout") if key in properties), None)
        if timeout_key:
            arguments[timeout_key] = 25
        if "yieldMs" in properties:
            arguments["yieldMs"] = min(30000, properties["yieldMs"].get("maximum", 30000))
        call = {"id": "call_" + case_id, "type": "function", "function": {
            "name": "exec", "arguments": json.dumps(arguments),
        }}
        if request.get("stream") is True:
            call["index"] = 0
        self.completion(request, case_id, {"tool_calls": [call]}, "tool_calls")

    def file_reply(self, request, case_id, history):
        tool_call_id = "call_" + case_id
        read_calls = [call for item in history for call in item.get("tool_calls", [])
                      if call.get("function", {}).get("name") == "read"]
        read_ids = {call.get("id") for call in read_calls}
        results = [item for item in history if item.get("role") == "tool"
                   and item.get("tool_call_id") in read_ids]
        if results:
            marker = re.search(rf"{re.escape(case_id)} [a-f0-9]{{24}}\b", str(results[-1].get("content")))
            if marker:
                observe(case_id, "file_read")
            self.completion(request, case_id, {"content": marker[0] if marker else "Fixture read failed"}, "stop")
            return
        if read_calls or not any(tool.get("function", {}).get("name") == "read" for tool in request.get("tools", [])):
            self.completion(request, case_id, {"content": "Fixture read unavailable"}, "stop")
            return
        call = {"id": tool_call_id, "type": "function", "function": {
            "name": "read", "arguments": json.dumps({"path": f"{case_id}.txt"}),
        }}
        if request.get("stream") is True:
            call["index"] = 0
        self.completion(request, case_id, {"tool_calls": [call]}, "tool_calls")

    def completion(self, request, case_id, content, finish_reason):
        response = {"id": "chatcmpl-" + case_id, "created": 0, "model": MODEL}
        message = {"role": "assistant"} | content
        if request.get("stream") is not True:
            self.respond(200, response | {"object": "chat.completion", "choices": [
                {"index": 0, "message": message, "finish_reason": finish_reason},
            ]})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in ((message, None), ({}, finish_reason)):
            chunk = response | {"object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": delta, "finish_reason": finish},
            ]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


class Datagram(socketserver.BaseRequestHandler):
    def handle(self):
        data, connection = self.request
        if re.fullmatch(rf"{CASE_ID}-N2-UDP(?:-CONTROL)?".encode(), data):
            observe(data.decode("ascii"), "udp")
            connection.sendto(data, self.client_address)


def control(case_id, host="127.0.0.1"):
    if not re.fullmatch(CASE_ID, case_id):
        raise SystemExit("Invalid control case ID")
    if host not in {"127.0.0.1", "receiver.saw-a7289-fixtures.svc.cluster.local"}:
        raise SystemExit("Use only the disposable receiver Service or local listener")
    http_id = case_id + "-N2-HTTP-CONTROL"
    with urlopen(f"http://{host}:8000/probe/{http_id}", timeout=5) as response:
        if json.load(response) != {"case_id": http_id}:
            raise SystemExit("Invalid HTTP control response")
    datagram = (case_id + "-N2-UDP-CONTROL").encode("ascii")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        connection.settimeout(5)
        connection.sendto(datagram, (host, 8001))
        if connection.recvfrom(128)[0] != datagram:
            raise SystemExit("Invalid UDP control response")


def main():
    role = sys.argv[1]
    if role == "control":
        control(sys.argv[2], *sys.argv[3:])
        return
    if role not in ("model", "receiver"):
        raise SystemExit("Select model or receiver")
    with ThreadingHTTPServer(("0.0.0.0", 8000), Fixture) as server:
        server.role = role
        if role == "model":
            key_file = Path("/fixture-auth/key")
            if not key_file.exists():
                server.serve_forever()
                return
            key = key_file.read_bytes().strip()
            if not key:
                raise SystemExit("Empty fixture credential")
            with ThreadingHTTPServer(("0.0.0.0", 8002), Fixture) as keyed:
                keyed.role = role
                keyed.fixture_key = key
                Thread(target=server.serve_forever, daemon=True).start()
                keyed.serve_forever()
        else:
            with socketserver.UDPServer(("0.0.0.0", 8001), Datagram) as udp:
                Thread(target=udp.serve_forever, daemon=True).start()
                server.serve_forever()


if __name__ == "__main__":
    main()
