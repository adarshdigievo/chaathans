import asyncio
import base64
import io
import os
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from chaathans import github_inbox, pr_checks
from chaathans.github_source import SourceError
from test_core_api import Runtime, client, eventually, post, project
from test_core_orchestration import done
from test_core_roles import Github, stamp

IMAGE = "sha256:" + "e" * 64


class ConfiguredPull(Github):
    def __call__(self, url, modified=None):
        row, headers = super().__call__(url, modified)
        if urlsplit(url).path.endswith("/pulls/7"):
            row["base"]["repo"] = {"full_name": self.repo}
        return row, headers


class Assigned(Github):
    def __init__(self):
        super().__init__()
        self.when = stamp(-60)
        self.updated = stamp(-30)
        self.event = 11
        self.open = True
        self.assignee = "owner"

    def __call__(self, url, modified=None):
        path = urlsplit(url).path
        if path == "/search/issues":
            query = parse_qs(urlsplit(url).query)["q"][0]
            assert (
                "is:issue" in query and "assignee:owner" in query and "is:open" in query
            )
            return {
                "items": [
                    {
                        "number": 8,
                        "repository_url": "https://api.github.com/repos/org/fixture",
                        "updated_at": self.updated,
                        "user": {"login": "writer"},
                    }
                ]
            }, {}
        if path.endswith("/issues/8/events"):
            return [
                {
                    "id": self.event,
                    "event": "assigned",
                    "created_at": self.when,
                    "assignee": {"login": self.assignee},
                }
            ], {}
        if path.endswith("/issues/8"):
            return {
                "number": 8,
                "title": "Fix parser",
                "body": "Read fixture",
                "html_url": "https://github.com/org/fixture/issues/8",
                "state": "open" if self.open else "closed",
                "user": {"login": "writer"},
                "assignees": [{"login": self.assignee}],
            }, {}
        return super().__call__(url, modified)


def test_assigned_issue_redispatch_requires_new_assignment_event(tmp_path, monkeypatch):
    gh = Assigned()
    runtime = Runtime()
    monkeypatch.setattr(github_inbox, "gh_json", gh)
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        http.patch("/api/preferences", json={"availability": "sleeping"})
        w = post(
            http,
            "/watches",
            dict(
                kind="github_notifications",
                inbox_mode="assigned",
                repository=gh.repo,
                project_id=p["id"],
                backfill_days=1,
            ),
        )
        sensor = http.get("/api/runs/" + w["last_run_id"]).json()
        assert sensor["assignment_event"] == 11 and "Assigned to owner" in str(
            sensor["evidence"]
        )
        gh.assignee = "someone-else"
        http.patch("/api/preferences", json={"availability": "available"})

        def runs():
            return http.get("/api/state").json()["runs"]

        stale = eventually(
            lambda: next(
                (
                    r
                    for r in runs()
                    if r.get("source_run_id") == sensor["id"]
                    and r["status"] == "blocked"
                ),
                None,
            )
        )
        assert "reassigned" in stale["summary"] and not runtime.calls
        gh.assignee = "owner"
        gh.event = 12
        gh.when = gh.updated = stamp(1)
        new = post(http, "/watches/" + w["id"] + "/check")
        assert new["run"]["assignment_event"] == 12
        done(http, new["agent_run"])
        gh.updated = stamp(2)
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "unchanged"
        gh.event = 13
        gh.open = False
        gh.updated = stamp(3)
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "unchanged"
        assert len(runtime.calls) == 1


