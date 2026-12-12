from test_core_api import Runtime, client, eventually, post, project


class Agents(Runtime):
    def providers(self):
        return [
            {"id": name, "available": True} for name in ("codex", "claude", "copilot")
        ]


def finished(http, run, status="completed"):
    return eventually(
        lambda: (
            record
            if (record := http.get("/api/runs/" + run["id"]).json())["status"] == status
            else None
        )
    )


def test_owner_access_is_bound_to_one_agent_and_workspace(tmp_path):
    runtime = Agents()
    root = tmp_path / "state"
    with client(root, runtime) as http:
        catalog = {
            p["id"]: p["permission_modes"] for p in http.get("/api/providers").json()
        }
        assert catalog == {
            "codex": ["auto", "ask", "full"],
            "claude": ["auto", "ask", "full"],
            "copilot": ["auto", "ask", "full"],
        }
        chat = post(http, "/chats", {"provider": "codex"})
        path = "/api/chats/" + chat["id"]
        assert chat["permission_mode"] == "auto"

        def say(**params):
            return http.post(
                path + "/messages", json={"content": "Read fixture", **params}
            )

        assert say(permission_mode="full").status_code == 409
        assert (
            http.patch(
                path, json={"permission_mode": "full", "permission_provider": "claude"}
            ).status_code
            == 409
        )
        first = finished(http, say().json()["run"])
        grant = http.patch(path, json={"permission_mode": "full"}).json()
        assert grant["permission_provider"] == "codex"
        full = finished(http, say().json()["run"])
        assert (
            full["permission_mode"] == "full"
            and runtime.calls[-1]["extensions"]["permission_mode"] == "full"
        )
        assert (
            full["session_key"] != first["session_key"]
            and not full["requested_session_id"]
        )
        assert say(provider="claude", permission_mode="full").status_code == 409
    with client(root, runtime) as http:
        assert http.get(path).json()["permission_provider"] == "codex"
        http.patch(path, json={"permission_mode": "ask"}).raise_for_status()
        assert say(permission_mode="auto").status_code == 409
        third = finished(http, say().json()["run"])
        assert len({r["session_key"] for r in (first, full, third)}) == 3
        switched = http.patch(path, json={"provider": "copilot"}).json()
        assert (
            switched["permission_mode"] == "auto"
            and switched["permission_provider"] is None
        )
        copilot_ask = finished(http, say(permission_mode="ask").json()["run"])
        assert copilot_ask["permission_mode"] == "ask"
        assert say(permission_mode="full").status_code == 409
        copilot_auto = finished(http, say().json()["run"])
        assert runtime.calls[-1]["extensions"]["native_owner_tools"] is True
        http.patch(path, json={"permission_mode": "full"}).raise_for_status()
        copilot_full = finished(http, say().json()["run"])
        assert copilot_full["session_key"] != copilot_auto["session_key"]
        assert runtime.calls[-1]["extensions"]["permission_mode"] == "full"
        p = project(http, tmp_path)
        http.patch(
            "/api/projects/" + p["id"], json={"file_edits": "review"}
        ).raise_for_status()
        assert (
            http.post(
                "/api/chats",
                json={
                    "permission_mode": "full",
                    "provider": "codex",
                    "project_id": p["id"],
                },
            ).status_code
            == 409
        )
        http.patch(
            path, json={"provider": "claude", "permission_mode": "full"}
        ).raise_for_status()
        assert (
            http.patch(path, json={"project_id": p["id"]}).json()["permission_mode"]
            == "auto"
        )
        http.patch(
            "/api/projects/" + p["id"], json={"file_edits": "native"}
        ).raise_for_status()
        config = tmp_path / "project" / ".codex"
        config.mkdir()
        (config / "config.toml").write_text("")
        check = "/api/projects/" + p["id"] + "/check-permissions"
        assert (
            http.post(
                check, json={"provider": "codex", "permission_mode": "full"}
            ).status_code
            == 409
        )
        assert http.post(
            check, json={"provider": "codex", "permission_mode": "ask"}
        ).is_success


