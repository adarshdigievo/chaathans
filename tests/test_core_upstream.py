import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest
from test_core_api import client, post, project

from chaathans import github_source as source


def release(tag):
    return {
        "id": int(tag),
        "tag_name": "v" + tag,
        "name": "Test release " + tag,
        "draft": False,
        "published_at": f"2026-11-{int(tag):02}T12:00:00Z",
        "body": "Published changes.",
        "assets": [],
    }


def test_release_baseline_conditional_change_coverage_and_restarts(tmp_path, monkeypatch):
    data = {"row": release("1"), "etag": "first"}
    calls = []

    def api(endpoint, accept, conditional=None):
        calls.append((endpoint, accept, conditional))
        return (None if conditional == data["etag"] else json.dumps(data["row"]).encode()), {
            "ETag": data["etag"]
        }

    monkeypatch.setattr(source, "get", api)
    directory = tmp_path / "host"
    with client(directory) as http:
        p = project(http, tmp_path)
        w = post(
            http,
            "/watches",
            {"kind": "github_release", "repository": "Owner/Upstream", "project_id": p["id"]},
        )
        assert w["last_status"] == "baseline" and w["repository"] == "owner/upstream"
        assert http.get("/api/state").json()["runs"] == []
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "unchanged"
    with client(directory) as http:
        data.update(row=release("2"), etag="second")
        result = post(http, "/watches/" + w["id"] + "/check")
        assert result["status"] == "untested" and "untested" in result["run"]["summary"]
        assert "https://github.com/owner/upstream/releases/tag/v2" in str(result["run"]["evidence"])
        assert "Published changes." in str(result["run"]["evidence"])
        approval = result["approval"]
        assert not Path(p["path"], approval["path"]).exists()
        post(http, "/approvals/" + approval["id"] + "/approve")
        assert "Published changes." in Path(p["path"], approval["path"]).read_text()
        assert calls[-1] == (
            "/repos/owner/upstream/releases/latest",
            "application/vnd.github+json",
            "first",
        )
        data.update(row=release("1"), etag="stale")
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "stale"
        assert len(http.get("/api/state").json()["runs"]) == 2


def test_release_asset_checks_and_original_input_replay(tmp_path, monkeypatch):
    row = release("1")
    asset = b'{"type":"object","properties":{"n":{"type":"integer"}},"required":["n"]}'

    def api(endpoint, accept, conditional=None):
        if endpoint.endswith("assets/9"):
            assert accept == "application/octet-stream"
            return asset, {}
        return json.dumps(row).encode(), {"ETag": row["tag_name"]}

    monkeypatch.setattr(source, "get", api)
    with client(tmp_path / "host") as http:
        p = project(http, tmp_path)
        root = Path(p["path"])
        (root / "spec.json").write_text('{"type":"object"}')
        (root / "example.json").write_text("{}")
        w = post(
            http,
            "/watches",
            {
                "kind": "github_release",
                "repository": "org/spec",
                "path": "spec.json",
                "sample_path": "example.json",
                "project_id": p["id"],
            },
        )
        row.update(
            release("2"),
            assets=[{"id": 9, "state": "uploaded", "name": "schema.json", "size": len(asset)}],
        )
        result = post(http, "/watches/" + w["id"] + "/check")
        assert result["status"] == "failed"
        (root / "spec.json").write_text('{"type":"integer"}')
        assert post(http, "/runs/" + result["run"]["id"] + "/replay")["outcome"] == "failed"
        assert http.post("/api/approvals/" + result["approval"]["id"] + "/approve").status_code == 409


def test_release_failure_backoff_preserves_cursor(tmp_path, monkeypatch):
    calls = []

    def api(endpoint, accept, conditional=None):
        calls.append(endpoint)
        if len(calls) > 1:
            raise source.SourceError("Rate limited", 600)
        return json.dumps(release("1")).encode(), {"ETag": "one"}

    monkeypatch.setattr(source, "get", api)
    with client(tmp_path / "host") as http:
        p = project(http, tmp_path)
        invalid = http.post(
            "/api/watches",
            json={"kind": "github_release", "repository": "owner/../secret", "project_id": p["id"]},
        )
        assert invalid.status_code == 422 and not calls
        w = post(
            http, "/watches", {"kind": "github_release", "repository": "org/spec", "project_id": p["id"]}
        )
        result = post(http, "/watches/" + w["id"] + "/check")
        assert result["status"] == "error" and result["watch"]["last_hash"] == "1"
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "backoff" and len(calls) == 2
        assert not http.get("/api/state").json()["runs"]


