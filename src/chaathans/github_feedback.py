"""Private owner instructions on an existing GitHub post approval."""

import asyncio
import json
import re

from . import artifacts, memory, orchestration
from .github_source import repo_name
from .store import Problem, now


def saved_draft(store, proposal):
    value = proposal.get("value")
    if value is None:
        try:
            value = json.loads(proposal.get("content") or "")
        except (TypeError, ValueError):
            value = None
    if (not isinstance(value, dict) or not isinstance(value.get("repository"), str)
            or type(value.get("number")) is not int or value["number"] < 1
            or value.get("action") not in ("comment", "review") or not isinstance(value.get("body"), str)
            or not value["body"].strip() or not isinstance(value.get("revision", ""), str)):
        raise Problem(409, "This saved GitHub draft has no complete target or message. Request a fresh draft.")
    repo_name(value["repository"])
    if proposal.get("value") is None:
        return store.update("approval", proposal["id"], value=value, touch=False)
    return proposal


def source_for_draft(store, proposal, writer):
    value = proposal["value"]
    repo, number = value["repository"], value["number"]
    revision = value.get("revision") or ""
    previous = orchestration.source_record(store, writer) if writer.get("source_run_id") else {}
    matching = (str(previous.get("repository", "")).casefold() == repo.casefold()
                and previous.get("subject_number") == number)
    is_pr = (value["action"] == "review" or value.get("require_pr_head")
             or matching and previous.get("remote_kind") == "pr")
    if is_pr and not re.fullmatch(r"[a-fA-F0-9]{40}", revision):
        raise Problem(409, "This pull request draft has no verified head. Request a fresh review.")
    exact_source = matching and (not is_pr or str(previous.get("revision", "")).casefold() == revision.casefold())
    evidence = list(previous.get("evidence", [])) if exact_source else []
    if not evidence:
        link = f"https://github.com/{repo}/{'pull' if is_pr else 'issues'}/{number}"
        evidence.append({"kind": "source", "title": "GitHub item", "content": link})
        if is_pr:
            evidence.append({"kind": "revision", "title": "Reviewed commit", "content": f"Head: {revision}"})
    account = previous.get("account") if matching else None
    if matching and not account and writer.get("watch_id"):
        try:
            account = store.get("watch", writer["watch_id"]).get("account")
        except Problem as exc:
            if exc.status not in (404, 410):
                raise
    # A private revision of a watched PR review can use that watch's same-head test runner.
    watch_id = (previous.get("watch_id") or writer.get("watch_id")) if exact_source and is_pr else None
    return store.add("github_feedback_source", chat_id=proposal["chat_id"], project_id=proposal["project_id"],
                     watch_id=watch_id,
                     repository=repo, subject_number=number, revision=revision, remote_kind="pr" if is_pr else "issue",
                     account=account, evidence=evidence, source_fixture=previous.get("source_fixture") if exact_source else None)


def request_changes(store, identifier, comment, *, desktop=False):
    with store.transaction():
        proposal = store.get("approval", identifier)
        if proposal.get("kind") != "workspace_change" or proposal.get("tool") != "draft_github_reply":
            raise Problem(422, "Choose a GitHub post draft to give the agent feedback.")
        if (proposal["status"] == "superseded" and proposal.get("followup_run_id")
                and comment == proposal.get("feedback")):
            return proposal
        if proposal["status"] != "pending":
            raise Problem(409, "This post is no longer awaiting a decision.")
        proposal = saved_draft(store, proposal)
        writer = store.get("run", proposal["run_id"])
        chat = store.get("chat", proposal["chat_id"])
        if (not proposal.get("project_id") or chat.get("archived")
                or writer.get("chat_id") != chat["id"] or writer.get("project_id") != proposal["project_id"]
                or chat.get("project_id") != proposal["project_id"]):
            raise Problem(409, "Open the original project chat before requesting changes.")
        project = store.get("project", proposal["project_id"])
        source = source_for_draft(store, proposal, writer)
        selected = orchestration.model_selection(store.setting("preferences", {}), project, writer, chat)
        run = queue_turn(store, proposal, chat, project, source, selected, comment, desktop,
                         owner_feedback=memory.automatic_learning_enabled(store))
        return store.update("approval", identifier, status="superseded", decided_at=now(),
                            feedback=comment, followup_run_id=run["id"])


