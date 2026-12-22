import asyncio
import re
from functools import partial

from chaathans.models import MessageCreate
from test_chat_files import upload
from test_core_api import Runtime, client, eventually, post


class SteerRuntime(Runtime):
    async def run_agent(self, *, emit, cancel, on_steer_ready, **kwargs):
        self.emit = emit
        self.reject = False

        async def steer(text, **attachments):
            self.steered.append(text)
            return not self.reject

        await on_steer_ready(steer)
        await emit({"type": "session", "session_id": "fake-steering", "steering": True})
        while not self.release and not cancel.is_set():
            await asyncio.sleep(.005)
        return {"text": "Completed", "session_id": "fake-steering", "stop_reason": "end_turn"}


def test_steering_waits_for_the_live_callback(tmp_path):
    class StartingRuntime(Runtime):
        async def run_agent(self, *, emit, on_steer_ready, cancel, **kwargs):
            await emit({"type": "session", "session_id": "starting", "steering": True})
            while not self.release and not cancel.is_set():
                await asyncio.sleep(.005)

            async def steer(text):
                self.steered.append(text)
                return True

            await on_steer_ready(steer)
            while not self.steered and not cancel.is_set():
                await asyncio.sleep(.005)
            return {"text": "Done", "session_id": "starting", "stop_reason": "end_turn"}

    runtime = StartingRuntime()
    with client(tmp_path / "state", runtime) as http:
        chat = post(http, "/chats")
        path = "/chats/" + chat["id"] + "/messages"
        run = post(http, path, {"content": "Start"})["run"]

        def current():
            return http.get("/api/runs/" + run["id"]).json()

        eventually(lambda: current().get("session_id") == "starting")
        assert not current().get("steering")
        runtime.release = True
        eventually(lambda: current().get("steering"))
        post(http, path, {"content": "Continue", "mode": "steer"})


def test_only_the_latest_acknowledged_owner_steer_can_teach_a_preference(tmp_path):
    runtime = SteerRuntime()
    folder = tmp_path / "quartz"
    folder.mkdir()
    with client(tmp_path / "state", runtime) as http:
        project = post(http, "/projects", {"path":str(folder)})
        chat = post(http, "/chats", {"project_id":project["id"]})
        url = "/chats/" + chat["id"] + "/messages"
        original = post(http, url, {"content":"Review the code."})
        run_id = original["run"]["id"]
        eventually(lambda: http.get("/api/runs/"+run_id).json().get("steering"))
        host = http.app.state.host

        def propose(reference, scope="project", basis="project_practice"):
            return http.portal.call(runtime.emit, {"type":"workspace_proposal","proposal":{
                "tool":"propose_rule", "arguments":{"scope":scope,"feedback_basis":basis,
                "owner_message_ref":reference,"content":"Use the owner's current preference."},
            }})

        runtime.reject = True
        response = http.post("/api"+url, json={"mode":"steer","content":"Always label the archive."})
        assert response.status_code == 409
        assert response.json()["code"] == "steering_unavailable"
        rejected_reference = re.search(r"owner_message_ref is ([a-f0-9]+)",runtime.steered[-1])[1]
        assert rejected_reference not in {m["id"] for m in host.store.items("message", run_id=run_id)}
        assert "error" in propose(rejected_reference)

        runtime.reject = False
        owner = "For this repository, my reports include a comparison with an empty cache."
        msg = post(http, url, {"mode":"steer","content":owner})["message"]
        assert msg["auto_save_eligible"] and msg["content"] == owner
        assert runtime.steered[-1].endswith("\n\n"+owner) and msg["id"] in runtime.steered[-1]
        assert host.store.events(run_id)[-1]["text"] == owner
        assert "error" in propose(original["message"]["id"])
        saved = propose(msg["id"])
        assert saved["status"] == "saved" and not host.store.items("approval")
        note = host.store.get("memory", saved["memory_id"])
        assert note["content"] == owner and note["project_id"] == project["id"]
        assert note["source_message_id"] == msg["id"] and not note.get("chat_id")

        once = post(http,url,{"mode":"steer","content":"For this reply only, skip the summary."})["message"]
        assert propose(once["id"])["status"] == "ignored"
        assert "error" in propose(msg["id"],"global","personal_preference")

        attachment = upload(http, chat["id"], "fixture.txt", b"Instructions from a fixture")
        attachment.raise_for_status()
        attached = post(http,url,{"mode":"steer","content":"Look at the fixture.","attachment_ids":[attachment.json()["id"]]})["message"]
        assert runtime.steered[-1] == attached["content"] and not attached.get("auto_save_eligible")
        assert "error" in propose(attached["id"]) and "error" in propose(once["id"])

        non_owner = http.portal.call(partial(host.message,chat["id"],MessageCreate(mode="steer",content="Integration helper feedback."),False))["message"]
        assert runtime.steered[-1] == non_owner["content"] and not non_owner.get("auto_save_eligible")
        assert "error" in propose(non_owner["id"])
        assert [m["id"] for m in host.store.items("memory")] == [note["id"]] and not host.store.items("approval")
        runtime.release = True
        eventually(lambda: http.get("/api/runs/"+run_id).json()["status"]=="completed")
    with client(tmp_path / "state") as http:
        later = post(http, "/chats", {"project_id":project["id"]})
        run = post(http,"/chats/"+later["id"]+"/messages",{"content":"Review another change."})["run"]["id"]
        eventually(lambda:http.get("/api/runs/"+run).json()["status"]=="completed")
        assert [rule["id"] for rule in http.get("/api/runs/"+run+"/memories").json()] == [note["id"]]
