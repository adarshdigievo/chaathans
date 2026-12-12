"""A finished private experiment containing two independent file changes and one memory proposal."""
from pathlib import Path
import sys

from chaathans import drafts, experiment_results

sys.path.insert(0, "tests")
from test_core_api import client, post

directory = Path(sys.argv[1])
folder = directory / "Mail parser"
folder.mkdir()
with client(directory / "state") as http:
    http.patch("/api/preferences", json={"initiative":"no"}).raise_for_status()
    project = post(http, "/projects", {"path":str(folder)})
    chat = post(http, "/chats", {"project_id":project["id"], "title":"Try stricter parsing"})
    store = http.app.state.host.store
    run = store.add("run", title=chat["title"], origin="watch", provider="test", experiment=True, status="completed",
                    chat_id=chat["id"], project_id=project["id"], summary="Updated the parser and tests.", evidence=[])
    store.update("chat", chat["id"], origin="watch", watch_kind="initiative", experiment_run_id=run["id"])
    for path in ("parse.py", "test_parse.py"):
        drafts.create_draft(store, run, {"path":path,"base_sha256":None,"content":"candidate\n"})
    store.add("approval", kind="workspace_change", run_id=run["id"], chat_id=chat["id"], project_id=project["id"],
              status="pending", title="Remember test command", tool="propose_rule", value={"content":"Use pytest."})
    experiment_results.finish(store, run)
