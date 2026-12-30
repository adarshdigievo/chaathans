"""A native ACP turn can outlive the idle interval while doing work or asking its owner."""

import asyncio
import sys

import pytest

from chaathans import agent_runtime
from chaathans.acp_transport import AgentError, Connection, process_group


ADAPTER = r"""
import sys,json,time
def send(**values):
 print(json.dumps(dict(jsonrpc="2.0",**values)),flush=True)
print("ready",flush=True)
msg=json.loads(sys.stdin.readline())
sid=msg["params"]["sessionId"]; mode=msg["params"]["prompt"][0]["text"]
def update(kind,session=sid,**fields):
 send(method="session/update",params={"sessionId":session,"update":{"sessionUpdate":kind,**fields}})
if mode=="progress":
 for i in range(7):
  time.sleep(.06)
  update("agent_thought_chunk" if i%2 else "agent_message_chunk", content={"type":"text","text":str(i)})
elif mode=="idle":
 for i in range(12):
  update("usage_update",used=i,size=300)
  update("agent_message_chunk",session="unrelated",content={"type":"text","text":"working"})
  update("tool_call_update",toolCallId="existing",status="in_progress")
  update("plan",entries=[{"content":"one unchanging plan"}])
  time.sleep(.06)
elif mode=="tool":
 for i in range(7):
  time.sleep(.06)
  update("tool_call_update",toolCallId="real",status="in_progress",content=[{"type":"content","content":{"type":"text","text":str(i)}}])
elif mode in ("terminal", "saturated", "snapshot", "unchanged", "growing", "clipped"):
 start="fixture-private"*3200 if mode=="saturated" else "x"*(32001 if mode in ("growing","clipped") else 1100)
 update("tool_call",toolCallId="term",rawInput={"command":"fixture"},rawOutput={"stdout":start})
 for i in range(7):
  time.sleep(.06)
  if mode in ("terminal", "saturated"):
   update("tool_call_update",toolCallId="term",_meta={"terminal_output_delta":{"terminal_id":"term","data":"fixture-private"}})
  elif mode in ("growing","clipped"):
   update("tool_call_update",toolCallId="term",rawOutput={"stdout":start+("x"*(i+1) if mode=="growing" else "")})
  else:
   update("tool_call_update",toolCallId="term",rawOutput={"stdout":"x"*1100+(str(i) if mode=="snapshot" else "")})
elif mode=="owner":
 send(id="question",method="elicitation/create",params={"sessionId":sid,"mode":"form","message":"Which room?","requestedSchema":{"type":"object"}})
 answer=json.loads(sys.stdin.readline());assert answer["id"]=="question"
elif mode=="disconnect":
 sys.exit()
elif mode=="stop":
 update("agent_message_chunk",content={"type":"text","text":"started"})
 time.sleep(8)
send(id=msg["id"],result={"stopReason":"end_turn"})
time.sleep(.05)
"""


@pytest.mark.parametrize(
    "mode", ["progress", "tool", "idle", "owner", "disconnect", "stop", "terminal", "saturated", "snapshot",
             "unchanged", "growing", "clipped"]
)
def test_real_transport_uses_activity_and_waits_for_owner(tmp_path, monkeypatch, mode):
    # The disconnect case needs to observe EOF even if process exit takes longer
    # than the short idle interval used to exercise activity tracking.
    if mode != "disconnect":
        monkeypatch.setattr(agent_runtime, "PROMPT_IDLE_SECONDS", 0.24)

    async def check():
        session = agent_runtime.Session("test", tmp_path, tmp_path, False, False, {})
        session.id = "here"
        touched = asyncio.Event()

        async def emit(_event):
            touched.set()

        async def ask(form):
            assert form["message"] == "Which room?"
            await asyncio.sleep(0.5)
            return {"option": "first"}

        session.emit = emit
        session.ask = ask
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            ADAPTER,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            **process_group(),
        )
        # Interpreter startup on a busy host can exceed the prompt's idle budget.
        try:
            assert (await asyncio.wait_for(child.stdout.readline(), 10)).strip() == b"ready"
        except BaseException:
            if child.returncode is None:
                child.kill()
            await child.wait()
            raise
        credential = "fixture-private" if mode in ("terminal", "saturated") else None
        conn = session.conn = Connection(child, session.notify, session.handle, credential=credential)
        try:
            task = asyncio.create_task(
                session.request_prompt([{"type": "text", "text": mode}])
            )
            if mode == "stop":
                await asyncio.wait_for(touched.wait(), 1)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif mode in ("idle", "unchanged", "clipped"):
                with pytest.raises(AgentError, match="stopped reporting activity"):
                    await task
            elif mode == "disconnect":
                with pytest.raises(AgentError, match="disconnected"):
                    await asyncio.wait_for(task, 10)
            else:
                assert (await task)["stopReason"] == "end_turn"
            assert session.prompt_deadline is None and not conn.pending
        finally:
            await conn.close()

    asyncio.run(check())
