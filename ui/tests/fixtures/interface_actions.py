"""Seed an owner-reviewable notebook proposal in the disposable browser workspace."""
from pathlib import Path
import subprocess
import sys

from chaathans.native_extensions import record_proposal

sys.path.insert(0, "tests")
from test_core_api import client, post

directory = Path(sys.argv[1])
folder = directory / "Fieldwork"
folder.mkdir()
subprocess.run(["git", "init", "--quiet", str(folder)], check=True)
(folder / "notes.md").write_text("# Observations\n")
with client(directory / "state") as http:
    project = post(http, "/projects", {"path":str(folder)})
    chat = post(http, "/chats", {"title":"Set up my notebook", "project_id":project["id"]})
    store = http.app.state.host.store
    proposal = record_proposal(store, {"id":"notebook-writer", "chat_id":chat["id"], "project_id":project["id"]}, {
        "tool":"customize_interface", "arguments":{
            "kind":"view", "scope":"global", "name":"Field notebook", "config":{
                "template":"notebook", "pages":True, "placements":["sidebar","toolbar","response"],
                "actions":["open_project_diff","open_project_files","draft_project_review"],
                "html":"<button data-chaathans-action='draft_project_review'>Prepare review</button>",
            },
        },
    })
    assert "approval_id" in proposal, proposal
