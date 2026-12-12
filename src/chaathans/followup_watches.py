"""Turn a measured project finding into one owner-reviewed upstream release watch."""

import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError

from . import acp_workspace, github_source, upstream
from .models import WatchCreate
from .paths import digest, project_file, read_file
from .store import Problem, now


def shareable_text(project, source_path):
    if not isinstance(source_path, str) or not acp_workspace.source_path(source_path):
        raise Problem(422, "Cite a shareable file in this project that links to the upstream repository.")
    target = project_file(project, source_path)
    if target != Path(project["path"]) / source_path or target.stat().st_nlink != 1:
        raise Problem(422, "Cite a regular project document.")
    source = read_file(project, source_path).decode()
    if acp_workspace.SECRET.search(source):
        raise Problem(422, "Choose another source document.")
    return source


def source_reference(project, source_path, repository):
    source = shareable_text(project, source_path)
    for number, line in enumerate(source.splitlines(), 1):
        # Consume whole links so a URL inside a redirect or a query is never a citation.
        for candidate in re.finditer(r"""(?<![\w/:#?&%@=.-])https?://[^\s<>()[\]"'`]+""", line, re.I):
            try:
                url = urlsplit(candidate.group().rstrip(".,;:!"))
            except ValueError:
                continue
            if url.scheme != "https" or url.netloc.casefold() != "github.com":
                continue
            path = unquote(url.path)
            parts = path.split("/")
            if len(parts) < 3 or parts[0] or ".." in parts or "\\" in path:
                continue
            target = parts[1] + "/" + parts[2].removesuffix(".git")
            if target.casefold() == repository.casefold():
                return {"path": source_path, "line": number, "sha256": digest(source.encode())}
    raise Problem(422, "The cited file must link to this exact GitHub repository.")


def previous(store, project_id, repository):
    existing = next((w for w in store.items("watch", project_id=project_id)
                     if w.get("kind") == "github_release" and w.get("repository") == repository), None)
    if existing:
        return {"watch_id": existing["id"], "status": "already watched" if existing["enabled"] else "paused"}
    prior = store.db.execute("""
        SELECT id, json_extract(data, '$.status') FROM objects
        WHERE kind='approval' AND json_extract(data, '$.project_id')=?
          AND json_type(data, '$.followup_watch')='object'
          AND json_extract(data, '$.value.repository')=?
          AND (json_extract(data, '$.status') IN ('rejected','pending') OR
               (json_extract(data, '$.status')='deferred' AND json_extract(data,'$.defer_until')>?))
        ORDER BY seq DESC LIMIT 1
    """, (project_id, repository, now())).fetchone()
    return {"approval_id": prior[0], "status": prior[1]} if prior else None


def stage(store, run, args):
    """Save a candidate on the run. Only completion with recorded evidence exposes a decision."""
    try:
        if not (run.get("experiment") and run.get("source_run_id") and run.get("project_id")) or run.get("review_of"):
            raise Problem(422, "Only a project experiment can propose a follow-up release watch.")
        args = dict(args)
        source_path = args.pop("source_path", None)
        evidence_check = args.pop("evidence_check", None)
        if evidence_check is not None and (not isinstance(evidence_check, str) or not 1 <= len(evidence_check) <= 240):
            raise Problem(422, "Choose a recorded check title or suite.")
        allowed = {"kind", "repository", "name", "interval_seconds", "research_focus", "path", "sample_path", "asset_name"}
        if set(args) - allowed or args.get("kind") != "github_release":
            raise Problem(422, "Choose a GitHub release watch in the experiment’s own project.")
        repo = github_source.repo_name(args.get("repository"))
        project = store.get("project", run["project_id"])
        source = source_reference(project, source_path, repo)
        args.setdefault("interval_seconds", 86400)
        request = WatchCreate.model_validate({**args, "repository": repo, "project_id": project["id"]})
        if not (request.research_focus or "").strip() or request.interval_seconds < 60:
            raise Problem(422, "Describe the check to run on a new release and choose an interval of at least one minute.")
        for path in (request.path, request.sample_path):
            if path:
                shareable_text(project, path)
        upstream.release_inputs(project, request)
        if prior := previous(store, project["id"], repo):
            return prior
        pending = run.get("followup_candidate")
        if pending and pending["watch"]["repository"] != repo:
            raise Problem(409, "Each experiment can recommend one upstream watch.")
        store.update("run", run["id"], touch=False, followup_candidate={
            "source": source, "check": evidence_check, "watch": request.model_dump(exclude_none=True, exclude_unset=True)})
        return {"status": "staged", "message": "The owner can decide after Chaathans records a completed check."}
    except ValidationError:
        return {"error": "The watch details could not be validated."}
    except (OSError, TypeError, ValueError, Problem) as exc:
        return {"error": str(exc)}


