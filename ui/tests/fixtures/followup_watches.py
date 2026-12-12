"""Seed real watch proposals and a changed citation in a disposable owner workspace."""
from pathlib import Path
import sys

from chaathans import experiment_results, followup_watches
from chaathans.native_extensions import record_proposal

sys.path.insert(0, "tests")
from test_core_api import client, post

directory = Path(sys.argv[1])
folder = directory / "Envelope SDK"
folder.mkdir()
with client(directory / "state") as http:
    http.patch("/api/preferences",json={"initiative":"no","auto_suggestions":False,"research_releases":False}).raise_for_status()
    project = post(http, "/projects", {"path":str(folder)})
    store = http.app.state.host.store
    for scope, file in [("envelopes","README.md"), ("changed","MIGRATION.md"), ("pause","PAUSE.md"), ("mute","MUTE.md")]:
        repository = "example/" + scope
        document = folder / file
        document.write_text("# Envelope format\n" + "\n" * 10 + f"Upstream: https://github.com/{repository}\n")
        chat = post(http, "/chats", {"title":"Evaluate " + scope,"project_id":project["id"]})
        run = store.add("run", title="Evaluate " + scope, origin="watch", status="completed", provider="test",
                        project_id=project["id"],chat_id=chat["id"], experiment=True, source_run_id="sensor",
                        summary="Completed the envelope trial.", evidence=[{
                            "kind":"check", "source":"experiment_eval", "phase":"baseline", "suite":"eval.py",
                            "title":"Candidate envelope check", "content":"The original fixture failed.", "exit_code":1,
                        }, {
                            "kind":"check", "source":"experiment_eval", "phase":"candidate", "suite":"eval.py",
                            "title":"Candidate envelope check", "content":"13 fixture examples passed.", "exit_code":0,
                        }])
        store.update("chat",chat["id"],experiment_run_id=run["id"])
        answer = followup_watches.stage(store, run, {
            "name":"Watch " + scope, "kind":"github_release", "repository":repository, "source_path":file,
            "interval_seconds":86400, "research_focus":"Check the envelope on each new release.", "evidence_check":"eval.py",
        })
        assert answer["status"] == "staged", answer
        experiment_results.finish(store,store.get("run", run["id"]))
        if scope == "changed":
            document.write_text(document.read_text() + "The compatibility rules changed.\n")
    chat = post(http,"/chats",{"title":"My scheduled report"})
    proposal = record_proposal(store, {"id":"schedule-writer","chat_id":chat["id"]}, {
        "tool":"propose_watch", "arguments":{"kind":"schedule","name":"Weekly release report",
        "cron":"0 9 * * 1","timezone":"UTC","prompt":"Summarize this week's releases."},
    })
    assert "approval_id" in proposal, proposal
