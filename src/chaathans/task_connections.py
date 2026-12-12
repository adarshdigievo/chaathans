"""Host-authorized HTTPS operations for live integration verification."""

from contextlib import closing
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
import http.client
import json
import os
import re
import stat
import subprocess
import sys
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit

from . import serpapi_plugin
from .system_vault import vault

# Executed only inside the credential-free Linux guest.
GUEST_RELAY = r"""
from contextlib import closing
import http.client
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        with closing(http.client.HTTPConnection("127.0.0.1", 5319, timeout=90)) as conn:
            rpc = {"id":1, "method":"tools/call", "params":{"name":"connection_request","arguments":{"path":self.path}}}
            conn.request("POST", "/tools", json.dumps(rpc))
            result = json.load(conn.getresponse()).get("result", {})
        data = json.dumps(result.get("body", {"error":"Connection unavailable"})).encode()
        self.send_response(result.get("status", 502))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Relay) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        env = {**os.environ, "CHAATHANS_CONNECTION_URL":f"http://127.0.0.1:{server.server_port}"}
        sys.exit(subprocess.call(sys.argv[1:], env=env))
"""


def named_key(service, account):
    if sys.platform == "darwin":
        proc = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                service,
                "-a",
                account,
                "-w",
            ],
            capture_output=True,
            timeout=10,
        )
        return proc.stdout.decode().strip() if proc.returncode == 0 else None
    return vault().get_password(service, account)


def request(endpoint, allowed, auth, key_loader, arguments):
    if (
        not isinstance(arguments, dict)
        or set(arguments) != {"path"}
        or not isinstance(path := arguments["path"], str)
    ):
        raise ValueError("Choose a connected endpoint.")
    dest, source = urlsplit(endpoint), urlsplit(path)
    if (
        len(path) > 8192
        or source.scheme
        or source.netloc
        or source.fragment
        or source.path != dest.path
        or any(ord(c) < 32 for c in path)
    ):
        raise ValueError("The request does not match the authorized endpoint.")
    pairs = parse_qsl(source.query, max_num_fields=48, keep_blank_values=True)
    field = auth["name"]
    query = [(k, v) for k, v in pairs if auth["in"] != "query" or k != field]
    if any(k not in allowed for k, _ in query):
        raise ValueError("The request has an unauthorized parameter.")
    key = key_loader()
    if not key:
        raise ValueError("Unlock the configured credential.")
    headers = {"Accept": "application/json"}
    if auth["in"] == "query":
        query.append((field, key))
    else:
        headers[field] = auth.get("prefix", "") + key
    with closing(
        http.client.HTTPSConnection(dest.hostname, port=dest.port, timeout=60)
    ) as conn:
        url = dest.path + ("?" + urlencode(query) if query else "")
        conn.request("GET", url, headers=headers)
        reply = conn.getresponse()
        raw = reply.read(2 * 1024**2 + 1)
        if 300 <= reply.status < 400 or len(raw) > 2 * 1024**2:
            raise ValueError("Redirect or oversized service response.")
        body = json.loads(raw)
    # Match decoded JSON strings as well as credentials embedded in returned URLs.
    secrets = {key, quote(key, safe=""), quote_plus(key, safe="")}

    def redact(value):
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[redacted]")
        elif isinstance(value, list):
            return [redact(item) for item in value]
        elif isinstance(value, dict):
            return {redact(k): redact(v) for k, v in value.items()}
        return value

    return {"status": reply.status, "body": redact(body)}


@dataclass(frozen=True)
class Connection:
    endpoint: str
    parameters: set[str]
    auth: dict
    key_loader: Callable[[], str | None]

    def __call__(self, arguments):
        return request(
            self.endpoint, self.parameters, self.auth, self.key_loader, arguments
        )


def configured(directory, builtin=None):
    connections = {}
    if builtin:
        connections["serpapi"] = Connection(
            "https://serpapi.com/search.json",
            {
                "q",
                "engine",
                "gl",
                "hl",
                "num",
                "location",
                "start",
                "google_domain",
                "device",
                "tbm",
                "tbs",
                "safe",
            },
            {"in": "query", "name": "api_key"},
            partial(
                serpapi_plugin.load_key,
                builtin["_serpapi_ref"],
                builtin["_serpapi_storage"],
            ),
        )
    path = directory / "task-connections.json"
    try:
        with os.fdopen(
            os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0),
            ),
            "rb",
        ) as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 65536
                or os.name == "posix"
                and (info.st_uid != os.getuid() or info.st_mode & 0o077)
            ):
                raise ValueError(
                    "Task connections must be a private, owner-controlled file."
                )
            records = json.load(stream)
    except FileNotFoundError:
        return connections
    if not isinstance(records, dict):
        raise ValueError("Expected named task connections.")
    for name, cfg in records.items():
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,48}", name) or not isinstance(
            cfg, dict
        ):
            raise ValueError("Invalid task connection.")
        endpoint = cfg.get("endpoint")
        dest = urlsplit(endpoint) if isinstance(endpoint, str) else None
        auth, allowed = cfg.get("auth"), cfg.get("parameters")
        if (
            not dest
            or dest.scheme != "https"
            or not dest.hostname
            or dest.username is not None
            or dest.password is not None
            or not dest.path.startswith("/")
            or dest.query
            or dest.fragment
            or not isinstance(allowed, list)
            or not all(isinstance(k, str) and k.isidentifier() for k in allowed)
            or not isinstance(auth, dict)
            or auth.get("in") not in {"query", "header"}
            or not isinstance(auth.get("name"), str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", auth["name"])
            or not all(
                isinstance(auth.get(k), str) and auth[k].strip()
                for k in ("service", "account")
            )
        ):
            raise ValueError("Invalid endpoint, parameters or named credential.")
        connections[name] = Connection(
            endpoint,
            set(allowed),
            auth,
            partial(named_key, auth["service"], auth["account"]),
        )
    return connections
