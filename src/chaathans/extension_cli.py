"""Manage the same extension catalog from a local shell or a running headless host."""

import http.client
import json
import os
import re
from urllib.parse import urlsplit

from .extension_catalog import import_components, scan
from .store import Problem, Store


def descriptors(rows):
    return [
        {
            key: row[key]
            for key in ("name", "kind", "enabled", "project_id")
            if key in row
        }
        for row in rows
    ]


def from_host(url, method, path, body=None):
    parsed = urlsplit(url)
    token = re.fullmatch(r"/auth/([A-Za-z0-9_-]+)", parsed.path)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not token
    ):
        raise Problem(
            422,
            "CHAATHANS_HOST_URL must be the private loopback launch URL printed by chaathans serve.",
        )
    connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=20)
    try:
        headers = {
            "Authorization": "Bearer " + token[1],
            "Content-Type": "application/json",
        }
        connection.request(
            method,
            path,
            body=json.dumps(body) if body is not None else None,
            headers=headers,
        )
        response = connection.getresponse()
        if response.status not in (200, 201):
            raise Problem(
                response.status,
                f"The local host returned HTTP {response.status}. Check the file, project and host.",
            )
        return json.load(response)
    finally:
        connection.close()


def run(args):
    url = os.environ.get("CHAATHANS_HOST_URL")
    if args.action == "import" and args.preview and not url:
        return descriptors(scan(args.path))
    if url:
        if args.action == "list":
            rows = from_host(url, "GET", "/api/extensions")
        else:
            rows = from_host(
                url,
                "POST",
                "/api/extensions/import",
                {
                    "path": str(args.path.expanduser().resolve()),
                    "project_id": args.project,
                    "preview": args.preview,
                },
            )["components"]
    else:
        store = Store(args.data_dir)
        try:
            if args.action == "list":
                rows = store.items("extension")
            else:
                rows = import_components(store, scan(args.path), args.project)
        finally:
            store.close()
    return descriptors(rows)
