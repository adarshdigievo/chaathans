import os
import subprocess

import pytest

from chaathans.project_inspect import changes, diff, inspect_checkout, list_files, read_file


def test_agent_checkout_reads_current_worktree_and_keeps_git_config_private(tmp_path):
    main = tmp_path / "checkout"
    linked = tmp_path / "worktree"
    main.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(main), *args], text=True).strip()

    git("init", "-b", "main")
    git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "Fixture for linked worktree reads")
    sha = git("rev-parse", "HEAD")
    git("worktree", "add", "-b", "feature", str(linked))
    git("config", "http.extraHeader", "Authorization: Bearer harmlessFakeFixtureValue")
    for path, branch in ((main, "main"), (linked, "feature")):
        assert inspect_checkout(path, {"action": "head"}) == {
            "source": "Chaathans Git inspector", "branch": branch, "commit": sha,
        }
        (path / "client.py").write_text("value = 4\n")
        (path / ".env").write_text("private fixture")
        assert inspect_checkout(path, {"action": "status"})["entries"] == [{"path": "client.py", "status": "??"}]
        assert "value = 4" in inspect_checkout(path, {"action": "diff", "path": "client.py"})["content"]
        for arguments in ({"action": "diff", "path": ".git/config"}, {"action": "head", "path": "../external"}):
            with pytest.raises(ValueError):
                inspect_checkout(path, arguments)
    impostor = tmp_path / "unrelated"
    impostor.mkdir()
    (impostor / ".git").write_text("gitdir: " + str(main / ".git"))
    with pytest.raises(ValueError, match="linked worktree"):
        inspect_checkout(impostor, {"action": "head"})


