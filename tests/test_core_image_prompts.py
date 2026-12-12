import asyncio
import base64
import hashlib

import pytest

from chaathans.browser_evidence import MAX_BYTES, image_references, resolve_images
from chaathans.store import Problem, Store
from test_core_api import Runtime, client, eventually, post

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAucB9Wl6FyAAAAAASUVORK5CYII=")


class ImageRuntime(Runtime):
    async def run_agent(self, *, prompt, images=None, emit, cancel, on_steer_ready, **kwargs):
        self.calls.append((prompt, images or []))

        async def steer(text, *, images=None):
            self.steered.append((text, images or []))
            return True

        await on_steer_ready(steer)
        await emit({"type":"session", "session_id":"local", "steering":True})
        if prompt.endswith("record example"):
            await emit({"type":"tool_image", "title":"Test capture", "mime":"image/png", "data":base64.b64encode(PNG).decode()})
        if prompt.endswith("hold turn"):
            while not self.release and not cancel.is_set():
                await asyncio.sleep(0.01)
        return {"text":"Complete", "session_id":"local", "stop_reason":"end_turn"}


@pytest.mark.parametrize("reviewed", [False, True], ids=["run-screenshot", "reviewed-image"])
def test_recorded_images_resolve_only_from_explicit_user_message_in_same_chat(tmp_path, reviewed):
    runtime = ImageRuntime()
    with client(tmp_path / "host", runtime) as http:
        chat = post(http, "/chats")
        other = post(http, "/chats")
        url = "/chats/" + chat["id"] + "/messages"

        def done(run_id):
            return eventually(lambda: r if (r := http.get("/api/runs/" + run_id).json())["status"] == "completed" else None)

        first = post(http, url, {"content":"record example"})["run"]["id"]
        digest = done(first)["evidence"][0]["image_id"]
        marker = f"[Chaathans image: {first}/{digest}]"
        if reviewed:
            upload = http.post("/api/chats/" + chat["id"] + "/attachments", content=PNG, headers={"Content-Type": "image/png"})
            assert upload.is_success
            marker = upload.json()["marker"]
            assert chat["id"] in marker
        annotation = f"Fix the button at (112,231). {marker} Same capture: {marker}"
        assert runtime.calls[-1][1] == []

        rejected = http.post("/api/chats/" + other["id"] + "/messages", json={"content":annotation})
        assert rejected.status_code == 422
        assert http.get("/api/chats/" + other["id"]).json()["messages"] == []
        missing = http.post("/api" + url, json={"content":f"[Chaathans image: unknown/{digest}]"})
        assert missing.status_code == 422 and missing.json() == rejected.json()

        sent = post(http, url, {"content":annotation})["run"]
        done(sent["id"])
        assert runtime.calls[-1][0].endswith(annotation)
        image = {"reference":marker, "mime":"image/png", "data":PNG}
        assert runtime.calls[-1][1] == [image]

        live = post(http, url, {"content":"hold turn"})["run"]
        eventually(lambda: bool(runtime.calls[-1][0].endswith("hold turn")))
        post(http, url, {"content":annotation, "mode":"steer"})
        assert runtime.steered[-1] == (annotation, [image])
        queued = post(http, url, {"content":annotation, "mode":"queue"})["run"]
        assert queued["status"] == "queued"
        runtime.release = True
        done(live["id"])
        done(queued["id"])
        assert runtime.calls[-1][0].endswith(annotation) and runtime.calls[-1][1] == [image]
        transcript = http.get("/api/chats/" + chat["id"]).json()
        assert base64.b64encode(PNG).decode() not in str(transcript)

        # A selected chat can bring text excerpts into a prompt; its pixels remain private.
        contextual = post(http, "/chats/" + other["id"] + "/messages",
                          {"content":"Summarize that discussion.", "context_chat_ids":[chat["id"]]})["run"]
        done(contextual["id"])
        assert runtime.calls[-1][1] == []


def test_screenshot_attachment_limits_apply_before_images_are_loaded(tmp_path):
    store = Store(tmp_path / "store")
    try:
        source = store.add("run", chat_id="same")
        refs = []
        for index in range(5):
            blob = PNG + bytes([index]) * (MAX_BYTES - len(PNG))
            digest = hashlib.sha256(blob).hexdigest()
            store.db.execute("INSERT INTO run_images VALUES (?,?,?,?)", (source["id"], digest, "image/png", blob))
            refs.append((source["id"], digest))
        assert resolve_images(store, "same", refs[:2]) == []
        with pytest.raises(Problem, match="6 MiB"):
            resolve_images(store, "same", refs[:3])
        with pytest.raises(Problem, match="four"):
            image_references(" ".join(f"[Chaathans image: {run}/{digest}]" for run, digest in refs))
        assert not image_references("http://localhost/sample.png path/to/sample.png [Chaathans image: ../file.png]")
    finally:
        store.close()
