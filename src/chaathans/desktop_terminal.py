"""Start a named command in the owner's sidebar and return its exit status."""

import asyncio
import json
import time
import uuid
from dataclasses import dataclass

from .desktop_requests import DesktopRequests
from .store import Problem
from .terminal_actions import KEY_SERVICE, approval_title, checked_action
from .terminal_failures import FAILURE_KINDS


@dataclass
class TerminalJob:
    run_id: str
    request_id: str
    action: str
    task: asyncio.Task
    started: bool = False
    stop_requested: bool = False


class DesktopTerminal(DesktopRequests):
    def __init__(self, timeout=45, poll_seconds=20, lease_seconds=90, *, previews=None):
        super().__init__("terminal", timeout)
        self.lease_seconds = lease_seconds
        self.poll_seconds = poll_seconds
        self.previews = previews
        self.jobs = {}
        self.last_exits = {}

    async def wait_for_result(self, item):
        # While the user is working in this PTY or its command is running, the
        # desktop advances the deadline. Losing it must also release the MCP job.
        while not item.result.done():
            remaining = item.command["expires_at"] - time.time()
            if remaining <= 0:
                raise TimeoutError
            await asyncio.wait({item.result}, timeout=remaining)
        return item.result.result()

    def heartbeat(self, identifier, started):
        if not self.active_run(identifier):
            return {"active": False}
        command = self.pending[identifier].command
        job = self.jobs.get(command["chat_id"])
        if started:
            command["expires_at"] = time.time() + self.lease_seconds
            if job and job.run_id == command["run_id"]:
                job.started = True
        reply = {"active": True, "expires_at": command["expires_at"]}
        if job and job.run_id == command["run_id"] and job.stop_requested:
            reply["stop_requested"] = True
        return reply

    async def request(self, run, directory, arguments, ask):
        chat_id = run["chat_id"]
        job = self.jobs.get(chat_id)
        if not isinstance(arguments, dict):
            return {"error": "Choose a sidebar terminal action."}
        if self.previews and arguments == {"action": "list_previews"}:
            return {"previews": self.previews.list(chat_id)}
        if self.previews and arguments.get("action") == "stop_preview":
            if set(arguments) != {"action", "preview_id"} or not isinstance(arguments["preview_id"], str):
                return {"error": "Supply the ID of a preview in this chat."}
            try:
                return await self.previews.stop(chat_id, arguments["preview_id"])
            except Problem as exc:
                return {"error": str(exc)}
        arguments = arguments.copy()
        wait = self.poll_seconds
        if "wait_ms" in arguments:
            millis = arguments.pop("wait_ms")
            if type(millis) is not int or not 0 <= millis <= 20_000:
                return {"error": "Choose a wait_ms between 0 and 20000 milliseconds."}
            wait = millis / 1000
        if arguments.get("action") in ("wait", "stop"):
            if set(arguments) != {"action", "request_id"}:
                return {"error": "That terminal request does not belong to this turn."}
            previous = self.last_exits.get(run["id"])
            if previous and previous[:2] == (chat_id, arguments["request_id"]):
                return previous[2].copy()
            if not job or job.run_id != run["id"] or job.request_id != arguments["request_id"]:
                return {"error": "That terminal request does not belong to this turn."}
            if arguments["action"] == "stop":
                if job.action != "run_command" or not job.started:
                    return {"error": "Only a running command started with run_command in this turn can be stopped."}
                if not job.task.done():
                    job.stop_requested = True
        else:
            try:
                fields = checked_action(arguments)
            except ValueError as exc:
                return {"error": str(exc)}
            if job:
                return {"error": "This chat already has a terminal action in progress. Wait for its result."}
            task = asyncio.create_task(self.run_action(run, directory, fields, ask))
            job = self.jobs[chat_id] = TerminalJob(run["id"], uuid.uuid4().hex, fields["action"], task)
        # Native MCP clients have different call deadlines. A slow password entry
        # or owner decision can span calls without asking twice or restarting it.
        task = job.task
        done, _ = await asyncio.wait({task}, timeout=wait)
        if not done:
            status = "stopping" if job.stop_requested else "running" if job.started else "waiting"
            return {"status": status, "request_id": job.request_id,
                    "next_step": "Use wait with this request_id to collect the command's exit status."}
        result = {"error": "The originating run has stopped."} if task.cancelled() else task.result()
        if self.jobs.get(chat_id) is job:
            self.jobs.pop(chat_id)
            if job.action == "run_command" and job.started and "exit_code" in result:
                self.last_exits[run["id"]] = (chat_id, job.request_id, result.copy())
        return result

    def cancel_run(self, run_id):
        self.last_exits.pop(run_id, None)
        super().cancel_run(run_id)
        for chat_id, job in tuple(self.jobs.items()):
            if job.run_id == run_id:
                del self.jobs[chat_id]
                if not job.task.done():
                    job.task.cancel()

    async def run_action(self, run, directory, fields, ask):
        if fields["action"].startswith("git_") and not run.get("project_id"):
            return {"error": "Choose a local Git project for this command."}
        if run.get("permission_mode") == "ask" or fields["action"] == "run_command":
            title = approval_title(fields)
            # The program and every argument belong to this one decision.
            tool = {"kind": "execute", "title": title}
            message = f"Run in the sidebar terminal? {title}"
            if "argv" in fields:
                invocation = {"directory": directory, "argv": fields["argv"]}
                if fields.get("report_failure"):
                    message = f"Run in the sidebar and share a failure category with the agent? {title}"
                    invocation["report_failure"] = True
                if policy := fields.get("keep_alive"):
                    invocation["keep_alive"] = policy
                    message = f"Keep {policy['name']} running after this turn? Review the command, deadline and restart policy. The agent can see the loopback address printed by the server."
                tool["input"] = json.dumps(invocation, ensure_ascii=False, indent=2)
                message += "\n" + tool["input"]
            answer = await ask({
                "kind": "permission", "message": message, "tool": tool,
                "requestedSchema": {
                    "type": "object", "additionalProperties": False, "required": ["option"],
                    "properties": {"option": {"type": "string", "oneOf": [
                        {"const": "allow_once", "title": "Allow this preview" if fields.get("keep_alive") else "Allow once"},
                        {"const": "reject_once", "title": "Decline"},
                    ]}},
                },
            })
            if not isinstance(answer, dict) or answer.get("option") != "allow_once":
                return {"error": "The owner declined this terminal action."}
        if policy := fields.get("keep_alive"):
            if not self.previews:
                return {"error": "Preview recovery is unavailable."}
            try:
                return self.previews.ensure(run, directory, fields["argv"], policy)
            except ValueError as exc:
                return {"error": str(exc)}
        result = await self.submit(run, {"directory": directory, "label": approval_title(fields)[:160], **fields})
        if fields["action"] == "save_credential" and result.get("ok"):
            scope = run.get("project_id") or run["chat_id"]
            result.update(service=KEY_SERVICE, account=f"{scope}:{fields['key_name']}")
        return result

    def finish(self, identifier, reply):
        item = self.claimed_item(identifier)
        # Treat every desktop result as untrusted. Resolve a small numeric code
        # locally, only for the exact invocation the owner allowed.
        share_failure = item.command["action"] == "run_command" and item.command.get("report_failure") is True
        failure = reply.get("failure_code")
        if reply.get("ok") is False:
            result = {"error": "The sidebar terminal could not complete this action. Check its status in Chaathans."}
            if share_failure and type(failure) is int and failure == 6:
                result = {"error": "The executable was not found in this project or on PATH.", "failure_kind": "executable_not_found"}
        elif reply.get("ok") is True and type(code := reply.get("exit_code")) is int and -255 <= code <= 65535:
            job = self.jobs.get(item.command["chat_id"])
            if (reply.get("stopped") is True and job and job.stop_requested
                    and job.run_id == item.command["run_id"]):
                result = {"ok": True, "status": "stopped", "exit_code": code}
            else:
                result = {"ok": code == 0, "exit_code": code}
                if code != 0:
                    result["error"] = "The sidebar command exited unsuccessfully."
                    if share_failure and type(failure) is int and failure in FAILURE_KINDS:
                        result["failure_kind"] = FAILURE_KINDS[failure][0]
        else:
            raise Problem(422, "Report the terminal exit status.")
        item.result.set_result(result)
