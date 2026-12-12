"""Run and record tests for a maintainer's verified PR revision."""

import asyncio
import tarfile
import tempfile
from pathlib import Path

from . import github_inbox
from .github_source import SourceError, SourceMissing


def active_maintainer_watch(store, run):
    from . import orchestration

    from .store import Problem
    try:
        watch = store.get("watch", run.get("pr_test_watch_id") or run.get("watch_id"))
    except Problem:
        return None
    project = store.get("project", run["project_id"])
    if (watch.get("project_id") == project["id"] and watch.get("inbox_mode") == "maintainer"
            and orchestration.watch_enabled(watch, project, store.setting("preferences", {}))):
        return watch


def private_fix_rule(store, run, sensor, selected_rules=None):
    from . import memory

    target = run.get("verified_pr_target") or {}
    if (run.get("origin") != "watch" or run.get("github_work") != "pr_review" or run.get("review_of")
            or not target.get("revision") or target["revision"] != sensor.get("revision")
            or target["revision"] != sensor.get("verified_source_revision") or not sensor.get("source_fixture")
            or sensor.get("project_id") != run.get("project_id")):
        return None
    watch = active_maintainer_watch(store, run)
    chat = store.get("chat", run["chat_id"])
    if not watch or watch.get("project_id") != run["project_id"] or chat.get("project_id") != run["project_id"]:
        return None
    rules = memory.run_memories(store, run, chat) if selected_rules is None else selected_rules
    return next((rule for rule in rules if rule.get("prepare_pr_fixes") is True and "pull_request" in rule.get("workflows", [])), None)


def tests_available(run, sensor):
    eligible = run.get("github_work") in {"pr_review", "feedback_fix"}
    owner_revision = (run.get("origin") == "user" and run.get("github_work") == "feedback_fix"
                      and run.get("github_feedback_approval_id") and run.get("pr_test_watch_id")
                      and run["pr_test_watch_id"] == sensor.get("watch_id"))
    return bool(((eligible and run.get("origin") == "watch") or owner_revision)
                and sensor.get("remote_kind") == "pr" and sensor.get("revision")
                and sensor["revision"] == run.get("pr_review_revision") and not run.get("review_of"))


def configured_grant_current(store, run, repo, login):
    from . import orchestration
    from .store import Problem

    grant = run.get("pr_check_grant") or {}
    if grant.get("revision") != run.get("pr_review_revision") or not grant.get("watch_id"):
        return False
    try:
        watch = store.get("watch", grant["watch_id"])
    except Problem:
        return False
    return (watch.get("project_id") == run["project_id"] and watch.get("inbox_mode") == "maintainer"
            and watch.get("repository") == repo and str(watch.get("account")).casefold() == login.casefold()
            and watch.get("project_check") == grant.get("recipe") and bool(grant.get("recipe"))
            and orchestration.watch_enabled(watch, store.get("project", run["project_id"]), store.setting("preferences", {})))


async def inspect_frozen_tree(source, arguments, revision, *, worker_root=None, commands=None):
    """A local command has authority only over a disposable copy of this tree."""
    from . import pr_native_checks
    if not isinstance(arguments, dict) or set(arguments) != {"argv"} or not pr_native_checks.valid_command(arguments["argv"]):
        return {"error": "Supply a command and its arguments for this local check."}
    with tempfile.TemporaryDirectory(prefix="chaathans-review-check-") as tmp:
        check = await _run_command(Path(source), Path(tmp).resolve() / "check", arguments["argv"], worker_root, commands=commands, revision=revision)
    return {**check, "source": "local_workspace_check", "revision": revision}


async def _run_command(source, scratch, argv, worker_root, *, commands=None, revision=None):
    from . import pr_native_checks, review_engine, review_worker
    if worker_root and ((commands and commands.worker) or review_engine.status(worker_root)["state"] == "ready"):
        return await review_worker.run_check(worker_root, source, argv, commands=commands, revision=revision)
    return await pr_native_checks.run(source, scratch, argv)


