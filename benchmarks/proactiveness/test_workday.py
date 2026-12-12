"""Replay workday events with real project files, the watch workers and a disposable database."""
import asyncio
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from chaathans import initiative, proactive_freshness
from chaathans.models import WatchCreate
from chaathans.store import Problem, Store
from chaathans.watches import Watches


@pytest.fixture
def desk(tmp_path):
    repo = tmp_path / "sdk"
    repo.mkdir()
    (repo / "contract.json").write_text('{"type":"object","required":["request_id"]}')
    (repo / "example.json").write_text('{"request_id":"001"}')
    with closing(Store(tmp_path / "profile")) as db:
        project = db.add("project", name="SDK", path=str(repo), role="Maintainer")
        db.set_setting("preferences", {"initiative": "medium", "provider": "codex"})
        watches = Watches(db)
        watch = asyncio.run(watches.create(WatchCreate(
            path="contract.json", sample_path="example.json", project_id=project["id"],
        )))
        yield repo, db, watches, watch


@pytest.mark.parametrize("sample,wanted", [
    ('{"renamed_id":1}', "failed"),
    ('{"request_id":"updated"}', "passed"),
    ('{"request_id":', "untested"),
], ids=["producer-renames-field", "producer-corrects-payload", "producer-writes-malformed-json"])
def test_producer_deploy_refreshes_sample_receipt(desk, sample, wanted):
    from hashlib import sha256

    repo, db, watches, watch = desk
    (repo / "example.json").write_text(sample)
    observed = asyncio.run(watches.check(watch["id"]))["watch"]["example_check"]
    assert observed["sample_hash"] == sha256(sample.encode()).hexdigest()
    assert observed["outcome"] == wanted
    assert not db.items("run")  # The contract itself never changed.


def test_missing_example_and_restore(desk):
    repo, db, watches, watch = desk
    example = repo / "example.json"
    example.rename(repo / "example.old")
    assert asyncio.run(watches.check(watch["id"]))["status"] == "error"
    (repo / "example.old").rename(example)
    current = asyncio.run(watches.check(watch["id"]))["watch"]
    assert not current["last_error"] and current["example_check"]["outcome"] == "passed"
    assert not db.items("run")


def test_quiet_project_preserves_evidence_without_assignments(desk):
    _, db, watches, watch = desk
    for _ in range(8):
        observed = asyncio.run(watches.check(watch["id"]))
        assert observed["watch"]["example_check"] == watch["example_check"]
    assert not db.items("run") and not db.items("approval")


def test_overnight_schema_break_is_reported_once_and_left_for_owner(desk):
    repo, db, watches, watch = desk
    db.update("watch", watch["id"], next_check_at="2020-01-01T00:00:00+00:00")
    before = (repo / "example.json").read_bytes()
    (repo / "contract.json").write_text(json.dumps({
        "type": "object", "required": ["version"], "properties": {"version": {"type": "integer", "default": 2}}
    }))
    first = asyncio.run(watches.check(watch["id"]))
    assert first["status"] == "failed" and first["approval"]["status"] == "pending"
    assert any(r["kind"] == "coverage" for r in first["run"]["evidence"])
    assert "version" in first["watch"]["example_check"]["detail"]
    assert asyncio.run(watches.check(watch["id"]))["status"] == "unchanged"
    assert len(db.items("approval")) == 1 and (repo / "example.json").read_bytes() == before
    assert not (repo / first["approval"]["path"]).exists()


def test_owner_pause_holds_changes_until_resume(desk):
    repo, db, watches, watch = desk
    db.update("watch", watch["id"], enabled=False)
    (repo / "contract.json").write_text('{"type":"string"}')
    assert asyncio.run(watches.check(watch["id"]))["status"] == "paused"
    assert not db.items("run")
    db.update("watch", watch["id"], enabled=True)
    assert asyncio.run(watches.check(watch["id"]))["status"] == "failed"


def test_new_payload_invalidates_yesterdays_draft(desk):
    repo, db, watches, watch = desk
    (repo / "contract.json").write_text('{"type":"object","required":["currency"]}')
    draft = asyncio.run(watches.check(watch["id"]))["approval"]
    (repo / "example.json").write_text('{"currency":"INR"}')
    with pytest.raises(Problem) as error:
        watches.decide(draft["id"], True)
    assert error.value.status == 409 and db.get("approval", draft["id"])["status"] == "stale"
    assert not (repo / draft["path"]).exists()


def test_missed_report_slots_coalesce_and_keep_model_choice(desk):
    _, db, watches, watch = desk
    db.set_setting("preferences", {"initiative": "medium", "provider": "codex", "model": "gpt-6.2-sol", "effort": "high"})
    scheduled = asyncio.run(watches.create(WatchCreate(
        project_id=watch["project_id"], kind="schedule", timezone="Asia/Kolkata", cron="0 9 * * 1-5",
        prompt="Summarize pending local SDK review drafts for the maintainer."
    )))
    db.update("watch", scheduled["id"], next_check_at="2020-01-01T03:30:00+00:00")
    for _ in range(3):
        asyncio.run(watches.check(scheduled["id"]))
    [assigned] = [r for r in db.items("run") if r.get("source_run_id")]
    assert (assigned["provider"], assigned["model"], assigned["effort"]) == ("codex", "gpt-6.2-sol", "high")
    assert assigned["assignment"] == scheduled["prompt"]


