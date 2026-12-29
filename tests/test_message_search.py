import json
import sqlite3
import pytest

from chaathans.message_search import search
from chaathans.store import Store
from test_core_api import client, post


@pytest.mark.parametrize("portable", [True, False])
def test_agent_search_scopes_other_chats_and_optional_same_chat_reviews(tmp_path, monkeypatch, portable):
    from chaathans import message_search, orchestration

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        project = db.add("project", name="Local", path=str(tmp_path))
        neighbor = db.add("chat", project_id=project["id"], title="Decision")
        current = db.add("chat", project_id=project["id"], title="Current")
        archived = db.add("chat", project_id=project["id"], title="Archive", archived=True)
        other = db.add("chat", project_id=None, title="Private")
        message = db.add("message", chat_id=neighbor["id"], role="user", content="Mint toolbar. password=private-example-value")
        for chat in [archived, current, other]:
            for _ in range(13):
                db.add("message", chat_id=chat["id"], role="assistant", content="Mint")
        run = dict(provider="claude", origin="user", chat_id=current["id"], project_id=project["id"])
        result = orchestration.search_project_chats(db, run, {"query":"mint", "project_id":"other"})
        hit, = result["matches"]
        assert orchestration.search_project_chats(db, run | {"provider": "copilot"}, {"query": "mint"})["matches"] == [hit]
        assert (hit["chat_id"], hit["message_id"]) == (neighbor["id"], message["id"])
        assert "[redacted]" in hit["snippet"] and "private-example" not in hit["snippet"]
        secret = "A" * 400
        db.add("message", chat_id=neighbor["id"], role="user", content=f"password={secret} deployment passed")
        owner, = search(db, "deployment")
        assert "A" * 10 in owner["snippet"]
        safe, = orchestration.search_project_chats(db, run, {"query": "deployment"})["matches"]
        assert safe["snippet"] == "[redacted] deployment passed"
        # Dot boundaries in large identifiers must not restart a label scan at
        # every character. Keep checking the full label and the whole value.
        line = "x." * 10000 + " deployment service.secret-key=" + secret
        db.add("message", chat_id=neighbor["id"], role="user", content=line)
        first = orchestration.search_project_chats(db, run, {"query": "deployment"})["matches"][0]
        assert first["snippet"].endswith("deployment [redacted]")
        assert "A" * 10 not in first["snippet"]
        reviewer = db.add("run", chat_id=current["id"], review_of="original-writer",
                          reviewer_name="Evidence", status="completed")
        answer = db.add("message", chat_id=current["id"], role="assistant", run_id=reviewer["id"],
                        content="The verifier found a missing clock boundary.")
        for hidden in (other, archived):
            db.add("message", chat_id=hidden["id"], role="assistant", content=answer["content"])
        query = {"query": "clock boundary"}
        assert orchestration.search_project_chats(db, run, query)["matches"] == []
        for origin in ("user", "goal"):
            review, = orchestration.search_project_chats(
                db, run | {"origin":origin}, query | {"include_current_chat":True}
            )["matches"]
            assert (review["message_id"], review["chat_id"]) == (answer["id"], current["id"])
            assert review["review"] == {"kind":"independent", "run_id":reviewer["id"],
                                        "writer_run_id":"original-writer", "reviewer":"Evidence"}
        assert "error" in orchestration.search_project_chats(db, run, query | {"include_current_chat":"false"})
        for changes in [dict(project_id=None), dict(origin="watch"), dict(review_of="writer")]:
            assert "error" in orchestration.search_project_chats(db, run | changes, {"query":"mint"})
    finally:
        db.close()


@pytest.mark.parametrize("portable", [True, False])
def test_search_preserves_a_short_decision_across_the_word_excerpt_boundary(tmp_path, monkeypatch, portable):
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Handoff")
        decision = ("For the regional rollout we decided to keep the canary in place until the change has "
                    "been running for a full hour and the mobile clients have all reported their first "
                    "successful import. The owner who can authorize the second stage is the SDK release desk.")
        db.add("message", chat_id=chat["id"], role="user", content=decision)
        for query in ("regional rollout", "SDK release desk"):
            assert search(db, query)[0]["snippet"] == decision
    finally:
        db.close()


