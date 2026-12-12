"""In-memory, single-consumer requests from a chat to its desktop."""

import asyncio
import time
import uuid
from dataclasses import dataclass

from .store import Problem


@dataclass
class Pending:
    command: dict
    result: asyncio.Future
    claimed: bool = False


class DesktopRequests:
    def __init__(self, surface, timeout):
        self.surface = surface
        self.timeout = timeout
        self.pending = {}

    async def submit(self, run, fields):
        if any(p.command["chat_id"] == run["chat_id"] for p in self.pending.values()):
            return {"error": f"This chat already has a {self.surface} action in progress. Wait for its result."}
        identifier = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        item = self.pending[identifier] = Pending({
            "id": identifier, "chat_id": run["chat_id"], "run_id": run["id"],
            "project_id": run.get("project_id"), "expires_at": time.time() + self.timeout, **fields,
        }, future)
        try:
            return await self.wait_for_result(item)
        except TimeoutError:
            return {"error": f"The Chaathans desktop {self.surface} did not confirm this action in time."}
        finally:
            self.pending.pop(identifier, None)

    async def wait_for_result(self, item):
        return await asyncio.wait_for(item.result, timeout=self.timeout)

    def next_request(self):
        return next((item for item in self.pending.values() if not item.claimed and not item.result.done()
                     and item.command["expires_at"] > time.time()), None)

    def claim(self):
        if item := self.next_request():
            item.claimed = True
            return item.command
        return None

    def cancel_run(self, run_id):
        for item in self.pending.values():
            if item.command["run_id"] == run_id and not item.result.done():
                item.result.set_result({"error": "The originating run has stopped."})

    def active_run(self, identifier):
        item = self.pending.get(identifier)
        if item and item.claimed and not item.result.done() and item.command["expires_at"] > time.time():
            return item.command["run_id"]
        return None

    def claimed_item(self, identifier):
        item = self.pending.get(identifier)
        if not item or item.result.done() or item.command["expires_at"] <= time.time():
            raise Problem(404, f"That {self.surface} request has ended.")
        if not item.claimed:
            raise Problem(409, f"Claim the {self.surface} request before acknowledging it.")
        return item