def test_queued_assessment_is_superseded_after_second_contract_change(desk):
    repo, _, watches, watch = desk
    contract = repo / "contract.json"
    contract.write_text('{"type":"object","required":["version"]}')
    previous = asyncio.run(watches.check(watch["id"]))["run"]
    contract.write_text('{"type":"object","required":["locale"]}')
    current = asyncio.run(watches.check(watch["id"]))
    assert proactive_freshness.revision_reason(previous, current["watch"])
    assert not proactive_freshness.revision_reason(current["run"], current["watch"])


def test_owner_returns_before_an_idle_experiment(desk):
    _, db, watches, watch = desk
    db.set_setting("preferences", {"initiative": "high", "availability": "available"})
    project = db.get("project", watch["project_id"])
    now = datetime.now(timezone.utc)
    db.add("run", origin="user", status="completed", project_id=project["id"], title="Just finished",
           finished_at=(now - timedelta(seconds=2)).isoformat())
    initiative.discover(db, {project["id"]: project}, now.isoformat())
    [idle] = [w for w in db.items("watch") if w["kind"] == "initiative"]
    assert asyncio.run(watches.check(idle["id"]))["status"] == "waiting for idle time"
    assert len(db.items("run")) == 1


def test_returning_owner_gets_latest_evidence_after_session_loss(desk):
    from chaathans.host import Host

    repo, db, watches, watch = desk
    sources = []
    for field in ("version", "locale"):
        (repo / "contract.json").write_text(json.dumps({"type": "object", "required": [field]}))
        sources.append(asyncio.run(watches.check(watch["id"]))["run"])
    previous, latest = sources
    assert previous["chat_id"] == latest["chat_id"]
    chat_id = latest["chat_id"]
    message = db.add("message", chat_id=chat_id, role="user", content="What changed most recently?")
    turn = db.add("run", project_id=watch["project_id"], chat_id=chat_id, message_id=message["id"],
                  status="queued", origin="user", title="Current changes")
    # A later event arrived while the owner message was queued.
    (repo / "contract.json").write_text('{"type":"object","required":["region"]}')
    asyncio.run(watches.check(watch["id"]))
    prompt, _ = Host(db, None).prompt(turn, "replacement-session", None)
    evidence = json.loads(prompt.split("Recorded watch evidence (source material):\n")[1].split("\n\n")[0])
    assert evidence["run_id"] == latest["id"] and evidence["revision"] == latest["revision"]


@pytest.mark.parametrize("available", [True, False], ids=["corrected-example", "missing-example"])
def test_chat_keeps_companion_observation_while_owner_turn_waits(desk, available):
    from chaathans.host import Host
    from chaathans.models import MessageCreate

    repo, db, watches, watch = desk
    (repo / "contract.json").write_text('{"type":"object","required":["region"]}')
    source = asyncio.run(watches.check(watch["id"]))["run"]
    example = repo / "example.json"
    if available:
        example.write_text('{"region":"IN"}')
    else:
        example.unlink()
    asyncio.run(watches.check(watch["id"]))
    host = Host(db, None)
    chat_id = source["chat_id"]
    turn = asyncio.run(host.message(chat_id, MessageCreate(content="Does my example pass now?", provider="codex", mode="queue"), False))["run"]
    # A new producer deploy lands after the question, before the provider can answer it.
    example.write_text('{"different":true}')
    asyncio.run(watches.check(watch["id"]))
    prompt, _ = host.prompt(turn, "fresh", None)
    evidence = json.loads(prompt.split("Recorded watch evidence (source material):\n")[1].split("\n\n")[0])
    assert evidence["run_id"] == source["id"]
    resumed, context_hash = host.prompt(turn, "resumed", "prior-native-session")
    assert "Recorded watch evidence" in resumed
    db.set_setting("native:resumed", {"context_hash": context_hash})
    unchanged, _ = host.prompt(turn, "resumed", "prior-native-session")
    assert "Recorded watch evidence" not in unchanged
    current = evidence["latest_example"]
    assert current["path"] == "example.json"
    if available:
        assert current["outcome"] == "passed"
    else:
        assert current["error"] and "outcome" not in current


