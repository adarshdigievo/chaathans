import asyncio
import hashlib
import json
import time
from http.cookies import SimpleCookie
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chaathans import companions
from chaathans.api import create_app
from chaathans.paths import digest

ORIGIN = "http://127.0.0.1"
OWNER = {"authorization": "Bearer owner-token"}


class Runtime:
    def __init__(self):
        self.steered = []
        self.release = False

    def providers(self):
        return [{"id": "test", "available": True}]

    async def run_agent(self, *, prompt, emit, cancel, on_steer_ready, ask, **kwargs):
        async def steer(text):
            self.steered.append(text)
            return True

        await on_steer_ready(steer)
        await emit({"type": "session", "session_id": "local", "steering": True})
        if prompt.endswith("wait here"):
            while not self.release and not cancel.is_set():
                await asyncio.sleep(0.02)
        await emit({"type": "delta", "text": "hello"})
        return {"text": "hello world", "session_id": "local", "stop_reason": "end_turn"}


@pytest.fixture
def runtime():
    return Runtime()


@pytest.fixture
def http(tmp_path, runtime):
    app = create_app(tmp_path / "data", token="owner-token", runtime=runtime)
    with TestClient(app, base_url=ORIGIN) as client:
        yield client


def owner(http, method, path, **kwargs):
    return http.request(method, "/api" + path, headers=OWNER, **kwargs)


def ok(response):
    assert response.is_success, response.text
    return response.json()


def device(http, cookie, method, path, headers=None, **kwargs):
    sent = {"origin": ORIGIN, **({"cookie": cookie} if cookie else {}), **(headers or {})}
    return http.request(method, "/companion/api" + path, headers=sent, **kwargs)


def pair(http, code, name="Pixel", cookie=None):
    response = device(http, cookie, "POST", "/pair", json={"code": code, "name": name})
    # Each device keeps its own cookie. The test sends it explicitly per request.
    http.cookies.clear()
    return response


def cookie_of(response):
    jar = SimpleCookie(response.headers["set-cookie"])
    name, morsel = next(iter(jar.items()))
    return f"{name}={morsel.value}", morsel


def paired(http, projects=None, name="Pixel"):
    code = ok(owner(http, "POST", "/companions/pairings", json={"projects": projects}))["code"]
    response = pair(http, code, name)
    assert response.status_code == 200, response.text
    return cookie_of(response)[0], response.json()["device"]


def project(http, tmp_path, name):
    path = tmp_path / name
    path.mkdir(exist_ok=True)
    return ok(owner(http, "POST", "/projects", json={"path": str(path)}))


def eventually(fn, timeout=10):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        value = fn()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("condition timed out")


def test_import_with_unknown_activity_stays_undated_until_a_new_turn(http):
    store = http.app.state.host.store
    operation = "2026-11-10T09:00:00.000+00:00"
    with store.transaction():
        recent = store.add("chat", title="Recent", project_id=None, created_at="2026-10-31T10:00:00.000+00:00")
        unknown = store.add("chat", title="Undated", project_id=None, created_at=operation,
                            native_import={"imported_at": operation, "last_activity_at": None})
        store.add("message", chat_id=unknown["id"], role="assistant", content="Imported text",
                  imported=True, native_time_unknown=True)
    cookie, _ = paired(http)
    detail = "/chats/" + unknown["id"]
    ok(owner(http, "PATCH", detail, json={"title": "Kept", "sidebar_pinned": True}))
    assert [c["id"] for c in ok(owner(http, "GET", "/state"))["chats"]] == [recent["id"], unknown["id"]]
    listed = ok(device(http, cookie, "GET", "/state"))["chats"]
    assert [(c["id"], c["updated_at"]) for c in listed] == [(recent["id"], recent["updated_at"]), (unknown["id"], None)]
    opened = ok(device(http, cookie, "GET", detail))
    assert opened["updated_at"] is None and opened["messages"][0]["native_time_unknown"] is True
    ok(owner(http, "POST", detail + "/messages", json={"content": "Continue", "provider": "test"}))
    first = ok(device(http, cookie, "GET", "/state"))["chats"][0]
    assert first["id"] == unknown["id"] and first["updated_at"] != operation and first["updated_at"]