def test_github_http_readonly_no_credentials_and_conditional(monkeypatch):
    class Client:
        def open(self, request, timeout):
            assert request.get_method() == "GET"
            assert request.full_url == "https://api.github.com/repos/owner/repo/releases/latest"
            assert "authorization" not in dict((k.lower(), v) for k, v in request.header_items())
            assert request.get_header("If-none-match") == "old"
            raise HTTPError(request.full_url, 429, "Limit", {"Retry-After": "120"}, io.BytesIO(b"{}"))

    monkeypatch.setattr(source, "build_opener", lambda *args: Client())
    with pytest.raises(source.SourceError) as error:
        source.latest("owner/repo", "old")
    assert error.value.retry_after >= 120


def test_notifications_stay_in_named_repo_and_signed_in_account(tmp_path, monkeypatch):
    from chaathans import github_inbox

    def thread(identifier, reason, repository="org/repo", stamp="2026-11-21T00:00:00Z"):
        return {
            "id": identifier,
            "reason": reason,
            "repository": {"full_name": repository},
            "updated_at": stamp,
            "subject": {
                "url": f"https://api.github.com/repos/{repository}/pulls/{identifier}",
                "title": "Request " + identifier,
            },
        }

    rows = [thread("1", "mention")]
    identity = {"login": "local-owner"}
    calls = []

    def api(endpoint, modified=None):
        calls.append(endpoint)
        if endpoint == "/user":
            return identity, {}
        if "notifications" in endpoint:
            return rows, {"x-poll-interval": "90", "last-modified": "Sat, 21 Nov 2026 00:00:00 GMT"}
        if endpoint == "/repos/org/repo/pulls/2/files?per_page=12":
            return [{"filename": "example.py", "patch": "@@ -1 +1 @@\n-old\n+new"}], {}
        assert endpoint == "/repos/org/repo/pulls/2"
        return {
            "body": "Please review this update.",
            "head": {"sha": "f" * 40},
            "changed_files": 2,
            "state": "open",
        }, {}

    monkeypatch.setattr(github_inbox, "gh_json", api)
    with client(tmp_path / "host") as http:
        p = project(http, tmp_path)
        w = post(
            http,
            "/watches",
            {"kind": "github_notifications", "repository": "org/repo", "project_id": p["id"]},
        )
        assert w["last_status"] == "baseline" and w["account"] == "local-owner"
        assert not http.get("/api/state").json()["runs"]
        rows += [
            thread("2", "review_requested"),
            thread("3", "comment"),
            thread("4", "mention", "other/repo"),
        ]
        check = "/watches/" + w["id"] + "/check"
        result = post(http, check)
        assert result["status"] == "requests" and len(result["results"]) == 1
        assert "f" * 40 in str(result["run"]["evidence"]) and result["run"]["outcome"] == "unreviewed"
        assert "example.py" in str(result["run"]["evidence"])
        assert result["agent_run"]["source_run_id"] == result["run"]["id"]
        assert not http.get("/api/state").json()["approvals"]
        assert post(http, check)["status"] == "unchanged"
        identity["login"] = "different"
        assert post(http, check)["status"] == "error"
        assert len(http.get("/api/state").json()["runs"]) == 2
        assert "/repos/other/repo/pulls/4" not in calls


def test_notification_cli_uses_fixed_get_request(monkeypatch):
    from types import SimpleNamespace

    from chaathans import github_inbox

    monkeypatch.setattr(github_inbox.shutil, "which", lambda name: "/bin/gh")

    def execute(args, **options):
        assert args == [
            "/bin/gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "--include",
            "--header",
            "If-Modified-Since: date",
            "/repos/org/repo/notifications?all=true&per_page=100",
        ]
        assert "GH_TOKEN" not in options["env"] and options["stdin"] == github_inbox.subprocess.DEVNULL
        return SimpleNamespace(
            stdout=b"HTTP/2.0 304 Not Modified\r\nX-Poll-Interval: 90\r\n\r\n", returncode=0
        )

    monkeypatch.setattr(github_inbox.subprocess, "run", execute)
    assert github_inbox.gh_json("/repos/org/repo/notifications?all=true&per_page=100", "date")[0] is None


def test_tagged_mcp_schema_fallback_uses_release_tag_and_real_definition(monkeypatch, tmp_path):
    from chaathans.compatibility import compare

    tag = "2026-07-28"
    method = {"const": "tools/list"}
    previous = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {
            "ListToolsRequest": {
                "type": "object",
                "required": ["method"],
                "properties": {"method": method},
            }
        },
    }
    current = json.loads(json.dumps(previous))
    current["$defs"]["ListToolsRequest"]["required"].append("params")

    def get(endpoint, accept):
        assert endpoint.endswith("/contents/schema/2026-07-28/schema.json?ref=2026-07-28")
        assert accept == "application/vnd.github.raw+json"
        return json.dumps(current).encode(), {}

    monkeypatch.setattr(source, "get", get)
    body, name, gap = source.schema_asset(
        "modelcontextprotocol/modelcontextprotocol", {"tag": tag, "assets": []}
    )
    assert not gap and name.endswith("/schema.json")
    (tmp_path / "before").write_text(json.dumps(previous))
    (tmp_path / "after").write_bytes(body)
    (tmp_path / "sample").write_text('{"method":"tools/list"}')
    result = compare(tmp_path)
    assert result["outcome"] == "failed" and "ListToolsRequest" in str(result["evidence"])
    assert "is a required property" in str(result["evidence"])