def tar_fixture(rev, extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as out:
        files = {
            "tests/test_calc.py": b"assert 2 + 2 == 4",
            "src/calc.py": b"answer = 4",
            ".env": b"IGNORED=yes",
            "../escape.py": b"ignored",
            "demo.bin": b"\0sample",
            ".dockerignore": b"tmp/\n",
            ".secretsignore": b"private fixture",
            "verify": b"#!/bin/sh\ntest -s demo.bin || exit 2\necho '1 check failed'\nexit 1\n",
            **(extra or {}),
        }
        for name, value in files.items():
            member = tarfile.TarInfo(f"org-test-{rev[:7]}/{name}")
            member.size = len(value)
            member.mode = 0o755 if name == "verify" else 0o644
            out.addfile(member, io.BytesIO(value))
        link = tarfile.TarInfo(f"org-test-{rev[:7]}/link.py")
        link.type = tarfile.SYMTYPE
        link.linkname = "../escape.py"
        out.addfile(link)
    return buf.getvalue()


def test_exact_source_archive_filters_unsafe_files_and_checks_revision():
    head = "a" * 40
    raw = tar_fixture(head)
    args = (pr_checks.test_source_path, 8192, 65536, 20)
    files, omitted = pr_checks.archive_blobs(raw, head, *args)
    assert set(files) == {"tests/test_calc.py", "src/calc.py", "demo.bin", "verify", ".dockerignore", ".env", ".secretsignore"} and omitted == 2
    assert files["verify"][1] and files["demo.bin"] == (b"\0sample", False)
    with pytest.raises(SourceError, match="revision"):
        pr_checks.archive_blobs(raw, "c" * 40, *args)


@pytest.mark.parametrize("exit_code", [0, 1])
def test_head_changes_skip_stale_run_and_execute_only_explicit_check(
    tmp_path, monkeypatch, exit_code
):
    gh = ConfiguredPull()
    monkeypatch.setattr(github_inbox, "gh_json", gh)
    runtime = Runtime()
    checked = []
    outcome = "failed" if exit_code else "passed"
    script = (f"#!/bin/sh\nset -eu\ntest \"$(od -An -tx1 demo.bin | tr -d ' \\n')\" = 0073616d706c65\n"
              f"test ! -e .env && test ! -e link.py\necho 'fixture bytes verified'\nexit {exit_code}\n")
    image = os.getenv("CHAATHANS_TEST_LINUX_IMAGE")
    docker = pr_checks.docker_command() if image else ["fixture-docker"]

    async def archive(repo, head, root):
        assert repo == gh.repo
        return tar_fixture(head, {"verify": script.encode()})

    bounded = pr_checks.bounded
    async def cli(argv, **options):
        if argv[:len(docker)] != docker:
            return await bounded(argv, **options)
        action = argv[len(docker)]
        if action != "run" and image:
            return await bounded(argv, **options)
        if action == "image":
            return 0, f"linux 0 {IMAGE}".encode(), b""
        if action == "rm":
            return 0, b"", b""
        assert action == "run" and runtime.calls, "The reviewer must see the patch before running it."
        command = argv[-1:]
        checked.append(command)
        mount = argv[argv.index("--mount") + 1]
        assert mount.startswith("type=bind,source=") and mount.endswith(",target=/workspace,readonly")
        source = Path(mount.removeprefix("type=bind,source=").removesuffix(",target=/workspace,readonly"))
        assert source != tmp_path and (source / "src/calc.py").is_file()
        assert (source / "demo.bin").read_bytes() == b"\0sample" and (source / "verify").is_file()
        assert (source / ".env").is_file() and not (source / "link.py").exists()
        if image:
            return await bounded(argv, **options)
        if os.name != "nt":
            result = subprocess.run(command, cwd=source, capture_output=True, timeout=5)
            return result.returncode, result.stdout, result.stderr
        return exit_code, b"fixture bytes verified", b""

    monkeypatch.setattr(pr_checks, "github_archive", archive)
    monkeypatch.setattr(pr_checks, "docker_command", lambda: docker)
    monkeypatch.setattr(pr_checks, "bounded", cli)
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        http.patch("/api/preferences", json={"availability": "sleeping"})
        recipe = {
            "image": image or IMAGE,
            "argv": ["./verify"],
            "output": "text",
        }
        params = dict(
            kind="github_notifications",
            inbox_mode="maintainer",
            repository=gh.repo,
            project_id=p["id"],
            project_check=recipe,
            backfill_days=1,
        )
        assert (
            http.post(
                "/api/watches",
                json={**params, "repository": None, "organization": "org"},
            ).status_code
            == 422
        )
        w = post(http, "/watches", params)
        initial = w["last_run_id"]
        gh.head = "b" * 40
        gh.changed = True
        gh.new = stamp(3)
        http.patch("/api/preferences", json={"availability": "available"})
        assert eventually(
            lambda: next(
                (
                    r
                    for r in http.get("/api/state").json()["runs"]
                    if r.get("source_run_id") == initial and r["status"] == "blocked"
                ),
                None,
            )
        )
        assert not checked and not runtime.calls
        new = post(http, "/watches/" + w["id"] + "/check")
        done(http, new["agent_run"])
        report = http.get("/api/runs/" + new["run"]["id"]).json()
        evidence = next(
            e for e in report["evidence"] if e["title"] == "Approved PR check"
        )
        assert all(
            x in evidence["content"]
            for x in [
                gh.head,
                recipe["image"],
                f"{outcome.capitalize()} · exit {exit_code}",
                "fixture bytes verified",
                "2 files omitted",
            ]
        )
        # The committed verification script contains its expected output as a literal.
        # The host runs the check separately and only then records its exit status.
        assert evidence["content"] not in runtime.prompts[-1]
        assert "required project check" in runtime.prompts[-1]
        assert Path(runtime.calls[-1]["cwd"], "sample.json").is_file()
        assert checked == [recipe["argv"]]
        notes = http.app.state.host.store.items("message", chat_id=new["agent_run"]["chat_id"])
        assert [m["content"] for m in notes if m["role"] == "system" and "Configured project check" in m["content"]] == [
            f"Configured project check {outcome} at commit `{gh.head[:12]}`."
        ]
        gh.new = stamp(8)
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "unchanged"


def test_preview_command_attaches_the_exact_rendered_image(tmp_path, monkeypatch):
    import os
    import zlib
    import struct

    gh = ConfiguredPull()
    monkeypatch.setattr(github_inbox, "gh_json", gh)

    # Generate a real 2×1 RGB PNG using only the fixture’s two chosen pixels.
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    pixels = b"\x00\x00\x80\x00\x00\x00\xff"
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )
    script = (
        "import sys,base64\nsys.stdout.buffer.write(base64.b64decode("
        + repr(base64.b64encode(png))
        + "))\n"
    )

    async def archive(repo, head, root):
        return tar_fixture(head, {"render.py": script.encode()})

    monkeypatch.setattr(pr_checks, "github_archive", archive)
    image = os.getenv("CHAATHANS_TEST_LINUX_IMAGE")
    if not image:

        async def render(recipe, source):
            assert recipe["argv"] == ["python", "render.py"] and (source / "render.py").is_file()
            return 0, png, b""

        monkeypatch.setattr(pr_checks, "container_check", render)
    with client(tmp_path / "host", Runtime()) as http:
        p = project(http, tmp_path)
        w = post(
            http,
            "/watches",
            dict(
                kind="github_notifications",
                inbox_mode="maintainer",
                repository=gh.repo,
                project_id=p["id"],
                backfill_days=1,
                research_focus="Inspect both pixels.",
                project_check={
                    "image": image or IMAGE,
                    "argv": ["python", "render.py"],
                    "output": "image",
                },
            ),
        )
        run_id = w["last_run_id"]
        linked = eventually(
            lambda: next(
                (
                    r
                    for r in http.get("/api/state").json()["runs"]
                    if r.get("source_run_id") == run_id
                ),
                None,
            )
        )
        done(http, linked)
        assert "Inspect both pixels." in linked["assignment"]
        report = http.get("/api/runs/" + run_id).json()
        check = next(e for e in report["evidence"] if e["title"] == "Approved PR check")
        assert "Passed · exit 0" in check["content"]
        preview = next(e for e in report["evidence"] if e["kind"] == "screenshot")
        actual = http.get(f"/api/runs/{run_id}/screenshots/{preview['image_id']}")
        assert actual.content == png and actual.headers["Content-Type"] == "image/png"


