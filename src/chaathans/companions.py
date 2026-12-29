"""Paired companion devices: one-time pairing, owner-set grants and a redacted read surface.

A companion is another browser or phone that reaches this host through its
existing loopback listener, normally over SSH local port forwarding. It never
holds the owner's launch token or cookie. Its own cookie is scoped to
``/companion/api``, so the owner endpoints under ``/api`` never receive it and
the owner middleware keeps rejecting it there.

Every device starts read-only. The owner separately allows steering a running
turn and deciding file, Git and GitHub drafts. The device surface is purpose
built: it has no filesystem browser, settings, provider inventory, memories,
extensions or project paths.
"""

import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, StringConstraints

from . import __version__, chat_lifecycle
from .host import BUSY
from .models import Content, Input, Short
from . import role_watches
from .native_date_repair import mark_unknown_message_time
from .store import Problem, now

PAIRING_SECONDS = 300
PAIRING_ATTEMPTS = 5
DEVICE_LIMIT = 20
COOKIE_SECONDS = 180 * 86400
SEEN_INTERVAL = 60
PREFIX = "/companion/api"
# Crockford base32 avoids I, L, O and U so a code can be read aloud and typed.
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 12
EVIDENCE_LIMIT = 20000
EVENT_TEXT_LIMIT = 4000
MESSAGE_LIMIT = 300
EVENT_FIELDS = ("type", "text", "title", "status", "kind", "at")
# Devices may decide reviewed drafts only. Settings, rules, views and watches stay on the host.
DRAFT_KINDS = {"file_edit", "release_report"}
DRAFT_TOOLS = {"draft_git_action", "draft_github_reply"}

clock = time.time

DeviceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Scope = list[Short] | None


class PairingCreate(Input):
    projects: Scope = Field(default=None, max_length=200)


class DeviceEdit(Input):
    name: DeviceName | None = None
    steer: bool | None = None
    approve: bool | None = None
    projects: Scope = Field(default=None, max_length=200)


class PairRequest(Input):
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    name: DeviceName


class SteerRequest(Input):
    content: Content


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def normalize(code):
    return re.sub(r"[\s-]", "", code.upper()).translate(str.maketrans("OIL", "011"))


def new_code():
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    return "-".join(raw[i : i + 4] for i in range(0, CODE_LENGTH, 4))


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds")


def check_scope(store, projects):
    if projects is None:
        return None
    if not projects:
        raise Problem(422, "Choose at least one project or allow every project.")
    known = {p["id"] for p in store.items("project")}
    if any(p not in known for p in projects):
        raise Problem(422, "Choose projects that are open on this host.")
    return list(dict.fromkeys(projects))


def visible(device, project_id):
    """A device without a project list sees the whole workspace, including standalone chats."""
    scope = device.get("projects")
    return scope is None or (project_id is not None and project_id in scope)


def approval_visible(device, approval):
    # A sidebar preview lists checkouts across the workspace, even when its chat belongs to one project.
    change = approval.get("value")
    if isinstance(change, dict) and change.get("kind") == "project_sidebar":
        return visible(device, None)
    return visible(device, approval.get("project_id"))


def decidable(approval):
    kind = approval.get("kind")
    return kind in DRAFT_KINDS or (kind == "workspace_change" and approval.get("tool") in DRAFT_TOOLS)


def public_device(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "grants": {"read": True, "steer": bool(row.get("steer")), "approve": bool(row.get("approve"))},
        "projects": row.get("projects"),
        "created_at": row["created_at"],
        "last_seen_at": row.get("last_seen_at"),
        "last_action_at": row.get("last_action_at"),
    }


def settle(store, row):
    if row["status"] == "pending" and clock() >= row["expires"]:
        return store.update("companion_pairing", row["id"], status="expired", code_hash=None)
    return row


def pairing_view(store, row):
    row = settle(store, row)
    device = None
    if row.get("device_id"):
        try:
            device = public_device(store.get("companion", row["device_id"]))
        except Problem:
            device = None
    return {
        "id": row["id"],
        "status": row["status"],
        "expires_at": row["expires_at"],
        "expires_in": max(0, int(row["expires"] - clock())) if row["status"] == "pending" else 0,
        "projects": row.get("projects"),
        "device": device,
    }


