"""Fixed, read-only GitHub source requests. No endpoint accepts a user-supplied URL."""

import hashlib
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .store import Problem

# github.com managed accounts append an underscore and a 3–8 character enterprise shortcode.
OWNER = r"(?=[a-zA-Z0-9_-]{1,39}(?:/|\Z))[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?(?:_[a-zA-Z0-9]{3,8})?"
LOGIN = re.compile(OWNER)
REPOSITORY = re.compile(OWNER + r"/[a-zA-Z0-9_.-]{1,100}")
CAP = 1_048_576


class SourceError(Exception):
    def __init__(self, message, retry_after=300):
        super().__init__(message)
        self.retry_after = max(60, min(retry_after, 86400))


class SourceMissing(SourceError):
    pass


class NoPublishedRelease(SourceError):
    pass


class AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        allowed = {
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
            "github-production-release-asset-2e65be.s3.amazonaws.com",
        }
        if (
            target.scheme != "https"
            or target.hostname not in allowed
            or target.username
            or target.password
            or target.port not in (None, 443)
        ):
            raise SourceError("GitHub redirected outside its release asset hosts.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def repo_name(value):
    if not value or not REPOSITORY.fullmatch(value) or value.split("/")[1] in (".", ".."):
        raise Problem(422, "Enter the GitHub repository as owner/name.")
    return value.lower()


def get(endpoint, accept, conditional=None):
    headers = {
        "User-Agent": "Chaathans-local-host/0.1",
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if conditional:
        headers["If-None-Match"] = conditional
    request = Request("https://api.github.com" + endpoint, headers=headers)
    try:
        with build_opener(ProxyHandler({}), AssetRedirect()).open(request, timeout=10) as response:
            body = response.read(CAP + 1)
            if len(body) > CAP:
                raise SourceError("The GitHub response exceeds the 1 MiB watch limit.")
            return body, response.headers
    except HTTPError as exc:
        with exc:
            if exc.code == 304:
                return None, exc.headers
            if exc.code in (403, 429):
                try:
                    wait = max(
                        int(exc.headers.get("Retry-After", "60")),
                        int(exc.headers.get("X-RateLimit-Reset", "0")) - int(time.time()),
                    )
                except (TypeError, ValueError):
                    wait = 300
                raise SourceError(
                    "GitHub limited this request. The watch will retry after its backoff.", wait
                ) from exc
            if exc.code == 404:
                raise SourceMissing("GitHub could not find that public repository resource.") from exc
            raise SourceError(
                f"GitHub returned HTTP {exc.code}. The previous cursor was preserved."
            ) from exc
    except (OSError, TimeoutError, URLError) as exc:
        raise SourceError("Could not reach GitHub. The previous cursor was preserved.") from exc


def latest(repository, etag):
    name = repo_name(repository)
    try:
        raw, headers = get(f"/repos/{name}/releases/latest", "application/vnd.github+json", etag)
    except SourceMissing as exc:
        # The latest-release route uses 404 for both missing repositories and empty release histories.
        get(f"/repos/{name}", "application/vnd.github+json")
        raise NoPublishedRelease("The public repository has no published stable release.") from exc
    if raw is None:
        return None, etag
    try:
        row = json.loads(raw)
        tag, rid = row["tag_name"], row["id"]
        if (
            row.get("draft")
            or row.get("prerelease")
            or not isinstance(tag, str)
            or not isinstance(rid, int)
        ):
            raise ValueError
        assets = [
            {"id": a["id"], "name": a["name"], "size": a["size"], "digest": a.get("digest")}
            for a in row.get("assets", [])
            if a.get("state") == "uploaded"
            and isinstance(a.get("id"), int)
            and isinstance(a.get("name"), str)
            and isinstance(a.get("size"), int)
        ]
        return {
            "id": str(rid),
            "tag": tag[:240],
            "name": str(row.get("name") or tag)[:240],
            "published_at": row.get("published_at"),
            "assets": assets,
            "url": f"https://github.com/{name}/releases/tag/{quote(tag, safe='')}",
            "notes": str(row.get("body") or "")[:12000],
        }, headers.get("ETag")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SourceError("GitHub returned an unreadable release record.") from exc


def schema_asset(repository, release, name=None):
    def eligible(asset):
        label = asset["name"].lower()
        return (
            asset["name"] == name
            if name
            else label in {"openapi.json", "schema.json", "swagger.json", "schema-latest.json"}
            or label.endswith(".schema.json")
        )

    choices = [a for a in release["assets"] if eligible(a) and 0 < a["size"] <= CAP]
    if (
        not choices
        and not name
        and repository == "modelcontextprotocol/modelcontextprotocol"
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", release["tag"])
    ):
        tag = release["tag"]
        path = f"schema/{tag}/schema.json"
        try:
            data, _ = get(
                f"/repos/{repository}/contents/{path}?ref={tag}", "application/vnd.github.raw+json"
            )
        except SourceMissing:
            return None, None, "This MCP tag has no published protocol schema at its versioned source path."
        return data, path, None
    if len(choices) != 1:
        gap = (
            "The release contains several candidate schemas. Select one by asset name."
            if choices
            else "The release has no matching JSON schema asset within the 1 MiB limit."
        )
        return None, None, gap
    asset = choices[0]
    data, _ = get(
        f"/repos/{repo_name(repository)}/releases/assets/{asset['id']}", "application/octet-stream"
    )
    checksum = asset.get("digest")
    if len(data) != asset["size"] or (
        checksum and checksum.startswith("sha256:") and hashlib.sha256(data).hexdigest() != checksum[7:]
    ):
        raise SourceError("The downloaded release asset failed its published size or digest check.")
    return data, asset["name"], None
