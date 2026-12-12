import os
from pathlib import Path

import pytest

from chaathans import review_sources
from test_core_api import Runtime, client, eventually, post, project


def test_pages_cover_redacted_frozen_text_and_directory():
    long = "ä" * 17001
    raw = "\n".join(["first", long, 'password = "fake-test-value-only"', "-----BEGIN PRIVATE KEY-----",
                     "private material", "-----END PRIVATE KEY-----", *map(str, range(170))])
    files = {f"source/pkg/{i}.py": {"text": raw} for i in range(131)}
    files["base/demo.py"] = {"text": "old"}
    files["review.json"] = {"text": "{}"}
    files["source/.env"] = {"text": "excluded"}
    cursor, names = {}, []
    while cursor is not None:
        page = review_sources.read_page(files, cursor)
        names.extend(page["paths"])
        cursor = page["next"]
    assert len(names) == len(set(names)) == 133 and "source/.env" not in names
    shown = []
    path = names[-1]
    cursor = {"path": path}
    while cursor:
        page = review_sources.read_page(files, cursor)
        assert len(page["text"]) <= 8000
        while len(shown) < page["end_line"]:
            shown.append("")
        for i, fragment in enumerate(page["text"].split("\n"), start=page["line"] - 1):
            shown[i] += fragment
        cursor = page["next"]
    assert shown[:6] == ["first", long, "[redacted]", "[redacted]", "[redacted]", "[redacted]"]
    assert shown[6:] == list(map(str, range(170)))


@pytest.mark.parametrize("args", [
    {"path": "../abc"}, {"path": "/source/x"}, {"path": "source/../x"}, {"path": "source/.env"},
    {"path": "source/image"}, {"path": "base/missing"}, {"path": "other.py"}, {"path": None},
    {"path": []}, {"path": "review.json", "line": True}, {"path": "review.json", "line": 2},
    {"path": "review.json", "column": 8}, {"offset": -1}, {"offset": True}, {"line": 3},
])
def test_failed_reads_are_explicit(args):
    files = {"review.json": {"text": "hello"}, "source/image": {"base64": "AA=="},
             "other.py": {"text": "unrelated"}, "source/.env": {"text": "hidden"}}
    assert "error" in review_sources.read_page(files, args)


@pytest.mark.parametrize("failed", [True, False])
def test_ordinary_review_records_success_and_marks_incomplete_coverage(tmp_path, failed):
    class ReadingRuntime(Runtime):
        def providers(self):
            return [*super().providers(), {"id": "codex", "available": True}]

        async def run_agent(self, *, emit, **kw):
            if not kw.get("review"):
                return await super().run_agent(emit=emit, **kw)
            assert kw["extensions"]["frozen_review"]
            await emit({"type": "session", "session_id": "peer"})
            page = await emit({"type": "read_review_file", "arguments": {"path": "source/lib.py", "line": 2}})
            assert page["text"] == "value = 42"
            if failed:
                missing = await emit({"type": "read_review_file", "arguments": {"path": "source/absent.py"}})
                assert "error" in missing
            return {"text": "Checked the implementation.", "session_id": "peer", "review_outcome": "assessed"}

    with client(tmp_path / "profile", ReadingRuntime()) as http:
        p = project(http, tmp_path)
        Path(p["path"], "lib.py").write_text("# contract\nvalue = 42\n")
        chat = post(http, "/chats", {"project_id": p["id"]})
        writer = post(http, f"/chats/{chat['id']}/messages", {"content": "Read the contract."})["run"]
        eventually(lambda: http.get("/api/runs/" + writer["id"]).json()["status"] == "completed")
        peer = post(http, f"/runs/{writer['id']}/review", {"provider": "codex"})
        result = eventually(lambda: r if (r := http.get("/api/runs/" + peer["id"]).json())["status"]
                            in ("completed", "blocked", "failed") else None)
        assert result["review_outcome"] == ("unconfirmed" if failed else "assessed"), result
        assert result["status"] == ("blocked" if failed else "completed")
        assert result["review_source_coverage"] == ("partial" if failed else "source_read")
        receipts = [e for e in result["evidence"] if e.get("source") == "frozen_review"]
        assert [e["path"] for e in receipts] == ["source/lib.py"] + (["source/absent.py"] if failed else [])
        assert ("Partial source coverage" in result["summary"]) == failed


@pytest.mark.skipif(os.environ.get("CHAATHANS_TEST_LIVE_REVIEW") != "1",
                    reason="Opt in to a real subscription-funded Codex review.")
@pytest.mark.parametrize("tree", ["source", "base"])
def test_native_codex_review_reads_previous_revision(tmp_path, tree):
    import hashlib
    import json
    import secrets
    from contextlib import closing

    from chaathans import agent_runtime, artifacts
    from chaathans.store import Store

    profile = tmp_path / "profile"
    with client(profile, agent_runtime) as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"], "provider": "codex", "model": "gpt-6.2-sol",
                                     "effort": "high"})
    name = "contract examples/labels.txt"
    path = Path(p["path"], name)
    path.parent.mkdir()
    text = "active " + secrets.token_hex(12)
    path.write_text(text + "\n")
    with closing(Store(profile)) as store:
        writer = store.add("run", title="Verify the active label", chat_id=chat["id"], project_id=p["id"],
                           provider="codex", model="gpt-6.2-sol", effort="high", status="completed",
                           session_id="recorded-writer", origin="user", summary="The contract label was checked.")
        capture = review_sources.freeze(profile, p["path"], tmp_path / "writer")
        if tree == "base":
            records = {name: {"text": text + "\n"}}
            before = review_sources.save(profile, records, "Captured base revision.", verified_pr=True)
            after = review_sources.save(profile, {name: {"text": "changed in the patch\n"}},
                                        "Captured proposed revision.", verified_pr=True)
            capture = {**after, "base_digest": before["digest"]}
        packet = {"writer_run_id": writer["id"], "review_format": 2, "writer_source": capture,
                  "request": f"Verify and quote the precise label recorded in {tree}/{name}.",
                  "answer": "The contract label was checked."}
        store.update("run", writer["id"], review_digest=artifacts.save(profile, json.dumps(packet, indent=2).encode()))
    path.write_text("replaced in the live checkout after the writer finished\n")
    with client(profile, agent_runtime) as http:
        peer = post(http, f"/runs/{writer['id']}/review", {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"})
        run = eventually(lambda: r if (r := http.get("/api/runs/" + peer["id"]).json())["status"]
                         in ("completed", "failed", "blocked") else None, timeout=300)
        assert run["status"] == "completed", run.get("summary")
        expected = hashlib.sha256(text.encode()).hexdigest()
        assert any(e.get("source") == "frozen_review" and e.get("path") == tree + "/" + name and
                   e.get("sha256") == expected for e in run["evidence"])