def create_pairing(store, projects):
    projects = check_scope(store, projects)
    if len(store.items("companion")) >= DEVICE_LIMIT:
        raise Problem(409, f"Revoke a device before pairing another. The limit is {DEVICE_LIMIT}.")
    code = new_code()
    expires = clock() + PAIRING_SECONDS
    with store.transaction():
        # One live code at a time. Older codes stop working as soon as a new one exists.
        for old in store.items("companion_pairing"):
            store.remove("companion_pairing", old["id"])
        row = store.add(
            "companion_pairing",
            status="pending",
            code_hash=digest(normalize(code)),
            expires=expires,
            expires_at=stamp(expires),
            attempts=0,
            projects=projects,
            device_id=None,
        )
    return {**pairing_view(store, row), "code": code}


def cancel_pairing(store, identifier):
    row = settle(store, store.get("companion_pairing", identifier))
    if row["status"] == "pending":
        row = store.update("companion_pairing", identifier, status="cancelled", code_hash=None)
    return pairing_view(store, row)


def consume(store, code, name, previous=None):
    """Exchange a live one-time code for a new read-only device and its long-lived secret."""
    live = [
        row
        for row in (settle(store, r) for r in store.items("companion_pairing", status="pending"))
        if row["status"] == "pending"
    ]
    if not live:
        raise Problem(410, "This pairing code expired or was already used. Ask the owner for a new code.")
    row = live[-1]
    if not secrets.compare_digest(digest(normalize(code)), row["code_hash"]):
        attempts = row.get("attempts", 0) + 1
        if attempts >= PAIRING_ATTEMPTS:
            store.update("companion_pairing", row["id"], attempts=attempts, status="locked", code_hash=None)
            raise Problem(410, "Too many incorrect codes. Ask the owner for a new pairing code.")
        store.update("companion_pairing", row["id"], attempts=attempts)
        raise Problem(401, "That pairing code is not correct.")
    secret = secrets.token_urlsafe(32)
    with store.transaction():
        if store.get("companion_pairing", row["id"])["status"] != "pending":
            raise Problem(410, "This pairing code was already used. Ask the owner for a new code.")
        if previous:
            # Pairing the same browser again replaces its old access.
            store.remove("companion", previous["id"])
        device = store.add(
            "companion",
            name=name,
            steer=False,
            approve=False,
            projects=row.get("projects"),
            secret_hash=digest(secret),
            last_seen=clock(),
            last_seen_at=now(),
            last_action_at=None,
        )
        store.update(
            "companion_pairing", row["id"], status="paired", code_hash=None, device_id=device["id"], paired_at=now()
        )
    return device, f"{device['id']}.{secret}"


def edit_device(store, identifier, changes):
    store.get("companion", identifier)
    if "projects" in changes:
        changes["projects"] = check_scope(store, changes["projects"])
    return public_device(store.update("companion", identifier, **changes))


def revoke(store, identifier):
    store.remove("companion", identifier)
    for row in store.items("companion_pairing", status="paired"):
        if row.get("device_id") == identifier:
            store.update("companion_pairing", row["id"], status="revoked")
    return {"id": identifier, "revoked": True}


def clip(value, limit):
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return (text[:limit], True) if len(text) > limit else (text, False)


def public_message(row):
    return {
        "id": row["id"],
        "role": row.get("role"),
        "content": row.get("content") or "",
        "mode": row.get("mode"),
        "run_id": row.get("run_id"),
        "provider": row.get("provider"),
        "model": row.get("model"),
        "effort": row.get("effort"),
        "created_at": row["created_at"],
        **({"native_time_unknown": True} if row.get("native_time_unknown") else {}),
        "device": row.get("device_name"),
    }


def public_run(row, *, summary=False):
    evidence = []
    entries = (row.get("evidence") or [])[:32]
    for entry in ([] if summary else entries):
        content, cut = clip(entry.get("content"), EVIDENCE_LIMIT)
        evidence.append(
            {
                "kind": entry.get("kind"),
                "title": entry.get("title"),
                "status": entry.get("status"),
                "content": content,
                "truncated": bool(cut or entry.get("truncated")),
            }
        )
    question = row.get("question") or {}
    model_option = next((o for o in row.get("options") or [] if o.get("category") == "model"), {})
    effort_option = next((o for o in row.get("options") or [] if o.get("category") == "thought_level"), {})
    return {
        **{
            key: row.get(key)
            for key in (
                "id",
                "chat_id",
                "status",
                "title",
                "summary",
                "origin",
                "provider",
                "outcome",
                "review_of",
                "helper_of",
                "started_at",
                "finished_at",
                "created_at",
                "updated_at",
            )
        },
        "model": model_option.get("currentValue") or row.get("model"),
        "effort": effort_option.get("currentValue") or row.get("effort"),
        "steering": bool(row.get("steering")),
        "question": question.get("message") if row.get("status") == "waiting" else None,
        "evidence": evidence,
        "evidence_count": len(entries),
    }