def test_owner_creates_single_use_codes_and_secrets_stay_hashed(http, tmp_path):
    assert http.post("/api/companions/pairings", json={}).status_code == 401
    created = owner(http, "POST", "/companions/pairings", json={})
    assert created.status_code == 201
    pairing = created.json()
    assert pairing["status"] == "pending" and 290 <= pairing["expires_in"] <= 300
    assert ok(owner(http, "GET", "/companions/pairings/" + pairing["id"]))["status"] == "pending"
    assert "code" not in ok(owner(http, "GET", "/companions"))["pairing"]

    # Spacing and case are forgiven so a code can be typed on a phone.
    first = pair(http, pairing["code"].lower().replace("-", " "), name="Pixel")
    assert first.status_code == 200
    cookie, morsel = cookie_of(first)
    assert morsel["httponly"] and morsel["samesite"].lower() == "strict"
    assert morsel["path"] == "/companion/api" and int(morsel["max-age"]) > 86400
    assert first.json()["device"]["grants"] == {"read": True, "steer": False, "approve": False}

    status = ok(owner(http, "GET", "/companions/pairings/" + pairing["id"]))
    assert status["status"] == "paired" and status["device"]["name"] == "Pixel"
    assert pair(http, pairing["code"]).status_code == 410

    secret = cookie.split("=", 1)[1].split(".", 1)[1]
    store = http.app.state.host.store
    rows = [r[0] for r in store.db.execute("SELECT data FROM objects UNION ALL SELECT data FROM settings")]
    raw = companions.normalize(pairing["code"])
    assert not any(secret in r or raw in r or pairing["code"] in r for r in rows)
    saved = store.items("companion")[0]
    assert saved["secret_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert "secret_hash" not in owner(http, "GET", "/companions").text

    # The device credential never opens owner or pairing endpoints.
    for method, path in (("GET", "/state"), ("GET", "/companions"), ("POST", "/companions/pairings")):
        assert http.request(method, "/api" + path, headers={"cookie": cookie}, json={}).status_code == 401
    assert ok(device(http, cookie, "GET", "/session"))["paired"] is True
    assert ok(device(http, None, "GET", "/session"))["paired"] is False
    forged = cookie.rsplit(".", 1)[0] + "." + "x" * len(secret)
    assert device(http, forged, "GET", "/state").status_code == 401


def test_codes_expire_lock_after_wrong_attempts_and_cancel(http, monkeypatch):
    pairing = ok(owner(http, "POST", "/companions/pairings", json={}))
    start = time.time()
    monkeypatch.setattr(companions, "clock", lambda: start + companions.PAIRING_SECONDS + 1)
    assert pair(http, pairing["code"]).status_code == 410
    assert ok(owner(http, "GET", "/companions/pairings/" + pairing["id"]))["status"] == "expired"
    monkeypatch.setattr(companions, "clock", time.time)

    pairing = ok(owner(http, "POST", "/companions/pairings", json={}))
    for _ in range(companions.PAIRING_ATTEMPTS - 1):
        assert pair(http, "0000-0000-0000").status_code == 401
    assert pair(http, "0000-0000-0000").status_code == 410
    assert pair(http, pairing["code"]).status_code == 410
    assert ok(owner(http, "GET", "/companions/pairings/" + pairing["id"]))["status"] == "locked"

    older = ok(owner(http, "POST", "/companions/pairings", json={}))
    newer = ok(owner(http, "POST", "/companions/pairings", json={}))
    assert owner(http, "GET", "/companions/pairings/" + older["id"]).status_code == 404
    assert pair(http, older["code"]).status_code == 401
    assert ok(owner(http, "DELETE", "/companions/pairings/" + newer["id"]))["status"] == "cancelled"
    assert pair(http, newer["code"]).status_code == 410
    assert ok(owner(http, "GET", "/companions"))["devices"] == []


def test_device_reads_only_redacted_data_in_its_projects(http, tmp_path):
    a, b = project(http, tmp_path, "alpha"), project(http, tmp_path, "beta")
    chat_a = ok(owner(http, "POST", "/chats", json={"project_id": a["id"], "title": "Alpha work"}))
    chat_b = ok(owner(http, "POST", "/chats", json={"project_id": b["id"], "title": "Beta work"}))
    loose = ok(owner(http, "POST", "/chats", json={"title": "Loose"}))
    ok(owner(http, "POST", "/memories", json={"content": "Private rule"}))
    store = http.app.state.host.store
    with store.transaction():
        for p in (a, b):
            store.add("watch", project_id=p["id"], name="Schema " + p["name"], kind="local",
                      path=str(Path(p["path"], "schema.json")), enabled=True, last_status="ok",
                      last_checked_at=None, next_check_at=None, interval_seconds=300)

    assert owner(http, "POST", "/companions/pairings", json={"projects": []}).status_code == 422
    assert owner(http, "POST", "/companions/pairings", json={"projects": ["missing"]}).status_code == 422
    cookie, row = paired(http, projects=[a["id"]])
    response = device(http, cookie, "GET", "/state")
    state = ok(response)
    assert response.headers["cache-control"] == "no-store"
    assert str(tmp_path) not in response.text and "Private rule" not in response.text
    assert set(state) == {"device", "host", "preferences", "projects", "chats", "approvals", "watches"}
    assert set(state["preferences"]) == {"theme", "custom_theme", "color_palette", "typography"}
    assert state["projects"] == [{"id": a["id"], "name": "alpha"}]
    assert [c["id"] for c in state["chats"]] == [chat_a["id"]]
    assert [w["name"] for w in state["watches"]] == ["Schema alpha"] and "path" not in state["watches"][0]

    assert ok(device(http, cookie, "GET", "/chats/" + chat_a["id"]))["title"] == "Alpha work"
    for hidden in (chat_b, loose):
        assert device(http, cookie, "GET", "/chats/" + hidden["id"]).status_code == 404
    # No filesystem, settings, provider or extension surface exists for a device.
    for path in (f"/projects/{a['id']}/files", "/preferences", "/providers", "/extensions", "/memories"):
        missing = device(http, cookie, "GET", path)
        assert missing.status_code == 404 and missing.headers["content-type"] == "application/json"
    for path in (f"/projects/{a['id']}/files", "/extensions/discover", "/state", "/digest"):
        assert http.get("/api" + path, headers={"cookie": cookie}).status_code == 401

    # An approval grant never reaches drafts outside the device's projects.
    outside = store.add("approval", kind="file_edit", status="pending", path="beta.py", content="x = 1\n",
                        diff="", title="Edit beta.py", description="Beta", chat_id=chat_b["id"],
                        project_id=b["id"], run_id="none")
    sidebar = store.add("approval", kind="workspace_change", tool="customize_interface", status="pending",
                        value={"kind":"project_sidebar"}, title="Organize project sidebar", description="",
                        content="Full workspace project list", chat_id=chat_a["id"], project_id=a["id"], run_id="none")
    ok(owner(http, "PATCH", "/companions/devices/" + row["id"], json={"approve": True}))
    assert ok(device(http, cookie, "GET", "/state"))["approvals"] == []
    assert ok(device(http, cookie, "GET", "/chats/" + chat_a["id"]))["approvals"] == []
    assert device(http, cookie, "GET", "/approvals/" + sidebar["id"]).status_code == 404
    assert device(http, cookie, "POST", f"/approvals/{sidebar['id']}/approve", json={}).status_code == 404
    assert device(http, cookie, "POST", f"/approvals/{outside['id']}/approve", json={}).status_code == 404
    assert store.get("approval", outside["id"])["status"] == "pending"
    assert http.get("/companion").status_code == 200

    ok(owner(http, "PATCH", "/companions/devices/" + row["id"], json={"projects": None}))
    everything = ok(device(http, cookie, "GET", "/state"))
    assert {c["id"] for c in everything["chats"]} == {chat_a["id"], chat_b["id"], loose["id"]}
    assert ok(device(http, cookie, "GET", "/approvals/" + sidebar["id"]))["detail"] == "Full workspace project list"


def test_steering_needs_a_grant_and_a_running_turn(http, tmp_path, runtime):
    p = project(http, tmp_path, "alpha")
    chat = ok(owner(http, "POST", "/chats", json={"project_id": p["id"]}))
    idle = ok(owner(http, "POST", "/chats", json={"project_id": p["id"]}))
    run = ok(owner(http, "POST", f"/chats/{chat['id']}/messages", json={"content": "wait here"}))["run"]
    eventually(lambda: owner(http, "GET", "/runs/" + run["id"]).json().get("steering"))
    cookie, row = paired(http)

    steer = {"content": "Use fixtures for this test"}
    denied = device(http, cookie, "POST", f"/chats/{chat['id']}/steer", json=steer)
    assert denied.status_code == 403 and runtime.steered == []
    assert owner(http, "PATCH", "/companions/devices/missing", json={"steer": True}).status_code == 404
    assert owner(http, "PATCH", "/companions/devices/" + row["id"], json={"read": False}).status_code == 422
    assert http.patch("/api/companions/devices/" + row["id"], json={"steer": True},
                      headers={"cookie": cookie}).status_code == 401
    assert device(http, cookie, "PATCH", "/devices/" + row["id"], json={"steer": True}).status_code == 404
    granted = ok(owner(http, "PATCH", "/companions/devices/" + row["id"], json={"steer": True}))
    assert granted["grants"] == {"read": True, "steer": True, "approve": False}

    assert ok(device(http, cookie, "GET", "/chats/" + chat["id"]))["steerable"] is True
    sent = ok(device(http, cookie, "POST", f"/chats/{chat['id']}/steer", json=steer))
    assert runtime.steered == ["Use fixtures for this test"]
    assert sent["message"]["mode"] == "steer" and sent["message"]["device"] == "Pixel"
    events = ok(device(http, cookie, "GET", f"/runs/{run['id']}/events"))["events"]
    assert any(e["type"] == "steer" and e["text"] == steer["content"] for e in events)

    # A paired device's existing steering grant does not extend to Full access.
    http.app.state.host.store.update("run", run["id"], permission_mode="full")
    assert not ok(device(http, cookie, "GET", "/chats/" + chat["id"]))["steerable"]
    assert device(http, cookie, "POST", f"/chats/{chat['id']}/steer", json=steer).status_code == 403
    assert runtime.steered == ["Use fixtures for this test"]

    # An idle chat is never started, queued or turned into a saved rule from a device.
    rule = {"content": "Always remember to use tabs in every project"}
    assert device(http, cookie, "POST", f"/chats/{idle['id']}/steer", json=rule).status_code == 409
    store = http.app.state.host.store
    assert store.items("message", chat_id=idle["id"]) == [] and store.items("run", chat_id=idle["id"]) == []
    assert not any("tabs" in m["content"] for m in store.items("memory"))
    assert device(http, cookie, "POST", "/chats", json={"title": "new"}).status_code == 404

    runtime.release = True
    eventually(lambda: owner(http, "GET", "/runs/" + run["id"]).json()["status"] == "completed")
    assert device(http, cookie, "POST", f"/chats/{chat['id']}/steer", json=steer).status_code == 409
    assert len(store.items("run", chat_id=chat["id"])) == 1


def test_approval_grant_covers_drafts_only_and_revocation_blocks_next_decision(http, tmp_path):
    p = project(http, tmp_path, "alpha")
    file = Path(p["path"], "example.py")
    file.write_text("value = 1\n")
    chat = ok(owner(http, "POST", "/chats", json={"project_id": p["id"]}))
    run = ok(owner(http, "POST", f"/chats/{chat['id']}/messages", json={"content": "original task"}))["run"]
    eventually(lambda: owner(http, "GET", "/runs/" + run["id"]).json()["status"] == "completed")
    from chaathans.drafts import create_draft

    store = http.app.state.host.store
    edit = create_draft(store, run, {"path": "example.py", "content": "value = 3\n",
                                     "base_sha256": digest(file.read_bytes())})
    theme = store.add("approval", kind="workspace_change", tool="propose_theme", status="pending",
                      value={"name": "Ink", "mode": "dark", "background": "#101010", "accent": "#55ccbb"},
                      content="{}", title="Use Ink", description="Theme", chat_id=chat["id"],
                      project_id=p["id"], run_id=run["id"])
    cookie, row = paired(http)

    listed = {a["id"]: a for a in ok(device(http, cookie, "GET", "/state"))["approvals"]}
    assert listed[edit["id"]]["device_decidable"] and not listed[edit["id"]]["can_decide"]
    assert "+value = 3" in listed[edit["id"]]["detail"] and "base_sha256" not in listed[edit["id"]]
    assert not listed[theme["id"]]["device_decidable"]
    assert device(http, cookie, "POST", f"/approvals/{edit['id']}/approve", json={}).status_code == 403
    assert file.read_text() == "value = 1\n"

    ok(owner(http, "PATCH", "/companions/devices/" + row["id"], json={"approve": True}))
    approved = ok(device(http, cookie, "POST", f"/approvals/{edit['id']}/approve", json={}))
    assert approved["status"] == "approved" and approved["decided_by_device"] == "Pixel"
    assert file.read_text() == "value = 3\n"
    assert device(http, cookie, "POST", f"/approvals/{edit['id']}/reject", json={}).status_code == 409
    for verb in ("approve", "reject"):
        assert device(http, cookie, "POST", f"/approvals/{theme['id']}/{verb}", json={}).status_code == 403
    assert store.get("approval", theme["id"])["status"] == "pending"
    assert http.app.state.host.preferences()["theme"] == "system"

    second = create_draft(store, run, {"path": "example.py", "content": "value = 4\n",
                                       "base_sha256": digest(file.read_bytes())})
    assert ok(owner(http, "DELETE", "/companions/devices/" + row["id"]))["revoked"] is True
    revoked = device(http, cookie, "POST", f"/approvals/{second['id']}/approve", json={})
    assert revoked.status_code == 401
    assert store.get("approval", second["id"])["status"] == "pending" and file.read_text() == "value = 3\n"
    assert device(http, cookie, "GET", "/state").status_code == 401
    assert ok(device(http, cookie, "GET", "/session"))["paired"] is False
    assert ok(owner(http, "GET", "/companions"))["devices"] == []


def test_device_requests_are_bound_to_the_page_origin(http):
    cookie, _ = paired(http)
    path = "/forget"
    for headers in (
        {"origin": "https://untrusted.example"},
        {"sec-fetch-site": "same-site"},
        {"sec-fetch-site": "cross-site"},
        {"host": "bad.example"},
    ):
        assert device(http, cookie, "POST", path, json={}, headers=headers).status_code == 403
    assert device(http, cookie, "GET", "/state", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    no_origin = http.post("/companion/api" + path, json={}, headers={"cookie": cookie})
    assert no_origin.status_code == 403
    form = device(http, cookie, "POST", path, content=b"x=1",
                  headers={"content-type": "application/x-www-form-urlencoded"})
    assert form.status_code == 415
    unauthenticated = device(http, None, "GET", "/state")
    assert unauthenticated.status_code == 401 and unauthenticated.headers["cache-control"] == "no-store"
    assert ok(device(http, cookie, "GET", "/session", headers={"sec-fetch-site": "same-origin"}))["paired"]


def test_forget_and_repairing_a_browser_replace_its_access(http):
    cookie, first = paired(http, name="Laptop browser")
    code = ok(owner(http, "POST", "/companions/pairings", json={}))["code"]
    again = pair(http, code, name="Laptop browser", cookie=cookie)
    assert again.status_code == 200
    replacement, _ = cookie_of(again)
    devices = ok(owner(http, "GET", "/companions"))["devices"]
    assert [d["id"] for d in devices] == [again.json()["device"]["id"]] and devices[0]["id"] != first["id"]
    assert device(http, cookie, "GET", "/state").status_code == 401

    forgotten = device(http, replacement, "POST", "/forget", json={})
    assert forgotten.status_code == 200 and "Max-Age=0" in forgotten.headers["set-cookie"]
    assert ok(owner(http, "GET", "/companions"))["devices"] == []
    assert device(http, replacement, "GET", "/state").status_code == 401
    assert json.loads(owner(http, "GET", "/companions").text)["pairing"] is None


def test_device_validators_and_on_demand_details_follow_current_grants(http, tmp_path):
    store = http.app.state.host.store
    p = project(http,tmp_path,"alpha")
    chat = ok(owner(http,"POST","/chats",json={"project_id":p["id"]}))
    run = store.add("run",chat_id=chat["id"],project_id=p["id"],status="completed",evidence=[{"content":"private check output"}],
                    options=[{"category":"model","currentValue":"resolved-model","options":[{"value":"private-other-model"}]}])
    draft = store.add("approval",chat_id=chat["id"],project_id=p["id"],run_id=run["id"],kind="file_edit",status="pending",content="private file patch")
    cookie, identity = paired(http,[p["id"]])
    other_project = project(http,tmp_path,"beta")
    other, _ = paired(http,[other_project["id"]])
    headers = {"X-Chaathans-View":"summary"}
    url = "/chats/"+chat["id"]
    initial=device(http,cookie,"GET",url,headers=headers)
    assert initial.is_success and "private" not in initial.text
    assert initial.json()["runs"][0]["evidence_count"]==1
    assert initial.json()["runs"][0]["model"]=="resolved-model"
    assert "detail" not in initial.json()["approvals"][0]
    headers["If-None-Match"]=initial.headers["etag"]
    repeated = device(http,cookie,"GET",url,headers=headers)
    assert repeated.status_code==304 and not repeated.content
    complete=device(http,cookie,"GET",url,headers={"If-None-Match":headers["If-None-Match"]})
    assert complete.status_code==200 and "private check output" in complete.text
    for detail, content in [(f"/runs/{run['id']}","private check output"),(f"/approvals/{draft['id']}","private file patch")]:
        assert content in device(http,cookie,"GET",detail).text
        assert device(http,other,"GET",detail).status_code==404
    assert device(http,other,"GET",url,headers=headers).status_code==404
    access="/companions/devices/"+identity["id"]
    ok(owner(http,"PATCH",access,json={"approve":True}))
    updated=device(http,cookie,"GET",url,headers=headers)
    assert updated.status_code==200 and updated.json()["approvals"][0]["can_decide"]
    ok(owner(http,"PATCH",access,json={"projects":[other_project["id"]]}))
    assert device(http,cookie,"GET",url,headers=headers).status_code==404
    ok(owner(http,"DELETE",access))
    assert device(http,cookie,"GET",url,headers=headers).status_code==401