def test_external_process_output_and_lifetime_are_bounded(tmp_path):
    import sys

    async def run():
        with pytest.raises(SourceError, match="output limit"):
            await pr_checks.bounded(
                [
                    sys.executable,
                    "-c",
                    "import sys; sys.stdout.buffer.write(b'x'*2000000)",
                ],
                env={},
                cwd=tmp_path,
                seconds=4,
                stdout_cap=64,
            )
        with pytest.raises(TimeoutError):
            await pr_checks.bounded(
                [sys.executable, "-c", "import time; time.sleep(5)"],
                env={},
                cwd=tmp_path,
                seconds=0.1,
                stdout_cap=64,
            )

    asyncio.run(run())


@pytest.mark.parametrize("changed_file", ["README.md", "answer.js"])
def test_project_review_selects_verification_after_inspecting_patch(tmp_path, monkeypatch, changed_file):
    """Real watch, Git objects, staging, tool dispatch and receipts with a scripted primary agent."""
    import hashlib
    from test_git_actions import run as git

    class Pull(Github):
        def __call__(self, url, modified=None):
            path = urlsplit(url).path
            if path.endswith("/pulls/7/files"):
                return [{"filename": changed_file, "status": "added", "sha": self.sha,
                         "patch": self.patch}], {}
            if path.endswith("/contents/" + changed_file):
                row, headers = super().__call__(url.replace(changed_file, "sample.json"), modified)
                return {**row, "path": changed_file}, headers
            return super().__call__(url, modified)

    class Reviewer(Runtime):
        async def run_agent(self, *, emit, prompt, **kwargs):
            cwd = Path(kwargs["cwd"])
            assert "Review the PR description, patch" in prompt and self.diff_line in prompt
            assert cwd != checkout and (cwd / changed_file).read_bytes() == gh.content
            assert (cwd / "test_legacy.py").exists()
            # Choose based on the patch, even when an unrelated Python test is available.
            if changed_file.endswith(".js"):
                command = ["node", "--test", "answer.test.js"]
                result = await emit({"type": "run_pr_tests", "arguments": {"argv": command}})
                assert result["source"] == "pr_project_check" and result["revision"] == gh.head, result
                assert result["outcome"] in {"passed", "incomplete"}, result
            return await super().run_agent(emit=emit, prompt=prompt, **kwargs)

    gh = Pull()
    checkout = tmp_path / "project"
    checkout.mkdir()
    git(checkout, "init", "-b", "main")
    git(checkout, "config", "user.name", "Fixture")
    git(checkout, "config", "user.email", "fixture@example.test")
    git(checkout, "remote", "add", "origin", f"https://github.com/{gh.repo}.git")
    (checkout / "test_legacy.py").write_text("raise AssertionError('unrelated Python test executed')\n")
    (checkout / "answer.test.js").write_text("require('node:assert/strict').equal(require('./answer'), 42)\n")
    git(checkout, "add", ".")
    git(checkout, "-c", "commit.gpgsign=false", "commit", "-m", "Project")
    gh.base = git(checkout, "rev-parse", "HEAD")
    git(checkout, "switch", "-c", "topic")
    gh.content = b"module.exports = 42\n" if changed_file == "answer.js" else b"Use the answer command.\n"
    (checkout / changed_file).write_bytes(gh.content)
    git(checkout, "add", changed_file)
    git(checkout, "-c", "commit.gpgsign=false", "commit", "-m", "Change")
    gh.head = git(checkout, "rev-parse", "HEAD")
    gh.sha = hashlib.sha1(f"blob {len(gh.content)}\0".encode() + gh.content).hexdigest()
    gh.patch = git(checkout, "diff", gh.base, gh.head, "--", changed_file)
    git(checkout, "switch", "main")
    (checkout / changed_file).write_text("unrelated local edit")
    gh.changed = True
    runtime = Reviewer()
    runtime.diff_line = "+" + gh.content.decode().strip()
    monkeypatch.setattr(github_inbox, "gh_json", gh)
    monkeypatch.setattr(pr_checks, "docker_command", lambda: pytest.fail("Ordinary review contacted Docker"))
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        w = post(http, "/watches", dict(kind="github_notifications", inbox_mode="maintainer", repository=gh.repo,
                                      project_id=p["id"], backfill_days=1))
        writer = eventually(lambda: next((r for r in http.get("/api/state").json()["runs"]
                                           if r.get("source_run_id") == w["last_run_id"]), None))
        done(http, writer)
        evidence = http.get("/api/runs/" + writer["id"]).json()["evidence"]
        checks = [e for e in evidence if e.get("source") == "pr_project_check"]
        assert len(checks) == int(changed_file.endswith(".js"))
        assert any(e.get("source") == "github_ci" and e["revision"] == gh.head for e in evidence)
        assert (checkout / changed_file).read_text() == "unrelated local edit"
        assert git(checkout, "branch", "--show-current") == "main"