def public_approval(row, device, *, summary=False):
    value = row.get("value") if isinstance(row.get("value"), dict) else {}
    allowed = decidable(row)
    return {
        **{
            key: row.get(key)
            for key in (
                "id",
                "kind",
                "tool",
                "title",
                "description",
                "status",
                "chat_id",
                "project_id",
                "run_id",
                "created_at",
                "updated_at",
                "decided_at",
            )
        },
        "path": row.get("path") if row.get("kind") in DRAFT_KINDS else None,
        **({} if summary else {"detail": row.get("diff") or row.get("content") or ""}),
        "action": value.get("action") if row.get("tool") == "draft_git_action" else None,
        "device_decidable": allowed,
        "can_decide": allowed and row.get("status") == "pending" and bool(device.get("approve")),
        "decided_by_device": (row.get("decided_by_device") or {}).get("name"),
    }


def public_watch(row):
    return {
        key: row.get(key)
        for key in (
            "id",
            "name",
            "project_id",
            "chat_id",
            "kind",
            "repository",
            "enabled",
            "last_status",
            "last_checked_at",
            "next_check_at",
            "last_run_id",
        )
    }


def public_event(row):
    item = {"seq": row["seq"]}
    for key in EVENT_FIELDS:
        if key in row and isinstance(row[key], (str, int, float, bool)):
            item[key] = clip(row[key], EVENT_TEXT_LIMIT)[0] if isinstance(row[key], str) else row[key]
    return item


def live_run(store, chat_id, *, runs=None):
    """The turn a steer reaches, using the host's own precedence for busy turns."""
    if runs is None:
        runs = store.items("run", chat_id=chat_id)
    busy = [r for r in runs if r["status"] in BUSY and not r.get("review_of")]
    return next((r for r in busy if r["status"] != "queued"), busy[0] if busy else None)


def bootstrap(host, device, *, summary=False, github_retry=None):
    store = host.store
    prefs = host.preferences()
    projects = [{"id": p["id"], "name": p["name"]} for p in store.items("project") if visible(device, p["id"])]
    latest = dict(store.db.execute("""
        SELECT json_extract(data,'$.chat_id'), json_extract(data,'$.status') FROM objects
        WHERE kind='run' AND json_extract(data,'$.review_of') IS NULL ORDER BY seq
    """))
    chats = [
        {
            "id": c["id"],
            "title": c["title"],
            "project_id": c.get("project_id"),
            "origin": c.get("origin"),
            "updated_at": chat_lifecycle.activity_at(c),
            "run_status": latest.get(c["id"]),
        }
        for c in store.items("chat")
        if not c.get("archived") and visible(device, c.get("project_id"))
    ]
    chats.sort(key=chat_lifecycle.activity_order, reverse=True)
    return {
        "device": public_device(device),
        "host": {"version": __version__, "availability": prefs.get("availability")},
        "preferences": {key: prefs[key] for key in ("theme", "custom_theme", "color_palette", "typography")},
        "projects": projects,
        "chats": chats,
        "approvals": [
            public_approval(a, device, summary=summary)
            for a in store.items("approval", status="pending")
            if approval_visible(device, a)
        ],
        "watches": [public_watch(role_watches.poll_schedule(w, github_retry))
                    for w in store.items("watch") if visible(device, w.get("project_id"))],
    }


def scoped_chat(store, device, identifier):
    chat = store.get("chat", identifier)
    if not visible(device, chat.get("project_id")):
        raise Problem(404, "Chat was not found.")
    return chat


def chat_detail(host, device, identifier, *, summary=False):
    store = host.store
    chat = scoped_chat(store, device, identifier)
    where = "FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=?"
    total = store.db.execute("SELECT count(*) " + where, (identifier,)).fetchone()[0]
    messages = [json.loads(data) for (data,) in store.db.execute("SELECT data " + where + " ORDER BY seq DESC LIMIT ?",(identifier,MESSAGE_LIMIT))]
    for message in messages:
        mark_unknown_message_time(chat, message)
    runs = store.items("run", chat_id=identifier)
    live = live_run(store, identifier, runs=runs)
    return {
        "id": chat["id"],
        "title": chat["title"],
        "project_id": chat.get("project_id"),
        "origin": chat.get("origin"),
        "archived": bool(chat.get("archived")),
        "updated_at": chat_lifecycle.activity_at(chat),
        "messages": [public_message(m) for m in reversed(messages)],
        "earlier_messages": total - len(messages),
        "runs": [public_run(r, summary=summary) for r in runs],
        "approvals": [
            public_approval(a, device, summary=summary)
            for a in store.items("approval", chat_id=identifier)
            if approval_visible(device, a)
        ],
        "live_run_id": live["id"] if live else None,
        "steerable": bool(
            live and live["status"] != "queued" and live.get("permission_mode") != "full"
            and not chat.get("archived") and host.steer_callbacks.get(live["id"])
        ),
    }