def test_search_backfills_and_tracks_source_changes(tmp_path):
    # Simulate the objects table of a previous install, before a search index existed.
    with sqlite3.connect(tmp_path / "workspace.sqlite3") as old:
        old.execute("CREATE TABLE objects(seq INTEGER PRIMARY KEY, kind TEXT, id TEXT, data TEXT, UNIQUE(kind,id))")
        old.executemany("INSERT INTO objects(kind,id,data) VALUES(?,?,?)", [
            ("chat", "c", json.dumps({"id":"c","title":"Release review"})),
            ("message", "m", json.dumps({"id":"m","role":"assistant","chat_id":"c","content":"We chose café blue for the release."})),
        ])
    db = Store(tmp_path)
    try:
        hit, = search(db, "cafe rel")
        assert (hit["message_id"], hit["chat_id"], hit["role"]) == ("m","c","assistant")
        assert "café" in hit["snippet"]
        db.update("message", "m", content="Reverse course: use lavender.")
        assert not search(db, "cafe") and search(db, "lavender")[0]["message_id"] == "m"
        db.update("chat", "c", archived=True)
        assert not search(db, "lavender")
        db.update("chat", "c", archived=False)
        db.add("message", chat_id="c", role="system", content="lavender secret system trace")
        assert len(search(db,"lavender")) == 1
        db.remove("message","m")
        assert not search(db,"lavender")
    finally:
        db.close()


def test_owner_search_returns_bounded_ranked_safe_snippets(tmp_path):
    with client(tmp_path) as http:
        chat = post(http, "/chats", {"title":"Architecture"})
        store = http.app.state.host.store
        rows = [store.add("message", role="user", chat_id=chat["id"], content="Apply deterministic oatmeal.")
                for _ in range(16)]
        low = store.add("message", role="assistant", chat_id=chat["id"], content="neutral "*200 + "oatmeal")
        resp = http.get("/api/search/messages", params={"q": "determi oat"})
        assert resp.status_code == 200
        hits = resp.json()
        assert [h["message_id"] for h in hits] == [r["id"] for r in reversed(rows[-12:])]
        assert all(len(h["snippet"]) <= 320 and h["chat_title"] == "Architecture" for h in hits)
        assert http.get("/api/search/messages",params={"q": "neutral oatmeal"}).json()[0]["message_id"] == low["id"]
        assert http.get("/api/search/messages",params={"q": '"*" OR ()'}).json() == []
        assert http.get("/api/search/messages", params={"q": "a"*161}).status_code == 422
        assert http.get("/api/search/messages", params={"q":"!!!"}).json() == []
        http.headers.clear()
        assert http.get("/api/search/messages",params={"q":"oatmeal"}).status_code == 401


def test_move_between_fts5_and_portable_index(tmp_path, monkeypatch):
    from chaathans import message_search

    with_fts = Store(tmp_path)
    chat = with_fts.add("chat", title="Pilot")
    first = with_fts.add("message", chat_id=chat["id"], role="assistant", content="Purple pulley")
    deleted = with_fts.add("message", chat_id=chat["id"], role="user", content="Purple deleted")
    with_fts.close()
    with monkeypatch.context() as patch:
        patch.setattr(message_search, "has_fts5", lambda db: False)
        portable = Store(tmp_path)
        assert len(search(portable,"pu")) == 2
        portable.update("message",first["id"],content="Café lavender")
        portable.remove("message",deleted["id"])
        added = portable.add("message",chat_id=chat["id"],role="user",content="Lavender pilot")
        assert not search(portable,"purple")
        assert [h["message_id"] for h in search(portable,"laven")] == [added["id"],first["id"]]
        assert search(portable,"cafe lav")[0]["message_id"] == first["id"]
        portable.close()
        reopened = Store(tmp_path)
        reopened.update("message",added["id"],content="Amber pilot")
        reopened.close()
    restored = Store(tmp_path)
    try:
        assert not search(restored,"purp")
        assert [h["message_id"] for h in search(restored,"lav")] == [first["id"]]
        assert search(restored,"amber")[0]["message_id"] == added["id"]
    finally:
        restored.close()


