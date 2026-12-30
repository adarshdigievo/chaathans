"""Stable project conversations for owner visits and automatic watch reports."""

from .store import Problem


def latest_run(store, watch):
    if identifier := watch.get("last_run_id"):
        try:
            run = store.get("run", identifier)
        except Problem as exc:
            if exc.status != 404:
                raise
        else:
            if run.get("project_id", watch["project_id"]) == watch["project_id"] and run.get("watch_id") == watch["id"]:
                return run
    return None


def result_chat(store, watch):
    if watch.get("chat_id"):
        chat = store.get("chat", watch["chat_id"])
        if chat.get("archived") or chat.get("project_id") != watch.get("project_id"):
            raise Problem(409, "Restore the schedule's chat in its owning workspace first.")
        return chat
    identifier = watch.get("watch_chat_id") or watch.get("schedule_chat_id")
    if not identifier:
        identifier = (latest_run(store, watch) or {}).get("chat_id")
    if identifier:
        try:
            chat = store.get("chat", identifier)
        except Problem as exc:
            if exc.status != 404:
                raise
        else:
            if chat.get("origin") == "watch" and not chat.get("archived") and chat.get("project_id") == watch["project_id"]:
                return chat
    return None


def latest_assessment(store, watch):
    source = latest_run(store, watch)
    if not source or not source.get("chat_id"):
        return None
    row = store.db.execute("""
        SELECT id FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?
          AND json_extract(data,'$.source_run_id')=? AND json_extract(data,'$.review_of') IS NULL
          AND (json_extract(data,'$.proactive_outdated') IS NULL
               OR (json_extract(data,'$.revision_of') IS NULL AND json_extract(data,'$.owner_retried') IS NOT 1))
          ORDER BY seq DESC LIMIT 1
    """, (source["chat_id"], source["id"])).fetchone()
    return store.get("run", row[0]) if row else None


def ensure(store, watch):
    """Call inside the transaction that opens a conversation or records a result."""
    current = store.get("watch", watch["id"])
    chat = result_chat(store, current)
    if chat is None:
        chat = store.add("chat", project_id=current["project_id"], title=current["name"], origin="watch",
                         author="Chaathans", archived=False, provider=None, model=None, effort=None)
    if current.get("watch_chat_id") != chat["id"]:
        fields = {"watch_chat_id": chat["id"]}
        if current.get("kind") == "schedule":
            fields["schedule_chat_id"] = chat["id"]
        store.update("watch", current["id"], **fields)
    return chat


def new_report(store, watch, title):
    """Give each event a conversation, reusing an empty chat the owner already opened."""
    chat = result_chat(store, store.get("watch", watch["id"]))
    fields = {"title": title, "watch_kind": watch["kind"], "watch_id": watch["id"]}
    if chat and not store.db.execute("""
        SELECT 1 FROM objects WHERE kind IN ('run','message') AND json_extract(data,'$.chat_id')=? LIMIT 1
    """, (chat["id"],)).fetchone():
        return store.update("chat", chat["id"], **fields)
    chat = store.add("chat", project_id=watch["project_id"], origin="watch", author="Chaathans",
                     archived=False, provider=None, model=None, effort=None, **fields)
    store.update("watch", watch["id"], watch_chat_id=chat["id"])
    return chat


def open_chat(store, identifier):
    with store.transaction():
        watch = store.get("watch", identifier)
        if watch.get("project_id"):
            store.get("project", watch["project_id"])
        chat = ensure(store, watch)
        run = latest_run(store, watch)
        if run and watch.get("chat_id"):
            run = latest_assessment(store, watch) or run
        return {"chat": chat, "run_id": run["id"] if run and run["chat_id"] == chat["id"] else None}
