import asyncio
import io
import json
import os
import tarfile

import pytest

from chaathans import artifacts, github_inbox, pr_checks
from chaathans.github_source import SourceError
from chaathans.store import Store
from test_git_actions import repo, run as git
from test_github_maintainer_edits import BASE, pull


SAMPLE_TOKEN = "ghp_" + "0123456789" * 3


def make_archive(head, files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, value in files.items():
            info = tarfile.TarInfo(f"team-repo-{head[:7]}/{path}")
            info.size = len(value)
            tar.addfile(info, io.BytesIO(value))
        link = tarfile.TarInfo(f"team-repo-{head[:7]}/alias.py")
        link.type = tarfile.SYMTYPE
        link.linkname = "../outside"
        tar.addfile(link)
    return out.getvalue()


@pytest.mark.parametrize("scenario", ["local", "remote", "archive-unavailable", "changed-file-mismatch"])
def test_ordinary_review_uses_verified_project_inputs_and_preserves_evidence(repo, tmp_path, monkeypatch, scenario):
    from chaathans import pr_ci, pr_native_checks

    files = {
        "a.py": b"original\n",
        "utils.py": b"answer = 42\n",
        "tests/conftest.py": b"from utils import answer\n",
        "src/schema.py": b"api_key = resolve_local_settings()\nreturn_value = 2\n",
        "uv.lock": b"v" * 222_379,
        ".python-version": b"3.13\n",
        ".github/workflows/tests.yml": b"name: tests\n",
        "justfile": b"check:\n    zig build test\n",
        "old-runner": b"password = \"never-disclose-this-value\"\n",
        "icon.png": b"\x89PNG\0image data",
        ".env": b"local=fixture",
    }
    git(repo, "switch", "-c", "topic")
    for path, value in files.items():
        item = repo / path
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(value)
    git(repo, "add", "--all")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Add test inputs")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "main")
    git(repo, "remote", "add", "origin", f"https://github.com/{BASE}.git")
    (repo / "utils.py").write_text("untracked = True")
    (repo / "a.py").write_text("unrelated work tree edit")
    git(repo, "replace", head, "HEAD")
    status = git(repo, "status", "--porcelain")
    revision = head if scenario in {"local", "changed-file-mismatch"} else "2" * 40
    row = pull()
    row["head"]["sha"] = revision
    def read(endpoint):
        if endpoint == "/user":
            return {"login":"owner"}, {}
        assert endpoint == f"/repos/{BASE}/pulls/17"
        return row, {}
    archives = []
    async def download(repo_name, sha, root):
        assert repo_name == BASE and revision == sha
        archives.append(sha)
        if scenario == "archive-unavailable":
            raise SourceError("The pinned archive is unavailable")
        assert scenario == "remote"
        return make_archive(sha, {**files, "../outside.py": b"untrusted"})

    staged = []
    write_tree = pr_checks.write_test_tree
    def verify_tree(blobs, source):
        write_tree(blobs, source)
        staged.append(source)
        for path, expected in files.items():
            assert (source / path).read_bytes() == expected
        assert not (source / "alias.py").exists() and not (source.parent / "outside.py").exists()
        assert not (source / ".git").exists()
        if os.name != "nt":
            assert (source / "src").stat().st_mode & 0o005 == 0o005
            assert (source / "uv.lock").stat().st_mode & 0o004

    async def ci(repo, sha, account):
        assert (repo, sha, account) == (BASE, revision, "owner")
        return {"kind": "check", "source": "github_ci", "title": "GitHub CI", "outcome": "missing", "revision": sha,
                "content": "No checks reported for this commit."}
    monkeypatch.setattr(pr_ci, "collect", ci)
    monkeypatch.setattr(github_inbox, "gh_json", read)
    monkeypatch.setattr(pr_checks, "github_archive", download)
    monkeypatch.setattr(pr_checks, "write_test_tree", verify_tree)
    monkeypatch.setattr(pr_native_checks, "run", lambda *_: pytest.fail("Source collection executed a check before review"))
    monkeypatch.setattr(pr_checks, "docker_command", lambda: pytest.fail("Source collection accessed Docker"))
    original = {"a.py":pr_checks.source_record(b"different bytes" if scenario == "changed-file-mismatch" else files["a.py"])}
    store = Store(tmp_path / "host")
    try:
        project = store.add("project", path=str(repo))
        watch = store.add("watch", inbox_mode="maintainer", account="owner", enabled=True, project_id=project["id"])
        artifact = artifacts.save(store.directory, json.dumps(original).encode())
        sensor = store.add("run", remote_kind="pr", repository=BASE, subject_number=17, project_id=project["id"],
                           revision=revision, verified_source_revision=revision, source_fixture=artifact, evidence=[{"title":"Original diff", "kind":"diff"}])
        run = store.add("run", github_work="pr_review", project_id=project["id"], watch_id=watch["id"], source_run_id=sensor["id"])
        asyncio.run(pr_checks.prepare(store, run))
        asyncio.run(pr_checks.prepare(store, run))
        updated = store.get("run", sensor["id"])
        assert json.loads(artifacts.read(store.directory, artifact)) == original
        assert sum(r["title"] == "Project test workspace" for r in updated["evidence"]) == 1
        assert updated["evidence"][1]["title"] == "Original diff"
        if scenario in {"archive-unavailable", "changed-file-mismatch"}:
            assert updated["source_fixture"] == artifact
            if scenario == "changed-file-mismatch":
                assert not updated.get("verified_source_revision") and "did not match" in updated["evidence"][0]["content"]
            else:
                assert not updated["review_source_complete"] and "Could not stage" in updated["evidence"][0]["content"]
        else:
            assert staged and all(not path.exists() for path in staged)
            assert len(staged) == (2 if not updated["review_source_complete"] else 1)
            assert updated["verified_source_revision"] == revision
            context = updated["evidence"][0]["content"]
            assert ".github/workflows/tests.yml" in context and "zig build test" in context
            assert "never-disclose-this-value" in context and "PNG" not in context
            assert updated["evidence"][-1]["title"] == "GitHub CI"
            shared = json.loads(artifacts.read(store.directory, updated["source_fixture"]))
            assert set(shared) == set(files)
            for name, record in shared.items():
                assert pr_checks.pr_review_source.file_bytes(record) == files[name]
        assert bool(archives) == (scenario in {"remote","archive-unavailable"})
        assert git(repo, "branch", "--show-current") == "main" and git(repo, "status", "--porcelain") == status
    finally:
        store.close()


@pytest.mark.skipif(os.name == "nt", reason="Unix socket discovery")
@pytest.mark.parametrize(("cli_dir", "socket_path"), [
    (".rd/bin", ".rd/docker.sock"), (".docker/bin", ".docker/desktop/docker.sock"),
    (".docker/bin", ".colima/default/docker.sock"), (".docker/bin", ".orbstack/run/docker.sock"),
])
def test_local_docker_from_desktop_path(tmp_path, monkeypatch, cli_dir, socket_path):
    from pathlib import Path
    exe = tmp_path / cli_dir / "docker"
    exe.parent.mkdir(parents=True)
    exe.touch(mode=0o755)
    socket = tmp_path / socket_path
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(Path, "is_socket", lambda p: p == socket)
    # Machines with a system docker should still exercise the fallback lookup.
    which = pr_checks.shutil.which
    monkeypatch.setattr(pr_checks.shutil, "which", lambda name, path=None: which(name, path=str(exe.parent)) if path and str(exe.parent) in path.split(os.pathsep) else None)
    monkeypatch.setenv("DOCKER_HOST", "tcp://unrelated.example:9999")
    monkeypatch.setenv("DOCKER_CONTEXT", "remote")
    assert pr_checks.docker_command() == [str(exe), "--host", "unix://" + str(socket)]


def test_simultaneous_review_sessions_reuse_complete_immutable_projection(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from chaathans import acp_workspace, orchestration

    store = Store(tmp_path)
    barrier = threading.Barrier(2)
    materialize = acp_workspace.materialize
    def concurrent_materialize(data, destination):
        materialize(data, destination)
        barrier.wait(timeout=10)
    monkeypatch.setattr(acp_workspace, "materialize", concurrent_materialize)
    try:
        snapshot = {"src/test.py":pr_checks.source_record(b"test = True\n")}
        fixture = artifacts.save(tmp_path, json.dumps(snapshot).encode())
        sensor = store.add("run", source_fixture=fixture)
        runs = [store.add("run", chat_id="chat", source_run_id=sensor["id"], github_work="pr_review",
                          provider="codex", origin="watch") for _ in range(2)]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda run: orchestration.session_binding(store, run), runs))
        assert results[0][1] == results[1][1] and results[0][2] != results[1][2]
        assert (Path(results[0][1]) / "src/test.py").read_text() == "test = True\n"
        assert list((tmp_path / "github-inputs").iterdir()) == [Path(results[0][1])]
    finally:
        store.close()