@pytest.mark.parametrize("portable", [True, False])
def test_search_with_combining_accents(tmp_path, monkeypatch, portable):
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Notes")
        msg = db.add("message", chat_id=chat["id"], role="user", content="Check the résumé before sending")
        hits = search(db, "re\u0301sume\u0301")
        assert [hit["message_id"] for hit in hits] == [msg["id"]]
    finally:
        db.close()


@pytest.mark.parametrize("portable", [True, False])
@pytest.mark.parametrize("word, query", [("deployment", "deployment"), ("re\u0301sume\u0301", "résumé")])
def test_search_keeps_matching_word_after_long_identifier(tmp_path, monkeypatch, portable, word, query):
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Notes")
        db.add("message", chat_id=chat["id"], role="assistant", content=f"pre{word} is unrelated. " + "x" * 400 + f" {word} passed")
        hit, = search(db, query)
        assert f"{query} passed" in hit["snippet"]
        assert len(hit["snippet"]) <= 320
    finally:
        db.close()


@pytest.mark.parametrize("portable", [True, False])
def test_excerpt_keeps_multiword_matches_together(tmp_path, monkeypatch, portable):
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Notes")
        content = "alpha " + "x" * 270 + " alpha beta " + "y" * 60
        db.add("message", chat_id=chat["id"], role="user", content=content)
        phrase, = search(db, "alpha beta")
        assert "alpha beta" in phrase["snippet"]
        partial, = search(db, "bet alp")
        assert "alpha beta" in partial["snippet"]
    finally:
        db.close()


@pytest.mark.parametrize("portable", [True, False])
def test_search_matches_decomposed_filenames_and_long_prefixes(tmp_path, monkeypatch, portable):
    import unicodedata
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Notes")
        for name in ("보고서", "ガイド", "작" * 60 + "도"):
            filename = unicodedata.normalize("NFD", name)
            msg = db.add("message", chat_id=chat["id"], role="user", content=filename + ".txt")
            for query in (filename, name):
                if len(query) <= 160:
                    assert [h["message_id"] for h in search(db, query)] == [msg["id"]]
        assert not search(db, "작" * 60 + "표")
        for i in range(12):
            db.add("message", chat_id=chat["id"], role="user", content=f"カ イト{i}")
        hit, = search(db, "ガイド")
        assert hit["snippet"].endswith(".txt")
    finally:
        db.close()


@pytest.mark.parametrize("query", ["ガイド イド", "イド ガイド"])
def test_fts_overlapping_prefixes_keep_each_token_start(tmp_path, query):
    db = Store(tmp_path)
    try:
        if not db.uses_fts5:
            pytest.skip("Requires FTS5")
        chat = db.add("chat", title="Files")
        filename = "ガイド カ\u3099イド.txt"
        msg = db.add("message", chat_id=chat["id"], role="user", content="old " * 110 + filename)
        hit, = search(db, query)
        assert hit["message_id"] == msg["id"] and hit["snippet"].endswith(".txt")
    finally:
        db.close()


def test_fts_short_probes_verify_real_token_starts_before_limiting_results(tmp_path):
    db = Store(tmp_path)
    try:
        if not db.uses_fts5:
            pytest.skip("Requires FTS5")
        chat = db.add("chat", title="Files")
        valid = db.add("message", chat_id=chat["id"], role="user", content="re\u0301sume\u0301.txt")
        for i in range(12):
            db.add("message", chat_id=chat["id"], role="user", content=f"resumption pre\u0301resume {i}")
        for query in ("resume", "résumé"):
            hit, = search(db, query)
            assert hit["message_id"] == valid["id"]
    finally:
        db.close()


