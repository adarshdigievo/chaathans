"""Trusted side of the private socket. This container never receives project files."""
import concurrent.futures
import contextlib
import http.client
import json
import os
import re
import secrets
import selectors
import socket
import socketserver
import sys
import threading
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler

SOCKET = "/ipc/review.sock"
# Public package distribution endpoints. No repository logins are accepted here.
REGISTRIES = frozenset({
    "pypi.org", "files.pythonhosted.org", "registry.npmjs.org",
    "index.crates.io", "static.crates.io", "proxy.golang.org", "sum.golang.org",
})
MODEL_ROUTES = {
    "/models": "/models", "/v1/models": "/models", "/responses": "/responses",
    "/v1/responses": "/responses", "/chat/completions": "/chat/completions",
    "/v1/chat/completions": "/chat/completions", "/v1/messages": "/v1/messages",
}
MAX_BODY = 8 * 1024 * 1024


def pipe(left, right):
    """Forward TLS bytes unchanged; never inject package credentials."""
    with selectors.DefaultSelector() as selector:
        selector.register(left, selectors.EVENT_READ, right)
        selector.register(right, selectors.EVENT_READ, left)
        while ready := selector.select(90):
            for key, _ in ready:
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)


class Gateway(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, config, path=SOCKET):
        self.config = config
        self.pending = {}
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(64)
        super().__init__(path, Handler)

    def process_request(self, request, addr):
        if self.slots.acquire(blocking=False):
            super().process_request(request, addr)
        else:
            request.close()

    def process_request_thread(self, request, addr):
        try:
            super().process_request_thread(request, addr)
        finally:
            self.slots.release()

    def tool(self, message):
        identifier = secrets.token_hex(16)
        future = concurrent.futures.Future()
        with self.lock:
            self.pending[identifier] = future
            print(json.dumps({"id":identifier, "call":message}), flush=True)
        try:
            return future.result(timeout=90)
        finally:
            with self.lock:
                self.pending.pop(identifier, None)

    def replies(self):
        for line in sys.stdin.buffer:
            data = json.loads(line)
            with self.lock:
                future = self.pending.pop(data["id"], None)
                if future:
                    future.set_result(data.get("result"))
        self.shutdown()


