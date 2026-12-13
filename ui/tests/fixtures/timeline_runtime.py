"""Pause a streamed turn after its tool calls so the browser can inspect it live."""

import asyncio
from pathlib import Path

from test_core_api import Runtime


class TimelineRuntime(Runtime):
    def __init__(self, gate):
        super().__init__()
        self.gate = Path(gate)

    def providers(self):
        return [*super().providers(), {"id": "codex", "available": True}]

    async def wait_for_gate(self, path, cancel):
        async with asyncio.timeout(40):
            while not path.exists() and not cancel.is_set():
                await asyncio.sleep(0.05)

    async def run_agent(self, *, emit, cancel, ask, prompt, **kwargs):
        if prompt.endswith("Illustrate doubling"):
            await emit({"type": "delta", "text": "Doubling multiplies the value by two."})
            result = await emit({"type": "show_visual", "arguments": {
                "title": "Powers of two",
                "html": '<button onclick="this.textContent *= 2">2</button>',
            }})
            assert result.get("ok")
            await self.wait_for_gate(self.gate, cancel)
            return {"text": "Doubling multiplies the value by two.", "stop_reason": "end_turn"}
        if prompt.endswith("Check the release notes and suggest a chat rule"):
            await emit({"type": "tool", "kind": "read", "id": "notes", "title": "Read release notes", "status": "completed"})
            await emit({"type": "workspace_proposal", "proposal": {"tool": "propose_rule", "arguments": {
                "scope": "chat", "content": "Include the release date in each entry.",
            }}})
            await self.wait_for_gate(self.gate.with_name("continue-after-memory"), cancel)
            await emit({"type": "reasoning", "text": "Check the version numbers."})
            await emit({"type": "tool", "kind": "execute", "id": "versions", "title": "Compare release tags", "status": "completed"})
            await self.wait_for_gate(self.gate, cancel)
            answer = "Release tags match the notes."
            await emit({"type": "delta", "message_id": "final", "text": answer})
            return {"text": answer, "stop_reason": "end_turn"}
        if prompt.endswith("Choose rollout options"):
            await emit({"type": "session", "session_id": "choices"})
            await ask({"kind": "permission", "message": "Run the staging check?",
                       "requestedSchema": {"type": "object", "properties": {"option": {
                           "oneOf": [{"const": "once", "title": "Allow once"}, {"const": "no", "title": "Reject"}]
                       }}, "required": ["option"]}})
            answer = await ask({"kind": "elicitation", "message": "Which stage should I test?",
                                "requestedSchema": {"type": "object", "properties": {
                                    "stage": {"type": "string", "title": "Stage name"}
                                }, "required": ["stage"]}})
            result = "Checked stage " + answer["stage"] if isinstance(answer, dict) else "No stage selected."
            await emit({"type": "delta", "message_id": "final", "text": result})
            return {"text": result, "session_id": "choices", "stop_reason": "end_turn"}
        await emit({"type": "delta", "message_id": "intro", "text": "I’ll check the "})
        await emit({"type": "delta", "message_id": "intro", "text": "engine list."})
        await emit({"type": "tool", "kind": "execute", "id": "list", "title": "List engines", "status": "in_progress"})
        await emit({"type": "delta", "message_id": "update", "text": "I found two engines."})
        await emit({"type": "tool", "id": "list", "status": "completed"})
        await emit({"type": "reasoning", "text": "Check each engine separately."})
        await emit({"type": "tool", "kind": "execute", "id": "smoke", "title": "Run engine checks", "status": "completed"})
        await self.wait_for_gate(self.gate, cancel)
        answer = "Both engine checks passed."
        await emit({"type": "delta", "message_id": "final", "text": answer})
        return {"text": answer, "stop_reason": "end_turn"}
