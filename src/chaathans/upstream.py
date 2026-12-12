"""Reconcile a named repository's public release cursor and record local evidence."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import watch_chats
from . import artifacts, github_source
from .drafts import create_draft
from .orchestration import queue_watch
from .paths import project_file, read_file
from .store import Problem, now


def next_time(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def release_inputs(project, request):
    root = Path(project["path"])
    local = {}
    for key in ("path", "sample_path"):
        value = getattr(request, key)
        if value:
            local[key] = project_file(project, value).relative_to(root).as_posix()
            read_file(project, local[key])
        else:
            local[key] = None
    if local["sample_path"] and not local["path"]:
        raise Problem(422, "Choose the local schema that describes the project example.")
    if request.asset_name and (
        "/" in request.asset_name
        or "\\" in request.asset_name
        or not request.asset_name.lower().endswith(".json")
    ):
        raise Problem(422, "Choose a JSON asset by its file name.")
    return local


def register(store, project, request):
    organization = request.organization.lower() if request.organization else None
    if organization and (request.kind != "github_notifications" or request.repository):
        raise Problem(422, "Choose one repository or one organization for this notification watch.")
    repository = None if organization else github_source.repo_name(request.repository)
    local = release_inputs(project, request)
    existing = next((
        w for w in store.items("watch", project_id=project["id"])
        if w.get("kind") == request.kind and not w.get("role_retired")
        and w.get("inbox_mode", "mentions") == request.inbox_mode
        and w.get("organization") == organization
        and w.get("repository") == repository
        and w.get("path") == local["path"]
        and w.get("sample_path") == local["sample_path"]
    ), None)
    if existing:
        # The owner can attach an explicit PR check to the automatic maintainer watch.
        if existing.get("follows_project_role") and request.project_check:
            return store.update("watch", existing["id"], project_check=request.project_check.model_dump())
        raise Problem(409, "This repository source already has a watch.")
    return store.add(
        "watch",
        kind=request.kind,
        inbox_mode=request.inbox_mode,
        research_focus=(request.research_focus or "").strip() or None,
        project_check=request.project_check.model_dump() if request.project_check else None,
        backfill_days=request.backfill_days,
        repository=repository,
        organization=organization,
        name=request.name or repository or organization,
        project_id=project["id"],
        asset_name=request.asset_name,
        **local,
        enabled=True,
        interval_seconds=max(60, request.interval_seconds),
        last_checked_at=None,
        next_check_at=next_time(300),
        last_status="pending",
        last_error=None,
        last_hash=None,
        etag=None,
    )


async def check_release(watches, watch, project, *, manual=False):
    store = watches.store
    identifier = watch["id"]
    retry_at = watch.get("retry_at")
    if retry_at and retry_at > now():
        return {"status": "backoff", "watch": watch, "error": watch["last_error"]}
    schedule = {
        "last_checked_at": now(),
        "next_check_at": next_time(watch["interval_seconds"]),
        "last_error": None,
        "retry_at": None,
    }
    try:
        release, etag = await asyncio.to_thread(github_source.latest, watch["repository"], watch["etag"])
        previous = watch.get("last_release")
        if (
            not release
            or previous
            and release["id"] == previous["id"]
            and release["tag"] == previous["tag"]
        ):
            result = store.update(
                "watch",
                identifier,
                last_status="unchanged",
                etag=etag,
                last_release=release or previous,
                **schedule,
            )
            return {"watch": result, "status": "unchanged"}
        if previous is None and not watch.get("baseline_empty"):
            result = store.update(
                "watch",
                identifier,
                last_status="baseline",
                etag=etag,
                last_release=release,
                last_hash=release["id"],
                **schedule,
            )
            return {"watch": result, "status": "baseline"}
        if (
            previous
            and release.get("published_at")
            and previous.get("published_at")
            and release["published_at"] < previous["published_at"]
        ):
            result = store.update(
                "watch",
                identifier,
                last_status="stale",
                last_error="GitHub returned a release older than the recorded baseline.",
                last_checked_at=schedule["last_checked_at"],
                next_check_at=schedule["next_check_at"],
            )
            return {"watch": result, "status": "stale"}
        data, asset_name, gap = None, None, "No local project schema was selected for comparison."
        old = sample = None
        if watch["path"]:
            data, asset_name, gap = await asyncio.to_thread(
                github_source.schema_asset, watch["repository"], release, watch["asset_name"]
            )
            if data:
                try:
                    old = read_file(project, watch["path"])
                    sample = read_file(project, watch["sample_path"]) if watch["sample_path"] else None
                except Problem as exc:
                    gap = str(exc)
                    data = None
        saved = None
        if data and old is not None:
            saved = {
                "before": artifacts.save(store.directory, old),
                "after": artifacts.save(store.directory, data),
                "sample": artifacts.save(store.directory, sample) if sample is not None else None,
            }
    except github_source.NoPublishedRelease as exc:
        if watch.get("last_release"):
            updated = store.update(
                "watch",
                identifier,
                last_status="stale",
                last_error=str(exc),
                last_checked_at=now(),
                next_check_at=schedule["next_check_at"],
            )
            return {"status": "stale", "watch": updated}
        updated = store.update(
            "watch", identifier, last_status="baseline", baseline_empty=True, **schedule
        )
        return {"status": "baseline", "watch": updated}
    except github_source.SourceError as exc:
        retry = next_time(exc.retry_after)
        result = store.update(
            "watch",
            identifier,
            last_status="error",
            last_error=str(exc),
            retry_at=retry,
            last_checked_at=now(),
            next_check_at=retry,
        )
        return {"status": "error", "watch": result, "error": str(exc)}
    title = f"{watch['repository']} released {release['tag']}"
    with store.transaction():
        pending = next(
            (
                r
                for r in reversed(store.items("run", project_id=project["id"]))
                if r.get("watch_id") == identifier
                and r.get("revision") == release["id"]
                and r["status"] == "interrupted"
            ),
            None,
        )
        if pending:
            chat = store.get("chat", pending["chat_id"])
            run = store.update("run", pending["id"], status="running", snapshots=saved, finished_at=None)
        else:
            chat = watch_chats.ensure(store, watch)
            run = store.add(
                "run",
                title=title,
                project_id=project["id"],
                chat_id=chat["id"],
                watch_id=identifier,
                origin="watch",
                provider="github-release",
                started_on_desktop=False,
                manual_trigger=manual,
                status="running",
                revision=release["id"],
                parent_revision=previous["id"] if previous else None,
                snapshots=saved,
                evidence=[],
                summary="",
                started_at=now(),
                finished_at=None,
            )
        store.update("watch", identifier, last_status="checking", last_checked_at=now())
        store.event(run["id"], {"type": "source", "text": release["url"]})
    evidence = [
        {
            "kind": "source",
            "title": "GitHub release",
            "content": f"{previous['tag'] if previous else 'First published release'} → {release['tag']}\n{release['url']}\nPublished: {release.get('published_at') or 'unavailable'}",
        },
        {
            "kind": "notes",
            "title": "Release notes",
            "content": release["notes"] or "No release notes were published.",
        },
    ]
    outcome = "untested"
    candidate = None
    if saved:
        try:
            trial = await watches.compare_saved(run)
            outcome = trial["outcome"]
            candidate = trial.get("draft")
            evidence.append(
                {
                    "kind": "source",
                    "title": asset_name,
                    "content": f"Release asset SHA-256: {saved['after']}\nProject schema: {watch['path']}",
                }
            )
            evidence.extend(trial["evidence"])
        except asyncio.CancelledError:
            store.update("run", run["id"], status="interrupted", finished_at=now())
            raise
        except (TimeoutError, ValueError, OSError, Problem) as exc:
            gap = str(exc) or "The compatibility worker timed out."
    if gap:
        evidence.append({"kind": "coverage", "title": "Compatibility untested", "content": gap})
    summaries = {
        "passed": "The supported schema compatibility checks passed.",
        "changed": "The release schema changes the project's declared interface.",
        "failed": "A project example failed validation against the release schema.",
        "inconclusive": "The available schema comparison was inconclusive.",
        "untested": "Compatibility is untested. " + (gap or ""),
    }
    summary = f"{title}. {summaries[outcome]}"
    report = f"# {title}\n\n{summary}\n\n" + "\n\n".join(
        f"## {e['title']}\n\n{e['content']}" for e in evidence
    )
    with store.transaction():
        run = store.update(
            "run",
            run["id"],
            status="completed",
            summary=summary,
            evidence=evidence,
            outcome=outcome,
            finished_at=now(),
        )
        store.add("message", role="system", chat_id=chat["id"], run_id=run["id"], content=summary)
        path = f"chaathans-{run['id'][:12]}.md"
        approval = store.add(
            "approval",
            kind="release_report",
            project_id=project["id"],
            chat_id=chat["id"],
            run_id=run["id"],
            watch_id=identifier,
            title="Save release report",
            path=path,
            description=f"Save the captured {release['tag']} report in {project['name']}.",
            revision=release["id"],
            source_path=watch["path"] if saved else None,
            source_hash=saved["before"] if saved else None,
            sample_path=watch["sample_path"] if saved else None,
            sample_hash=saved["sample"] if saved else None,
            status="pending",
            content=report,
        )
        edit = None
        if candidate and watch["sample_path"]:
            try:
                edit = create_draft(
                    store,
                    run,
                    {"path": watch["sample_path"], "content": candidate, "base_sha256": saved["sample"]},
                )
            except (Problem, OSError) as exc:
                store.event(
                    run["id"],
                    {"type": "notice", "text": f"The tested example could not be staged: {exc}"},
                )
        result = store.update(
            "watch",
            identifier,
            last_status=outcome,
            last_hash=release["id"],
            last_release=release,
            last_run_id=run["id"],
            etag=etag,
            **schedule,
        )
        store.event(run["id"], {"type": "result", "text": summary})
        agent_run = queue_watch(store, watch, run, manual_trigger=manual)
    return {
        "watch": result,
        "status": outcome,
        "run": run,
        "approval": approval,
        "edit_approval": edit,
        "agent_run": agent_run,
        "chat": chat,
    }
