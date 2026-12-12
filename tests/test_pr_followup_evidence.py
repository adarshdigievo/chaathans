from chaathans import drafts, pr_followup_evidence
from chaathans.paths import digest
from test_core_api import client, post
from test_github_followup_worktrees import WorkspaceReader, completed, parallel_prs, pr_head, repo, send


def test_later_approved_edits_are_compared_to_the_reviewed_commit(parallel_prs):
    data, _, _, chats, _, checkouts = parallel_prs
    reader = WorkspaceReader()
    reader.release_readers.set()
    with client(data, reader) as http:
        owner = completed(http, send(http, chats[21], "Inspect a.py."))
        store = http.app.state.host.store
        for path, content in (("a.py", "second correction\n"), ("extra.py", "new regression\n")):
            existing = checkouts[21] / path
            proposal = drafts.create_draft(store, owner, {
                "path": path, "content": content, "base_sha256": digest(existing.read_bytes()) if existing.exists() else None,
            })
            post(http, f"/approvals/{proposal['id']}/approve")
        next_turn = completed(http, send(http, chats[21], "Inspect both approved fixes."))
        context = pr_followup_evidence.capture(store, next_turn)
        first, layered, extra = context["local_edits"]
        assert not first["matches_applied"] and layered["matches_applied"] and extra["matches_applied"]
        patch = first["current_diff_from_reviewed_revision"]
        assert "-original" in patch and "+second correction" in patch and "-fixed in PR" not in patch
        assert "--- /dev/null" in extra["current_diff_from_reviewed_revision"]
        assert "+new regression" in extra["current_diff_from_reviewed_revision"]
        other = completed(http, send(http, chats[22], "Inspect the other PR."))
        assert all(row["path"] != "extra.py" for row in pr_followup_evidence.capture(store, other)["local_edits"])