def touch(store, device_id, **changes):
    """Record device activity without failing when the owner revoked it meanwhile."""
    try:
        store.get("companion", device_id)
    except Problem:
        return
    store.update("companion", device_id, **changes)


def install(app, *, decide, poll):
    """Add owner management under /api/companions and the device surface under /companion/api.

    Call before the web client's catch-all route. ``decide`` is the owner's approval
    handler, so a device decision runs the same repository checks as one made on the host.
    """

    def host():
        return app.state.host

    def store():
        return host().store

    def cookie_name():
        key = store().setting("companion_cookie_key", None)
        if not key:
            # Per-host names keep two forwarded hosts on one device from replacing each other's cookie.
            key = secrets.token_hex(6)
            store().set_setting("companion_cookie_key", key)
        return "chaathans_device_" + key

    def identify(request):
        ident, _, secret = request.cookies.get(cookie_name(), "").partition(".")
        if not ident or not secret:
            return None
        try:
            row = store().get("companion", ident)
        except Problem:
            return None
        if not secrets.compare_digest(digest(secret), row.get("secret_hash") or ""):
            return None
        return row

    def guard(request: Request):
        site = request.headers.get("sec-fetch-site")
        if site and site not in ("same-origin", "none"):
            raise Problem(403, "Open the companion page on this host.")
        if request.method not in ("GET", "HEAD"):
            if not request.headers.get("origin"):
                raise Problem(403, "Send this request from the companion page.")
            if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                raise Problem(415, "Send this request from the companion page.")

    def device(request: Request):
        row = identify(request)
        if row is None:
            raise Problem(401, "This browser is not paired with the host, or its access was revoked.")
        if clock() - row.get("last_seen", 0) > SEEN_INTERVAL:
            row = store().update("companion", row["id"], last_seen=clock(), last_seen_at=now())
        return row

    owner = APIRouter(prefix="/api/companions")

    @owner.get("")
    async def overview():
        pending = [pairing_view(store(), r) for r in store().items("companion_pairing", status="pending")]
        return {
            "devices": [public_device(r) for r in store().items("companion")],
            "pairing": next((p for p in pending if p["status"] == "pending"), None),
            "pairing_seconds": PAIRING_SECONDS,
        }

    @owner.post("/pairings", status_code=201)
    async def start_pairing(body: PairingCreate | None = None):
        return create_pairing(store(), body.projects if body else None)

    @owner.get("/pairings/{identifier}")
    async def pairing_status(identifier: str):
        return pairing_view(store(), store().get("companion_pairing", identifier))

    @owner.delete("/pairings/{identifier}")
    async def stop_pairing(identifier: str):
        return cancel_pairing(store(), identifier)

    @owner.patch("/devices/{identifier}")
    async def change_device(identifier: str, body: DeviceEdit):
        changes = body.model_dump(exclude_unset=True)
        if changes.get("name") is None:
            changes.pop("name", None)
        for grant in ("steer", "approve"):
            if grant in changes and changes[grant] is None:
                changes.pop(grant)
        return edit_device(store(), identifier, changes)

    @owner.delete("/devices/{identifier}")
    async def revoke_device(identifier: str):
        return revoke(store(), identifier)

    remote = APIRouter(prefix=PREFIX, dependencies=[Depends(guard)])

    @remote.get("/session")
    async def session(request: Request):
        row = identify(request)
        return {
            "paired": row is not None,
            "device": public_device(row) if row else None,
            "host": {"version": __version__},
        }

    @remote.post("/pair")
    async def pair(body: PairRequest, request: Request):
        row, credential = consume(store(), body.code, body.name, identify(request))
        response = JSONResponse({"paired": True, "device": public_device(row), "host": {"version": __version__}})
        response.set_cookie(
            cookie_name(), credential, max_age=COOKIE_SECONDS, httponly=True, samesite="strict", path=PREFIX
        )
        return response

    @remote.post("/forget")
    async def forget(row=Depends(device)):
        revoke(store(), row["id"])
        response = JSONResponse({"paired": False})
        response.delete_cookie(cookie_name(), path=PREFIX, httponly=True, samesite="strict")
        return response

    @remote.get("/state")
    async def state(request: Request, row=Depends(device)):
        summary = request.headers.get("x-chaathans-view") == "summary"
        github_retry = role_watches.active_github_retry(store(), now())
        return poll(request, (summary, github_retry), lambda: bootstrap(host(), row, summary=summary, github_retry=github_retry),
                    device_id=row["id"])

    @remote.get("/chats/{identifier}")
    async def chat(identifier: str, request: Request, row=Depends(device)):
        scoped_chat(store(), row, identifier)
        summary = request.headers.get("x-chaathans-view") == "summary"
        return poll(request, (summary, tuple(host().steer_callbacks)), lambda: chat_detail(host(), row, identifier, summary=summary), device_id=row["id"])

    @remote.get("/approvals/{identifier}")
    async def approval(identifier: str, row=Depends(device)):
        item = store().get("approval", identifier)
        if not approval_visible(row, item):
            raise Problem(404, "Approval was not found.")
        if item.get("chat_id"):
            scoped_chat(store(), row, item["chat_id"])
        return public_approval(item, row)

    @remote.get("/runs/{identifier}/events")
    async def events(identifier: str, after: int = Query(default=0, ge=0), row=Depends(device)):
        run = store().get("run", identifier)
        scoped_chat(store(), row, run["chat_id"])
        page = store().events(identifier, after, limit=200)
        return {
            "events": [public_event(e) for e in page if e.get("type") != "delta"],
            "next": page[-1]["seq"] if page else after,
        }

    @remote.get("/runs/{identifier}")
    async def run_evidence(identifier: str, row=Depends(device)):
        run = store().get("run", identifier)
        scoped_chat(store(), row, run["chat_id"])
        return public_run(run)

    @remote.post("/chats/{identifier}/steer")
    async def steer(identifier: str, body: SteerRequest, row=Depends(device)):
        if not row.get("steer"):
            raise Problem(403, "The owner has not allowed this device to steer chats.")
        records = store()
        chat = scoped_chat(records, row, identifier)
        if chat.get("archived"):
            raise Problem(409, "Restore this chat on the host before steering it.")
        live = live_run(records, identifier)
        if live and live.get("permission_mode") == "full":
            raise Problem(403, "Only the local owner can steer a turn running with Full access.")
        callback = host().steer_callbacks.get(live["id"]) if live and live["status"] != "queued" else None
        if callback is None:
            # A device never starts or queues a turn, so idle chats cannot be steered.
            raise Problem(409, "Nothing in this chat can take a correction now. A device steers only a running turn.")
        if not await callback(body.content):
            raise Problem(409, "This run cannot accept a correction right now.")
        with records.transaction():
            message = records.add(
                "message",
                chat_id=identifier,
                role="user",
                content=body.content,
                run_id=live["id"],
                mode="steer",
                device_id=row["id"],
                device_name=row["name"],
            )
            records.event(live["id"], {"type": "steer", "text": body.content, "device": row["name"]})
            records.update("chat", identifier)
            touch(records, row["id"], last_action_at=now())
        return {"message": public_message(message), "run": public_run(records.get("run", live["id"]))}

    @remote.post("/approvals/{identifier}/{decision}")
    async def decision(identifier: str, decision: str, row=Depends(device)):
        if decision not in ("approve", "reject"):
            raise Problem(404, "Choose approve or reject.")
        if not row.get("approve"):
            raise Problem(403, "The owner has not allowed this device to approve drafts.")
        records = store()
        item = records.get("approval", identifier)
        if not approval_visible(row, item):
            raise Problem(404, "Approval was not found.")
        if not decidable(item):
            raise Problem(403, "Decide this change on the host. Devices decide file, Git and GitHub drafts only.")
        if item["status"] != "pending":
            raise Problem(409, "This draft is no longer pending.")
        await decide(identifier, decision)
        touch(records, row["id"], last_action_at=now())
        try:
            item = records.update("approval", identifier, decided_by_device={"id": row["id"], "name": row["name"]})
        except Problem:
            return {"id": identifier, "status": "removed"}
        return public_approval(item, row)

    @remote.api_route("/{rest:path}", methods=["GET", "POST", "PATCH", "PUT", "DELETE"], include_in_schema=False)
    async def missing(rest: str):
        raise Problem(404, "This route does not exist.")

    app.include_router(owner)
    app.include_router(remote)

    @app.middleware("http")
    async def private(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(PREFIX + "/"):
            response.headers["Cache-Control"] = "no-store"
        return response
