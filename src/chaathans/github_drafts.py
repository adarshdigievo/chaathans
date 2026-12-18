"""Bind a PR feedback fix to the contributor's exact checkout and current remote head."""

import asyncio
import json
import re
from pathlib import Path
from weakref import WeakValueDictionary

from . import artifacts, github_worktrees, orchestration
from .github_source import REPOSITORY, SourceError, repo_name
from .github_worktrees import CheckoutRequired
from .store import Problem


_checkout_locks = WeakValueDictionary()


def _checkout_lock(store, project, repository, number):
    # Only operations preparing the same PR can race to create its worktree.
    key = (store.directory, project["id"], repository.casefold(), number)
    return _checkout_locks.setdefault(key, asyncio.Lock())


async def _prepare_checkout(store, project, repository, number, expected, pinned):
    checkout, created = await asyncio.to_thread(github_worktrees.prepare, project, repository, number,
                                               expected, store.directory, pinned)
    # The same head branch can have two PRs targeting different base branches.
    # Claim a discovered checkout before yielding to either run. Keep other
    # PRs' uncommitted edits out of the current review.
    claim = "pr-checkout-owner:" + orchestration.fingerprint([str(checkout), expected["branch"], expected["revision"]])
    identity = [repository.casefold(), number]
    previous = store.setting(claim, None)
    if previous and previous != identity:
        if pinned:
            raise CheckoutRequired("The saved checkout is associated with another pull request.")
        return await asyncio.to_thread(github_worktrees.prepare, project, repository, number, expected,
                                       store.directory, None, managed=True)
    if not previous:
        store.set_setting(claim, identity)
    return checkout, created


def target(pull):
    head = pull.get("head") or {}
    repository = (head.get("repo") or {}).get("full_name")
    branch, revision = head.get("ref"), head.get("sha")
    if (isinstance(repository, str) and REPOSITORY.fullmatch(repository)
            and isinstance(branch, str) and 0 < len(branch) <= 256 and branch.isprintable()
            and isinstance(revision, str) and re.fullmatch("[0-9a-fA-F]{40}", revision)):
        return {"repository": repository.lower(), "branch": branch, "revision": revision.lower()}
    return None


def maintainer_edits(pull, repository):
    """Describe repository-level access for this account. Branch rules can still restrict a push."""
    from . import github_inbox

    def push_access(repo, name):
        access = (repo.get("permissions") or {}).get("push")
        if type(access) is bool:
            return access
        try:
            current, _ = github_inbox.gh_json(f"/repos/{name}")
        except SourceError:
            return None
        if isinstance(current, dict) and str(current.get("full_name", "")).casefold() == name:
            access = (current.get("permissions") or {}).get("push")
            return access if type(access) is bool else None
        return None

    base = (pull.get("base") or {}).get("repo") or {}
    head = (pull.get("head") or {}).get("repo") or {}
    head_name = str(head.get("full_name") or "").casefold()
    unknown = {"allowed": None, "detail": "GitHub did not confirm the signed-in account's edit access to this PR."}
    if str(base.get("full_name") or "").casefold() != repository or not target(pull):
        return unknown
    direct = push_access(head, head_name)
    if direct is True:
        return {"allowed": True, "detail": "The signed-in account has write access to the PR head repository. Branch rules still apply."}
    if head_name == repository:
        if direct is None:
            return unknown
        return {"allowed": False, "detail": "The signed-in account lacks write access to the PR repository."}
    enabled = pull.get("maintainer_can_modify")
    if enabled is True:
        upstream = push_access(base, repository)
        if upstream is True:
            return {"allowed": True, "detail": "The fork allows maintainer edits and the signed-in account can write to the base repository. Branch rules still apply."}
        if upstream is False and direct is False:
            return {"allowed": False, "detail": "The fork allows maintainer edits, but the signed-in account lacks write access to either repository."}
    if enabled is False and direct is False:
        return {"allowed": False, "detail": "The fork has disabled maintainer edits and the signed-in account lacks direct write access."}
    return unknown


def original(store, run, path):
    from . import pr_review_source
    sensor = orchestration.source_record(store, run)
    files = json.loads(artifacts.read(store.directory, sensor["source_fixture"]))
    base = files.get(path)
    if base is None and sensor.get("review_source_complete") is False:
        raise Problem(409, "This path was outside the partial PR capture. Refresh the PR workspace before drafting a change to it.")
    if base and base.get("redacted"):
        raise Problem(422, "This review copy has masked lines. It cannot be used as the base for a file edit.")
    target = run.get("verified_pr_target") if run.get("github_fix_rule") else sensor.get("feedback_target")
    return (pr_review_source.file_bytes(base) if base else None), target, bool(base and base.get("executable"))


def checkout_hint(target):
    return (f"Apply locally to {target['repository']} on {target['branch']} at {target['revision'][:12]}. "
            "Chaathans finds or prepares the matching checkout.")


