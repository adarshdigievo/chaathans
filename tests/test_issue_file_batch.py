import json
from pathlib import Path

import pytest

from chaathans import acp_workspace, artifacts, desktop_notices, drafts, native_extensions, return_digest
from chaathans.paths import digest
from chaathans.reviewers import finish_github_proposals
from test_core_api import client, post, project
from test_git_actions import run as git


def issue_files(http, tmp_path, *, permissions=False, edited_path="widget.py"):
    p = project(http, tmp_path, name="Widget SDK")
    http.patch("/api/projects/" + p["id"], json={"github_role_watch": False}).raise_for_status()
    root = Path(p["path"])
    git(root, "init")
    git(root, "remote", "add", "origin", "https://github.com/example/widget.git")
    (root / edited_path).write_bytes(b"original\n")
    (root / "old.py").write_bytes(b"obsolete\n")
    (root / "check.py").write_bytes(b"check()\n")
    chat = post(http, "/chats", {"project_id": p["id"], "title": "Fix empty widget input", "provider": "test"})
    store = http.app.state.host.store

    def setup():
        watch = store.add("watch", enabled=False, repository="example/widget", name="Widget issues",
                          project_id=p["id"], kind="github_notifications", last_status="baseline")
        fields = dict(project_id=p["id"], chat_id=chat["id"], github_work="issue_fix", origin="watch",
                      watch_id=watch["id"], status="completed", evidence=[])
        baseline = acp_workspace.snapshot(root)
        sensor = store.add("run", **fields, remote_kind="issue", repository=watch["repository"], subject_number=12,
                           source_fixture=artifacts.save(store.directory, json.dumps(baseline).encode()),
                           title="Issue #12: Empty widget input", provider="github-inbox", summary="")
        run = store.add("run", **fields, title=chat["title"], provider="test", source_run_id=sensor["id"],
                        summary="I fixed the empty input case, added a test and removed the old implementation.")
        store.set_setting("experiment-inputs:" + run["id"], {
            "all_files": True, "entries": sorted(baseline),
            "hashes": {path: file["sha256"] for path, file in baseline.items()},
        })
        files = [drafts.create_draft(store, run, event)["id"] for event in (
            {"path": edited_path, "base_sha256": digest(b"original\n"),
             "content": "original\n" if permissions else "fixed\n", "executable": permissions},
            {"path": "tests/test_widget.py", "base_sha256": None, "content": "test\n", "executable": False},
            {"path": "old.py", "base_sha256": digest(b"obsolete\n"), "content": "", "delete": True},
        )]
        reply = native_extensions.record_proposal(store, run, {
            "tool": "draft_github_reply", "arguments": {"repository": watch["repository"], "number": 12,
                "action": "comment", "body": "I reproduced the problem with empty input."},
        })
        return run, files, reply["approval_id"]

    return (*http.portal.call(setup), root)


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_issue_files_wait_for_review_and_decide_only_selected_local_changes(tmp_path, decision):
    with client(tmp_path / "data") as http:
        run, files, reply, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        url = f"/api/runs/{run['id']}/issue-files"
        request = {"decision": decision, "approval_ids": files}
        assert http.post(url, json=request).status_code == 409
        http.portal.call(finish_github_proposals, store, run)
        assert http.post(url.replace("issue-files", "experiment-files"), json=request).status_code == 409
        for invalid in (reply, files[0]):
            assert http.post(url, json={**request, "approval_ids": [files[0], invalid]}).status_code == 422
        assert (root / "widget.py").read_text() == "original\n"
        request["approval_ids"] = files[:2]
        for _ in range(2):
            assert http.post(url, json=request).json()["count"] == 2
        approved = decision == "approve"
        assert (root / "widget.py").read_text() == ("fixed\n" if approved else "original\n")
        assert (root / "tests/test_widget.py").exists() == approved
        assert (root / "old.py").exists()
        assert store.get("approval", files[2])["status"] == store.get("approval", reply)["status"] == "pending"
        assert http.post(url, json={**request, "approval_ids": files}).is_success
        assert (root / "old.py").exists() != approved
        assert store.get("approval", reply)["status"] == "pending"


