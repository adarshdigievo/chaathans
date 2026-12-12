from datetime import datetime, timedelta, timezone

from chaathans.browser_evidence import MAX_BYTES
from chaathans.store import Store
from test_core_api import Runtime, client, eventually, post
from test_core_image_prompts import PNG


def test_review_ownership_and_explicit_reminder_survive_restart(tmp_path):
    root = tmp_path / "state"
    runtime = Runtime()
    with client(root, runtime) as http:
        first, other = post(http, "/chats")["id"], post(http, "/chats")["id"]
        path = f"/api/chats/{first}"
        foreign = f"/api/chats/{other}"
        upload = path + "/attachments"
        headers = {"Content-Type": "image/png"}
        assert http.post(upload, content=b"not an image", headers=headers).status_code == 415
        assert http.post(upload, content=PNG, headers={"Content-Type":"image/jpeg"}).status_code == 415
        assert http.post(upload, content=PNG + bytes(MAX_BYTES), headers=headers).status_code == 413
        item = http.post(upload, content=PNG, headers=headers).json()
        assert item["created"] is True
        assert http.post(upload, content=PNG, headers=headers).json() == {**item, "created": False}
        shot = upload + "/" + item["digest"]
        assert http.get(shot).content == PNG
        assert http.get(foreign + "/attachments/" + item["digest"]).status_code == 404
        assert http.delete(shot).status_code == 204 and http.get(shot).status_code == 404
        assert http.post(upload, content=PNG, headers=headers).json() == item
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        body = {"title":"Review contrast", "content":"Fix the label. " + item["marker"], "due_at":future}
        assert http.post(foreign + "/reminders", json=body).status_code == 422
        assert http.post(path + "/reminders", json=dict(body, due_at="2020-01-01T09:00")).status_code == 422
        reminder = http.post(path + "/reminders", json=body).json()["id"]
        assert http.delete(foreign + "/reminders/" + reminder).status_code == 404
        assert http.delete(shot).status_code == 409
        assert not http.get("/api/state").json()["visual_reminders"]
        assert not http.get(path).json()["messages"]
    store = Store(root)
    try:
        store.update("visual_reminder", reminder, due_at="2026-01-01T00:00:00.000+00:00")
    finally:
        store.close()
    for _ in range(2):
        with client(root, runtime) as http:
            due = eventually(lambda: http.get("/api/state").json()["visual_reminders"])
            assert [item["id"] for item in due] == [reminder]
            messages = http.get(path).json()["messages"]
            assert len(messages) == 1 and messages[0]["role"] == "system"
            assert body["content"] in messages[0]["content"]
            assert not http.get(foreign).json()["messages"]
            assert not runtime.calls
    with client(root, runtime) as http:
        assert http.delete(path + "/reminders/" + reminder).status_code == 204
        assert not http.get("/api/state").json()["visual_reminders"]
        assert http.delete(shot).status_code == 409