def test_diff_tracks_staged_and_unstaged_changes(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    path = tmp_path / "sample.py"
    path.write_text("answer = 1\n")
    assert changes(tmp_path)["entries"] == [{"path": "sample.py", "status": "??"}]
    assert diff(tmp_path, "sample.py")["untracked"]
    git("add", "--", "sample.py")
    path.write_text("answer = 2\n")
    patch = diff(tmp_path, "sample.py")["content"]
    assert "Staged\n" in patch and "Working tree\n" in patch
    assert "+answer = 1" in patch and "+answer = 2" in patch
    path.unlink()
    assert "-answer = 1" in diff(tmp_path, "sample.py")["content"]


def test_browser_lists_regular_files_but_omits_hard_links(tmp_path):
    folder = tmp_path / "Café project"
    folder.mkdir()
    (folder / "sample notes.csv").write_bytes(b"item,count\n")
    private = tmp_path / "private.txt"
    private.write_text("outside")
    (folder / "linked.txt").hardlink_to(private)
    assert list_files(folder)["entries"] == [
        {"name": "sample notes.csv", "path": "sample notes.csv", "kind": "file", "size": 11}
    ]
    with pytest.raises(ValueError):
        read_file(folder, "linked.txt")


def test_source_browser_limits_paths_to_visible_project_files(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    source = project / "source"
    source.mkdir()
    (source / "main.py").write_bytes(b"answer = 1\n")
    outside = tmp_path / "outside.py"
    outside.write_text("outside the project\n")
    (project / "link.py").symlink_to(outside)
    assert [e["name"] for e in list_files(project)["entries"]] == ["source"]
    assert read_file(project, "source/main.py")["content"] == "answer = 1\n"
    with pytest.raises(ValueError):
        read_file(project, "link.py")


def test_project_changes_api_keeps_index_worktree_and_new_files_separate(tmp_path):
    from fastapi.testclient import TestClient
    from chaathans.api import create_app

    repo = tmp_path / "working copy"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=example@example.invalid", *args],
            cwd=repo, check=True, capture_output=True,
        ).stdout

    git("init")
    name = "sample [1].py"
    (repo / name).write_text("original\n")
    (repo / "removed.txt").write_text("gone\n")
    git("add", ".")
    git("commit", "-m", "Seed disposable worktree")
    (repo / name).write_text("in the index\n")
    git("add", "--", name)
    (repo / name).write_text("on disk\nsecond line\n")
    (repo / "removed.txt").unlink()
    (repo / "new file.csv").write_bytes(b"item,count\napple,3")
    (repo / "empty.md").touch()
    (repo / "graphic.dat").write_bytes(b"abc\x00xyz")
    (repo / ".env").write_text("private value")
    index_before = (repo / ".git" / "index").read_bytes()
    app = create_app(tmp_path / "state", token="fixture")
    with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer fixture"}) as http:
        p = http.post("/api/projects", json={"path": str(repo)})
        assert p.status_code == 201, p.text
        base = "/api/projects/" + p.json()["id"]
        result = http.get(base + "/changes").json()
        by_scope = {group: {entry["path"]: entry for entry in rows} for group, rows in result["groups"].items()}
        assert by_scope["staged"][name] == {"path": name, "status": "M", "added": 1, "deleted": 1, "binary": False}
        assert by_scope["unstaged"][name]["added"] == 2
        assert by_scope["unstaged"]["removed.txt"]["deleted"] == 1
        assert by_scope["untracked"]["new file.csv"]["added"] == 2
        assert by_scope["untracked"]["empty.md"]["added"] == 0
        assert by_scope["untracked"]["graphic.dat"]["binary"] is True
        assert ".env" not in by_scope["untracked"]

        def patch(path, scope):
            response = http.get(base + "/diff", params={"path": path, "scope": scope})
            assert response.is_success, response.text
            return response.json()

        assert "-original\n+in the index\n" in patch(name, "staged")["content"]
        worktree = patch(name, "unstaged")
        assert "-in the index\n+on disk\n+second line\n" in worktree["content"]
        added = patch("new file.csv", "untracked")
        assert added["added"] == 2
        assert added["content"] == "--- /dev/null\n+++ b/new file.csv\n@@ -0,0 +1,2 @@\n+item,count\n+apple,3\n\\ No newline at end of file\n"
        binary = patch("graphic.dat", "untracked")
        assert binary["content"] == ""
        for count in ("added", "deleted"):
            assert binary[count] is by_scope["untracked"]["graphic.dat"][count] is None
        assert patch("removed.txt", "unstaged")["deleted"] == 1
        for path, scope in [(name, "unknown"), (name, "untracked"), (".env", "untracked"), ("../outside.txt", "staged")]:
            assert http.get(base + "/diff", params={"path": path, "scope": scope}).status_code == 400
        assert (repo / ".git" / "index").read_bytes() == index_before


def test_text_browser_includes_source_config_metadata_and_bounded_unicode(tmp_path):
    from chaathans.acp_workspace import MAX_FILE

    project = tmp_path / "project"
    project.mkdir()
    for name in [".env", "prod.env", "cert.pem", "vault.kdbx"]:
        (project / name).write_text("private")
    (project / ".gitignore").write_bytes(b"cache/\n")
    (project / "readings.csv").write_text("x,y\n1,2\n")
    (project / "binary.dat").write_bytes(b"\xff\x00\xfe")
    (project / "large.md").write_bytes(b"x" * (MAX_FILE - 1) + "é".encode())
    (project / "unsafe.txt").write_text("-----BEGIN PRIVATE KEY-----\n")
    (project / "subdir").mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("owner file")
    (project / "linked-dir").symlink_to(tmp_path, target_is_directory=True)
    (project / "linked.txt").hardlink_to(outside)
    entries = list_files(project)["entries"]
    assert [e["name"] for e in entries] == ["subdir", ".gitignore", "binary.dat", "large.md", "readings.csv", "unsafe.txt"]
    assert read_file(project, ".gitignore")["size"] == 7
    assert read_file(project, "binary.dat") == {"path": "binary.dat", "binary": True, "content": "", "size": 3, "truncated": False}
    excerpt = read_file(project, "large.md")
    assert excerpt["truncated"] and not excerpt["binary"] and "�" not in excerpt["content"]
    for path in ["linked-dir/outside.txt", "linked.txt", "../outside.txt"]:
        with pytest.raises(ValueError):
            read_file(project, path)
    assert read_file(project,"unsafe.txt")["content"] == (project / "unsafe.txt").read_bytes().decode()
    assert changes(project)["is_git"] is False


def test_comparison_uses_local_common_ancestor_and_excludes_dirty_files(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=example@example.invalid", *args],
            cwd=tmp_path, check=True, capture_output=True,
        ).stdout.decode().strip()

    git("init", "-b", "main")
    (tmp_path / "base.md").write_text("common\n")
    git("add", ".")
    git("commit", "-m", "Common ancestor")
    ancestor = git("rev-parse", "HEAD")
    git("switch", "-c", "feature")
    (tmp_path / "feature.md").write_text("feature result\n")
    git("add", ".")
    git("commit", "-m", "Feature only")
    head = git("rev-parse", "HEAD")
    git("switch", "main")
    (tmp_path / "main.md").write_text("main only\n")
    git("add", ".")
    git("commit", "-m", "Base diverges")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("switch", "feature")
    original_refs = git("show-ref")
    working = changes(tmp_path)
    assert working["entries"] == []
    assert working["branches"]["head"] == "feature"
    base = working["branches"]["default_base"]
    assert base == "refs/remotes/origin/main"
    compared = changes(tmp_path, base)
    assert compared["comparison"] == {"base_ref": base, "base": "origin/main", "head": "feature",
                                      "from_oid": ancestor, "to_oid": head}
    [entry] = compared["groups"]["committed"]
    assert entry == {"path": "feature.md", "status": "A", "added": 1, "deleted": 0, "binary": False}
    (tmp_path / "feature.md").write_text("working-tree revision\n")
    result = diff(tmp_path, "feature.md", "committed", base)
    assert "+feature result\n" in result["content"] and "working-tree" not in result["content"]
    assert result["comparison"] == compared["comparison"]
    assert git("show-ref") == original_refs
    for invalid in ["--all", "HEAD~1", "refs/remotes/origin/absent"]:
        with pytest.raises(ValueError):
            changes(tmp_path, invalid)


def test_patch_byte_limit_drops_only_the_incomplete_utf8_suffix(tmp_path, monkeypatch):
    from chaathans import project_inspect

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    git("init", "-b", "main")
    file = tmp_path / "report.txt"
    file.write_bytes(b"baseline\n")
    git("add", "--", file.name)
    git("commit", "-m", "Fixture baseline")
    git("switch", "-c", "work")
    for revision in ("committed", "staged", "working"):
        file.write_text("海 " + revision + "\n", encoding="utf-8")
        if revision != "working":
            git("add", "--", file.name)
        if revision == "committed":
            git("commit", "-m", "Fixture comparison")
    for scope in ("committed", "staged", "unstaged"):
        base = "refs/heads/main" if scope == "committed" else ""
        full = diff(tmp_path, file.name, scope, base)["content"]
        prefix = full[:full.index("海")]
        with monkeypatch.context() as context:
            context.setattr(project_inspect, "MAX_FILE", len(prefix.encode()) + 1)
            clipped = diff(tmp_path, file.name, scope, base)
        assert clipped["truncated"] and clipped["content"] == prefix


def test_renames_keep_git_counts_and_hide_private_paths(tmp_path):
    import json

    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=tmp_path, check=True, capture_output=True,
        ).stdout

    git("init", "-b", "main")
    old, new = "first [v1].txt", "résumé [v2].txt"
    base_text = "".join(f"Line {line}\n" for line in range(20))
    (tmp_path / old).write_text(base_text)
    (tmp_path / "visible.txt").write_text("Public example\n")
    (tmp_path / ".hidden.txt").write_text("Private example\n")
    git("add", ".")
    git("commit", "-m", "Disposable rename baseline")
    git("switch", "-c", "rename")
    git("mv", old, new)
    git("mv", "visible.txt", ".private.txt")
    git("mv", ".hidden.txt", "ordinary.txt")
    staged_text = base_text.replace("Line 4\n", "Revised line 4\n")
    (tmp_path / new).write_text(staged_text)
    git("add", "--", new)
    (tmp_path / new).write_text(staged_text + "Working-tree addition\n")

    def assert_scope(result, scope, base=""):
        by_path = {row["path"]: row for row in result["groups"][scope]}
        assert set(by_path) == {new, "ordinary.txt", "visible.txt"}
        assert by_path[new] == {"path": new, "previous_path": old, "status": "R", "added": 1, "deleted": 1, "binary": False}
        assert by_path["visible.txt"]["status"] == "D" and by_path["visible.txt"]["deleted"] == 1
        assert by_path["ordinary.txt"]["status"] == "A" and by_path["ordinary.txt"]["added"] == 1
        assert ".hidden.txt" not in json.dumps(result) and ".private.txt" not in json.dumps(result)
        renamed = diff(tmp_path, new, scope, base)
        assert renamed["added"] == 1 and renamed["deleted"] == 1
        assert "rename from first [v1].txt" in renamed["content"] and "rename to résumé [v2].txt" in renamed["content"]
        assert "-Line 4\n+Revised line 4" in renamed["content"] and "Working-tree addition" not in renamed["content"]
        visible_patch = diff(tmp_path, "visible.txt", scope, base)["content"]
        public_patch = diff(tmp_path, "ordinary.txt", scope, base)["content"]
        assert "-Public example" in visible_patch and ".private.txt" not in visible_patch
        assert "+Private example" in public_patch and ".hidden.txt" not in public_patch

    before = (tmp_path / ".git/index").read_bytes()
    working = changes(tmp_path)
    assert_scope(working, "staged")
    assert working["groups"]["unstaged"] == [{"path": new, "status": "M", "added": 1, "deleted": 0, "binary": False}]
    assert "+Working-tree addition" in diff(tmp_path, new, "unstaged")["content"]
    assert (tmp_path / ".git/index").read_bytes() == before
    git("commit", "-m", "Disposable rename revision")
    assert_scope(changes(tmp_path, "refs/heads/main"), "committed", "refs/heads/main")


@pytest.mark.skipif(os.name == "nt", reason="Windows does not allow tab characters in filenames.")
def test_inspector_reads_literal_tabs_in_git_paths(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    folder = "with\ttab"
    (tmp_path / folder).mkdir()
    path = folder + "/file\tname.txt"
    (tmp_path / path).write_text("before\n")
    git("add", "--", path)
    (tmp_path / path).write_text("after\n")
    new = "new\tfile.txt"
    (tmp_path / new).write_text("one line\n")
    assert {entry["name"] for entry in list_files(tmp_path)["entries"]} == {folder, new}
    assert list_files(tmp_path, folder)["entries"][0]["path"] == path
    assert read_file(tmp_path, path)["content"] == "after\n"
    groups = changes(tmp_path)["groups"]
    assert groups["staged"][0]["path"] == groups["unstaged"][0]["path"] == path
    assert groups["untracked"][0]["path"] == new
    assert "-before\n+after\n" in diff(tmp_path, path, "unstaged")["content"]
    assert '+++ "b/new\\tfile.txt"' in diff(tmp_path, new, "untracked")["content"]
    (tmp_path / "line\nbreak.txt").touch()
    assert "line\nbreak.txt" not in {entry["name"] for entry in list_files(tmp_path)["entries"]}