@pytest.mark.parametrize("guard", ["checkout", "file", "inputs", "run", "chat", "project", "feedback", "unfinished", "pr"])
def test_issue_files_validate_the_whole_selection_before_writing(tmp_path, guard):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        if guard == "checkout":
            git(root, "remote", "set-url", "origin", "https://github.com/other/widget.git")
        elif guard == "file":
            (root / "old.py").write_text("owner edit\n")
        elif guard == "inputs":
            (root / "check.py").write_text("changed_check()\n")
        elif guard == "unfinished":
            store.update("run", run["id"], status="running")
        elif guard == "pr":
            store.update("run", run["id"], github_work="feedback_fix")
        elif guard == "feedback":
            store.update("approval", files[2], feedback_target={"branch": "main"})
        else:
            store.update("approval", files[2], **{guard + "_id": "different"})
        result = http.post(f"/api/runs/{run['id']}/issue-files", json={"decision": "approve", "approval_ids": files})
        assert result.status_code == (422 if guard in {"run", "chat", "project", "feedback"} else 409)
        assert (root / "widget.py").read_text() == "original\n"
        assert not (root / "tests").exists()
        assert (root / "old.py").read_text() == ("owner edit\n" if guard == "file" else "obsolete\n")
        if guard == "checkout":
            assert all(store.get("approval", item)["status"] == "pending" for item in files)
            git(root, "remote", "set-url", "origin", "https://github.com/example/widget.git")
            assert http.post(f"/api/runs/{run['id']}/issue-files",
                             json={"decision": "approve", "approval_ids": files}).is_success
        if guard in {"file", "inputs"}:
            assert store.get("approval", files[2])["status"] == "stale"


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_checkout_mismatch_keeps_interrupted_issue_receipt(tmp_path, decision):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        store.update("approval", files[0], applying=True)
        (root / "widget.py").write_bytes(b"fixed\n")
        url = f"/api/runs/{run['id']}/issue-files"
        git(root, "remote", "set-url", "origin", "https://github.com/other/widget.git")
        result = http.post(url, json={"decision": decision, "approval_ids": files})
        assert result.status_code == 409
        assert store.get("approval", files[0])["applying"]
        assert all(store.get("approval", item)["status"] == "pending" for item in files)
        git(root, "remote", "set-url", "origin", "https://github.com/example/widget.git")
        assert http.post(url, json={"decision": "approve", "approval_ids": files}).is_success
        assert all(store.get("approval", item)["status"] == "approved" for item in files)


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("written", [False, True])
@pytest.mark.parametrize("fork", [False, True])
def test_issue_receipt_after_watch_deletion(tmp_path, batch, written, fork):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        store.update("approval", files[0], applying=True)
        if written:
            (root / "widget.py").write_bytes(b"fixed\n")
        original = "example/widget"
        if fork:
            original = "contributor/widget"
            store.update("watch", run["watch_id"], resolve_fork_parent=True, checkout_repository=original)
            git(root, "remote", "set-url", "origin", "https://github.com/" + original)
        http.delete("/api/watches/" + run["watch_id"]).raise_for_status()

        def decline():
            if batch:
                return http.post(f"/api/runs/{run['id']}/issue-files",
                                 json={"decision": "reject", "approval_ids": files[:1]})
            return http.post(f"/api/approvals/{files[0]}/reject")

        git(root, "remote", "set-url", "origin", "https://github.com/other/widget.git")
        assert decline().status_code == 409
        assert store.get("approval", files[0])["applying"]
        git(root, "remote", "set-url", "origin", "https://github.com/" + original)
        assert decline().status_code == (409 if written else 200)
        receipt = store.get("approval", files[0])
        assert not receipt["applying"] and receipt["status"] == ("approved" if written else "rejected")
        assert store.get("approval", files[1])["status"] == "pending"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_owner_edit_after_watch_deletion_retires_interrupted_file(tmp_path, action):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        store.update("approval", files[0], applying=True)
        http.delete("/api/watches/" + run["watch_id"]).raise_for_status()
        (root / "widget.py").write_bytes(b"owner edit\n")
        result = http.post(f"/api/approvals/{files[0]}/{action}")
        assert result.status_code == 409
        receipt = store.get("approval", files[0])
        assert receipt["status"] == "stale" and not receipt["applying"]
        assert store.get("approval", files[1])["status"] == "pending"
        assert (root / "widget.py").read_bytes() == b"owner edit\n"


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("interrupted", [False, True])
def test_removed_watch_does_not_permit_new_writes(tmp_path, batch, interrupted):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        if interrupted:
            store.update("approval", files[0], applying=True)
        http.delete("/api/watches/" + run["watch_id"]).raise_for_status()
        if batch:
            result = http.post(f"/api/runs/{run['id']}/issue-files",
                               json={"decision": "approve", "approval_ids": files[:1]})
        else:
            result = http.post(f"/api/approvals/{files[0]}/approve")
        assert result.status_code == 409
        assert (root / "widget.py").read_bytes() == b"original\n"
        if interrupted:
            assert store.get("approval", files[0])["applying"]
            assert http.post(f"/api/approvals/{files[0]}/reject").is_success