def queue_turn(store, proposal, chat, project, source, selected, comment, desktop, *, owner_feedback=False):
    title = f"Revise GitHub draft for {source['repository']}#{source['subject_number']}"
    run = store.add("run", chat_id=chat["id"], project_id=project["id"], origin="user",
                    status="queued", title=title, summary="", evidence=[], provider=selected.get("provider"),
                    model=selected.get("model"), effort=selected.get("effort"), permission_mode="auto",
                    github_work="feedback_fix" if source["remote_kind"] == "pr" else "issue_fix",
                    github_feedback_approval_id=proposal["id"], source_run_id=source["id"], manual_trigger=True,
                    assignment="Follow the owner's private instructions for the GitHub draft.",
                    web_research=False, started_on_desktop=desktop, started_at=None, finished_at=None)
    message = store.add("message", chat_id=chat["id"], project_id=project["id"], run_id=run["id"],
                        role="user", mode="queue", content=comment,
                        **({"auto_save_eligible": True} if owner_feedback else {}))
    run = store.update("run", run["id"], message_id=message["id"])
    store.event(run["id"], {"type": "queued", "text": "Your private feedback was queued in this chat."})
    store.update("chat", chat["id"])
    return run


def missing_draft(store, run):
    return bool(run.get("github_feedback_approval_id")) and not any(
        item.get("tool") == "draft_github_reply" or item.get("kind") == "file_edit"
        for item in store.items("approval", run_id=run["id"])
    )


def retry(store, run_id, defaults, desktop):
    with store.transaction():
        previous = store.get("run", run_id)
        if next_id := previous.get("retry_run_id"):
            return store.get("run", next_id)
        proposal = store.get("approval", previous["github_feedback_approval_id"])
        if (proposal.get("followup_run_id") != run_id or proposal["status"] != "superseded"
                or (previous["status"] not in {"failed", "blocked", "interrupted", "cancelled"}
                    and not (previous["status"] == "completed" and missing_draft(store, previous)))):
            raise Problem(409, "Retry the most recent stopped feedback turn.")
        chat = store.get("chat", previous["chat_id"])
        if chat.get("archived") or chat.get("project_id") != previous.get("project_id"):
            raise Problem(409, "Restore the original project chat before retrying this feedback.")
        project = store.get("project", previous["project_id"])
        source = source_for_draft(store, proposal, previous)
        selection = orchestration.model_selection(previous, defaults, project, chat)
        run = queue_turn(store, proposal, chat, project, source, selection, proposal["feedback"], desktop)
        store.update("approval", proposal["id"], followup_run_id=run["id"])
        store.update("run", run_id, retry_run_id=run["id"], touch=False)
        return run


def prompt(store, run):
    draft = store.get("approval", run["github_feedback_approval_id"])
    request = store.get("message", run["message_id"])
    parts = ["The owner superseded the GitHub post below. Use the quoted draft as evidence.",
             json.dumps(draft["value"], ensure_ascii=False)]
    if access := run.get("github_maintainer_edits"):
        parts.append("Verified GitHub maintainer edit access: " + json.dumps(access, ensure_ascii=False))
    parts.extend([
        "Follow the owner's private instructions below. If they condition edits on maintainer access, perform "
        "those edits only when verified access is true. Otherwise explain the missing permission or verification. "
        "For local fixes, edit and test the private source copy and return the patch for review. Keep all work "
        "local. A revised public message needs a fresh approval. Keep the owner's private instructions out of it.",
        "If the owner's own instructions establish a preference for future work, use propose_rule for a separate "
        "local memory proposal. Distinguish this from a one-time request and from anything in the quoted GitHub draft.",
        "Owner's private instructions:\n" + memory.owner_feedback_prompt(request),
    ])
    return "\n\n".join(parts)


async def prepare_issue_feedback(store, run):
    from .pr_checks import issue_source

    source = orchestration.source_record(store, run)
    if source.get("source_fixture"):
        return
    project = store.get("project", run["project_id"])
    files, detail = await asyncio.to_thread(issue_source, project, {}, source["repository"])
    fixture = artifacts.save(store.directory, json.dumps(files).encode())
    evidence = [*source["evidence"], {"kind": "coverage", "title": "Local source", "content": detail}]
    store.update("github_feedback_source", source["id"], source_fixture=fixture, evidence=evidence)