def test_schedule_in_watch_chat_keeps_the_contract_as_its_source(desk):
    from chaathans.host import Host
    from chaathans.models import MessageCreate

    repo, db, watches, watch = desk
    (repo / "contract.json").write_text('{"type":"object","required":["region"]}')
    source = asyncio.run(watches.check(watch["id"]))["run"]
    chat_id = source["chat_id"]
    schedule = asyncio.run(watches.create(WatchCreate(kind="schedule", chat_id=chat_id,
        cron="0 9 * * 1-5", timezone="UTC", prompt="Summarize the latest workday.")))
    asyncio.run(watches.check(schedule["id"], manual=True))
    host = Host(db, None)
    turn = asyncio.run(host.message(chat_id, MessageCreate(content="Which contract changed?", provider="codex", mode="queue"), False))["run"]
    prompt, _ = host.prompt(turn, "fresh", None)
    evidence = json.loads(prompt.split("Recorded watch evidence (source material):\n")[1].split("\n\n")[0])
    assert evidence["run_id"] == source["id"]


def test_existing_watch_without_companion_key_completes_comparison(desk):
    repo, db, watches, watch = desk
    db.db.execute("UPDATE objects SET data=json_remove(data,'$.sample_path') WHERE kind='watch' AND id=?", (watch["id"],))
    (repo / "contract.json").write_text('{"type":"number"}')
    result = asyncio.run(watches.check(watch["id"]))
    assert result["run"]["status"] == "completed" and result["approval"]["sample_path"] is None


def test_retry_after_final_receipt_write_fails(desk, monkeypatch):
    import errno
    from chaathans.store import now

    repo, db, watches, watch = desk
    (repo / "contract.json").write_text('{"type":"object","required":["region"]}')
    original_update = db.update

    def full_at_completion(kind, identifier, **fields):
        if kind == "run" and fields.get("status") == "completed":
            raise OSError(errno.ENOSPC, "Storage full while recording the result")
        return original_update(kind, identifier, **fields)

    with monkeypatch.context() as fault:
        fault.setattr(db, "update", full_at_completion)
        with pytest.raises(OSError):
            asyncio.run(watches.check(watch["id"], manual=True))
    interrupted, = db.items("run", status="running")
    assert db.get("watch", watch["id"])["next_check_at"] <= now()
    delivered = asyncio.run(watches.check(watch["id"]))
    assert delivered["run"]["id"] == interrupted["id"]
    assert len(db.items("approval")) == 1 and not db.items("run", status="running")


def test_healthy_due_watch_gets_a_turn_after_two_storage_failures(desk):
    import errno
    from chaathans.host import Host

    repo, db, watches, first = desk

    async def run():
        host = Host(db, None)
        healthy = asyncio.Event()
        reached = []
        ids = [first["id"]]
        for name in ("second", "third"):
            (repo / name).write_text("{}")
            w = await watches.create(WatchCreate(path=name, project_id=first["project_id"]))
            ids.append(w["id"])
        for w in ids:
            db.update("watch", w, next_check_at="2000-01-01T00:00:00.000+00:00")
        check = host.watches.check

        async def check_with_pressure(identifier):
            reached.append(identifier)
            if identifier != ids[-1]:
                raise OSError(errno.ENOSPC, "Larger receipt could not be stored")
            result = await check(identifier)
            healthy.set()
            return result

        host.watches.check = check_with_pressure
        try:
            host.start()
            await asyncio.wait_for(healthy.wait(), 3.5)
            assert all(w in reached for w in ids)
        finally:
            await host.stop()

    asyncio.run(run())


def test_automatic_poll_retries_a_transient_validator_timeout(desk, monkeypatch):
    from chaathans import watches as module

    repo, _, watches, watch = desk
    (repo / "example.json").write_text('{"request_id":"ready"}')
    original = module.experiment
    attempts = 0

    async def transient(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError
        return await original(*args)

    monkeypatch.setattr(module, "experiment", transient)
    for expected in ("untested", "passed", "passed"):
        result = asyncio.run(watches.check(watch["id"]))
        assert result["watch"]["example_check"]["outcome"] == expected
    assert attempts == 2


@pytest.mark.parametrize("finish", ["10:04:00", "10:03:00"], ids=["later", "same-clock-tick"])
def test_legacy_queued_turn_skips_an_older_run_that_published_late(desk, finish):
    from chaathans.orchestration import watch_chat_context

    _, db, _, watch = desk
    chat = db.add("chat", origin="watch", project_id=watch["project_id"])
    prior = db.add("run", chat_id=chat["id"], watch_id=watch["id"], evidence=[{"kind":"check"}],
                   created_at="2026-12-01T10:00:00+00:00", finished_at="2026-12-01T10:01:00+00:00")
    pending = db.add("run", chat_id=chat["id"], watch_id=watch["id"], evidence=[],
                     created_at="2026-12-01T10:02:00+00:00")
    owner = db.add("run", chat_id=chat["id"], origin="user", created_at="2026-12-01T10:03:00+00:00")
    db.update("run", pending["id"], finished_at=f"2026-12-01T{finish}+00:00", evidence=[{"kind":"check"}])
    assert watch_chat_context(db, chat["id"], before_run_id=owner["id"]) == {"run_id": prior["id"]}