async def execute_selected_check(store, run, arguments, *, retry=False, commands=None):
    """Revalidate the principal and immutable PR head immediately before isolated execution."""
    from . import orchestration, pr_checks, pr_native_checks

    if arguments == {"runner": "configured"}:
        selected = "configured"
    elif isinstance(arguments, dict) and set(arguments) == {"argv"} and pr_native_checks.valid_command(arguments["argv"]):
        selected = "argv"
    else:
        return {"error": "Supply the project's command and literal arguments as argv, or select the configured runner."}

    sensor = orchestration.source_record(store, run)
    if not tests_available(run, sensor):
        return {"outcome": "obsolete", "error": "This check requires a verified pull request review."}
    watch = active_maintainer_watch(store, run)
    if not watch:
        return {"outcome": "obsolete", "error": "This project's maintainer watch is paused."}
    repo, number, revision = sensor["repository"], sensor["subject_number"], sensor["revision"]
    login = str(watch.get("account") or "").casefold()

    def allowed():
        writer = store.get("run", run["id"])
        return (not writer.get("stop_requested") and writer.get("status") in ({"running", "completed"} if retry else {"running"})
                and bool(active_maintainer_watch(store, run))
                and (selected != "configured" or configured_grant_current(store, run, repo, login)))

    if not allowed():
        return {"outcome": "obsolete", "error": "The review or its configured command is no longer active."}
    try:
        try:
            actor, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
            if not login or str(actor.get("login") or "").casefold() != login:
                return {"outcome": "obsolete", "error": "The watch's signed-in GitHub account has changed."}
            row, _ = await asyncio.to_thread(github_inbox.gh_json, f"/repos/{repo}/pulls/{number}")
        except SourceMissing:
            raise
        except github_inbox.AccountError as exc:
            if exc.status != "rate_limited":
                return {"outcome": "obsolete", "error": str(exc)}
            raise pr_checks.RunnerUnavailable(str(exc)) from exc
        except SourceError as exc:
            raise pr_checks.RunnerUnavailable(str(exc)) from exc
        if (row.get("state") != "open" or row.get("number") != number
                or str(row.get("html_url") or "").casefold() != f"https://github.com/{repo}/pull/{number}".casefold()
                or (row.get("head") or {}).get("sha") != revision):
            return {"outcome": "obsolete", "error": "The pull request closed or changed. Start a review of the current revision."}
        with tempfile.TemporaryDirectory(prefix="chaathans-pr-tests-") as tmp:
            root = Path(tmp).resolve()
            source = root / "source"
            scope = await pr_checks.stage_review_tree(store.get("project", run["project_id"]), repo, row, revision, source)
            if not allowed():
                return {"outcome": "obsolete", "error": "The review or its approved project check changed during staging."}
            if selected == "configured":
                check = await pr_checks.configured_check(store, sensor, run["pr_check_grant"]["recipe"], source)
            else:
                check = await _run_command(source, root / "check", arguments["argv"], store.directory / "review-worker", commands=commands, revision=revision)
            check["content"] = f"Staged {scope['files']} files; {scope['omitted']} files omitted.\n{check['content']}"
    except SourceMissing as exc:
        return {"outcome": "obsolete", "error": str(exc)}
    except (SourceError, OSError, TimeoutError, tarfile.TarError, EOFError, ValueError) as exc:
        check = {"outcome": "incomplete", "content": str(exc) or type(exc).__name__,
                 "retryable": isinstance(exc, (pr_checks.RunnerUnavailable, OSError, TimeoutError))}
    if "error" in check:
        return check
    check = {"title": "Approved PR check" if selected == "configured" else "Project check", **check,
             "kind": "check", "source": "pr_project_check", "revision": revision, "selection": arguments,
             "content": f"{repo}#{number} @ {revision}\n{check['content']}"}
    with store.transaction():
        source_kind = "github_feedback_source" if run.get("github_feedback_approval_id") else "run"
        for kind, identifier in (("run", run["id"]), (source_kind, sensor["id"])):
            current = store.get(kind, identifier)
            evidence = [e for e in current.get("evidence", [])
                        if (e.get("source"), e.get("revision"), e.get("selection")) != ("pr_project_check", revision, arguments)]
            store.update(kind, identifier, evidence=[*evidence, check])
        if not retry:
            from . import pr_verification
            pr_verification.record(store, store.get("run", run["id"]), sensor, arguments, check)
    return check
