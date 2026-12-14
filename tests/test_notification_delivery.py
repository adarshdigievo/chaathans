"""Read realistic paginated gh output through the notification and review approval endpoints."""

import json
import os
import sys

from chaathans.native_extensions import record_proposal
from test_core_api import client, post


CLI = '''import json, os, sys
from pathlib import Path
from urllib.parse import urlsplit
root = Path(os.environ["GH_CONFIG_DIR"])
argv = sys.argv[1:]
method = argv[argv.index("--method")+1] if "--method" in argv else "GET"
endpoint = next((x for x in argv if x.startswith(("/", "repos/"))), "")
endpoint = "/" + endpoint.lstrip("/")
with (root / "calls.jsonl").open("a") as f:
    print(json.dumps([method, endpoint]), file=f)
if not endpoint or method != "GET":
    sys.exit(20)
mapping = json.loads((root / "responses.json").read_text())
page = mapping.get(endpoint, mapping.get(urlsplit(endpoint).path))
if page is None:
    sys.exit(21)
if "--include" in argv:
    print("HTTP/2.0 200 OK")
    for name, value in page.get("headers", {}).items():
        print(name + ": " + value)
    print()
print(json.dumps(page["body"]))
'''


def fixture_gh(root, monkeypatch):
    root.mkdir()
    script = root / ("command.py" if os.name == "nt" else "gh")
    script.write_text("#!" + sys.executable + "\n" + CLI)
    if os.name == "nt":
        # cmd.exe splits GitHub query strings at "&". Keep the argv boundary
        # of the real gh.exe and run the fixture with the test interpreter.
        import subprocess
        launcher = root / "gh.exe"
        launcher.touch()
        run = subprocess.run

        def run_fixture(argv, *args, **kwargs):
            if os.path.normcase(argv[0]) == os.path.normcase(launcher):
                argv = [sys.executable, str(script), *argv[1:]]
            return run(argv, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", run_fixture)
    else:
        script.chmod(0o700)


def stamp(second):
    return f"2026-11-22T10:00:{second:02d}Z"


class Inbox:
    repo = "acme/tool"
    api = "/repos/" + repo
    url = "https://api.github.com" + api
    pages = api + "/notifications?all=true&per_page=100"

    def __init__(self, root):
        self.root = root
        self.responses = {}
        self.put("/user", {"login": "owner", "id": 3001})
        self.put(self.pages, [])
        self.put(self.pages + "&page=2", [])

    def put(self, endpoint, body, more=False):
        self.responses[endpoint] = {
            "body": body, "headers": {"link": '<https://api.github.com/next>; rel="next"'} if more else {},
        }
        (self.root / "responses.json").write_text(json.dumps(self.responses))

    def thread(self, number, second, *, comment=None, review=False, reason=None):
        kind = "pulls" if review else "issues"
        return {
            "id": str(number), "reason": reason or ("review_requested" if review else "mention"), "updated_at": stamp(second),
            "repository": {"full_name": "Acme/Tool", "owner": {"type": "Organization", "login": "Acme"}},
            "subject": {"url": f"{self.url}/{kind}/{number}", "title": f"Request {number}",
                        "latest_comment_url": f"{self.url}/issues/comments/{comment}" if comment else None},
        }

    def comment(self, number, comment_id, second, body, author="dev"):
        comment = {"id": comment_id, "updated_at": stamp(second), "body": body, "user": {"login": author},
                   "issue_url": self.url + "/issues/" + str(number)}
        self.put(f"{self.api}/issues/comments/{comment_id}", comment)
        return comment

    def pull(self, number, reviewer, sha):
        self.put(f"{self.api}/pulls/{number}", {"number": number, "html_url": f"https://github.com/{self.repo}/pull/{number}",
                 "state": "open", "requested_reviewers": [{"login": reviewer}], "requested_teams": [],
                 "head": {"sha": sha}, "base": {"sha": "f" * 40}, "body": "Review the parser."})
        self.put(f"{self.api}/pulls/{number}/files?per_page=12", [{"filename":"parser.py","status":"modified","patch":"@@\n-old\n+new"}])


def test_out_of_order_mentions_review_targets_and_stale_pr_approval(tmp_path, monkeypatch):
    binary = tmp_path / "bin"
    fixture_gh(binary, monkeypatch)
    monkeypatch.setenv("GH_CONFIG_DIR", str(binary))
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    gh = Inbox(binary)
    project = tmp_path / "project"
    project.mkdir()
    gh.put(gh.pages, [gh.thread(70, 1, reason="subscribed")])
    with client(tmp_path / "state") as http:
        p = post(http, "/projects", {"path": str(project)})
        http.patch("/api/preferences", json={"availability": "sleeping"}).raise_for_status()
        w = post(http, "/watches", {"kind":"github_notifications","repository":gh.repo,"project_id":p["id"]})
        assert w["last_status"] == "baseline"
        check = "/watches/" + w["id"] + "/check"
        seen = lambda: post(http, check)
        gh.put(gh.api + "/issues/7", {"body":"Track the SDK issue."})
        gh.put(gh.api + "/issues/9", {"body":"Investigate the client."})
        gh.pull(8, "OWNER", "a" * 40)
        gh.pull(10, "other", "d" * 40)
        first = gh.comment(7,701,5,"@owner please fix the missing entry")
        unrelated = gh.comment(7,702,7,"@someone-else can you check the docs?")
        gh.put(gh.api + "/issues/7/comments", [first,unrelated])
        gh.put(gh.pages, [gh.thread(8,8,review=True),gh.thread(10,9,review=True)], more=True)
        gh.put(gh.pages + "&page=2", [gh.thread(7,7,comment=702),gh.thread(8,4,review=True)])
        batch = seen()
        assert [row["run"]["thread_id"] for row in batch["results"]] == ["7","8"]
        issue, review = [row["run"] for row in batch["results"]]
        assert "fix the missing entry" in str(issue["evidence"]) and "check the docs" not in str(issue["evidence"])
        assert review["revision"] == "a"*40 and "Review requested" in review["title"]
        assert batch["watch"]["seen_threads"]["8"] == stamp(8)
        assert seen()["status"] == "unchanged"

        gh.comment(9,901,6,"@Owner can you draft this missing fix?")
        gh.put(gh.pages + "&page=2", [gh.thread(7,7,comment=702),gh.thread(9,6,comment=901),gh.thread(8,4,review=True)])
        assert [row["run"]["thread_id"] for row in seen()["results"]] == ["9"]
        follow = gh.comment(7,703,11,"@owner I already handled it",author="owner")
        gh.put(gh.api + "/issues/7/comments",[follow])
        gh.put(gh.pages,[gh.thread(8,12,review=True),gh.thread(7,11,comment=703)], more=True)
        assert seen()["status"] == "unchanged"
        actual = gh.comment(7,704,14,"@owner please also fix the retry path.")
        gh.put(gh.api + "/issues/7/comments",[actual])
        gh.put(gh.pages,[gh.thread(7,14,comment=704)])
        new = seen()["results"]
        assert len(new) == 1 and "also fix the retry path" in str(new[0]["run"]["evidence"])

        proposal = {"tool":"draft_github_reply","arguments":{"repository":gh.repo,"number":8,"action":"review",
            "revision":review["revision"],"body":"The recorded revision handles this case."}}
        db = http.app.state.host.store
        approval = http.portal.call(record_proposal, db, batch["results"][1]["agent_run"], proposal)["approval_id"]
        gh.pull(8, "owner", "b"*40)
        stale = http.post("/api/approvals/" + approval + "/approve")
        assert stale.status_code == 409
        assert http.get("/api/state").json()["approvals"][0]["status"] == "stale"
        assert http.post("/api/approvals/" + approval + "/approve").json()["status"] == "stale"
        gh.put(gh.pages,[gh.thread(8,15,review=True)])
        updated = seen()["results"]
        assert len(updated) == 1 and updated[0]["run"]["revision"] == "b"*40
        all_runs = http.get("/api/state").json()["runs"]
        assert len([r for r in all_runs if r["provider"]=="github-inbox"])==5
    calls = [json.loads(line) for line in (binary/"calls.jsonl").read_text().splitlines()]
    assert all(method=="GET" for method,endpoint in calls)
    assert any("page=2" in endpoint for method,endpoint in calls)
