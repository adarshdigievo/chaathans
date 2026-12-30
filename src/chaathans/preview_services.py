"""Own explicitly retained terminal previews beyond the originating agent turn."""

import asyncio
import json
import math
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from .store import Problem

ACTIVE_STATES = {"starting", "running", "retrying", "stopping"}
DEFAULT_DELAY = 2
# Keep only a loopback origin printed by the server. Discard paths, queries,
# credentials, and all other terminal output. A delimiter prevents partial ports.
LOCAL_ORIGIN = re.compile(rb"https?://(?:localhost|127\.0\.0\.1|\[::1\]):([0-9]{1,5})(?=[/\s?#\x1b]|$)", re.I)



def recovery_policy(value):
    if not isinstance(value, dict) or set(value) - {"name", "until", "max_restarts"}:
        raise ValueError("Specify a preview name, optional deadline and optional restart count.")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 160:
        raise ValueError("Give this preview a short, recognizable name.")
    count = value.get("max_restarts")
    if count is not None and (type(count) is not int or count < 0):
        raise ValueError("Use a nonnegative restart count, or null to retry until stopped.")
    until = value.get("until")
    if until is not None:
        try:
            parsed = datetime.fromisoformat(until)
            if parsed.tzinfo is None or parsed <= datetime.now(UTC):
                raise ValueError
            until = parsed.astimezone(UTC).isoformat()
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Choose a future deadline with its time zone.") from None
    return {"name": name.strip(), "until": until, "max_restarts": count}


def public(record):
    return {key: record.get(key) for key in (
        "id", "name", "status", "until", "max_restarts", "restarts", "next_retry", "exit_code", "reported_origin"
    )}


@dataclass
class Worker:
    wake: asyncio.Event
    task: asyncio.Task | None = None