def test_changed_permissions_apply_to_new_turns_and_revocation_blocks_queued_full(
    tmp_path,
):
    runtime = Agents()
    with client(tmp_path / "state", runtime) as http:
        chat = post(http, "/chats", {"provider": "codex", "permission_mode": "ask"})
        path = "/api/chats/" + chat["id"]
        active = http.post(path + "/messages", json={"content": "wait here"}).json()[
            "run"
        ]
        eventually(lambda: http.get("/api/runs/" + active["id"]).json().get("steering"))
        http.patch(path, json={"permission_mode": "full"}).raise_for_status()
        assert (
            http.post(path + "/messages", json={"content": "try steering"}).status_code
            == 409
        )
        queued = http.post(
            path + "/messages", json={"content": "Run later", "mode": "queue"}
        ).json()["run"]
        assert queued["permission_mode"] == "full"
        http.patch(path, json={"permission_mode": "auto"}).raise_for_status()
        runtime.release = True
        finished(http, active)
        assert "Confirm Full" in finished(http, queued, "blocked")["summary"]
        assert (
            len(runtime.calls) == 1
            and runtime.calls[0]["extensions"]["permission_mode"] == "ask"
        )
        retry = post(http, "/runs/" + queued["id"] + "/retry")["run"]
        assert finished(http, retry)["permission_mode"] == "auto"
        assert "permission_mode" not in runtime.calls[-1]["extensions"]
        moved = project(http, tmp_path)
        http.patch(path, json={"project_id": moved["id"]}).raise_for_status()
        response = http.post("/api/runs/" + queued["id"] + "/retry")
        assert response.status_code == 409 and "chat moved" in response.text


def test_full_chat_goal_and_one_off_research_use_their_own_permissions(tmp_path):
    runtime = Agents()
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats", {"provider": "codex", "permission_mode": "full"})
        goal = post(
            http,
            f"/chats/{chat['id']}/messages",
            {"content": "/goal Track export pricing"},
        )["goal"]
        eventually(
            lambda: any("Track export pricing" in prompt for prompt in runtime.prompts)
        )
        post(http, "/goals/" + goal["id"] + "/pause")
        watch = post(
            http,
            "/watches",
            {
                "kind": "schedule",
                "name": "Product research",
                "prompt": "Study export pricing.",
                "cron": "0 9 * * 1",
                "timezone": "UTC",
                "chat_id": chat["id"],
            },
        )
        post(http, "/watches/" + watch["id"] + "/check")
        eventually(lambda: any(call["background"] for call in runtime.calls))
        assert all(
            "permission_mode" not in call["extensions"] for call in runtime.calls
        )


def test_copilot_full_only_shown_for_negotiated_installation_and_account(tmp_path):
    from types import SimpleNamespace

    class Native(Agents):
        revision = "older"
        probes = []
        def providers(self):
            return [{"id": "copilot", "available": True, "_catalog_profile": self.revision,
                     "allowance_account": "owner"}]

        class OptionProbe:
            efforts_by_model = {}
            async def read(probe, provider, model, review, identity):
                _, revision = identity
                Native.probes.append(revision)
                modes = ["auto", "full"] if revision == "current" else ["auto"]
                probe.session = SimpleNamespace(copilot_catalog_revision=revision, copilot_permission_modes=modes)
                return []
            async def close(self):
                pass

    runtime = Native()
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats", {"provider": "copilot"})
        endpoint = "/api/chats/" + chat["id"]
        def modes():
            return http.get("/api/providers").json()[0]["permission_modes"]
        assert modes() == ["auto"]
        assert http.patch(endpoint, json={"permission_mode": "full"}).status_code == 409
        assert Native.probes == ["older"]
        runtime.revision = "current"
        eventually(lambda: modes() == ["auto", "full"])
        http.patch(endpoint, json={"permission_mode": "full"}).raise_for_status()
        assert Native.probes == ["older", "current"]
