from chaathans.project_role_repair import repair_imported_roles
from chaathans.store import Store
from test_core_api import client, post


def test_role_default_explicit_choice_and_reopening(tmp_path):
    one, two, three = (tmp_path / name for name in ("one", "two", "three"))
    for folder in (one, two, three):
        folder.mkdir()
    with client(tmp_path / "data") as http:
        opened = post(http, "/projects", {"path":str(one)})
        batch = post(http, "/projects/open-folders", {"paths":[str(two)]})["projects"][0]
        managed = post(http, "/projects/open-folders", {"paths":[str(three)], "role":"Maintainer"})["projects"][0]
        assert all((p["role"], p["role_source"]) == ("Contributor", "default") for p in (opened, batch))
        assert (managed["role"], managed["role_source"]) == ("Maintainer", "explicit")
        endpoint = "/api/projects/" + opened["id"]
        http.patch(endpoint, json={"role":"Contributor"}).raise_for_status()
        http.delete(endpoint).raise_for_status()
        restored = post(http, "/projects", {"path":str(one), "role":"Maintainer"})
        assert (restored["role"], restored["role_source"]) == ("Contributor", "explicit")
    with client(tmp_path / "data") as http:
        assert http.get(endpoint).json()["role_source"] == "explicit"
        assert http.get("/api/projects/" + managed["id"]).json()["role"] == "Maintainer"


def test_legacy_import_repair_requires_an_untouched_folder_and_matching_import(tmp_path):
    store = Store(tmp_path / "data")
    tick = "2026-11-20T10:00:00.001+00:00"
    following = "2026-11-20T10:00:00.002+00:00"
    later = "2026-11-20T10:01:00.000+00:00"
    def project(path, *, explicit=False, **fields):
        proj = store.add("project", path=str(path), name=path.name, mode="open", is_git=True,
                         created_at=tick, role="Maintainer", **fields)
        if not explicit:
            store.db.execute("UPDATE objects SET data=json_remove(data,'$.role_source') WHERE id=?", (proj["id"],))
        return proj

    def native(target, cwd, imported=following, **fields):
        return store.add("chat", project_id=target["id"], native_import={
            "provider":"codex", "session_id":str(cwd), "cwd":str(cwd), "imported_at":imported, **fields})

    try:
        default = project(tmp_path / "auto")
        native(default, default["path"])
        rows = []
        for name, source, properties in [
            ("chosen", {}, {"explicit":True}), ("manual-destination", {"destination":"project"}, {}),
            ("scoped", {"scope_project_id":"adapter-project"}, {}), ("later-import", {"imported":later}, {}),
            ("edited", {}, {"updated_at":later}), ("pinned", {}, {"sidebar_pinned":True}),
            ("different-folder", {}, {}), ("unrelated-next-object", {}, {}),
        ]:
            row = project(tmp_path / name, **properties)
            rows.append(row)
            if name == "unrelated-next-object":
                store.add("chat", project_id=None)
            cwd = tmp_path / ("another-folder" if name == "different-folder" else name)
            native(row, cwd, **source)

        worktree = tmp_path / "copilot-worktrees" / "main" / "branch"
        alias = project(worktree)
        store.db.execute("UPDATE objects SET data=json_set(data,'$.workspace_removed_at',?) WHERE id=?", (tick, alias["id"]))
        owner_id = "legacy-main-checkout"
        old = native({"id":owner_id}, worktree)
        owner = project(tmp_path / "main", identifier=owner_id)
        unrelated = project(tmp_path / "somewhere" / "main")
        rows.append(unrelated)
        chat = store.get("chat", old["id"])
        repair_imported_roles(store)
        assert all(store.get("project", p["id"])["role"] == "Maintainer" for p in rows)
        for p in (default, owner):
            after = store.get("project", p["id"])
            assert (after["role"], after["role_source"], after["updated_at"]) == ("Contributor", "default", tick)
        assert store.get("chat", old["id"]) == chat
        store.update("project", default["id"], role="Maintainer")
        repair_imported_roles(store)
        assert store.get("project", default["id"])["role_source"] == "explicit"
        assert store.get("project", default["id"])["role"] == "Maintainer"
    finally:
        store.close()
