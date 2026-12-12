import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from . import watch_chats
from . import artifacts, github_inbox, upstream
from .orchestration import queue_watch, watch_enabled
from .role_watches import scope_current
from .paths import digest, project_file, read_file
from .store import Problem, now


def deadline(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


async def experiment(directory, before, after, sample):
    with TemporaryDirectory(dir=directory, prefix="experiment-") as temp:
        for name, body in (("before", before), ("after", after), ("sample", sample)):
            if body is not None:
                (Path(temp) / name).write_bytes(body)
        if getattr(sys, "frozen", False):
            command = [sys.executable, "_compat", temp]
        else:
            command = [sys.executable, "-I", str(Path(__file__).with_name("compatibility.py")), temp]
        proc = await asyncio.create_subprocess_exec(
            *command,
            cwd=temp,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
            if proc.returncode:
                raise ValueError("The isolated comparison worker stopped.")
            return json.loads(stdout)
        except (asyncio.CancelledError, TimeoutError):
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise


class Watches:
    def __init__(self, store, on_checked=None, providers=None):
        self.store = store
        self.locks = {}
        self.on_checked = on_checked
        self.providers = providers

    async def example_check(self, schema, example):
        try:
            result = await experiment(self.store.directory, schema, schema, example)
        except (TimeoutError, ValueError, OSError):
            result = {}
        return self.example_receipt(result, digest(schema), example)

    @staticmethod
    def example_receipt(result, revision, example):
        verdict = result.get("example_check") or {
            "outcome": "untested",
            "retryable": True,
            "detail": next((e["content"] for e in result.get("evidence", []) if e["kind"] == "check"),
                           "The isolated validator could not finish."),
        }
        return {**verdict, "schema_hash": revision, "sample_hash": digest(example), "checked_at": now()}

    async def create(self, request):
        store = self.store
        project_id = request.project_id
        if request.chat_id:
            if request.kind != "schedule":
                raise Problem(422, "Choose a scheduled instruction for this chat.")
            chat = store.get("chat", request.chat_id)
            if chat.get("archived"):
                raise Problem(409, "Restore this chat before adding a schedule.")
            if project_id is not None and chat.get("project_id") != project_id:
                raise Problem(422, "Choose a chat in the selected project.")
            project_id = chat.get("project_id")
        elif not project_id:
            raise Problem(422, "Choose a chat or project for this watch.")
        project = store.get("project", project_id) if project_id else {}
        if request.kind == "schedule":
            from . import schedules

            return schedules.create(store, request, project)
        if request.notebook_target is not None:
            raise Problem(422, "Choose a scheduled instruction to save results to a notebook.")
        if request.project_check and (
            request.kind != "github_notifications" or request.inbox_mode != "maintainer" or not request.repository
            or request.organization
        ):
            raise Problem(422, "Approve project commands only on a maintainer watch for one named repository.")
        if request.project_check and any(not part or any(not c.isprintable() for c in part) for part in request.project_check.argv):
            raise Problem(422, "Enter a program and separate, nonempty arguments.")
        if request.kind in ("github_release", "github_notifications"):
            watch = upstream.register(store, project, request)
            return (await self.check(watch["id"], manual=True))["watch"]
        if request.kind != "local" or not request.path:
            raise Problem(422, "Choose a local project file or a supported repository source.")
        root = Path(project["path"])
        path = str(project_file(project, request.path).relative_to(root))
        baseline = read_file(project, path)
        sample = receipt = None
        if request.sample_path:
            sample = str(project_file(project, request.sample_path).relative_to(root))
            receipt = await self.example_check(baseline, read_file(project, sample))
        for existing in store.items("watch", project_id=project["id"]):
            if (
                existing.get("kind", "local") == "local"
                and existing.get("path") == path
                and existing.get("sample_path") == sample
            ):
                raise Problem(409, "This specification and example already have a watch.")
        with store.transaction():
            watch = store.add(
                "watch",
                kind="local",
                name=request.name or Path(path).name,
                project_id=project["id"],
                path=path,
                sample_path=sample,
                example_check=receipt,
                interval_seconds=request.interval_seconds,
                enabled=True,
                last_checked_at=now(),
                next_check_at=deadline(request.interval_seconds),
                last_status="baseline",
                last_error=None,
                last_hash=digest(baseline),
            )
            store.set_snapshot(watch["id"], baseline)
        return watch

    def history_example(self, project, watch, sample):
        if project["initiative"] != "high":
            return None
        for previous in reversed(self.store.items("run", project_id=project["id"])):
            saved = previous.get("snapshots", {})
            if (
                previous.get("watch_id") == watch["id"]
                and previous["status"] == "completed"
                and saved.get("sample")
                and saved["sample"] != sample
            ):
                return {"run_id": previous["id"], "sample": saved["sample"]}
        return None

    async def compare_saved(self, run):
        saved = run.get("snapshots")
        if not saved:
            raise Problem(409, "This run has no saved compatibility inputs.")
        directory = self.store.directory
        before = artifacts.read(directory, saved["before"])
        after = artifacts.read(directory, saved["after"])
        sample = artifacts.read(directory, saved["sample"]) if saved["sample"] else None
        result = await experiment(directory, before, after, sample)
        history = run.get("history_example")
        if history:
            prior_sample = artifacts.read(directory, history["sample"])
            prior = await experiment(directory, before, after, prior_sample)
            prior_result = next(
                (e["content"] for e in prior["evidence"] if e["title"] == "Project example"), None
            )
            result["evidence"].append(
                {
                    "kind": "history",
                    "title": "Earlier project example",
                    "content": f"Reused the example from run {history['run_id']}.\n"
                    + (prior_result or "The worker could not validate this example."),
                }
            )
            if prior_result and prior["outcome"] == "failed":
                result["outcome"] = "failed"
        return result

    async def replay(self, identifier):
        run = self.store.get("run", identifier)
        if run.get("origin") != "watch" or run["status"] != "completed":
            raise Problem(409, "Choose a completed compatibility check to replay.")
        try:
            result = await self.compare_saved(run)
        except (TimeoutError, OSError, ValueError) as exc:
            raise Problem(409, "The comparison worker could not replay its saved snapshots.") from exc
        self.store.event(
            identifier,
            {
                "type": "replay",
                "outcome": result["outcome"],
                "text": f"Replayed saved inputs. Result: {result['outcome']}.",
            },
        )
        return {"run_id": identifier, "outcome": result["outcome"], "evidence": result["evidence"]}

    async def check(self, identifier, manual=False):
        result = await self._check(identifier, manual)
        if self.on_checked and result["status"] != "checking":
            self.on_checked(result)
        return result

    async def _check(self, identifier, manual):
        store = self.store
        lock = self.locks.setdefault(identifier, asyncio.Lock())
        if lock.locked():
            return {"status": "checking", "watch": store.get("watch", identifier)}
        async with lock:
            watch = store.get("watch", identifier)
            project = store.get("project", watch["project_id"]) if watch.get("project_id") else {}
            if not scope_current(watch, project):
                return {"status": "paused", "watch": watch}
            if not manual and not watch_enabled(watch, project, store.setting("preferences", {})):
                return {"status": "paused", "watch": watch}
            if watch.get("kind") == "initiative":
                from . import initiative

                return await initiative.check(self, watch, project, manual=manual)
            if watch.get("kind") == "schedule":
                from . import schedules

                return await schedules.check(self, watch, project, manual=manual)
            if watch.get("kind") == "github_notifications":
                if watch.get("inbox_mode", "mentions") in ("maintainer", "contributor", "assigned"):
                    from . import github_roles

                    return await github_roles.check(self, watch, project, manual=manual)
                return await github_inbox.check(self, watch, project, manual=manual)
            if watch.get("kind") == "github_release":
                return await upstream.check_release(self, watch, project, manual=manual)
            if watch.get("last_status") == "checking":
                # Holding this watch's lock rules out a live local comparison.
                for prior in store.items("run", project_id=project["id"], status="running"):
                    if prior.get("watch_id") == identifier and prior.get("provider") == "local-check":
                        store.update("run", prior["id"], status="interrupted", finished_at=now())
            schedule = dict(last_checked_at=now(), next_check_at=deadline(watch["interval_seconds"]))
            due = datetime.fromisoformat(watch["next_check_at"])
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if not manual and datetime.now(timezone.utc) - due >= timedelta(seconds=watch["interval_seconds"]):
                schedule["last_catchup"] = {
                    "due_at": watch["next_check_at"], "checked_at": schedule["last_checked_at"],
                    "detail": "Compared the current file with the saved snapshot. Intermediate file versions were unavailable.",
                }
            try:
                data = read_file(project, watch["path"])
                revision = digest(data)
                sample = read_file(project, watch["sample_path"]) if watch.get("sample_path") else None
                if revision == watch["last_hash"]:
                    if sample is not None:
                        prior_check = watch.get("example_check") or {}
                        if (prior_check.get("sample_hash") != digest(sample)
                                or prior_check.get("schema_hash") != revision
                                or prior_check.get("retryable")
                                or (manual and prior_check.get("outcome") == "untested")):
                            schedule["example_check"] = await self.example_check(data, sample)
                    watch = store.update(
                        "watch", identifier, last_status="unchanged", last_error=None, **schedule
                    )
                    return {"status": "unchanged", "watch": watch}
            except Problem as exc:
                watch = store.update(
                    "watch", identifier, last_status="error", last_error=str(exc), **schedule
                )
                return {"status": "error", "watch": watch, "error": str(exc)}
            old = store.snapshot(identifier)
            saved = {
                "before": artifacts.save(store.directory, old),
                "after": artifacts.save(store.directory, data),
                "sample": artifacts.save(store.directory, sample) if sample is not None else None,
            }
            history = self.history_example(project, watch, saved["sample"])
            with store.transaction():
                pending = next(
                    (
                        r
                        for r in reversed(store.items("run", project_id=project["id"]))
                        if r.get("watch_id") == identifier
                        and r.get("revision") == revision
                        and r["status"] == "interrupted"
                        and r.get("parent_revision") == watch["last_hash"]
                    ),
                    None,
                )
                if pending:
                    run = store.update(
                        "run",
                        pending["id"],
                        status="running",
                        finished_at=None,
                        snapshots=saved,
                        history_example=history,
                    )
                    chat = store.get("chat", run["chat_id"])
                else:
                    chat = watch_chats.ensure(store, watch)
                    run = store.add(
                        "run",
                        project_id=project["id"],
                        chat_id=chat["id"],
                        watch_id=identifier,
                        title=f"Check {watch['name']}",
                        origin="watch",
                        status="running",
                        started_on_desktop=False,
                        manual_trigger=manual,
                        provider="local-check",
                        revision=revision,
                        parent_revision=watch["last_hash"],
                        started_at=now(),
                        finished_at=None,
                        summary="",
                        evidence=[],
                        snapshots=saved,
                        history_example=history,
                    )
                # The completed receipt advances the deadline. An interrupted final
                # write must leave even a manually started comparison eligible for retry.
                schedule["next_check_at"] = schedule["last_checked_at"]
                store.update("watch", identifier, last_status="checking", **schedule)
                store.event(
                    run["id"], {"type": "checkpoint", "text": "Captured local specification snapshots."}
                )
            try:
                result = await self.compare_saved(run)
            except asyncio.CancelledError:
                store.update("run", run["id"], status="interrupted", finished_at=now())
                raise
            except (TimeoutError, OSError, ValueError) as exc:
                result = {
                    "outcome": "inconclusive",
                    "draft": None,
                    "evidence": [
                        {
                            "kind": "check",
                            "title": "Comparison worker",
                            "content": str(exc) or "The worker exceeded its 15 second limit.",
                        }
                    ],
                }
            outcome = result["outcome"]
            summary = {
                "passed": "The compatibility check passed.",
                "changed": "The specification changed a previously declared interface.",
                "failed": "A project example failed validation against the new specification.",
                "inconclusive": "The compatibility check was inconclusive.",
            }[outcome]
            evidence = [
                {
                    "kind": "source",
                    "title": watch["path"],
                    "content": f"Prior SHA-256: {watch['last_hash']}\nCurrent SHA-256: {revision}",
                },
                *result["evidence"],
            ]
            if catchup := schedule.get("last_catchup"):
                evidence.append({"kind": "coverage", "title": "Watch catch-up",
                                 "content": f"Due {catchup['due_at']}. Checked {catchup['checked_at']}. {catchup['detail']}"})
            content = result["draft"]
            ext = "json" if content else "md"
            destination = f"chaathans-{run['id'][:12]}.{ext}"
            if not content:
                content = f"# {watch['name']}\n\n{summary}\n\n" + "\n\n".join(
                    f"## {e['title']}\n\n{e['content']}" for e in evidence
                )
            with store.transaction():
                run = store.update(
                    "run",
                    run["id"],
                    status="completed",
                    outcome=outcome,
                    summary=summary,
                    evidence=evidence,
                    finished_at=now(),
                )
                store.add(
                    "message",
                    role="system",
                    content=summary + f" Compared two snapshots of {watch['path']}.",
                    run_id=run["id"],
                    chat_id=chat["id"],
                )
                approval = store.add(
                    "approval",
                    project_id=project["id"],
                    chat_id=chat["id"],
                    run_id=run["id"],
                    watch_id=identifier,
                    source_path=watch["path"],
                    revision=revision,
                    sample_path=watch.get("sample_path"),
                    sample_hash=digest(sample) if sample is not None else None,
                    title="Save validated example" if result["draft"] else "Save comparison report",
                    description=f"Create {destination} in {project['name']}.",
                    path=destination,
                    status="pending",
                    content=content,
                )
                store.set_snapshot(identifier, data)
                watch = store.update(
                    "watch",
                    identifier,
                    last_status=outcome,
                    last_error=None,
                    last_hash=revision,
                    example_check=self.example_receipt(result, revision, sample) if sample is not None else None,
                    next_check_at=deadline(watch["interval_seconds"]),
                    last_run_id=run["id"],
                )
                store.update("chat", chat["id"])
                store.event(run["id"], {"type": "result", "text": summary})
                agent_run = queue_watch(store, watch, run, manual_trigger=manual)
            return {
                "status": outcome,
                "watch": watch,
                "run": run,
                "agent_run": agent_run,
                "chat": chat,
                "approval": approval,
            }

    def decide(self, identifier, approve):
        store = self.store
        proposal = store.get("approval", identifier)
        if proposal["status"] in ("approved", "rejected"):
            if (proposal["status"] == "approved") == approve:
                return proposal
            raise Problem(409, "This decision has already been recorded.")
        if proposal["status"] == "stale":
            raise Problem(409, "The local source changed after this draft was prepared.")
        if not approve:
            return store.update("approval", identifier, status="rejected", decided_at=now())
        project = store.get("project", proposal["project_id"])
        try:
            valid = not proposal["source_path"] or digest(
                read_file(project, proposal["source_path"])
            ) == (proposal.get("source_hash") or proposal["revision"])
            if proposal["sample_path"]:
                valid = (
                    valid
                    and digest(read_file(project, proposal["sample_path"])) == proposal["sample_hash"]
                )
        except Problem:
            valid = False
        if not valid:
            store.update("approval", identifier, status="stale")
            raise Problem(409, "The source or example changed. Check the watch again.")
        root = Path(project["path"])
        target = root / proposal["path"]
        if target.parent != root or root.resolve() != root:
            raise Problem(409, "The project folder has moved.")
        content = proposal["content"].encode()
        # A same-filesystem hard link publishes the entire draft atomically and never replaces a file.
        with TemporaryDirectory(dir=root, prefix=".chaathans-") as temp:
            staged = Path(temp) / "draft"
            with staged.open("xb") as out:
                out.write(content)
                out.flush()
                os.fsync(out.fileno())
            try:
                os.link(staged, target)
            except FileExistsError:
                if (
                    target.is_symlink()
                    or not target.is_file()
                    or target.stat().st_size != len(content)
                    or target.read_bytes() != content
                ):
                    raise Problem(409, "A different file already occupies the approved destination.")
            except OSError as exc:
                raise Problem(409, f"Could not publish the local draft: {exc.strerror}.") from exc
        return store.update("approval", identifier, status="approved", decided_at=now())