def finish(store, run):
    draft = run.get("followup_candidate")
    if not draft or run["status"] != "completed":
        return
    checks = [item for item in run.get("evidence", []) if item.get("source") == "experiment_eval"
              and item.get("kind") == "check" and item.get("phase") in {"candidate", "baseline"}
              and type(item.get("exit_code")) is int]
    if name := draft.get("check"):
        checks = [c for c in checks if name in (c.get("suite"), c.get("title"))]
    elif len({c.get("suite") or c["title"] for c in checks}) > 1:
        # An unqualified recommendation cannot borrow a result from an unrelated suite.
        checks = []
    if not checks:
        store.event(run["id"], {"type": "notice", "text": "Follow-up watch skipped. No matching completed check was recorded."})
        return
    value = draft["watch"]
    if any(a.get("followup_watch") for a in store.items("approval", run_id=run["id"])):
        return  # Replaying completion must preserve an earlier decision, even after a deferral expires.
    if previous(store, run["project_id"], value["repository"]):
        return
    project = store.get("project", run["project_id"])
    # Prefer the final candidate check. A failed check is a real finding too.
    check = next((c for c in checks if c["phase"] == "candidate"), checks[0])
    receipt = {"project": project["name"], "source": draft["source"], "check": check["title"], "phase": check["phase"],
               "outcome": "passed" if check["exit_code"] == 0 else "failed", "exit_code": check["exit_code"]}
    row = store.add("approval", kind="workspace_change", tool="propose_watch", value=value, followup_watch=receipt,
                    run_id=run["id"], project_id=run["project_id"], chat_id=run["chat_id"], status="pending",
                    title="Watch releases from " + value["repository"], description=value["research_focus"],
                    content=json.dumps({"watch": value, "evidence": receipt}, indent=2, ensure_ascii=False))
    store.event(run["id"], {"type": "approval", "approval_id": row["id"], "text": row["title"]})


def decide(store, row, approve, *, defer=False):
    """Register locally with the decision in one transaction. The scheduler checks the first release."""
    with store.transaction():
        row = store.get("approval", row["id"])
        if row["status"] != "pending":
            return row
        if defer:
            return store.update("approval", row["id"], status="deferred", decided_at=now(),
                                defer_until=upstream.next_time(7 * 86400))
        if not approve:
            return store.update("approval", row["id"], status="rejected", decided_at=now())
        value = row["value"]
        try:
            project = store.get("project", row["project_id"])
            run = store.get("run", row["run_id"])
            if run["status"] != "completed" or run.get("project_id") != project["id"] or run.get("chat_id") != row["chat_id"]:
                raise Problem(409, "The source experiment has changed.")
            cited = row["followup_watch"]["source"]
            current = source_reference(project, cited["path"], value["repository"])
            if cited.get("sha256") and cited["sha256"] != current["sha256"]:
                raise Problem(409, "The cited project file changed. Review a new watch proposal.")
            if any(w.get("kind") == "github_release" and w.get("repository") == value["repository"]
                   for w in store.items("watch", project_id=project["id"])):
                raise Problem(409, "A watch for this upstream already exists.")
            request = WatchCreate.model_validate(value)
            for path in (request.path, request.sample_path):
                if path:
                    shareable_text(project, path)
            watch = upstream.register(store, project, request)
        except (OSError, ValueError, Problem) as exc:
            return store.update("approval", row["id"], status="stale", description=str(exc))
        store.update("watch", watch["id"], next_check_at=now(), source_run_id=run["id"], source_approval_id=row["id"])
        return store.update("approval", row["id"], status="approved", decided_at=now(), watch_id=watch["id"])
