"""Project visibility for the sidebar. Project membership and activity are independent."""

import hashlib
import json

from .github_source import REPOSITORY
from .store import Problem


def inventory(store):
    # Use stored slugs so listing projects never opens a checkout or runs Git.
    # Older workspaces can still have a role-watch receipt from before remotes were saved.
    repositories = {}
    for project, repository in store.db.execute("""
        SELECT json_extract(data,'$.project_id'),json_extract(data,'$.checkout_repository')
        FROM objects WHERE kind='watch' AND json_extract(data,'$.follows_project_role')=1
        AND NOT coalesce(json_extract(data,'$.role_retired'),0)
        AND json_extract(data,'$.workspace_removed_at') IS NULL ORDER BY seq
    """):
        if isinstance(repository, str) and REPOSITORY.fullmatch(repository):
            repositories[project] = repository
    rows = []
    for project in store.items("project"):
        row = {"id": project["id"], "name": project["name"], "folder": project.get("path") or "",
               "visible": not project.get("sidebar_hidden")}
        remotes = project.get("github_remotes")
        if isinstance(remotes, dict):
            slugs = {k: v for k, v in remotes.items() if isinstance(v, str) and REPOSITORY.fullmatch(v)}
            if repo := slugs.get("origin") or slugs.get("upstream"):
                row["repository"] = repo
            if slugs.get("upstream") and slugs["upstream"] != row.get("repository"):
                row["upstream"] = slugs["upstream"]
        elif project["id"] in repositories:
            row["repository"] = repositories[project["id"]]
        rows.append(row)
    revision = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
    return rows, revision


def require_interactive(run):
    if run.get("origin", "user") != "user" or run.get("review_of") or run.get("helper_of") or run.get("source_run_id"):
        raise Problem(422, "Organize the project sidebar from an interactive chat.")


def describe(store, run, args):
    require_interactive(run)
    projects, revision = inventory(store)
    offset = args.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= len(projects):
        raise Problem(422, "Choose an offset from the project list.")
    if args.get("revision") is not None and args["revision"] != revision:
        raise Problem(409, "The project list changed. Read it again from the first page.")
    page = projects[offset:offset + 80]
    end = offset + len(page)
    return {"projects": page, "total": len(projects), "revision": revision,
            "next_offset": end if end < len(projects) else None}


def proposal(store, run, config, scope):
    require_interactive(run)
    if scope != "global" or not isinstance(config, dict) or config.keys() not in (
        {"revision", "visible_project_ids"}, {"revision", "show_all"},
    ):
        raise Problem(422, "Supply the inventory revision and either visible_project_ids or show_all in global scope.")
    rows, revision = inventory(store)
    if config["revision"] != revision:
        raise Problem(409, "The project sidebar changed. Read the inventory and prepare a fresh preview.")
    if "show_all" in config and config["show_all"] is not True:
        raise Problem(422, "Set show_all to true to restore all projects to the sidebar.")
    ids = [row["id"] for row in rows] if config.get("show_all") else config["visible_project_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise Problem(422, "Choose project IDs from the inventory.")
    selected = set(ids)
    if len(selected) != len(ids) or selected - {row["id"] for row in rows}:
        raise Problem(422, "Choose each visible project once, using its exact inventory ID.")
    visible = [row for row in rows if row["id"] in selected]
    hidden = [row for row in rows if row["id"] not in selected]
    return ("Organize project sidebar",
            f"Show {len(visible)} and hide {len(hidden)} in the sidebar. You can show hidden projects again.",
            {"kind": "project_sidebar", "scope": "global", "visible": visible, "hidden": hidden, "based_on": revision})


def apply(store, value):
    _, revision = inventory(store)
    if revision != value["based_on"]:
        raise Problem(409, "The project sidebar changed after this preview. Ask for a new preview.")
    for visible, rows in ((True, value["visible"]), (False, value["hidden"])):
        for row in rows:
            if row["visible"] != visible:
                store.update("project", row["id"], sidebar_hidden=not visible)
