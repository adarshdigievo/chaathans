from test_core_api import Runtime, client, post


def test_old_key_preference_cannot_enable_an_unsigned_client(tmp_path):
    class SignedOut(Runtime):
        def providers(self):
            return [{"id": "codex", "available": False}]

    runtime = SignedOut()
    with client(tmp_path / "data", runtime) as http:
        host = http.app.state.host
        host.store.set_setting("preferences", {"foreground_credentials": {"codex": "environment"}})
        assert "foreground_credentials" not in host.preferences()
        assert http.patch("/api/preferences", json={"foreground_credentials": {"codex": "environment"}}).status_code == 422
        assert not http.get("/api/state").json()["providers"][0]["available"]
        chat = post(http, "/chats", {"provider": "codex"})
        run = post(http, f"/chats/{chat['id']}/messages", {"content":"hello"})["run"]
        assert run["credential_source"] == "subscription"
        assert not runtime.calls