def followup_source(store, run):
    """Find the PR assessment this owner turn continues, within this chat only."""
    if not run.get("project_id") or run.get("source_run_id"):
        return None
    if run.get("review_of"):
        parent = store.get("run", run["review_of"])
        if (parent.get("chat_id"), parent.get("project_id")) != (run["chat_id"], run["project_id"]):
            raise CheckoutRequired("The reviewer and its writer belong to different workspaces.")
        run = parent
    if run.get("origin") not in {"user", "goal"} or run.get("source_run_id"):
        return None
    bound = run.get("pr_followup") or {}
    chat = store.get("chat", run["chat_id"])
    if chat.get("project_id") != run["project_id"]:
        raise CheckoutRequired("The chat’s project changed before its workspace could be opened.")
    if parent_chat_id := chat.get("parent_chat_id"):
        parent_chat = store.get("chat", parent_chat_id)
        if parent_chat.get("project_id") != run["project_id"] or parent_chat.get("parent_chat_id"):
            raise CheckoutRequired("The side chat’s parent belongs to another workspace.")
        chat = parent_chat
    if bound:
        writers = [store.get("run", bound["writer_id"])]
    else:
        if chat.get("origin") != "watch":
            return None
        # A watch may cover a whole organization. Its most recent delivery in
        # *another* chat must never redirect this turn (or its concurrent peers).
        rows = store.db.execute("""
            SELECT data FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?
              AND json_extract(data,'$.github_work') IN ('feedback_fix','pr_review')
              AND json_extract(data,'$.source_run_id') IS NOT NULL
              AND json_extract(data,'$.review_of') IS NULL
              AND seq < (SELECT seq FROM objects WHERE kind='run' AND id=?) ORDER BY seq DESC
        """, (chat["id"], run["id"]))
        writers = (json.loads(row[0]) for row in rows)
    source = None
    for writer in writers:
        if (writer.get("chat_id") != chat["id"] or writer.get("project_id") != run["project_id"]
                or writer.get("review_of")):
            raise CheckoutRequired("The recorded PR assessment belongs to a different workspace.")
        sensor = orchestration.source_record(store, writer)
        if (sensor.get("chat_id") != chat["id"] or sensor.get("project_id") != run["project_id"]
                or sensor.get("remote_kind") != "pr" or sensor.get("subject_number") is None
                or (not writer.get("github_feedback_approval_id") and
                    (sensor.get("provider") != "github-inbox" or sensor.get("watch_id") != writer.get("watch_id")))):
            raise CheckoutRequired("The PR assessment no longer matches the recorded GitHub task.")
        if source and (sensor["repository"], sensor["subject_number"]) != (source[1]["repository"], source[1]["subject_number"]):
            raise CheckoutRequired("This chat contains several pull requests. Open the task for the PR you want to continue.")
        if source is None:
            source = writer, sensor
    return source


def followup_project(store, run):
    """Resolve a run's local project without altering the shared project registration."""
    project = store.get("project", run["project_id"]) if run.get("project_id") else {}
    if bound := run.get("pr_followup"):
        root = github_worktrees.project_root(project, bound["repository"], bound["target"])
        checkout = github_worktrees.check(root, Path(bound["path"]), bound["target"])
        return {**project, "path": str(checkout)}
    if binding := run.get("worktree"):
        from . import chat_worktrees
        return chat_worktrees.resolve(store.directory, project, binding)
    return project


def _pinned_checkout(store, writer, target, binding):
    paths = {p["applied_checkout"] for p in store.items("approval", run_id=writer["id"])
             if p.get("applied_checkout") and p.get("feedback_target") == target
             and p.get("status") == "approved" and p.get("chat_id") == writer["chat_id"]
             and p.get("project_id") == writer["project_id"]}
    paths.update(p for p in (binding.get("path"), store.setting("pr-apply-checkout:" + writer["id"], None)) if p)
    if len(paths) > 1:
        raise CheckoutRequired("The recorded PR edits belong to different worktrees. Their locations could not be reconciled.")
    return next(iter(paths), None)


def recorded_followup_project(store, run, source):
    """Only read a previously bound checkout, including receipts from earlier versions."""
    if run.get("pr_followup"):
        return followup_project(store, run)
    writer, sensor = source
    expected = writer.get("verified_pr_target") or sensor.get("feedback_target")
    if not expected or expected.get("revision") != sensor.get("revision"):
        return None
    pinned = _pinned_checkout(store, writer, expected, {})
    if not pinned:
        return None
    project = store.get("project", writer["project_id"])
    root = github_worktrees.project_root(project, sensor["repository"], expected)
    return {**project, "path": str(github_worktrees.check(root, Path(pinned), expected))}