class PreviewServices:
    def __init__(self, store):
        self.store = store
        self.workers = {}
        self.closing = False

    def list(self, chat_id):
        return [public(p) for p in self.store.items("preview", chat_id=chat_id) if p["status"] in ACTIVE_STATES]

    def ensure(self, run, directory, argv, policy):
        if self.closing:
            raise ValueError("Chaathans is closing.")
        # A delayed approval can outlive the requested deadline.
        policy = recovery_policy(policy)
        for entry in self.store.items("preview", chat_id=run["chat_id"]):
            if entry["status"] in ACTIVE_STATES and entry["name"].casefold() == policy["name"].casefold():
                if entry["directory"] == str(directory) and entry["argv"] == argv and all(entry[k] == v for k, v in policy.items()):
                    return public(entry)
                raise ValueError("A preview with that name is already active. Stop it before changing its command or recovery policy.")
        entry = self.store.add("preview", chat_id=run["chat_id"], project_id=run.get("project_id"),
                               directory=str(directory), argv=argv, status="starting", restarts=0,
                               worktree=run.get("worktree"), pr_followup=run.get("pr_followup"),
                               next_retry=None, exit_code=None, **policy)
        self.schedule(entry)
        return public(entry)

    def restore(self):
        self.closing = False
        for entry in self.store.items("preview"):
            if entry["status"] in ACTIVE_STATES:
                self.schedule(entry)

    def schedule(self, entry):
        worker = Worker(asyncio.Event())
        self.workers[entry["id"]] = worker
        worker.task = asyncio.create_task(self.supervise(entry, worker))

    async def stop(self, chat_id, identifier):
        entry = self.store.get("preview", identifier)
        if entry["chat_id"] != chat_id:
            raise Problem(404, "Preview was not found in this chat.")
        if entry["status"] in ACTIVE_STATES:
            if entry["status"] != "stopping":
                self.store.update("preview", identifier, status="stopping")
            worker = self.workers.get(identifier)
            if worker:
                worker.wake.set()
                await asyncio.shield(worker.task)
            else:
                self.finish(entry, "stopped", "Stopped by you.")
        return public(self.store.get("preview", identifier))

    async def close(self):
        self.closing = True
        workers = list(self.workers.values())
        for worker in workers:
            worker.wake.set()
        await asyncio.gather(*(worker.task for worker in workers))

    def finish(self, entry, status, message):
        with self.store.transaction():
            self.store.update("preview", entry["id"], status=status, next_retry=None)
            self.store.add("message", role="system", chat_id=entry["chat_id"], run_id=None,
                           content=f"{entry['name']}: {message}")
            self.store.update("chat", entry["chat_id"])

    async def read_origin(self, identifier, stream):
        tail = b""
        found = False
        while chunk := await stream.read(8192):
            if found:
                continue
            sample = tail + chunk
            for match in LOCAL_ORIGIN.finditer(sample):
                if match.end() < len(sample) and 0 < int(match[1]) < 65536:
                    self.store.update("preview", identifier, reported_origin=match[0].decode("ascii"))
                    found = True
                    break
            tail = sample[-128:]

    async def supervise(self, entry, worker):
        identifier = entry["id"]
        process = None
        exit_task = None
        ready_task = None
        output_task = None
        final = None
        wake_task = asyncio.create_task(worker.wake.wait())
        deadline = datetime.fromisoformat(entry["until"]).timestamp() if entry["until"] else math.inf
        try:
            while True:
                entry = self.store.get("preview", identifier)
                if entry["status"] == "stopping":
                    final = ("expired", "The requested preview period ended.") if entry.get("expired") else ("stopped", "Stopped by you.")
                    return
                if time.time() >= deadline:
                    self.store.update("preview", identifier, status="stopping", expired=True)
                    final = ("expired", "The requested preview period ended.")
                    return
                if self.closing:
                    return
                if process is None:
                    retry = entry["next_retry"]
                    if retry and retry > time.time():
                        await asyncio.wait({wake_task}, timeout=min(retry, deadline) - time.time())
                        continue
                    self.store.update("preview", identifier, status="starting", next_retry=None, reported_origin=None,
                                      restarts=entry["restarts"] + int(retry is not None))
                    # The sidebar worker tears down its PTY and descendants on stdin
                    # EOF, including if the host is killed. Project output stays private.
                    if binding := entry.get("worktree") or entry.get("pr_followup"):
                        from .github_drafts import followup_project

                        try:
                            project = await asyncio.to_thread(followup_project, self.store, entry)
                            if entry.get("worktree"):
                                chat = self.store.get("chat", entry["chat_id"])
                                if chat.get("worktree") != binding or chat.get("project_id") != entry["project_id"]:
                                    raise ValueError("Chat moved")
                            if str(project["path"]) != entry["directory"]:
                                raise ValueError("Checkout moved")
                        except (Problem, ValueError, OSError):
                            final = ("failed", "The approved checkout changed. Review the preview command again.")
                            return
                        if self.closing or self.store.get("preview", identifier)["status"] == "stopping":
                            return
                        if time.time() >= deadline:
                            continue  # Verification can outlast the approved preview period.
                    command = [sys.executable]
                    if not getattr(sys, "frozen", False):
                        command += ["-I", "-m", "chaathans.cli"]
                    command += ["_desktop-agent-terminal", "run_command", entry["directory"],
                                entry["chat_id"], "", json.dumps(entry["argv"]), "100", "28"]
                    process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
                                  stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    output_task = asyncio.create_task(self.read_origin(identifier, process.stdout))
                    ready_task = asyncio.create_task(process.stderr.readline())
                    exit_task = asyncio.create_task(process.wait())
                # Re-evaluate wall time after natural sleep or a clock adjustment.
                signals = {exit_task, wake_task}
                if ready_task:
                    signals.add(ready_task)
                await asyncio.wait(signals, timeout=min(30, max(0, deadline - time.time())),
                                   return_when=asyncio.FIRST_COMPLETED)
                if self.closing or wake_task.done() or time.time() >= deadline:
                    continue
                if ready_task and ready_task.done():
                    if ready_task.result() == b"READY\n" and not exit_task.done():
                        self.store.update("preview", identifier, status="running")
                    ready_task = None
                if not exit_task.done():
                    continue
                if ready_task:
                    await ready_task
                    ready_task = None
                await output_task
                output_task = None
                code = exit_task.result()
                process.stdin.close()
                process = None
                exit_task = None
                entry = self.store.update("preview", identifier, exit_code=code, reported_origin=None)
                if entry["status"] == "stopping" or self.closing:
                    continue
                limit = entry["max_restarts"]
                if limit is not None and entry["restarts"] >= limit:
                    attempts = entry["restarts"]
                    label = "restart" if attempts == 1 else "restarts"
                    final = ("failed", f"Server exited with code {code} after {attempts} {label}. Recovery stopped.")
                    return
                delay = min(60, DEFAULT_DELAY * 2 ** min(entry["restarts"], 6))
                with self.store.transaction():
                    self.store.update("preview", identifier, status="retrying", next_retry=time.time() + delay,
                                      warned=bool(entry.get("warned") or entry["restarts"]))
                    if entry["restarts"] and not entry.get("warned"):
                        self.store.add("message", role="system", chat_id=entry["chat_id"], run_id=None,
                                       content=f"{entry['name']} exited again (code {code}). Chaathans will retry in "
                                               f"{delay:g}s. You can stop recovery in this chat.")
                        self.store.update("chat", entry["chat_id"])
        except (OSError, ValueError, RuntimeError) as error:
            final = ("failed", f"Chaathans could not run the preview ({type(error).__name__}).")
        finally:
            wake_task.cancel()
            if process is not None:
                process.stdin.close()
                await process.wait()
            signals = [t for t in (ready_task, exit_task, output_task, wake_task) if t]
            await asyncio.gather(*signals, return_exceptions=True)
            if final is None and self.store.get("preview", identifier)["status"] == "stopping":
                final = ("stopped", "Stopped by you.")
            if final:
                self.finish(entry, *final)
            self.workers.pop(identifier, None)