def test_collects_committed_patches_including_hidden_files(monkeypatch):
    from chaathans import github_roles

    head = "1" * 40
    row = {"head": {"sha": head}, "base": {"sha": "2" * 40}, "changed_files": 3}
    endpoint = "/repos/team/pkg/pulls/17"
    def read(path):
        if path == endpoint + "/files?per_page=12":
            return [{"filename": ".github/workflows/test.yml", "patch": "+      run: node --test"}], {"link": '<next>; rel="next"'}
        if path == endpoint + "/files?per_page=12&page=2":
            return [{"filename": "go.mod", "patch": "+module example.org/pkg"},
                    {"filename": ".env", "patch": "+private fixture value"}], {}
        assert path == endpoint
        return row, {}
    monkeypatch.setattr(github_inbox, "gh_json", read)
    evidence, _, revision = github_roles.pull_material("team/pkg", 17, row)
    assert revision == head
    assert {e["title"] for e in evidence if e["kind"] == "diff"} == {".github/workflows/test.yml", "go.mod", ".env"}
    coverage = next(e["content"] for e in evidence if e["title"] == "PR patch coverage")
    assert "3 of 3" in coverage
    assert "+private fixture value" in str(evidence)


def test_verified_pr_projection_preserves_entire_committed_text(tmp_path):
    from chaathans import pr_review_source

    raw = ("def resolve():\r\n"
           "    api_key = (\r\n"
           f'        "{SAMPLE_TOKEN}"\r\n'
           '        "private-continuation"\r\n'
           "    )\r\n"
           "    return 123\r\n").encode()
    (tmp_path / "implementation.py").write_bytes(raw)
    (tmp_path / "tests.py").write_bytes(b"before = 1\n" + b"# filler\n" * 8000 + f'value = "{SAMPLE_TOKEN}"\nafter = 3\n'.encode())
    (tmp_path / "large.py").write_bytes(b"x" * 160_001)
    (tmp_path / "binary.py").write_bytes(b"x\0y")
    (tmp_path / "example.txt").write_text("-----BEGIN PRIVATE KEY-----\nnever-visible\n-----END PRIVATE KEY-----\n")
    expected = {"implementation.py", "tests.py", "large.py", "binary.py", "example.txt", ".env", "deleted.py"}
    files, notes = pr_review_source.project(tmp_path, {}, expected)
    assert files.keys() == {"implementation.py", "tests.py", "example.txt", "large.py", "binary.py"}
    for name, entry in files.items():
        assert pr_review_source.file_bytes(entry) == (tmp_path / name).read_bytes()
    assert [s.partition(" — ")[0] for s in notes] == sorted(expected)
    assert any("large.py" in s and "available" in s for s in notes)
    assert any("binary.py" in s and "available" in s for s in notes)
    assert files["tests.py"]["text"].splitlines()[8002] == "after = 3"
    doc = 'Intro\n\n```sh\nexport API_KEY=abcdefghijklmnopqrst\nprivate-continuation\n```\nNext section\n'
    item, _ = pr_review_source.record("README.md", doc.encode())
    assert item["text"].splitlines()[6] == "Next section"
    assert item["text"] == doc


