"""Guest-only I/O helpers. The host independently validates every returned file and tool call."""
import base64
import hashlib
import http.client
import json
import os
import socket
import socketserver
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, "/opt/chaathans")
from gateway import SOCKET, pipe


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX) as peer:
            peer.connect(SOCKET)
            try:
                pipe(self.request, peer)
            except OSError:
                pass


class LocalProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    next_check = 0

    def service_actions(self):
        if time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + 30
            with socket.socket(socket.AF_UNIX) as peer:
                try:
                    peer.connect(SOCKET)
                except OSError:
                    raise SystemExit(0)  # The owning service or its gateway exited.


def mcp():
    for line in sys.stdin.buffer:
        request = json.loads(line)
        if "id" not in request:
            continue
        conn = http.client.HTTPConnection("127.0.0.1", 5319, timeout=120)
        try:
            conn.request("POST", "/tools", json.dumps(request), {"Content-Type":"application/json"})
            response = conn.getresponse()
            sys.stdout.buffer.write(response.read() + b"\n")
            sys.stdout.buffer.flush()
        finally:
            conn.close()


def files(action):
    root = Path("/work")
    inputs = json.load(sys.stdin)
    if action == "seed":
        for name, row in inputs.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = row["text"].encode() if "text" in row else base64.b64decode(row["base64"], validate=True)
            with path.open("xb") as f:
                f.write(data)
            path.chmod(0o700 if row.get("executable") else 0o600)
        return
    original = set(inputs)
    parents = {str(parent) for f in inputs for parent in Path(f).parents}
    ignore = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", "target", "dist", "build", ".cache"}
    changes = {}
    total = 0
    visited = 0
    for directory, dirs, names in os.walk(root, followlinks=False):
        relative = Path(directory).relative_to(root)
        dirs[:] = [d for d in dirs if d not in ignore or str(relative/d) in parents]
        for f in names:
            visited += 1
            if visited > 30000:
                raise ValueError("The candidate contains too many files to export")
            name = (relative/f).as_posix()
            if name not in original and f in ignore:
                continue
            path = root/name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 8*1024*1024:
                if name in original:
                    raise ValueError("A tracked path cannot be exported as a regular file")
                continue
            with path.open("rb") as stream:
                data = stream.read(8*1024*1024 + 1)
            if len(data) > 8*1024*1024:
                raise ValueError("File changed during export")
            digest = hashlib.sha256(data).hexdigest()
            executable = bool(info.st_mode & stat.S_IXUSR)
            if [digest, executable] == inputs.get(name):
                continue
            total += len(data)
            if total > 32*1024*1024 or len(changes) >= 5000:
                raise ValueError("Candidate exceeds the export budget")
            changes[name] = {"base64":base64.b64encode(data).decode(), "executable":executable}
    deleted = []
    for name in original:
        path = root/name
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("A tracked path became a link")
        if not path.exists():
            deleted.append(name)
    print(json.dumps({"writes":changes,"deletes":deleted}))


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "forward":
        with LocalProxy(("127.0.0.1", 5319), Forward) as server:
            server.serve_forever()
    elif action == "mcp":
        mcp()
    elif action in {"seed","export"}:
        files(action)