class Handler(BaseHTTPRequestHandler):
    timeout = 90

    def log_message(self, *_):
        pass

    def response(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_CONNECT(self):
        name, _, port = self.path.rpartition(":")
        if name not in REGISTRIES or port != "443":
            return self.response({"error":"Only public package registries are available from PR code."}, 403)
        try:
            with socket.create_connection((name, 443), timeout=30) as upstream:
                self.send_response(200)
                self.end_headers()
                pipe(self.connection, upstream)
        except OSError:
            self.close_connection = True

    def read_body(self):
        n = int(self.headers.get("Content-Length", "0"))
        if self.headers.get("Transfer-Encoding") or not 0 < n <= MAX_BODY:
            raise ValueError("Invalid body size")
        return json.loads(self.rfile.read(n))

    def do_POST(self):
        try:
            if self.path.startswith("/git/"):
                return self.git()
            value = self.read_body()
            if self.path == "/tools":
                if not isinstance(value, dict) or len(json.dumps(value)) > 128000:
                    raise ValueError("Invalid workspace request")
                return self.response(self.server.tool(value))
            self.model(value)
        except (ValueError, TypeError, TimeoutError):
            self.response({"error":"Invalid or expired review request"}, 400)

    def do_GET(self):
        if self.path.startswith("/git/"):
            return self.git()
        if self.path.startswith("/python/"):
            return self.python_asset()
        self.model(None)

    def relay(self, reply):
        self.send_response(reply.status)
        for key in ("Content-Type", "Content-Length", "Cache-Control"):
            if value := reply.getheader(key):
                self.send_header(key, value)
        self.end_headers()
        while data := reply.read1(65536):
            self.wfile.write(data)

    def git(self):
        # Git's upload-pack reads objects. receive-pack and authenticated requests
        # never cross this boundary, including for git URLs supplied by the PR.
        suffix = r"info/refs\?service=git-upload-pack" if self.command == "GET" else "git-upload-pack"
        if not re.fullmatch(r"/git/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+(?:\.git)?/" + suffix, self.path):
            return self.response({"error": "Use the public repository's HTTPS clone URL."}, 403)
        body = None
        headers = {"User-Agent": "git/2 Chaathans", "Git-Protocol": "version=2"}
        if self.command == "POST":
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                return self.response({"error": "Invalid Git request length."}, 400)
            body = self.rfile.read(length)
            headers["Content-Type"] = "application/x-git-upload-pack-request"
        if not self.headers.get("Git-Protocol"):
            headers.pop("Git-Protocol")
        with contextlib.closing(http.client.HTTPSConnection("github.com", timeout=120)) as conn:
            conn.request(self.command, self.path[4:], body, headers)
            self.relay(conn.getresponse())

    def python_asset(self):
        asset = self.path.removeprefix("/python/")
        if not re.fullmatch(r"[0-9]{8}/cpython-[A-Za-z0-9+_.%~-]+\.tar\.(gz|zst)", asset):
            return self.response({"error": "Unknown Python distribution."}, 404)
        with contextlib.closing(http.client.HTTPSConnection("github.com", timeout=90)) as github:
            github.request("GET", "/astral-sh/python-build-standalone/releases/download/" + asset, headers={"User-Agent": "Chaathans"})
            reply = github.getresponse()
            if reply.status != 302:
                return self.relay(reply)
            url = urlsplit(reply.getheader("Location", ""))
        if url.scheme != "https" or url.hostname != "release-assets.githubusercontent.com" or url.port not in (None, 443):
            return self.response({"error": "Unexpected Python download origin."}, 502)
        with contextlib.closing(http.client.HTTPSConnection(url.hostname, timeout=120)) as cdn:
            cdn.request("GET", url.path + "?" + url.query)
            self.relay(cdn.getresponse())

    def model(self, value):
        cfg = self.server.config
        route = MODEL_ROUTES.get(self.path.removeprefix("/model"))
        if (not cfg.get("token") or not self.path.startswith("/model/") or not route
                or (value is None) != (route == "/models")):
            return self.response({"error":"No model route for this request"}, 403)
        if value is not None and (not isinstance(value, dict) or value.get("model") != cfg["model"]):
            return self.response({"error":"Use the model selected for this run"}, 403)
        headers = {"Authorization":"Bearer " + cfg["token"], "Content-Type":"application/json",
                   "Copilot-Integration-Id":"copilot-developer-cli", "User-Agent":"GitHubCopilotCLI/1.0.122"}
        for key in ("Accept", "anthropic-version", "OpenAI-Intent", "X-Initiator"):
            if key in self.headers:
                headers[key] = self.headers[key]
        with contextlib.closing(http.client.HTTPSConnection("api.githubcopilot.com", timeout=180)) as conn:
            try:
                conn.request(self.command, route, None if value is None else json.dumps(value).encode(), headers)
                upstream = conn.getresponse()
            except OSError:
                return self.response({"error":"GitHub Copilot could not be reached"}, 502)
            self.send_response(upstream.status)
            self.send_header("Content-Type", upstream.getheader("Content-Type", "application/json"))
            self.end_headers()
            while chunk := upstream.read1(65536):
                self.wfile.write(chunk)


def main(path=SOCKET):
    config = json.loads(sys.stdin.buffer.readline(MAX_BODY))
    with Gateway(config, path) as gateway:
        os.chmod(path, 0o666 if path == SOCKET else 0o600)
        print('{"ready":true}', flush=True)
        threading.Thread(target=gateway.replies, daemon=True).start()
        gateway.serve_forever()


if __name__ == "__main__":
    main(*sys.argv[1:])