@pytest.mark.skipif(drafts.os.name != "nt", reason="Windows does not store POSIX execute bits")
@pytest.mark.parametrize("action", ["approve", "reject", "sibling"])
def test_windows_recovery_of_executable_contents(tmp_path, action):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        store.update("approval", files[0], applying=True, executable=True)
        (root / "widget.py").write_bytes(b"fixed\n")
        url = f"/api/runs/{run['id']}/issue-files"
        if action == "sibling":
            assert http.post(url, json={"decision": "approve", "approval_ids": files[1:]}).is_success
            action = "approve"
        result = http.post(f"/api/approvals/{files[0]}/{action}")
        assert result.status_code == (409 if action == "reject" else 200)
        assert store.get("approval", files[0])["status"] == "approved"


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("measured", [False, True])
def test_interrupted_sibling_only_blocks_measured_inputs(tmp_path, batch, measured):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        entry = "widget.py" if measured else "check.py"
        store.set_setting("experiment-inputs:" + run["id"], {
            "entries": [entry], "focus": None, "hashes": {entry: digest((root / entry).read_bytes())},
        })
        store.update("approval", files[0], applying=True)
        (root / "widget.py").write_bytes(b"owner edit\n")
        if batch:
            result = http.post(f"/api/runs/{run['id']}/issue-files",
                               json={"decision": "approve", "approval_ids": files[2:]})
        else:
            result = http.post(f"/api/approvals/{files[2]}/approve")
        assert result.status_code == (409 if measured else 200), result.text
        assert (root / "old.py").exists() == measured
        assert store.get("approval", files[0])["applying"]
        assert (root / "widget.py").read_bytes() == b"owner edit\n"


@pytest.mark.parametrize("interrupted,mode_only", [(False, False), (True, False), (True, True)])
def test_issue_review_accepts_a_sibling_that_removed_execute_permission(tmp_path, monkeypatch, interrupted, mode_only):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        key = "experiment-inputs:" + run["id"]
        inputs = store.setting(key, None)
        store.set_setting(key, {**inputs, "executables": ["widget.py"]})
        content = "original\n" if mode_only else "fixed\n"
        store.update("approval", files[0], applying=interrupted, executable=False,
                     content=content, result_sha256=digest(content.encode()))
        if interrupted:
            (root / "widget.py").write_bytes(content.encode())
        snapshot = acp_workspace.snapshot

        def with_permissions(*args, **kwargs):
            # Simulate the POSIX execute bit on Windows as well.
            result = snapshot(*args, **kwargs)
            if result["widget.py"]["sha256"] != digest(content.encode()):
                result["widget.py"]["executable"] = True
            return result

        monkeypatch.setattr(acp_workspace, "snapshot", with_permissions)
        url = f"/api/runs/{run['id']}/issue-files"
        selected = files[1:] if interrupted else files
        response = http.post(url, json={"decision": "approve", "approval_ids": selected})
        assert response.is_success, response.text
        assert (root / "tests/test_widget.py").exists()
        assert not (root / "old.py").exists()
        assert (root / "widget.py").read_bytes() == content.encode()


def test_command_script_review_after_interrupted_write(tmp_path):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path, edited_path="run.cmd")
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        proposal = store.update("approval", files[0], applying=True)
        assert not proposal["permission_changed"]
        (root / "run.cmd").write_bytes(proposal["content"].encode())
        url = f"/api/runs/{run['id']}/issue-files"
        response = http.post(url, json={"decision": "approve", "approval_ids": files[1:]})
        assert response.is_success, response.text
        assert http.post(url, json={"decision": "approve", "approval_ids": files[:1]}).is_success
        assert all(store.get("approval", file)["status"] == "approved" for file in files)