@pytest.mark.parametrize("portable", [True, False])
@pytest.mark.parametrize("mixed", ["보고서", "보고서", "ガイト\u3099", "カ\u3099イド", "작업"])
def test_search_mixed_normalization_filenames(tmp_path, monkeypatch, portable, mixed):
    import unicodedata
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Files")
        name = unicodedata.normalize("NFC", mixed)
        msg = db.add("message", chat_id=chat["id"], role="user", content="old " * 110 + mixed + ".txt")
        for i in range(12):
            db.add("message", chat_id=chat["id"], role="user", content=f"{mixed[0]} other {i}")
        for query in (mixed, name, unicodedata.normalize("NFD", mixed)):
            hit, = search(db, query)
            assert hit["message_id"] == msg["id"] and name + ".txt" in hit["snippet"]
    finally:
        db.close()


@pytest.mark.parametrize("portable", [True, False])
def test_search_keeps_prefixes_that_fit_across_many_short_words(tmp_path, monkeypatch, portable):
    from chaathans import message_search

    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Notes")
        body = "x" * 340 + " alpha " + "x " * 127 + "betamaximum" + "y" * 100
        db.add("message", chat_id=chat["id"], role="user", content=body)
        hit, = search(db, "alpha beta")
        assert "alpha" in hit["snippet"] and "beta" in hit["snippet"]
        assert len(hit["snippet"]) <= 320
    finally:
        db.close()


def test_portable_search_maps_combining_and_expanding_prefixes_to_the_source(tmp_path, monkeypatch):
    from chaathans import message_search

    monkeypatch.setattr(message_search, "has_fts5", lambda _db: False)
    db = Store(tmp_path)
    try:
        chat = db.add("chat", title="Notes")
        for word, query in [("test\u0332ing", "testing"), ("Straße", "strasse")]:
            body = "ß" * 400 + f" {word} finished"
            db.add("message", chat_id=chat["id"], role="user", content=body)
            hit, = search(db, query)
            assert f"{word} finished" in hit["snippet"]
            assert len(hit["snippet"]) <= 320
    finally:
        db.close()


@pytest.mark.parametrize("query", ["ing beta", "beta ing"])
def test_fts_excerpt_keeps_adjacent_terms_after_a_combining_mark(tmp_path, query):
    db = Store(tmp_path)
    try:
        if not db.uses_fts5:
            pytest.skip("requires SQLite FTS5")
        chat = db.add("chat", title="Notes")
        body = "beta " + "x" * 400 + " password=" + "y" * 380 + " test\u0332ing beta"
        db.add("message", chat_id=chat["id"], role="user", content=body)
        for scope in ({}, {"agent_chat": chat["id"]}):
            hit, = search(db, query, **scope)
            assert "test\u0332ing beta" in hit["snippet"]
            if scope:
                assert "yyyy" not in hit["snippet"]
    finally:
        db.close()


def test_fts_excerpt_keeps_a_match_after_a_combining_mark(tmp_path):
    db = Store(tmp_path)
    try:
        if not db.uses_fts5:
            pytest.skip("requires SQLite FTS5")
        chat = db.add("chat", title="Notes")
        body = "noise " * 100 + "password=" + "x" * 400 + " カ\u3099イト\u3099.txt" + " noise" * 80
        db.add("message", chat_id=chat["id"], role="user", content=body)
        # A precomposed query needs the same FTS word start as its folded form.
        for query in ("イト", "イド", "イト\u3099"):
            hit, = search(db, query)
            assert "ガイド.txt" in hit["snippet"]
            assert len(hit["snippet"]) <= 320
        safe, = search(db, "イト", agent_chat=chat["id"])
        assert "[redacted] ガイド.txt" in safe["snippet"]
        assert "xxxx" not in safe["snippet"]
    finally:
        db.close()