def test_first_release_after_confirmed_empty_repository(tmp_path, monkeypatch):
    data = {"published": False}

    def get(endpoint, accept, conditional=None):
        if endpoint == "/repos/org/spec":
            return b'{"full_name":"org/spec"}', {}
        if not data["published"]:
            raise source.SourceMissing("Not found.")
        return json.dumps(release("1")).encode(), {"ETag": "one"}

    monkeypatch.setattr(source, "get", get)
    with client(tmp_path / "host") as http:
        p = project(http, tmp_path)
        w = post(
            http, "/watches", {"kind": "github_release", "repository": "org/spec", "project_id": p["id"]}
        )
        assert w["last_status"] == "baseline" and w["baseline_empty"]
        data["published"] = True
        result = post(http, "/watches/" + w["id"] + "/check")
        assert result["status"] == "untested" and result["run"]["parent_revision"] is None
        assert "First published release" in str(result["run"]["evidence"])


def test_organization_inbox_routes_only_observed_repo_and_thread(tmp_path, monkeypatch):
    from chaathans import github_inbox
    from chaathans.native_extensions import project_repo
    from chaathans.orchestration import watch_reply_matches

    def thread(identifier, repo, reason="mention", subject_repo=None):
        return {
            "id": str(identifier),
            "reason": reason,
            "updated_at": f"2026-11-21T10:00:{identifier:02}Z",
            "repository": {
                "full_name": repo,
                "owner": {"type": "Organization", "login": repo.split("/")[0]},
            },
            "subject": {
                "title": "Report",
                "url": f"https://api.github.com/repos/{subject_repo or repo}/issues/{identifier}",
            },
        }

    rows = [thread(1, "unrelated/repo")]
    calls = []

    def read(endpoint, modified=None):
        calls.append(endpoint)
        if endpoint == "/user":
            return {"login": "signed-in"}, {}
        if endpoint == "/orgs/example":
            return {"login": "Example"}, {}
        if endpoint.startswith(("/notifications?", "/repos/example/tools/notifications?")):
            if "page=2" in endpoint:
                return [], {}
            return list(rows), {"link": '<https://api.github.com/notifications?page=2>; rel="next"'}
        if endpoint == "/repos/example/tools/issues/comments/12":
            return {
                "issue_url": "https://api.github.com/repos/example/tools/issues/2",
                "body": "Please confirm the sample output.",
            }, {}
        assert endpoint == "/repos/example/tools/issues/2"
        return {"body": "Feedback requested."}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "state") as http:
        p = project(http, tmp_path)
        watch = post(
            http,
            "/watches",
            {"kind": "github_notifications", "organization": "Example", "project_id": p["id"]},
        )
        assert watch["organization"] == "example" and not watch["repository"]
        overlapping = post(
            http,
            "/watches",
            {"kind": "github_notifications", "repository": "example/tools", "project_id": p["id"]},
        )
        rows.extend(
            [
                thread(2, "example/tools"),
                thread(3, "example/tools", subject_repo="other/repo"),
                thread(4, "someone/else"),
                thread(5, "example/unused", "subscribed"),
            ]
        )
        rows[1]["subject"]["latest_comment_url"] = (
            "https://api.github.com/repos/example/tools/issues/comments/12"
        )
        result = post(http, "/watches/" + watch["id"] + "/check")
        sensor = result["run"]
        assert len(result["results"]) == 1 and sensor["repository"] == "example/tools"
        repeat = post(http, "/watches/" + overlapping["id"] + "/check")
        assert not repeat["results"] and repeat["watch"]["last_run_id"] == sensor["id"]
        assert any(e["kind"] == "comment" and "sample output" in e["content"] for e in sensor["evidence"])
        assert all("/repos/other" not in call and "/repos/someone" not in call for call in calls)
        db = http.app.state.host.store
        assert http.portal.call(project_repo, db, p["id"], "example/tools")
        assert not http.portal.call(project_repo, db, p["id"], "example/unused")
        assert watch_reply_matches(
            sensor, {"repository": "example/tools", "number": 2, "action": "comment"}
        )
        assert not watch_reply_matches(
            sensor, {"repository": "example/tools", "number": 3, "action": "comment"}
        )
        assert post(http, "/watches/" + watch["id"] + "/check")["status"] == "unchanged"
        for bad in (
            {"organization": "example", "repository": "example/tools"},
            {"organization": "../outside"},
        ):
            assert (
                http.post(
                    "/api/watches", json={"kind": "github_notifications", "project_id": p["id"], **bad}
                ).status_code
                == 422
            )