def test_masked_review_file_cannot_become_an_edit_base(tmp_path):
    from chaathans import github_drafts
    from chaathans.store import Problem

    # Historical artifacts can still contain a redacted copy.
    item = {"text": "# [credential redacted]\nother = 1\n", "redacted": True, "sha256": "f" * 64}
    store = Store(tmp_path)
    try:
        fixture = artifacts.save(tmp_path, json.dumps({"server.py": item}).encode())
        sensor = store.add("run", source_fixture=fixture)
        with pytest.raises(Problem, match="masked lines"):
            github_drafts.original(store, {"source_run_id":sensor["id"]}, "server.py")
    finally:
        store.close()


def test_initial_github_capture_recovers_large_changed_test_when_checkout_is_unavailable(monkeypatch):
    import base64
    import hashlib
    from chaathans import github_roles

    head = "1" * 40
    body = b"# setup\n" * 9000 + b'api_key = "abcdefghijklmnopqrst"\nassert result == 200\n'
    sha = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
    name = "tests/test_server.py"
    def read(endpoint):
        assert endpoint == f"/repos/team/pkg/contents/{name}?ref={head}"
        return {"type": "file", "path": name, "sha": sha, "encoding": "base64", "size": len(body),
                "content": base64.b64encode(body).decode()}, {}
    monkeypatch.setattr(github_inbox, "gh_json", read)
    rows = [{"filename": f"deleted{i}.py", "status": "removed", "sha": sha} for i in range(6)]
    files, evidence = github_roles.verified_fixture("team/pkg", head, [*rows, {"filename": name, "sha": sha}])
    assert files[name]["text"].splitlines()[9001] == "assert result == 200"
    assert files[name]["text"].encode() == body
    assert files[name]["sha256"] == hashlib.sha256(body).hexdigest()
    assert evidence == []


