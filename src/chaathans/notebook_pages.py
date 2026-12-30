"""Persistent Markdown pages owned by an approved interface extension."""

from typing import Literal
from uuid import uuid4

from pydantic import Field, StrictInt, ValidationError

from .models import Input, Short
from .store import Problem, now

MAX_PAGE_CHARS = 2_000_000
COLUMNS = "id, title, parent_id, revision, created_at, updated_at"


class PageRequest(Input):
    operation: Literal["list", "get", "create", "update", "append", "delete"]
    page_id: Short | None = None
    title: Short | None = None
    markdown: str | None = Field(default=None, max_length=MAX_PAGE_CHARS)
    parent_id: Short | None = None
    revision: StrictInt | None = Field(default=None, ge=1)


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS notebook_pages (
            id TEXT PRIMARY KEY, extension_id TEXT NOT NULL, parent_id TEXT, title TEXT NOT NULL,
            markdown TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS notebook_tree ON notebook_pages(extension_id, parent_id, created_at, id);
        CREATE TABLE IF NOT EXISTS notebook_deliveries (
            watch_id TEXT NOT NULL, occurrence TEXT NOT NULL, page_id TEXT NOT NULL, run_id TEXT NOT NULL,
            created_at TEXT NOT NULL, scheduled_at TEXT, PRIMARY KEY(watch_id, occurrence)
        );
        CREATE INDEX IF NOT EXISTS notebook_sources ON notebook_deliveries(page_id, created_at);
        CREATE INDEX IF NOT EXISTS notebook_schedule_targets
            ON objects(json_extract(data,'$.notebook_target.page_id')) WHERE kind='watch';
        DROP TRIGGER IF EXISTS cleanup_extension_pages;
        CREATE TRIGGER IF NOT EXISTS protect_extension_pages BEFORE DELETE ON objects
            WHEN old.kind='extension' AND EXISTS (SELECT 1 FROM notebook_pages WHERE extension_id=old.id)
            BEGIN SELECT RAISE(ABORT,'Remove this notebook from a version that supports its pages.'); END;
        CREATE TRIGGER IF NOT EXISTS cleanup_page_sources AFTER DELETE ON notebook_pages
            BEGIN DELETE FROM notebook_deliveries WHERE page_id=old.id; END;
    """)
    if "scheduled_at" not in {column[1] for column in db.execute("PRAGMA table_info(notebook_deliveries)")}:
        db.execute("ALTER TABLE notebook_deliveries ADD COLUMN scheduled_at TEXT")


def remove_extension(store, identifier):
    with store.transaction():
        store.get("extension", identifier)
        assigned = store.db.execute(
            """
            SELECT 1 FROM objects WHERE kind='watch' AND json_extract(data,'$.workspace_removed_at') IS NULL
            AND json_extract(data,'$.notebook_target.extension_id')=? LIMIT 1
        """,
            (identifier,),
        ).fetchone()
        if assigned:
            raise Problem(409, "Choose another result page for the schedule before removing this notebook.")
        # Explicit removal in a page-aware client is the only operation that discards these pages.
        store.db.execute("DELETE FROM notebook_pages WHERE extension_id=?", (identifier,))
        store.remove("extension", identifier)


def book(store, identifier):
    row = store.get("extension", identifier)
    cfg = row.get("config") or {}
    if (
        row["kind"] != "view"
        or not row["enabled"]
        or cfg.get("layout") != "document"
        or cfg.get("pages") is not True
    ):
        raise Problem(404, "Open an enabled notebook with page access.")
    return row


def lookup(store, extension_id, page_id, *, body=True):
    cursor = store.db.execute(
        f"SELECT {COLUMNS}"
        + (", markdown" if body else "")
        + " FROM notebook_pages WHERE extension_id=? AND id=?",
        (extension_id, page_id),
    )
    row = cursor.fetchone()
    if row is None:
        raise Problem(404, "This page was not found in this notebook.")
    return dict(zip([column[0] for column in cursor.description], row))


def read(store, extension_id, page_id):
    page = lookup(store, extension_id, page_id)
    sources = store.db.execute(
        "SELECT watch_id, run_id, coalesce(scheduled_at, occurrence), created_at "
        "FROM notebook_deliveries WHERE page_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 100",
        (page_id,),
    )
    page["sources"] = [dict(zip(("watch_id", "run_id", "occurrence", "created_at"), row)) for row in sources]
    return page


def visible(store, project_id):
    rows = store.db.execute(
        """
        SELECT id, json_extract(data,'$.name'), json_extract(data,'$.project_id')
        FROM objects WHERE kind='extension' AND json_extract(data,'$.kind')='view'
          AND json_extract(data,'$.enabled') AND json_extract(data,'$.config.layout')='document'
          AND json_extract(data,'$.config.pages') AND json_extract(data,'$.workspace_removed_at') IS NULL
          AND (json_extract(data,'$.project_id') IS NULL OR json_extract(data,'$.project_id') IS ?)
        ORDER BY seq
    """,
        (project_id,),
    )
    return [{"id": identifier, "name": name, "project_id": project} for identifier, name, project in rows]


def check_parent(store, extension_id, parent_id, page_id=None):
    if parent_id is None:
        return
    lookup(store, extension_id, parent_id, body=False)
    if (
        page_id
        and store.db.execute(
            """
        WITH RECURSIVE ancestors(id,parent_id) AS (
            SELECT id,parent_id FROM notebook_pages WHERE extension_id=? AND id=?
            UNION SELECT p.id,p.parent_id FROM notebook_pages p JOIN ancestors a ON p.id=a.parent_id
        ) SELECT 1 FROM ancestors WHERE id=?
    """,
            (extension_id, parent_id, page_id),
        ).fetchone()
    ):
        raise Problem(409, "A page cannot be moved inside itself or one of its children.")


def update_body(store, page, **changes):
    if len(changes.get("markdown", "")) > MAX_PAGE_CHARS:
        raise Problem(413, "This page is full. Use another page for new results.")
    changed = {key: value for key, value in changes.items() if page[key] != value}
    if changed:
        # Keys come only from the explicit title, markdown and parent_id fields below.
        assignments = ", ".join(f"{key}=?" for key in changed)
        store.db.execute(
            f"UPDATE notebook_pages SET {assignments}, revision=revision+1, updated_at=? WHERE id=?",
            (*changed.values(), now(), page["id"]),
        )


def list_pages(store, extension_id, offset=0, limit=None):
    stmt = f"SELECT {COLUMNS} FROM notebook_pages WHERE extension_id=? ORDER BY created_at,id"
    params = [extension_id]
    if limit is not None:
        stmt += " LIMIT ? OFFSET ?"
        params += [limit + 1, offset]
    cursor = store.db.execute(stmt, params)
    keys = [column[0] for column in cursor.description]
    pages = [dict(zip(keys, row)) for row in cursor]
    if limit is not None and len(pages) > limit:
        return {"pages": pages[:limit], "next_offset": offset + limit}
    return {"pages": pages}


def page_action(store, extension_id, request):
    """The caller holds a store transaction during validation and all mutations."""
    book(store, extension_id)
    operation = request.operation
    fields = request.model_dump(exclude_unset=True, exclude={"operation"})
    allowed = {
        "list": set(),
        "get": {"page_id"},
        "create": {"title", "markdown", "parent_id"},
        "update": {"page_id", "revision", "title", "markdown", "parent_id"},
        "append": {"page_id", "markdown"},
        "delete": {"page_id", "revision"},
    }
    if fields.keys() - allowed[operation]:
        raise Problem(422, "Choose fields supported by this page operation.")
    if operation == "list":
        return list_pages(store, extension_id)
    if operation == "create":
        if not request.title or ("markdown" in fields and request.markdown is None):
            raise Problem(422, "Enter a page title and Markdown text.")
        check_parent(store, extension_id, request.parent_id)
        page_id, stamp = uuid4().hex, now()
        store.db.execute(
            "INSERT INTO notebook_pages(id,extension_id,parent_id,title,markdown,revision,created_at,updated_at) "
            "VALUES(?,?,?,?,?,1,?,?)",
            (page_id, extension_id, request.parent_id, request.title, request.markdown or "", stamp, stamp),
        )
        return {"page": read(store, extension_id, page_id)}
    if not request.page_id:
        raise Problem(422, "Choose a page by its ID.")
    if operation == "get":
        return {"page": read(store, extension_id, request.page_id)}
    page = lookup(store, extension_id, request.page_id)
    if operation in ("delete", "update"):
        if request.revision is None:
            raise Problem(422, "Include the page revision you read.")
        if request.revision != page["revision"]:
            raise Problem(409, "This page changed. Reload it and review your edits before saving.")
    if operation == "delete":
        if store.db.execute(
            "SELECT 1 FROM notebook_pages WHERE parent_id=? LIMIT 1", (page["id"],)
        ).fetchone():
            raise Problem(409, "Move or remove this page’s children first.")
        assigned = store.db.execute(
            """
            SELECT 1 FROM objects WHERE kind='watch' AND json_extract(data,'$.workspace_removed_at') IS NULL
            AND json_extract(data,'$.notebook_target.page_id')=? LIMIT 1
        """,
            (page["id"],),
        ).fetchone()
        if assigned:
            raise Problem(409, "Choose another result page for the schedule before deleting this page.")
        store.db.execute("DELETE FROM notebook_pages WHERE id=?", (page["id"],))
        return {"deleted": True}
    if operation == "append":
        if not request.markdown or not request.markdown.strip():
            raise Problem(422, "Enter Markdown to append.")
        update_body(store, page, markdown=join_markdown(page["markdown"], request.markdown))
    elif operation == "update":
        changes = {key: fields[key] for key in ("title", "markdown", "parent_id") if key in fields}
        if not changes or any(v is None for key, v in changes.items() if key != "parent_id"):
            raise Problem(422, "Supply a new title, Markdown text, or parent page.")
        if "parent_id" in changes:
            check_parent(store, extension_id, request.parent_id, page["id"])
        update_body(store, page, **changes)
    return {"page": read(store, extension_id, page["id"])}


def join_markdown(existing, addition):
    if not existing:
        return addition
    separator = "" if existing.endswith("\n\n") else "\n" if existing.endswith("\n") else "\n\n"
    return existing + separator + addition


def target_label(store, target, project_id):
    owner = book(store, target["extension_id"])
    if owner.get("project_id") not in (None, project_id):
        raise Problem(404, "Choose a notebook in this project or a workspace notebook.")
    page = lookup(store, owner["id"], target["page_id"], body=False)
    return owner["name"] + " / " + page["title"]


def scheduled_destination(store, run):
    """Revocation, including retargeting after a run started, takes effect immediately."""
    target = run.get("notebook_target")
    if not target:
        raise Problem(403, "This schedule has no notebook destination.")
    watch = store.get("watch", run["watch_id"])
    if (
        watch.get("kind") != "schedule"
        or watch.get("notebook_target") != target
        or watch.get("project_id") != run.get("project_id")
    ):
        raise Problem(409, "The schedule destination changed. The result is available in the run.")
    if not watch.get("enabled"):
        raise Problem(409, "The schedule was paused. The result is available in the run.")
    target_label(store, target, run.get("project_id"))
    return target, watch


def deliver(store, run, *, superseded=False):
    """Store the result and its receipt in the same transaction as a successful run."""
    if not run.get("notebook_target"):
        return
    if run.get("notebook_entry_preserved"):
        store.event(run["id"], {"type": "notice", "text": "Retry saved in chat. The notebook entry is unchanged."})
        return
    try:
        if superseded:
            raise Problem(409, "The schedule changed before this retry finished. The result is available in the run.")
        sensor = store.get("run", run["source_run_id"])
        if sensor.get("watch_id") != run.get("watch_id") or sensor.get("project_id") != run.get("project_id"):
            raise Problem(409, "The source run does not match this schedule.")
        occurrence = sensor.get("revision") or sensor["id"]
        # A manual check can start at the same instant as a cron slot, or as another manual check.
        # Retries reuse the original sensor. Automatic catch-up deduplicates on the scheduled slot.
        delivery_key = sensor["id"] if sensor.get("manual_trigger") else occurrence
        if store.db.execute(
            "SELECT 1 FROM notebook_deliveries WHERE watch_id=? AND occurrence=?",
            (sensor["watch_id"], delivery_key),
        ).fetchone():
            return
        target, watch = scheduled_destination(store, run)
        if run.get("notebook_result") is not None:
            result = run["notebook_result"]
        elif run.get("final_message_id"):
            result = store.get("message", run["final_message_id"])["content"]
        else:
            result = run.get("summary", "")
        if not result.strip():
            raise Problem(409, "This run has no written result to save.")
        page = lookup(store, target["extension_id"], target["page_id"])
        stamp = now()
        # Earlier occurrences stored the watch name in the timestamped run title.
        historical_name = sensor.get("watch_name") or sensor.get("title", "").rpartition(" · ")[0] or watch["name"]
        heading = "### " + " ".join(historical_name.splitlines()) + " · " + occurrence
        update_body(store, page, markdown=join_markdown(page["markdown"], heading + "\n\n" + result))
        store.db.execute(
            "INSERT INTO notebook_deliveries(watch_id,occurrence,page_id,run_id,created_at,scheduled_at) VALUES(?,?,?,?,?,?)",
            (watch["id"], delivery_key, page["id"], run["id"], stamp, occurrence),
        )
    except Problem as exc:
        store.update(
            "run",
            run["id"],
            notebook_delivery={"status": "skipped", "reason": str(exc), **run["notebook_target"]},
        )
        store.event(run["id"], {"type": "notice", "text": f"Notebook delivery skipped. {exc}"})
        return
    store.update("run", run["id"], notebook_delivery={"status": "saved", "occurrence": occurrence, **target})
    store.event(
        run["id"],
        {
            "type": "notice",
            "text": "Saved the scheduled result to " + page["title"] + ".",
            "page_id": page["id"],
            "extension_id": target["extension_id"],
        },
    )


def agent_action(store, run, arguments):
    try:
        if run.get("review_of") or run.get("origin") not in ("user", "goal", "watch"):
            raise Problem(403, "Notebook access is unavailable for this run.")
        args = dict(arguments)
        op = args.get("operation")
        with store.transaction():
            if run.get("source_run_id") or run.get("origin") == "watch":
                target, _ = scheduled_destination(store, run)
                if op == "notebooks":
                    owner = book(store, target["extension_id"])
                    return {
                        "notebooks": [
                            {"id": owner["id"], "name": owner["name"], "page_id": target["page_id"]}
                        ]
                    }
                if args.pop("extension_id", None) != target["extension_id"]:
                    raise Problem(403, "Use this schedule’s selected result page.")
                if op == "list":
                    return {"pages": [lookup(store, target["extension_id"], target["page_id"], body=False)]}
                if args.get("page_id") != target["page_id"] or op not in ("append", "get"):
                    raise Problem(403, "This schedule can read and append to its selected result page.")
                if op == "append":
                    if run.get("notebook_entry_preserved"):
                        raise Problem(409, "This attempt already has a notebook entry. Return the result in chat.")
                    content = PageRequest.model_validate(args).markdown
                    if not content or not content.strip():
                        raise Problem(422, "Enter the Markdown result to save.")
                    current = store.get("run", run["id"]).get("notebook_result") or ""
                    combined = join_markdown(current, content)
                    if len(combined) > MAX_PAGE_CHARS:
                        raise Problem(413, "This result is too long for a notebook page.")
                    store.update("run", run["id"], notebook_result=combined)
                    return {
                        "staged": True,
                        "page_id": target["page_id"],
                        "message": "This result will be appended once when the run succeeds.",
                    }
                identifier = target["extension_id"]
            else:
                if op == "notebooks":
                    return {"notebooks": visible(store, run.get("project_id"))}
                identifier = args.pop("extension_id", None)
                owner = book(store, identifier)
                if owner.get("project_id") not in (None, run.get("project_id")):
                    raise Problem(404, "This notebook is outside the current project.")
                if op == "delete":
                    raise Problem(403, "Delete pages in the notebook.")
            offset = args.pop("offset", 0)
            if (
                type(offset) is not int
                or not 0 <= offset <= 2**63 - 1
                or (offset and op not in ("get", "list"))
            ):
                raise Problem(422, "Choose a non-negative offset when reading or listing pages.")
            if op == "list":
                return list_pages(store, identifier, offset=offset, limit=50)
            result = page_action(store, identifier, PageRequest.model_validate(args))
            if "page" in result:
                page = result["page"]
                length = len(page["markdown"])
                page["markdown"] = page["markdown"][offset : offset + 16000]
                page["markdown_length"] = length
                if offset + 16000 < length:
                    page["next_offset"] = offset + 16000
            return result
    except (Problem, ValidationError) as exc:
        return {
            "error": str(exc)
            if isinstance(exc, Problem)
            else "Invalid notebook arguments. Check the tool schema."
        }


def register(app, db):
    @app.post("/api/extensions/{identifier}/pages")
    async def pages(identifier: str, request: PageRequest):
        store = db()
        with store.transaction():
            return page_action(store, identifier, request)
