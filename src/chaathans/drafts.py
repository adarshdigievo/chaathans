"""Apply explicit agent file proposals against their original local contents."""

import json
import os
import stat
import tempfile
from pathlib import Path

from . import acp_workspace, artifacts, github_drafts, pr_review_source, orchestration
from .acp_workspace import source_path
from .experiment_results import proposal_status
from .paths import digest, file_patch, publish_new_file
from .store import Problem, now


def relative_path(relative):
    path = Path(relative)
    if (
        not source_path(relative)
        or not path.parts
        or path.is_absolute()
        or path.anchor
        or ".." in path.parts
        or any(p.casefold() == ".git" for p in path.parts)
    ):
        raise Problem(422, "Drafts must name a file inside the project.")
    return path


def destination(project, relative):
    path = relative_path(relative)
    root = Path(project["path"])
    target = root / path
    if (
        target.resolve() != target
        or not root.is_dir()
        or any(parent.exists() and not parent.is_dir() for parent in target.parents)
    ):
        raise Problem(
            422, "The draft must use a project directory without symbolic links."
        )
    if target.exists() and (
        not target.is_file()
        or target.stat().st_size > 1024 * 1024
        or target.stat().st_nlink != 1
    ):
        raise Problem(422, "Only regular UTF-8 files of up to 1 MiB can be edited.")
    return target


STALE_DESCRIPTION = "The project file changed after this experiment started. Request a fresh draft before applying this change."
STALE_EVAL = "The evaluation inputs changed or could not be verified. Run a fresh experiment before applying this change."
STALE_ISSUE_EVAL = "The files used to check this issue fix changed or could not be verified. Request a fresh draft."
STALE_CHECKOUT = "This checkout no longer matches the GitHub item. Request a fresh draft."
STALE_FILE = "The project file changed. Request a fresh draft against the current checkout."


def original(path):
    if not path.exists():
        return None
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Problem(422, "Choose a regular file for the proposed edit.")
        body = stream.read(acp_workspace.MAX_FILE + 1)
    if len(body) > acp_workspace.MAX_FILE:
        raise Problem(422, "The original file exceeds the edit limit.")
    return body


def windows_github_base(body, expected):
    """Verify the full pinned LF version against a Git for Windows checkout."""
    if os.name != "nt" or not body or not expected or b"\r\n" not in body or b"\0" in body:
        return False
    return digest(body.replace(b"\r\n", b"\n")) == expected


def checkout_text(path, current, data):
    """Preserve uniform Windows endings while allowing LF shell scripts."""
    if (os.name == "nt" and current and data and b"\r\n" in current
            and b"\n" not in current.replace(b"\r\n", b"") and b"\r" not in data
            and b"\0" not in current and b"\0" not in data
            and Path(path).suffix.lower() not in {".sh", ".bash", ".zsh", ".fish", ".ksh"}
            and not data.startswith(b"#!")):
        # If endings are the entire change, restoring CRLF would discard the edit.
        if current.replace(b"\r\n", b"\n") == data:
            return data
        data = data.replace(b"\n", b"\r\n")
        if len(data) > acp_workspace.MAX_FILE:
            raise Problem(422, "The proposed file exceeds the size limit with Windows line endings.")
    return data


def execute_bits(target):
    # Windows stat infers execute bits from names like run.cmd. These are not
    # writable permissions, and windows_source.snapshot never records them.
    return 0 if os.name == "nt" else target.stat().st_mode & 0o111


def permission_matches(bits, executable):
    # Enabling sets owner execute, disabling clears owner, group and other.
    return bool(bits & stat.S_IXUSR) if executable else bits == 0