async def bind_followup(store, run):
    # Independent reviews consume their immutable review packet. Interactive
    # helpers instead read a private source snapshot taken from the writer's cwd.
    if run.get("review_of") and not run.get("helper_of"):
        return run
    source = followup_source(store, run)
    if not source:
        return run
    writer, sensor = source
    expected = writer.get("verified_pr_target") or sensor.get("feedback_target")
    if (not expected or expected.get("revision") != sensor.get("revision") or
            type(sensor.get("subject_number")) is not int or sensor["subject_number"] < 1):
        raise CheckoutRequired("The PR assessment has no verified head checkout. Refresh the PR task to continue.")
    repository = repo_name(sensor["repository"])
    number = sensor["subject_number"]
    project = store.get("project", run["project_id"])
    bound = run.get("pr_followup") or {}
    if run.get("helper_of"):
        bound = store.get("run", run["helper_of"]).get("pr_followup") or bound
    scope = {"writer_id": writer["id"], "sensor_id": sensor["id"], "repository": repository,
             "number": number, "target": expected}
    if bound and any(bound.get(key) != value for key, value in scope.items()):
        raise CheckoutRequired("The PR task changed since this turn started. Continue from the updated task.")
    async with _checkout_lock(store, project, repository, number):
        pinned = _pinned_checkout(store, writer, expected, bound)
        checkout, _ = await _prepare_checkout(store, project, repository, number, expected, pinned)
        store.set_setting("pr-apply-checkout:" + writer["id"], str(checkout))
        return store.update("run", run["id"], pr_followup={**scope, "path": str(checkout)}, touch=False)


def proposal_source(store, run):
    if run.get("pr_followup"):
        return followup_source(store, run)[1]
    return orchestration.source_record(store, run)


def require_checkout(store, proposal):
    expected = proposal["feedback_target"]
    project = store.get("project", proposal["project_id"])
    run = store.get("run", proposal["run_id"])
    sensor = proposal_source(store, run)
    root = github_worktrees.project_root(project, sensor["repository"], expected)
    pinned = (proposal.get("applied_checkout") or (run.get("pr_followup") or {}).get("path")
              or store.setting("pr-apply-checkout:" + run["id"], None))
    return github_worktrees.check(root, Path(pinned) if pinned else root, expected)


async def verify_remote(store, proposal):
    """Check on approval. A connectivity failure keeps the original draft available."""
    from . import drafts, github_inbox

    run = store.get("run", proposal["run_id"])
    sensor = proposal_source(store, run)
    repository, number = repo_name(sensor["repository"]), sensor["subject_number"]
    if type(number) is not int or number <= 0:
        raise Problem(409, "The saved draft has no verifiable pull request number.")
    expected = proposal["feedback_target"]
    project = store.get("project", proposal["project_id"])
    async def confirm_head():
        try:
            pull, _ = await asyncio.to_thread(github_inbox.gh_json, f"/repos/{repository}/pulls/{number}")
        except SourceError as exc:
            raise Problem(409, "GitHub could not confirm the current PR head. The draft is saved. Retry when connected.") from exc
        if not isinstance(pull, dict) or pull.get("state") not in {"open", "closed"}:
            raise Problem(409, "GitHub did not confirm the pull request status. The draft is saved.")
        if pull["state"] == "closed" or target(pull) != expected:
            reason = ("The PR was merged." if pull.get("merged") or pull.get("merged_at") else
                      "The PR was closed." if pull["state"] == "closed" else "The PR head changed. Review the current revision.")
            with store.transaction():
                for item in store.items("approval", run_id=run["id"]):
                    if item.get("feedback_target") == expected and item["status"] == "pending" and not drafts.recover_pr_receipt(store, item):
                        detail = reason + (" The earlier interrupted write could not be confirmed." if item.get("applying") else "")
                        store.update("approval", item["id"], status="stale", applying=False, description=detail)
            raise Problem(409, reason)
    # Multiple buttons/windows can approve different files from the same run at once.
    async with _checkout_lock(store, project, repository, number):
        current = store.get("approval", proposal["id"])
        if current["status"] != "pending" or drafts.recover_pr_receipt(store, current):
            return
        await confirm_head()
        binding = "pr-apply-checkout:" + run["id"]
        pinned = current.get("applied_checkout") or (run.get("pr_followup") or {}).get("path") or store.setting(binding, None)
        if store.get("approval", proposal["id"])["status"] != "pending":
            return
        try:
            candidate, created = await _prepare_checkout(store, project, repository, number, expected, pinned)
        except (OSError, ValueError, RuntimeError) as exc:
            raise CheckoutRequired("The PR worktree is unavailable. The draft is saved. Retry when its folder is accessible.") from exc
        if created:
            # Fetching and materializing the repository can take time. A closed or updated PR must win that race.
            await confirm_head()
        if store.get("approval", proposal["id"])["status"] == "pending":
            store.set_setting(binding, str(candidate))