def test_patch_budget_does_not_hide_later_files_or_their_verified_text(monkeypatch):
    import base64
    import hashlib
    from chaathans import github_roles

    head = "a" * 40
    content = b'api_key = "committed-fixture-value"\n'
    oid = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
    row = {"head": {"sha": head}, "changed_files": 13}
    def read(endpoint):
        if endpoint.endswith("/files?per_page=12"):
            return [{"filename": f"assets/{i}.svg", "patch": "+" * 12000} for i in range(12)], {"link": 'rel="next"'}
        if endpoint.endswith("&page=2"):
            return [{"filename": "app/auth.py", "sha": oid, "patch": "+change"}], {}
        if "/contents/" in endpoint:
            return {"type": "file", "path": "app/auth.py", "sha": oid, "encoding": "base64",
                    "size": len(content), "content": base64.b64encode(content).decode()}, {}
        assert endpoint.endswith("/pulls/17")
        return row, {}
    monkeypatch.setattr(github_inbox, "gh_json", read)
    evidence, files, _ = github_roles.pull_material("team/pkg", 17, row)
    assert "13 of 13" in next(e["content"] for e in evidence if e["title"] == "PR patch coverage")
    assert files["app/auth.py"]["text"].encode() == content


def test_copilot_and_peer_receive_verbatim_verified_pr_only(tmp_path, monkeypatch):
    from pathlib import Path
    from chaathans import agent_runtime, copilot_adapter, orchestration, pr_review_source, review_sources

    head = "b" * 40
    path = "app/auth.py"
    text = f'token = "{SAMPLE_TOKEN}"\r\n'
    record, _ = pr_review_source.record(path, text.encode())
    store = Store(tmp_path / "host")
    try:
        fixture = artifacts.save(store.directory, json.dumps({path: record}).encode())
        sensor = store.add("run", source_fixture=fixture, revision=head, verified_source_revision=head, review_source_version=2)
        run = store.add("run", chat_id="test", source_run_id=sensor["id"], github_work="pr_review", provider="copilot", origin="watch")
        _, cwd, directory = orchestration.session_binding(store, run)
        class Observed(Exception):
            pass

        actual = []
        async def open_worker(session, resume_id, emit):
            native = session.directory / "workspace"
            actual.append(native)
            name = ("source/" if session.review else "") + path
            assert session.extensions["verified_pr_source"] and (native / name).read_bytes() == text.encode()
            assert copilot_adapter.review_read(native, "read", {"path": name}, verified_pr=True)
            assert not copilot_adapter.review_read(native, "read", {"path": "../extra.py"}, verified_pr=True)
            raise Observed

        monkeypatch.setattr(agent_runtime.Session, "open", open_worker)
        def launch(base, project, inputs, *, review):
            with pytest.raises(Observed):
                asyncio.run(agent_runtime.run_agent(provider="copilot", prompt="Review", emit=None,
                               cwd=project, session_dir=base, background=not review, review=review,
                               verified_pr_inputs=inputs))
        launch(directory, cwd, {path: record}, review=False)
        (actual[0] / "extra.py").write_text("uncommitted session data")
        packet = review_sources.freeze(store.directory, cwd, directory, pr_fixture=orchestration.verified_pr_fixture(store, run))
        peer = tmp_path / "peer"
        peer.mkdir()
        digest = artifacts.save(store.directory, json.dumps({"writer_source": packet}).encode())
        target = review_sources.prepare(store.directory, peer, digest)
        inputs, is_pr = review_sources.packet_files(store.directory, digest)
        assert is_pr
        launch(peer, target, inputs, review=True)
        assert actual[0] != Path(directory) / "workspace" and actual[1] != target
        assert not (actual[1] / "source/extra.py").exists()
    finally:
        store.close()