def create_draft(store, run, event):
    project = github_drafts.followup_project(store, run)
    path, content = event.get("path"), event.get("content")
    if (
        not isinstance(path, str)
        or not isinstance(content, str)
        or len(content.encode()) > acp_workspace.MAX_FILE
        or "base_sha256" not in event
    ):
        raise Problem(422, "The proposed edit is incomplete or exceeds the supported size.")
    data = content.encode()
    binary = "base64" in event
    if binary:
        encoded = event["base64"]
        if not isinstance(encoded, str) or len(encoded) > 4 * ((acp_workspace.MAX_FILE + 2) // 3):
            raise Problem(422, "Invalid binary edit.")
        try:
            data = pr_review_source.file_bytes({"base64": encoded})
        except ValueError as exc:
            raise Problem(422, "Invalid binary edit.") from exc
        if len(data) > acp_workspace.MAX_FILE:
            raise Problem(422, "The proposed file exceeds the size limit.")
    relative_path(path)
    stale_description = STALE_DESCRIPTION
    feedback = run.get("github_work") == "feedback_fix" or bool(run.get("github_fix_rule"))
    feedback_target = (run.get("pr_followup") or {}).get("target")
    permissions = {}
    if feedback:
        body, feedback_target, was_executable = github_drafts.original(store, run, path)
        matches = bool(feedback_target) and (digest(body) if body is not None else None) == event["base_sha256"]
        stale_description = "The PR source or head branch could not be verified. Inspect the captured patch in this chat."
    elif run.get("github_work") and not matches_github_project(store, run, project):
        matches = False
        stale_description = "This GitHub item belongs to a different checkout. Inspect the captured patch in this chat."
    else:
        try:
            target = destination(project, path)
            body = original(target)
            if "executable" in event and not event.get("delete"):
                permissions["base_execute_bits"] = execute_bits(target) if body is not None else 0
            matches = (digest(body) if body is not None else None) == event["base_sha256"]
            if not matches and run.get("github_work") and not binary and windows_github_base(body, event["base_sha256"]):
                # Bind approval to the actual checkout bytes from this point on.
                event = {**event, "base_sha256": digest(body)}
                matches = True
        except (Problem, OSError, RuntimeError):
            if not (run.get("experiment") or run.get("github_work")):
                raise
            matches = False
    base = event["base_sha256"]
    if matches:
        if "executable" in event and not event.get("delete"):
            enabled = bool(event["executable"])
            permissions["permission_changed"] = (
                was_executable != enabled if feedback
                else not permission_matches(permissions["base_execute_bits"], enabled)
            )
        try:
            old = body.decode() if body is not None else ""
        except UnicodeDecodeError:
            old, binary = "", True
        if not binary and not event.get("delete") and not feedback_target:
            data = checkout_text(path, body, data)
            content = data.decode()
        patch = file_patch(old, content, path if base is not None else "/dev/null",
                           "/dev/null" if event.get("delete") else path)
    elif run.get("experiment") or run.get("github_work"):
        # The private candidate is still reviewable. Never build its diff against
        # unrelated contents that appeared in the owner's checkout during the run.
        patch = event.get("diff", "")
    else:
        raise Problem(409, "The file changed while the agent prepared its draft.")
    if binary:
        patch = "Binary file changed."
    description = f"Apply this file change to {project['name']}." if matches else stale_description
    if matches and feedback_target:
        description = github_drafts.checkout_hint(feedback_target)
    return store.add(
        "approval",
        kind="file_edit",
        delete=bool(event.get("delete")),
        session_key=run.get("session_key"),
        result_sha256=None if event.get("delete") else digest(data),
        **({"executable": bool(event["executable"])} if "executable" in event else {}),
        **permissions,
        project_id=project["id"],
        chat_id=run["chat_id"],
        run_id=run["id"],
        **({"github_work": run["github_work"]} if run.get("github_work") else {}),
        **({"feedback_target": feedback_target} if feedback_target else {}),
        **({"worktree": run["worktree"]} if run.get("worktree") else {}),
        status=proposal_status(store, run) if matches else "stale",
        path=path,
        base_sha256=base,
        content="" if binary else content,
        **({"binary_digest": artifacts.save(store.directory, data)} if binary and not event.get("delete") else {}),
        diff=patch,
        title=f"{'Delete' if event.get('delete') else 'Create' if base is None else 'Edit'} {path}",
        description=description,
    )


def matches_github_project(store, run, project):
    from .pr_checks import checkout_matches

    sensor = orchestration.source_record(store, run)
    watch = {} if run.get("github_feedback_approval_id") else store.get("watch", run["watch_id"])
    return checkout_matches(project, watch, sensor["repository"])


def apply_draft(store, identifier):
    return decide_draft(store, identifier, approve=True)


def evaluation_is_current(store, project, proposal):
    run_id = proposal.get("run_id")
    if not run_id:
        return True
    inputs = store.setting("experiment-inputs:" + run_id, None)
    if not inputs or not (inputs["entries"] or inputs.get("all_files")):
        # Older reports and checks without a recorded suite cannot substantiate a measured result.
        run = store.get("run", run_id)
        return not (run.get("experiment") and any(
            item.get("source") == "experiment_eval" and type(item.get("exit_code")) is int
            for item in run.get("evidence", [])
        ))
    from .experiment_workspace import evaluation_inputs, maintained_snapshot, suite_inputs

    siblings = store.items("approval", run_id=run_id)
    written = [row for row in siblings if row.get("kind") == "file_edit" and row["status"] == "approved"]
    try:
        if proposal.get("github_work") == "issue_fix":
            # A crash can leave another file on disk before its receipt is
            # recorded. Count only an exact completed write in this check.
            # The owner's decision on that separate card stays untouched.
            for row in siblings:
                if (row.get("kind") == "file_edit" and row["status"] == "pending" and row.get("applying")
                        and row.get("github_work") == "issue_fix" and row.get("project_id") == project["id"]
                        and row.get("chat_id") == proposal.get("chat_id") and row.get("feedback_target") is None):
                    # Only inspect a sibling if its write can affect the measured inputs.
                    if not inputs.get("all_files") and not suite_inputs({row["path"]: None}, inputs["entries"]):
                        continue
                    _, _, _, completed = checkout_state(project, row, store)
                    if completed:
                        written.append(row)
        if inputs.get("maintained_sources"):
            applied = {row["path"] for row in written}
            files = maintained_snapshot(project["path"], include=applied)
        else:
            files = acp_workspace.snapshot(project["path"])
    except (OSError, RuntimeError, Problem):
        return False
    if proposal.get("github_work"):
        # A PR worker may receive only its changed files. Tests outside that
        # snapshot did not participate in the measurement.
        from . import artifacts
        run = store.get("run", run_id)
        fixture = orchestration.source_record(store, run).get("source_fixture")
        if not fixture:
            return False
        scoped = set(json.loads(artifacts.read(store.directory, fixture)))
        scoped.update(row["path"] for row in siblings if row.get("kind") == "file_edit")
        files = {path: item for path, item in files.items() if path in scoped}
    executables = set(inputs.get("executables", ()))
    if inputs.get("all_files"):
        current = {path: source["sha256"] for path, source in files.items()}
    else:
        current = evaluation_inputs(files, pinned=inputs["entries"], focus=inputs["focus"])["hashes"]
    expected = dict(inputs["hashes"])
    # The owner may already have applied an evaluated test or fixture from this same experiment.
    for sibling in written:
        path = sibling["path"]
        if inputs.get("all_files") or suite_inputs({path: None}, inputs["entries"]):
            if sibling.get("delete"):
                expected.pop(path, None)
                executables.discard(path)
            else:
                expected[path] = sibling["result_sha256"]
                if sibling.get("executable") and os.name != "nt":
                    executables.add(path)
                elif "executable" in sibling:
                    executables.discard(path)
    return expected == current and (not inputs.get("all_files")
        or executables == {p for p, item in files.items() if item.get("executable")})


def checkout_state(project, proposal, store):
    target = destination(project, proposal["path"])
    current = original(target)
    base = digest(current) if current is not None else None
    # An interrupted write records the final bytes, before Git line-ending normalization.
    recorded_result = proposal.get("applying") and base == proposal.get("result_sha256", base)
    content = None if proposal.get("delete") else proposal["content"].encode()
    if proposal.get("binary_digest"):
        content = artifacts.read(store.directory, proposal["binary_digest"])
    else:
        if (proposal.get("feedback_target") and base != proposal["base_sha256"]
                and windows_github_base(current, proposal["base_sha256"])):
            # A PR can be checked out after the draft was prepared from its Git blob.
            # Keep the raw bytes in current for the final race check before replacement.
            base = proposal["base_sha256"]
        # Do not treat a completed CRLF write as a new request to convert the file to LF.
        if (recorded_result and proposal.get("result_sha256") and content is not None
                and windows_github_base(current, digest(content))):
            content = current
        else:
            content = checkout_text(proposal["path"], current, content)
    changed = base != proposal["base_sha256"]
    # A content-changing Windows write can only be verified by bytes. A
    # POSIX executable flag may have been saved on another platform.
    check_mode = (current is not None and content is not None and "executable" in proposal
                  and not (os.name == "nt" and changed))
    bits = execute_bits(target) if check_mode else None
    # A permission-only replacement leaves the original hash on disk. Recover
    # only when both the reviewed contents and the requested mode reached disk.
    completed = bool(recorded_result) and current == content and (
        permission_matches(bits, proposal["executable"]) if check_mode else changed
    )
    mode_changed = check_mode and bits != proposal.get("base_execute_bits", bits)
    if (changed or mode_changed) and not completed:
        raise Problem(409, "The destination changed. Ask the agent for a fresh draft.")
    return target, current, content, completed


def recover_pr_receipt(store, proposal):
    """Finish a previously approved write that reached disk before the host stopped."""
    if not proposal.get("applying"):
        return False
    try:
        root = github_drafts.require_checkout(store, proposal)
        _, _, _, completed = checkout_state({"path":str(root)}, proposal, store)
    except (OSError, Problem, RuntimeError):
        return False
    if not completed:
        return False
    store.update("approval", proposal["id"], status="approved", applying=False, decided_at=now(), applied_checkout=str(root))
    return True


class WatchRemoved(Problem):
    """Refuse a new write without discarding an interrupted approval."""

    def __init__(self):
        super().__init__(409, "The original watch was removed. No new files can be applied.")


def preserve_recovery_fork(store, watch):
    """Keep the fork mapping only on interrupted writes when deleting a watch."""
    if not watch.get("resolve_fork_parent") or not watch.get("checkout_repository"):
        return
    fork = {key: watch.get(key) for key in ("resolve_fork_parent", "repository", "checkout_repository")}
    rows = store.db.execute("""
        SELECT a.id FROM objects a JOIN objects r ON r.kind='run' AND r.id=json_extract(a.data,'$.run_id')
        WHERE a.kind='approval' AND json_extract(a.data,'$.kind')='file_edit'
          AND json_extract(a.data,'$.github_work')='issue_fix' AND json_extract(a.data,'$.status')='pending'
          AND json_extract(a.data,'$.applying') AND json_extract(r.data,'$.watch_id')=?
    """, (watch["id"],)).fetchall()
    for (identifier,) in rows:
        store.update("approval", identifier, touch=False, recovery_fork=fork)


def issue_checkout_writable(store, run, project, pending):
    """Verify the checkout. A deleted watch allows only reconciling existing writes."""
    from .pr_checks import checkout_matches

    try:
        matched = matches_github_project(store, run, project)
    except Problem as exc:
        if exc.status != 404:
            raise
        receipts = [p for p in pending if p.get("applying")]
        if not receipts:
            raise WatchRemoved() from exc
        repository = orchestration.source_record(store, run)["repository"]
        if all(checkout_matches(project, p.get("recovery_fork", {}), repository) for p in receipts):
            return False
        matched = False
    if not matched:
        raise Problem(409, "Restore the original GitHub checkout and try again. No new files were applied.")
    return True


def verify_destination(store, proposal):
    if proposal.get("feedback_target"):
        github_drafts.require_checkout(store, proposal)
    elif proposal.get("worktree"):
        github_drafts.followup_project(store, proposal)


def decide_draft(store, identifier, *, approve):
    proposal = store.get("approval", identifier)
    if proposal["status"] == ("approved" if approve else "rejected"):
        return proposal
    if proposal["status"] != "pending":
        raise Problem(409, "This draft is no longer pending. Review the latest result.")
    project = store.get("project", proposal["project_id"])
    stale_reason = None
    check_issue = (proposal.get("github_work") == "issue_fix" and (approve or proposal.get("applying"))
                   and not proposal.get("feedback_target"))
    writable = not check_issue or issue_checkout_writable(
        store, store.get("run", proposal["run_id"]), project, [proposal]
    )
    if not approve and (proposal.get("feedback_target") or proposal.get("worktree")) and not proposal.get("applying"):
        return store.update("approval", identifier, status="rejected", decided_at=now())
    try:
        if proposal.get("feedback_target"):
            project = {**project, "path": str(github_drafts.require_checkout(store, proposal))}
        elif proposal.get("worktree"):
            project = github_drafts.followup_project(store, proposal)
        elif approve and proposal.get("github_work") and not check_issue:
            run = store.get("run", proposal["run_id"])
            if not matches_github_project(store, run, project):
                stale_reason = STALE_CHECKOUT
                raise Problem(409, stale_reason)
        target, current, content, completed = checkout_state(project, proposal, store)
        if not completed:
            if not approve:
                return store.update("approval", identifier, status="rejected", applying=False, decided_at=now())
            if not writable:
                raise WatchRemoved()
            if not evaluation_is_current(store, project, proposal):
                stale_reason = STALE_ISSUE_EVAL if proposal.get("github_work") == "issue_fix" else STALE_EVAL
                raise Problem(409, stale_reason)
            store.update("approval", identifier, applying=True,
                         result_sha256=digest(content) if content is not None else None,
                         **({"applied_checkout": project["path"]} if proposal.get("feedback_target") or proposal.get("worktree") else {}))
            if proposal.get("delete"):
                if (
                    current is None
                    or destination(project, proposal["path"]) != target
                    or original(target) != current
                ):
                    raise Problem(409, "The file changed during review.")
                verify_destination(store, proposal)
                target.unlink()
                return store.update(
                    "approval",
                    identifier,
                    status="approved",
                    applying=False,
                    decided_at=now(),
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            destination(project, proposal["path"])
            fd, staged = tempfile.mkstemp(dir=target.parent, prefix=".chaathans-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                if current is None:
                    if proposal.get("executable"):
                        os.chmod(staged, 0o700)
                    verify_destination(store, proposal)
                    publish_new_file(staged, target)
                else:
                    mode = stat.S_IMODE(target.stat().st_mode) & 0o777
                    if "executable" in proposal:
                        mode = mode | stat.S_IXUSR if proposal["executable"] else mode & ~0o111
                    os.chmod(staged, mode)
                    if (
                        destination(project, proposal["path"]) != target
                        or original(target) != current
                        or ("base_execute_bits" in proposal and execute_bits(target) != proposal["base_execute_bits"])
                    ):
                        raise Problem(409, "The destination changed during review.")
                    verify_destination(store, proposal)
                    os.replace(staged, target)
            finally:
                Path(staged).unlink(missing_ok=True)
    except WatchRemoved:
        raise
    except github_drafts.CheckoutRequired:
        if not proposal.get("applying"):
            store.update("approval", identifier, applying=False)
        raise
    except (Problem, FileExistsError, FileNotFoundError, NotADirectoryError, IsADirectoryError, RuntimeError) as exc:
        store.update("approval", identifier, status="stale", applying=False,
                     description=stale_reason or STALE_FILE)
        raise Problem(409, stale_reason or "The destination changed. Ask the agent for a fresh draft.") from exc
    except OSError as exc:
        raise Problem(409, f"Could not apply the file edit: {exc.strerror}.") from exc
    result = store.update(
        "approval", identifier, status="approved", applying=False, decided_at=now()
    )
    if not approve:
        # A crash after replacing the file can leave an earlier approval's receipt unfinished.
        raise Problem(409, "The file was already applied. Its approval has been recorded.")
    return result


def decide_project_files(store, run_id, identifiers, *, approve, issue_fix):
    """Decide only the named local files from one completed experiment or issue fix."""
    run = store.get("run", run_id)
    if issue_fix:
        if (run.get("github_work") != "issue_fix" or run.get("experiment") or run["status"] != "completed"
                or not run.get("project_id") or not run.get("chat_id") or not run.get("source_run_id")):
            raise Problem(409, "Choose a completed GitHub issue fix.")
    elif not run.get("experiment") or run.get("github_work") or run["status"] != "completed":
        raise Problem(409, "Choose a completed local project experiment.")
    project = store.get("project", run["project_id"])
    if len(set(identifiers)) != len(identifiers):
        raise Problem(422, "Choose each file once.")
    requested = [store.get("approval", identifier) for identifier in identifiers]
    if any(p.get("kind") != "file_edit" or not p.get("path") or p.get("run_id") != run_id or
           p.get("project_id") != project["id"] or p.get("chat_id") != run.get("chat_id") or
           p.get("github_work") != run.get("github_work") or p.get("feedback_target") is not None for p in requested):
        raise Problem(422, "Choose only local file changes from this run.")
    closed = {"approved"} if approve else {"rejected", "stale"}
    if any(p["status"] not in closed and p["status"] != "pending" for p in requested):
        raise Problem(409, "A file decision changed. Review the current list before continuing.")
    pending = [p for p in requested if p["status"] == "pending"]

    writable = True
    if issue_fix and pending and (approve or any(p.get("applying") for p in pending)):
        writable = issue_checkout_writable(store, run, project, pending)

    # Check all targets before writing; a later sibling may have changed. A saved
    # Apply intent can also need its receipt repaired after a previous interruption.
    for proposal in list(pending):
        if (not approve or not writable) and not proposal.get("applying"):
            continue
        try:
            _, _, _, completed = checkout_state(project, proposal, store)
        except (Problem, FileNotFoundError, NotADirectoryError, IsADirectoryError, RuntimeError) as exc:
            store.update("approval", proposal["id"], status="stale", applying=False,
                         description=STALE_FILE if issue_fix else STALE_DESCRIPTION)
            raise Problem(409, f"Review {proposal['path']}: its destination changed. No new files were applied.") from exc
        except OSError as exc:
            raise Problem(409, f"Could not check {proposal['path']}: {exc.strerror}. No new files were applied.") from exc
        if completed:
            store.update("approval", proposal["id"], status="approved", applying=False, decided_at=now())
            if not approve:
                raise Problem(409, "A previous Apply already wrote this file. Review the remaining changes.")
            pending.remove(proposal)
    if approve and pending and not writable:
        raise WatchRemoved()
    if approve and pending and not evaluation_is_current(store, project, pending[0]):
        reason = STALE_ISSUE_EVAL if issue_fix else STALE_EVAL
        with store.transaction():
            for proposal in pending:
                store.update("approval", proposal["id"], status="stale", description=reason)
        raise Problem(409, reason + " No new files were applied.")
    if not approve:
        with store.transaction():
            for proposal in pending:
                try:
                    decide_draft(store, proposal["id"], approve=False)
                except Problem:
                    # An independently changed destination never becomes a learned rejection.
                    if store.get("approval", proposal["id"])["status"] != "stale":
                        raise
        return {"status": "closed", "count": len(requested)}
    # Keep each filesystem write and its own durable receipt together. If the owner edits
    # the checkout during the batch, keep completed writes and stop at the first conflict.
    for proposal in sorted(pending, key=lambda p: bool(p.get("delete"))):
        try:
            decide_draft(store, proposal["id"], approve=True)
        except Problem as exc:
            applied = sum(store.get("approval", p["id"])["status"] == "approved" for p in requested)
            raise Problem(exc.status, f"Applied {applied} of {len(requested)} files. Stopped at {proposal['path']}. {exc}") from exc
    return {"status": "approved", "count": len(requested)}


def experiment_draft(store, run, event):
    """Keep successive edits in a disposable chat anchored to the real project file."""
    request = dict(event)
    previous = None
    if run.get("session_key"):
        row = store.db.execute("""
            SELECT data FROM objects WHERE kind='approval' AND json_extract(data,'$.kind')='file_edit'
              AND json_extract(data,'$.project_id')=? AND json_extract(data,'$.session_key')=?
              AND json_extract(data,'$.path')=? ORDER BY seq DESC LIMIT 1
        """, (run["project_id"], run["session_key"], request["path"])).fetchone()
        if row:
            previous = json.loads(row[0])
    if (
        previous
        and previous["status"] in ("preparing", "pending", "rejected")
        and request["base_sha256"] == previous.get("result_sha256")
    ):
        request["base_sha256"] = previous["base_sha256"]
    with store.transaction():
        if request["base_sha256"] is None and request.get("delete"):
            proposal = None
        else:
            proposal = create_draft(store, run, request)
        if previous and previous["status"] in ("preparing", "pending"):
            store.update("approval", previous["id"], status="superseded")
        return proposal