@pytest.mark.parametrize("bits,requested,changed", [
    (0, False, False), (0o100, True, False), (0, True, True),
    (0o100, False, True), (0o010, False, True), (0o001, False, True),
])
def test_permission_review_compares_checkout_mode(tmp_path, monkeypatch, bits, requested, changed):
    with client(tmp_path / "data") as http:
        run, _, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        monkeypatch.setattr(drafts, "execute_bits", lambda path: bits, raising=False)
        proposal = drafts.create_draft(store, run, {
            "path": "widget.py", "base_sha256": digest(b"original\n"), "content": "fixed\n",
            "executable": requested,
        })
        assert proposal["permission_changed"] is changed


def test_changed_permissions_stop_a_pending_issue_review(tmp_path, monkeypatch):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        monkeypatch.setattr(drafts, "execute_bits", lambda path: 0o010)
        response = http.post(f"/api/runs/{run['id']}/issue-files",
                             json={"decision": "approve", "approval_ids": files})
        assert response.status_code == 409
        assert store.get("approval", files[0])["status"] == "stale"
        assert (root / "widget.py").read_bytes() == b"original\n"
        assert not (root / "tests/test_widget.py").exists()


@pytest.mark.parametrize("bits", [0o100, 0o010, 0o001])
@pytest.mark.parametrize("batch", [False, True])
def test_decline_before_permission_replacement(tmp_path, monkeypatch, bits, batch):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        store.update("approval", files[0], applying=True, executable=False, base_execute_bits=bits,
                     content="original\n", result_sha256=digest(b"original\n"))
        monkeypatch.setattr(drafts, "execute_bits", lambda path: bits, raising=False)
        if batch:
            response = http.post(f"/api/runs/{run['id']}/issue-files",
                                 json={"decision": "reject", "approval_ids": files[:1]})
        else:
            response = http.post(f"/api/approvals/{files[0]}/reject")
        assert response.is_success, response.text
        assert store.get("approval", files[0])["status"] == "rejected"
        assert store.get("approval", files[1])["status"] == "pending"


@pytest.mark.skipif(drafts.os.name == "nt", reason="requires POSIX execute bits")
@pytest.mark.parametrize("mode", [0o650, 0o641])
def test_permission_retry_clears_non_owner_execute_bits(tmp_path, mode):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        target = root / "widget.py"
        target.chmod(mode)
        store.update("approval", files[0], applying=True, executable=False, base_execute_bits=mode & 0o111,
                     content="original\n", result_sha256=digest(b"original\n"))
        response = http.post(f"/api/runs/{run['id']}/issue-files",
                             json={"decision": "approve", "approval_ids": files[:1]})
        assert response.is_success, response.text
        assert target.stat().st_mode & 0o777 == 0o640
        assert store.get("approval", files[0])["status"] == "approved"


@pytest.mark.parametrize("batch", [False, True])
def test_decline_recovers_completed_execute_permission_write(tmp_path, batch):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        key = "experiment-inputs:" + run["id"]
        store.set_setting(key, {**store.setting(key, None), "executables": ["widget.py"]})
        store.update("approval", files[0], applying=True, executable=False,
                     content="original\n", result_sha256=digest(b"original\n"))
        url = f"/api/runs/{run['id']}/issue-files"
        if batch:
            response = http.post(url, json={"decision": "reject", "approval_ids": files[:2]})
        else:
            response = http.post(f"/api/approvals/{files[0]}/reject")
        assert response.status_code == 409, response.text
        recovered = store.get("approval", files[0])
        assert recovered["status"] == "approved" and not recovered["applying"]
        assert store.get("approval", files[1])["status"] == "pending"
        assert http.post(url, json={"decision": "approve", "approval_ids": files[1:]}).is_success
        assert (root / "tests/test_widget.py").exists()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_issue_review_after_interrupted_sibling_write(tmp_path, index):
    with client(tmp_path / "data") as http:
        run, files, reply, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        prior = store.update("approval", files[index], applying=True)
        path = root / prior["path"]
        if prior.get("delete"):
            path.unlink()
        else:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(prior["content"].encode())

    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        remaining = [file for file in files if file != prior["id"]]
        url = f"/api/runs/{run['id']}/issue-files"
        result = http.post(url, json={"decision": "approve", "approval_ids": remaining})
        assert result.is_success, result.text
        assert all(store.get("approval", file)["status"] == "approved" for file in remaining)
        assert store.get("approval", prior["id"])["status"] == "pending"
        assert store.get("approval", reply)["status"] == "pending"
        assert http.post(url, json={"decision": "approve", "approval_ids": [prior["id"]]}).is_success
        assert (root / "widget.py").read_bytes() == b"fixed\n"
        assert (root / "tests/test_widget.py").read_bytes() == b"test\n"
        assert not (root / "old.py").exists()


