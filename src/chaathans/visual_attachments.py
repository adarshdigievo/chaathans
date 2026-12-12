"""Reviewed, chat-owned raster attachments and durable local follow-up reminders."""

import hashlib
import json
from datetime import datetime, timezone

from fastapi import Request, Response
from pydantic import BaseModel, Field

from .browser_evidence import MAX_BYTES, image_references, image_type, resolve_images
from .store import Problem, now


class Reminder(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=14000)
    due_at: datetime


def writable(store, chat_id):
    if store.get("chat", chat_id).get("archived"):
        raise Problem(409, "Restore this chat before adding a follow-up.")


def reminder_notice(row):
    return {k: row[k] for k in ("id", "chat_id", "title", "due_at")}


def notices(store):
    return [reminder_notice(row)
            for row in store.items("visual_reminder", status="due")]


def deliver_due(store, stamp):
    due = store.db.execute(
        """SELECT data FROM objects WHERE kind='visual_reminder'
           AND json_extract(data,'$.status')='scheduled' AND json_extract(data,'$.due_at')<=?
           ORDER BY json_extract(data,'$.due_at') LIMIT 32""", (stamp,)
    ).fetchall()
    for (data,) in due:
        item = json.loads(data)
        with store.transaction():
            store.add("message", role="system", chat_id=item["chat_id"], run_id=None,
                      content=f"Follow-up · {item['title']}\n{item['content']}", reminder_id=item["id"],
                      image_refs=image_references(item["content"]))
            store.update("visual_reminder", item["id"], status="due")
            store.update("chat", item["chat_id"])


def retained(store, chat_id, digest):
    marker = f"[Chaathans image: chat-{chat_id}/{digest}]"
    return store.db.execute(
        """SELECT 1 FROM objects WHERE kind IN ('message','visual_reminder')
           AND json_extract(data,'$.chat_id')=? AND instr(json_extract(data,'$.content'),?)>0 LIMIT 1""",
        (chat_id, marker),
    ).fetchone()


def register(app, db):
    @app.post("/api/chats/{chat_id}/attachments")
    async def attach(chat_id: str, request: Request):
        store = db()
        writable(store, chat_id)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_BYTES:
                raise Problem(413, "Choose an image under 3 MiB.")
            data.extend(chunk)
        mime = image_type(data)
        if not mime or mime != request.headers.get("content-type"):
            raise Problem(415, "Choose a bounded PNG, JPEG or WebP image.")
        digest = hashlib.sha256(data).hexdigest()
        with store.transaction():
            writable(store, chat_id)
            store.db.execute("DELETE FROM released_chat_images WHERE chat_id=? AND digest=?", (chat_id, digest))
            created = store.db.execute("SELECT 1 FROM chat_images WHERE chat_id=? AND digest=?", (chat_id, digest)).fetchone() is None
            if created:
                count = store.db.execute("SELECT count(*) FROM chat_images WHERE chat_id=?", (chat_id,)).fetchone()[0]
                used = store.db.execute("SELECT coalesce(sum(length(data)),0) FROM chat_images").fetchone()[0]
                if count >= 64 or used + len(data) > 384 * 1024 * 1024:
                    raise Problem(409, "The workspace attachment limit has been reached. Remove an unused attachment.")
                store.db.execute("INSERT INTO chat_images VALUES(?,?,?,?)", (chat_id, digest, mime, data))
        return {"digest": digest, "marker": f"[Chaathans image: chat-{chat_id}/{digest}]", "created": created}

    @app.get("/api/chats/{chat_id}/attachments/{digest}")
    async def image(chat_id: str, digest: str):
        row = db().db.execute("SELECT mime,data FROM chat_images WHERE chat_id=? AND digest=?", (chat_id, digest)).fetchone()
        if not row:
            raise Problem(404, "Attachment was not found in this chat.")
        return Response(row[1], media_type=row[0])

    @app.delete("/api/chats/{chat_id}/attachments/{digest}")
    async def remove(chat_id: str, digest: str):
        store = db()
        with store.transaction():
            used = retained(store, chat_id, digest)
            if used:
                store.db.execute("INSERT OR IGNORE INTO released_chat_images VALUES(?,?)", (chat_id, digest))
            else:
                store.db.execute("DELETE FROM chat_images WHERE chat_id=? AND digest=?", (chat_id, digest))
        if used:
            raise Problem(409, "This attachment is retained by a message or reminder.")
        return Response(status_code=204)

    @app.post("/api/chats/{chat_id}/reminders")
    async def schedule(chat_id: str, body: Reminder):
        store = db()
        writable(store, chat_id)
        if body.due_at.utcoffset() is None:
            raise Problem(422, "Choose a date and time with a time zone.")
        due_at = body.due_at.astimezone(timezone.utc).isoformat(timespec="milliseconds")
        if due_at <= now() or not body.title.strip() or not body.content.strip():
            raise Problem(422, "Enter a follow-up and choose a future time.")
        resolve_images(store, chat_id, image_references(body.content))
        if len(store.items("visual_reminder", chat_id=chat_id, status="scheduled")) >= 32:
            raise Problem(409, "This chat already has 32 scheduled follow-ups.")
        return store.add("visual_reminder", chat_id=chat_id, status="scheduled", title=body.title.strip(),
                         content=body.content.strip(), due_at=due_at)

    @app.delete("/api/chats/{chat_id}/reminders/{identifier}")
    async def dismiss(chat_id: str, identifier: str):
        store = db()
        item = store.get("visual_reminder", identifier)
        if item["chat_id"] != chat_id:
            raise Problem(404, "Reminder was not found in this chat.")
        with store.transaction():
            store.remove("visual_reminder", identifier)
            for owner, digest in image_references(item["content"]):
                if owner != "chat-" + chat_id:
                    continue
                released = store.db.execute("SELECT 1 FROM released_chat_images WHERE chat_id=? AND digest=?",
                                            (chat_id, digest)).fetchone()
                if released and not retained(store, chat_id, digest):
                    store.db.execute("DELETE FROM chat_images WHERE chat_id=? AND digest=?", (chat_id, digest))
        return Response(status_code=204)
