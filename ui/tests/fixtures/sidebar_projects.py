"""Build sidebar approval drafts in the disposable browser workspace."""

from pathlib import Path
import sys

from chaathans import project_sidebar
from chaathans.native_extensions import record_proposal

sys.path.insert(0, "tests")
from test_core_api import client, post


directory = Path(sys.argv[1])
with client(directory / "state") as http:
    projects = []
    for relative in ("main/Juniper", "work/Juniper", "juniper-mcp", "juniper-python", "notes", "archive/notes"):
        folder = directory / relative
        folder.mkdir(parents=True)
        projects.append(post(http, "/projects", {"path": str(folder)}))
    pinned = projects[-2]
    http.patch(f"/api/projects/{pinned['id']}", json={"sidebar_pinned": True, "top_pinned": True}).raise_for_status()
    chat = post(http, "/chats", {"title": "Review research notes", "project_id": pinned["id"]})
    http.patch(f"/api/chats/{chat['id']}", json={"sidebar_pinned": True}).raise_for_status()
    request_chat = post(http, "/chats", {"title": "Organize my sidebar"})
    store = http.app.state.host.store
    _, revision = project_sidebar.inventory(store)
    for index in range(2):
        draft = record_proposal(store, {"id": f"sidebar-writer-{index}", "chat_id": request_chat["id"]}, {
            "tool": "customize_interface",
            "arguments": {"name": "Organize project sidebar", "kind": "project_sidebar", "scope": "global",
                          "config": {"revision": revision, "visible_project_ids": [p["id"] for p in projects[:4]]}},
        })
        assert "approval_id" in draft, draft
    draft = record_proposal(store, {"id": "layout-writer", "chat_id": request_chat["id"]}, {
        "tool": "customize_interface",
        "arguments": {"name": "Reorder and page chats", "kind": "settings", "scope": "global",
                      "config": {"sidebar_chats_first": True, "sidebar_chat_page_size": 5}},
    })
    assert "approval_id" in draft, draft
