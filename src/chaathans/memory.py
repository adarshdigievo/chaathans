"""Scoped owner guidance and the exact revisions selected for agent runs."""

import json
import re
from contextlib import nullcontext

from pydantic import ValidationError

from .acp_workspace import SECRET
from .models import MemoryCreate, MemoryEdit, memory_workflow, validate_pr_fix_scope
from .store import Problem


def automatic_learning_enabled(store):
    prefs = store.setting("preferences", {})
    return prefs.get("suggest_rules", True) and prefs.get("auto_save_preferences", True)


def owner_feedback_prompt(message):
    if not message.get("auto_save_eligible"):
        return message["content"]
    return ("Current owner's message follows. Its owner_message_ref is " + message["id"]
            + ". If this expresses a standing preference, use that reference and feedback_basis in propose_rule. "
            "Only the owner text below is evidence of their intent.\n\n" + message["content"])


def feedback_source(store, run, reference):
    """Return only the most recent authenticated owner input accepted for this run."""
    if not isinstance(reference, str) or not reference or not run.get("message_id"):
        return None
    row = store.db.execute("""
        SELECT data FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=?
          AND json_extract(data,'$.run_id')=? AND json_extract(data,'$.role')='user'
          ORDER BY seq DESC LIMIT 1
    """, (run["chat_id"], run["id"])).fetchone()
    if not row:
        return None
    message = json.loads(row[0])
    if (message["id"] != reference or not message.get("auto_save_eligible")
            or message.get("image_refs") or message.get("attachments")
            or (reference != run["message_id"] and message.get("mode") != "steer")):
        return None
    return message


def _transaction(store):
    return nullcontext() if store.db.in_transaction else store.transaction()


def _selectors(fields):
    if "workflows" in fields:
        fields["workflows"] = sorted({memory_workflow(value) for value in fields["workflows"]})
    if "keywords" in fields:
        fields["keywords"] = sorted({" ".join(term.casefold().split()) for term in fields["keywords"]})
    if "skills" in fields:
        fields["skills"] = sorted(set(fields["skills"]), key=str.casefold)
    return fields


def memory_scope(row):
    return "chat" if row.get("chat_id") else "project" if row.get("project_id") else "global"


def scoped_memories(store, project_id, chat_id):
    # Exact pairs let SQLite seek into the active scope index, including a legacy
    # chat rule without its project ID. An OR over both columns scans unrelated projects.
    scopes = dict.fromkeys(((None, None), (project_id, None), (None, chat_id), (project_id, chat_id)))
    entries = []
    for scope in scopes:
        rows = store.db.execute("""
            SELECT data FROM objects INDEXED BY active_memory_scope
              WHERE kind='memory' AND json_extract(data,'$.active')=1
                AND json_extract(data,'$.workspace_removed_at') IS NULL
                AND json_extract(data,'$.project_id') IS ? AND json_extract(data,'$.chat_id') IS ? ORDER BY seq
        """, scope)
        entries.extend(_selectors(json.loads(row[0])) for row in rows)
    return entries


def create_memory(store, fields, *, deduplicate=True, identifier=None):
    # Source links are supplied by the authenticated host, never by an agent's arguments.
    source = {k: fields[k] for k in ("source_message_id", "source_chat_id") if fields.get(k)}
    try:
        row = _selectors(MemoryCreate.model_validate({
            k: v for k, v in fields.items() if k not in {"scope", "source_message_id", "source_chat_id"}
        }).model_dump())
    except ValidationError as exc:
        raise Problem(422, "Check the memory, scope and task conditions.") from exc
    with _transaction(store):
        if row["chat_id"]:
            chat = store.get("chat", row["chat_id"])
            if row["project_id"] and row["project_id"] != chat.get("project_id"):
                raise Problem(422, "The chat belongs to a different project.")
            row["project_id"] = chat.get("project_id")
        elif row["project_id"]:
            store.get("project", row["project_id"])
        scope = memory_scope(row)
        if fields.get("scope", scope) != scope:
            raise Problem(422, "Choose a matching project or chat for this memory.")
        if deduplicate:
            for prior in store.items("memory", project_id=row["project_id"], chat_id=row["chat_id"]):
                prior = _selectors(prior)
                if (prior.get("active") and prior.get("content", "").casefold() == row["content"].casefold()
                        and prior.get("kind", "rule") == row["kind"]
                        and prior.get("condition", "") == row["condition"]
                        and prior.get("workflows", []) == row["workflows"]
                        and prior.get("skills", []) == row["skills"]
                        and prior.get("prepare_pr_fixes", False) == row["prepare_pr_fixes"]
                        and prior.get("keywords", []) == row["keywords"]):
                    return prior
        return store.add("memory", identifier=identifier, **row, **source, scope=scope, revision=1, active=True)