@pytest.mark.parametrize("applying,content", [(False, b"fixed\n"), (True, b"owner changes\n")])
def test_issue_review_does_not_assume_unverified_writes_completed(tmp_path, applying, content):
    with client(tmp_path / "data") as http:
        run, files, _, root = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        store.update("approval", files[0], applying=applying)
        (root / "widget.py").write_bytes(content)
        result = http.post(f"/api/runs/{run['id']}/issue-files",
                           json={"decision": "approve", "approval_ids": files[1:]})
        assert result.status_code == 409
        assert not (root / "tests/test_widget.py").exists()
        assert (root / "old.py").exists()
        assert (root / "widget.py").read_bytes() == content


def test_partial_issue_file_decisions_retarget_one_notice_without_new_input_sounds(tmp_path):
    with client(tmp_path / "data") as http:
        run, files, reply, _ = issue_files(http, tmp_path)
        store = http.app.state.host.store
        http.portal.call(finish_github_proposals, store, run)
        initial = list(desktop_notices.input_ids(store))
        assert len(initial) == 2 and len(set(initial)) == 2
        for file in files:
            notices = desktop_notices.request_targets(store)
            assert [notice["target"] for notice in notices] == ["approval-" + file, "approval-" + reply]
            assert list(desktop_notices.input_ids(store)) == initial
            response = http.post(f"/api/runs/{run['id']}/issue-files",
                                 json={"decision": "approve", "approval_ids": [file]})
            assert response.is_success
        assert list(desktop_notices.input_ids(store)) == ["approval-" + reply]


def test_retiring_group_members_keeps_the_other_issue_files_in_the_saved_digest(tmp_path):
    with client(tmp_path / "data") as http:
        run, files, reply, _ = issue_files(http, tmp_path)
        host = http.app.state.host
        store = host.store
        http.portal.call(finish_github_proposals, store, run)
        return_digest.start(host, "2099-01-01")
        saved = store.setting("morning_digest", None)
        assert [i["id"] for g in saved["projects"] for i in g["items"]] == [*files, reply]

        def retire(identifier):
            store.update("approval", identifier, status="stale")
            return_digest.retire_items(store, {identifier})
            receipt = return_digest.read(host)
            items = [item for group in receipt["projects"] for item in group["items"]]
            assert receipt["count"] == len(items)
            assert items[-1]["id"] == reply
            return items[:-1]

        pair, = retire(files[1])
        assert pair["id"] == files[0] and pair["approval_ids"] == [files[0], files[2]]
        assert pair["title"] == "2 file changes"
        single, = retire(files[0])
        assert single["id"] == files[2] and single["approval_ids"] == [files[2]]
        assert single["title"] == "1 file change"
        assert retire(files[2]) == []


def test_issue_review_has_one_notification_and_digest_entry_alongside_the_reply(tmp_path):
    with client(tmp_path / "data") as http:
        run, files, reply, _ = issue_files(http, tmp_path)
        host = http.app.state.host
        store = host.store
        http.portal.call(finish_github_proposals, store, run)
        assert [notice["target"] for notice in desktop_notices.request_targets(store)] == [
            "approval-" + files[0], "approval-" + reply,
        ]
        digest = host.digest("2099-01-01")
        items = [item for group in digest["projects"] for item in group["items"]]
        assert [item["id"] for item in items] == [files[0], reply]
        assert items[0]["approval_ids"] == files
        store.update("approval", files[1], feedback_target={"branch": "other"})
        assert [notice["target"] for notice in desktop_notices.request_targets(store)] == [
            "approval-" + files[0], "approval-" + files[1], "approval-" + reply,
        ]