def _snapshot(row):
    return {
        "id": row["id"], "scope": memory_scope(row), "content": row["content"],
        "revision": row.get("revision", 1), "kind": row.get("kind", "rule"),
        **{key: row[key] for key in ("condition", "workflows", "keywords", "skills", "prepare_pr_fixes",
                                     "source", "source_chat_id", "source_message_id")
           if row.get(key)},
    }


def _keep_revision(store, snapshot):
    store.db.execute("INSERT OR IGNORE INTO memory_versions VALUES(?,?,?)",
                     (snapshot["id"], snapshot["revision"], json.dumps(snapshot)))


def revise_memory(store, identifier, fields, *, expected_revision=None, provenance=None):
    try:
        changes = _selectors(MemoryEdit.model_validate(fields).model_dump(exclude_none=True))
    except ValidationError as exc:
        raise Problem(422, "Check the requested memory changes.") from exc
    expected_revision = changes.pop("expected_revision", expected_revision)
    with _transaction(store):
        row = store.get("memory", identifier)
        revision = row.get("revision", 1)
        if expected_revision is not None and revision != expected_revision:
            raise Problem(409, "This memory has changed. Review its current version before editing.")
        updated = {**row, **changes}
        try:
            validate_pr_fix_scope(updated.get("prepare_pr_fixes"), updated.get("workflows", []))
        except ValueError as exc:
            raise Problem(422, str(exc)) from exc
        if all(row.get(k) == v for k, v in changes.items()):
            return row
        _keep_revision(store, _snapshot(row))
        return store.update("memory", identifier, **changes, **(provenance or {}), revision=revision + 1)


def task_context(store, run, chat):
    """Use host-owned task metadata and the current assignment, never the entire chat history."""
    source = run
    parent = run.get("review_of") or run.get("helper_of")
    if parent:
        writer = store.get("run", parent)
        if writer.get("chat_id") == chat["id"]:
            source = writer
    workflows = {"proactive" if source.get("origin") in {"watch", "goal"} else "interactive"}
    if run.get("review_of"):
        workflows.add("independent_review")
    if source.get("experiment"):
        workflows.add("experiment")
    if (source.get("github_work") in {"pr_review", "feedback_fix"}
            or (chat.get("github_work_item") or {}).get("kind") == "pr"):
        workflows.add("pull_request")
    watch_kind = source.get("watch_kind")
    if not watch_kind and source.get("watch_id"):
        row = store.db.execute("SELECT json_extract(data,'$.kind') FROM objects WHERE kind='watch' AND id=?",
                               (source["watch_id"],)).fetchone()
        watch_kind = row[0] if row else None
    if watch_kind == "schedule" or source.get("tonight_id") or (not watch_kind and source.get("schedule_owner_chat_id")):
        workflows.add("scheduled")
    texts = [source.get("title"), source.get("assignment"), run.get("helper_question"), run.get("review_reason")]
    input_id = source.get("review_input_id") or source.get("message_id")
    if input_id:
        texts.append(store.get("message", input_id).get("content"))
    if source.get("goal_id"):
        texts.append(store.get("goal", source["goal_id"]).get("objective"))
    return workflows, "\n".join(text for text in texts if text)


def _word_text(value):
    # Preserve significant language suffixes (C++/C#); make spaces, hyphens and underscores equivalent.
    words = re.findall(r"[^\W_]+(?:[+#]+)?", value.casefold())
    return " " + " ".join(words) + " " if words else ""


def run_memories(store, run, chat):
    rows = scoped_memories(store, chat.get("project_id"), chat["id"])
    if not any(row.get("workflows") or row.get("keywords") for row in rows):
        return [_snapshot(row) for row in rows]
    workflows, text = task_context(store, run, chat)
    terms = _word_text(text)
    return [_snapshot(row) for row in rows
            if workflows.issuperset(row.get("workflows", []))
            and (not row.get("keywords") or any(term in terms for k in row["keywords"] if (term := _word_text(k))))]


def planner_memories(store, project_id):
    # Future work has no title yet. Let the planner see conditional constraints before proposing it.
    return [_snapshot(row) for row in scoped_memories(store, project_id, None)
            if "interactive" not in row.get("workflows", [])]


def instruction(snapshot):
    return {k: snapshot[k] for k in ("scope", "content", "condition", "workflows", "keywords", "skills", "prepare_pr_fixes")
            if snapshot.get(k)}


def record_recall(store, run_id, snapshots):
    with _transaction(store):
        refs = []
        for entry in snapshots:
            _keep_revision(store, entry)
            refs.append([entry["id"], entry["revision"], entry["scope"]])
        store.update("run", run_id, touch=False, memory_refs=refs, memory_count=len(refs))


def recalled_memories(store, run):
    if not run.get("memory_refs"):
        return []
    rows = store.db.execute("""
        SELECT ref.value, v.data FROM json_each(?) ref LEFT JOIN memory_versions v
          ON v.memory_id=json_extract(ref.value,'$[0]') AND v.revision=json_extract(ref.value,'$[1]')
          ORDER BY ref.key
    """, (json.dumps(run["memory_refs"]),))
    entries = []
    for value, data in rows:
        if data:
            entries.append(json.loads(data))
        else:
            identifier, revision, scope = json.loads(value)
            entries.append({"id": identifier, "revision": revision, "scope": scope, "deleted": True,
                            "content": "This memory was deleted."})
    return entries


def requested_rule(text, chat, *, allow_implicit=True):
    normalized = " ".join(text.split())
    scopes = list(re.finditer(
        r"\b(?:in|for|across) (?:(?P<project>this (?:repo(?:sitory)?|project))"
        r"|(?P<chat>this (?:chat|conversation))|(?P<global>all (?:my )?projects))\b",
        normalized, re.IGNORECASE,
    ))
    scope = scopes[-1] if scopes else None
    explicit = re.match(
        r"^(?:please )?(?:remember(?: that| to|(?=:)|(?=\s+(?:in|for|across) (?:this|all) ))|save (?:this|a) (?:(?P<rule_scope>global|project|chat|standing) )?rule)[,: ]+(?P<body>.+)$",
        normalized, re.IGNORECASE,
    )
    if explicit:
        content = explicit["body"]
        if scopes and scopes[0].start() == explicit.start("body"):
            scope = scopes[0]
        if re.match(r"^(?:please )?remember to\b", normalized, re.IGNORECASE) and not scope and not re.search(
            r"\b(?:always|never|each|every|whenever|usually|typically|by default|from now on|future)\b",
            content, re.IGNORECASE,
        ):
            return None
    elif (allow_implicit and scope and not normalized[scope.end():].strip(" .!") and not SECRET.search(text)
          and not re.search(r"\b(?:only|once|today|tonight|this time|temporarily|for now)\b", normalized, re.I)
          and re.match(r"^(?:please )?(?:always|never) (?:use|run|write|include|cite|ask|check|prefer|format|preserve|keep|avoid|reply|call|commit|push|edit|publish|deploy|send|show|explain)\b", normalized, re.I)):
        content = text.strip()
    else:
        return None
    # A local save consumes the whole turn. Route compound instructions and
    # questions intact, even when their first clause would make a valid rule.
    clause = content.rstrip(".!")
    if "\n" in text.strip() or re.search(
        r"[?;,:—–]|[.!]\s|\b(?:and|then|but|also|instead|now please|when(?:ever)?|if|unless|while|before|after|during)\b"
        r"|^for\b|\bfor (?!this (?:repo(?:sitory)?|project|chat|conversation)\b|all (?:my )?projects\b)",
        clause, re.IGNORECASE,
    ):
        return None
    lower = normalized.casefold()
    declared_scope = (explicit["rule_scope"] or "").casefold() if explicit else ""
    if declared_scope in {"global", "project", "chat"}:
        kind = declared_scope
    elif scope:
        kind = scope.lastgroup
    elif "this chat" in lower or "this conversation" in lower or "chat rule" in lower:
        kind = "chat"
    elif any(term in lower for term in ("global rule", "globally", "all projects", "all my projects")):
        kind = "global"
    elif re.search(r"\b(?:this (?:repo(?:sitory)?|project)|project rule)\b", lower):
        kind = "project"
    else:
        kind = "project" if chat.get("project_id") else "global"
    return {"scope": kind, "content": content,
            "source": "Explicit instruction in chat" if explicit else "Learned from your feedback"}


def save_rule(store, chat, request, message_id, run_id=None):
    scope = request["scope"]
    message = {"role": "assistant", "chat_id": chat["id"], "run_id": run_id}
    if scope == "project" and not chat.get("project_id"):
        return store.add(
            "message",
            **message,
            content="Choose a project for this rule, then save it in that project's chat.",
        )
    project_id = chat.get("project_id") if scope != "global" else None
    chat_id = chat["id"] if scope == "chat" else None
    resource = create_memory(store, {
        "kind": "rule", "content": request["content"], "project_id": project_id, "chat_id": chat_id,
        "scope": scope, "source": request["source"], "source_chat_id": chat["id"],
        "source_message_id": message_id,
    })
    if resource.get("source_message_id") != message_id:
        return store.add("message", **message, content=f"This {scope} rule is already saved.", memory_id=resource["id"])
    return store.add(
        "message",
        **message,
        content=f"Saved this {scope} rule: {request['content']}",
        memory_id=resource["id"],
        memory_undo=True,
        memory_saved_revision=resource["revision"],
    )
