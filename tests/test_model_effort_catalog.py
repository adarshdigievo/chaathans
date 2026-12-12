import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from chaathans import agent_runtime, model_catalogs
from test_agent_runtime import native
from test_core_api import Runtime, client, eventually, post


SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.2-astra"


def model_options():
    return [
        {"id": "model", "category": "model", "currentValue": SOL, "options": [
            {"value": SOL, "name": "Sol"}, {"value": ASTRA, "name": "Astra"},
        ]},
        {"id": "reasoning_effort", "category": "thought_level", "currentValue": "low",
         "options": [{"value": "low", "name": "Low"}]},
    ]


def test_model_specific_disposable_probe_rejects_read_only_effort_without_a_turn(monkeypatch):
    class Adapter:
        model = SOL
        requests = []

        def options(self):
            opts = model_options()
            opts[0]["currentValue"] = self.model
            opts[1]["options"].append({"value": "high"})
            return opts

        async def request(self, method, params):
            assert method == "session/set_config_option"
            self.requests.append(params["configId"])
            if params["configId"] == "model":
                self.model = params["value"]
            elif self.model == SOL:
                raise agent_runtime.AgentError("Native setting rejected", code=-32603)
            return {"configOptions":self.options()}

    adapter = Adapter()
    workspaces = []
    async def open_session(session, *_):
        workspaces.append(session.project)
        session.conn, session.options = adapter, adapter.options()
    async def close_session(_session):
        pass
    monkeypatch.setattr(agent_runtime.Session, "open", open_session)
    monkeypatch.setattr(agent_runtime.Session, "close", close_session)

    async def browse():
        probe = agent_runtime.OptionProbe()
        try:
            base = await probe.read("registry-example", None, False)
            assert [o["category"] for o in base] == ["model"]
            assert await probe.read("registry-example", SOL, False) == base
            changed = await probe.read("registry-example", ASTRA, False)
            assert agent_runtime.choices(changed[1]) == ["low", "high"]
            assert adapter.requests == ["reasoning_effort", "model", "reasoning_effort"]
            for model in (SOL, ASTRA, ASTRA):
                await probe.read("registry-example", model, False)
            # Revisiting either model does not reconfirm a known outcome.
            await probe.session.apply_configuration(ASTRA, "low")
            assert adapter.requests == ["reasoning_effort", "model", "reasoning_effort", "model", "model"]
        finally:
            await probe.close()
    asyncio.run(browse())
    assert len(workspaces) == 1 and not workspaces[0].exists()


@pytest.mark.parametrize("code", [None, -32000, -32099])
def test_effort_transport_and_auth_failures_are_not_treated_as_capability_rejections(code):
    class Unreachable:
        async def request(self, *_):
            raise agent_runtime.AgentError("Cannot reach this agent", code=code)
    with pytest.raises(agent_runtime.AgentError, match="Cannot reach"):
        asyncio.run(agent_runtime.configure(Unreachable(), "s", model_options(), SOL, "low", verify_effort=True))


def test_rejected_effort_level_preserves_an_independently_confirmed_alternative():
    options = model_options()
    options[1]["options"].append({"value":"high"})
    class PartialSupport:
        async def request(self, method, params):
            if params["value"] == "high":
                raise agent_runtime.AgentError("Unsupported choice", code=-32602)
            assert params["value"] == "low"
            return {"configOptions":options}
    result = asyncio.run(agent_runtime.configure(PartialSupport(), "s", options, SOL, "high"))
    assert result[1]["currentValue"] == "low" and agent_runtime.choices(result[1]) == ["low"]


def test_explicit_model_must_be_confirmed_and_asynchronous_options_are_observed():
    options = model_options()
    active = options

    class Adapter:
        async def request(self, method, params):
            nonlocal active
            assert method == "session/set_config_option" and params["configId"] == "model"
            active = [{**options[0], "currentValue": ASTRA}]
            return {}
    selected = asyncio.run(agent_runtime.configure(Adapter(), "s", options, ASTRA, "high", latest=lambda:active))
    assert selected == active and len(selected) == 1

    class WrongModel:
        async def request(self, *_):
            return {"configOptions": options}
    with pytest.raises(agent_runtime.AgentError, match="did not confirm model"):
        asyncio.run(agent_runtime.configure(WrongModel(), "s", options, ASTRA, "low"))


def test_partial_writer_settings_cannot_reuse_a_previous_connectors_model_or_effort(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    with client(tmp_path/"data") as http:
        project = post(http, "/projects", {"path":str(folder)})
        chat = post(http, "/chats", {"project_id":project["id"]})
        for path in ("/api/preferences", "/api/projects/"+project["id"], "/api/chats/"+chat["id"]):
            def edit(delta):
                response = http.patch(path, json=delta)
                response.raise_for_status()
                return response.json()
            edit({"provider":"copilot", "model":"shared", "effort":"high"})
            changed = edit({"model":"other"})
            assert changed["provider"] == "copilot" and changed["effort"] is None
            edit({"effort":"low"})
            changed = edit({"provider":"claude"})
            assert changed["model"] is None and changed["effort"] is None


def test_completed_run_displays_only_the_effort_applied_by_its_native_session(tmp_path):
    class NativeEffort(Runtime):
        async def run_agent(self, *, emit, model, effort, **kwargs):
            assert (model, effort) == ("shared", "high")
            await emit({"type":"session", "session_id":"one", "requested_effort":effort,
                        "applied_effort":None, "options":[{"id":"m","category":"model","currentValue":model}]})
            await emit({"type":"delta","text":"OK"})
            return {"session_id":"one", "text":"OK"}

    with client(tmp_path/"db", NativeEffort()) as http:
        c = post(http, "/chats", {"provider":"test","model":"shared","effort":"high"})
        first = post(http, "/chats/"+c["id"]+"/messages", {"content":"Hello"})["run"]
        def done():
            run = http.get("/api/runs/"+first["id"]).json()
            return run if run["status"] == "completed" else None
        stored = eventually(done)
        assert stored["provider"] == "test" and stored["model"] == "shared"
        assert stored["requested_effort"] == "high" and stored["effort"] is None
        assert http.app.state.host.store.get("chat", c["id"])["effort"] == "high"


def test_changing_grouped_models_uses_the_latest_options_and_skips_redundant_writes(tmp_path, monkeypatch):
    def options(model, effort, others):
        group = {"group": "edge", "name": "Edge", "options": [
            {"value": value, "name": value.title(), "description": "Regional model"} for value in others
        ]}
        return agent_runtime.config_options([
            {"id": "opaque-model", "category": "model", "type": "select", "currentValue": model, "options": [group]},
            {"id": "opaque-level", "category": "thought_level", "currentValue": effort,
             "options": [{"value": effort, "name": effort}]},
            {"id": "future", "category": "thought_level", "type": "range", "options": []},
        ])

    initial = options("one", "lean", ["one", "two"])
    after_two = options("two", "expansive", ["one", "two", "three"])
    after_three = options("three", "adaptive", ["one", "three"])
    calls = []

    class Adapter:
        async def request(self, method, args):
            assert method == "session/set_config_option" and args["configId"] == "opaque-model"
            calls.append(args["value"])
            return {"configOptions": {"two": after_two, "three": after_three}[args["value"]]}

    async def open_fixture(session, *args, **kwargs):
        session.options = initial
        session.conn = Adapter()

    async def close_fixture(_session):
        pass

    monkeypatch.setattr(agent_runtime.Session, "open", open_fixture)
    monkeypatch.setattr(agent_runtime.Session, "close", close_fixture)

    async def browse():
        probe = agent_runtime.OptionProbe()
        try:
            await probe.read("registry-edge", "two", False)
            choices = await probe.read("registry-edge", "three", False)
            assert [opt["id"] for opt in choices] == ["opaque-model", "opaque-level"]
            assert choices[1]["currentValue"] == "adaptive"
            assert await agent_runtime.configure(probe.session.conn, "example", choices, "three", "adaptive") == choices
            assert (await probe.read("registry-edge", "", False))[0]["currentValue"] == "one"
            assert calls == ["two", "three"]
            return choices
        finally:
            await probe.close()

    choices = asyncio.run(browse())
    with client(tmp_path) as http:
        catalogs = http.app.state.host.catalogs
        catalogs.remember("profile", "three", False, choices)
        assert catalogs.preview("profile")["writer"]["models"][1] == {
            "value": "three", "name": "Three", "group": "Edge", "description": "Regional model",
        }


def test_new_model_family_pins_require_a_unique_advertised_alias_and_version():
    option = {"options": [{"value": "lumen", "name": "Claude Lumen 7.1"}]}
    assert model_catalogs.advertised_model(option, "claude-lumen-7-1") == "lumen"
    assert model_catalogs.advertised_model(option, "claude-lumen-7.1") == "lumen"
    assert model_catalogs.advertised_model(option, "claude-lumen-7-0") == "claude-lumen-7-0"
    option["options"].append({"value": "claude-lumen", "name": "Lumen 7.1"})
    assert model_catalogs.advertised_model(option, "claude-lumen-7-1") == "claude-lumen-7-1"


def test_legacy_model_choices_survive_effort_updates_and_yield_to_a_modern_selector():
    level = {"id": "knob", "category": "thought_level", "options": [{"value":"light"}, {"value":"dense"}]}
    options = agent_runtime.config_options([{**level, "currentValue": "light"}], {
        "currentModelId": "one", "availableModels": [{"modelId": "one"}, {"modelId": "two"}],
    })

    class Adapter:
        async def request(self, method, args):
            assert method == "session/set_config_option"
            if args["configId"] == "knob":
                return {"configOptions": [{**level, "currentValue": args["value"]}]}
            assert args["configId"] == "_legacy_model"
            return {"configOptions": [{**modern, "currentValue": args["value"]}]}

    connection = Adapter()
    updated = asyncio.run(agent_runtime.configure(connection, "test", options, None, "dense"))
    assert agent_runtime.choices(updated[1]) == ["one", "two"]
    modern = {"id":"_legacy_model", "category":"model", "type":"select", "currentValue":"one",
              "options":[{"value":"one"}, {"value":"two"}]}
    replacement = agent_runtime.config_options([modern], previous=updated)
    assert replacement == [modern]
    assert asyncio.run(agent_runtime.configure(connection, "test", replacement, "two", None))[0]["currentValue"] == "two"


def test_codex_catalog_uses_exact_native_model_effort_pairs():
    identifiers = [
        f"{SOL}[low]", f"{ASTRA}[medium]", f"{ASTRA}[xxhigh]",
        f"{ASTRA}[]", f"{ASTRA}[high", f"{ASTRA}[high]extra", ASTRA,
        "unadvertised-model[high]",
    ]
    legacy = {"availableModels": [{"modelId": value, "name": "Display text"} for value in identifiers]}

    efforts = model_catalogs.codex_efforts(model_options(), legacy)

    assert set(efforts) == {SOL, ASTRA}
    assert [choice["value"] for choice in efforts[SOL]] == ["low"]
    assert [choice["value"] for choice in efforts[ASTRA]] == ["medium", "xxhigh"]
    assert all(choice["name"] for choice in efforts[ASTRA])


def test_pinned_claude_review_model_keeps_its_advertised_efforts(tmp_path, monkeypatch):
    levels = [{"name": "Extra", "value": "xhigh"}]

    async def open_catalog(session, *_):
        session.options = [
            {"id": "model", "category": "model", "currentValue": "opus",
             "options": [{"value": "opus", "name": "Opus 5.5"}]},
            {"id": "effort", "category": "thought_level", "currentValue": "xhigh",
             "options": levels},
        ]

    monkeypatch.setattr(agent_runtime.Session, "open", open_catalog)
    runtime = Runtime()
    runtime.providers = lambda: [{"id": "claude", "available": True, "_catalog_profile": "adapter-a"}]
    runtime.OptionProbe = agent_runtime.OptionProbe
    runtime.discover_options = agent_runtime.discover_options
    with client(tmp_path, runtime) as http:
        path = "/api/providers/claude/options"
        pinned = http.get(path, params={"model": "claude-opus-5-5", "review": True}).json()
        assert pinned["options"][1]["options"] == levels
        assert pinned["resolvedModel"] == "opus"
        assert http.get(path, params={"model": "claude-opus-5.5"}).json()["resolvedModel"] == "opus"
        other = http.get(path, params={"model": "claude-opus-5-4", "review": True}).json()
        assert "resolvedModel" not in other
        assert [opt["category"] for opt in other["options"]] == ["model"]
        assert http.app.state.host.catalogs.preview("adapter-a")["review"]["efforts"]["opus"] == levels


def test_unselected_model_efforts_arrive_in_first_response_and_survive_restart(tmp_path, native, monkeypatch):
    native["session_dir"].mkdir()
    runtime = Runtime()
    account = "account-a-adapter-1"
    runtime.providers = lambda: [{"id": "codex", "available": True, "_catalog_profile": account}]
    methods = []
    request = agent_runtime.Connection.request

    async def catalog_response(connection, method, *args, **kwargs):
        methods.append(method)
        result = await request(connection, method, *args, **kwargs)
        if method == "session/new":
            result["configOptions"] = model_options()
            result["models"] = {"currentModelId": f"{SOL}[low]", "availableModels": [
                {"modelId": f"{SOL}[low]", "name": "Sol (low)"},
                {"modelId": f"{ASTRA}[xxhigh]", "name": "Astra (xxhigh)"},
            ]}
        return result

    monkeypatch.setattr(agent_runtime.Connection, "request", catalog_response)
    runtime.OptionProbe = agent_runtime.OptionProbe
    runtime.discover_options = agent_runtime.discover_options
    astra_choices = [{"value": "xxhigh", "name": "Xxhigh"}]

    with client(tmp_path, runtime) as http:
        result = http.get("/api/providers/codex/options").json()
        assert result["source"] == "live"
        assert result["effortsByModel"][ASTRA] == astra_choices
        assert result["options"][1]["currentValue"] == "low"
        assert result["options"][0]["currentValue"] == SOL
        assert http.get("/api/state").json()["runs"] == []

    with client(tmp_path, runtime) as http:
        def visible():
            return http.get("/api/state").json()["providers"][0].get("model_catalogs", {})

        catalog = visible()
        assert catalog["writer"]["efforts"][ASTRA] == astra_choices
        assert catalog["writer"]["efforts"][SOL] == [{"value": "low", "name": "Low"}]
        assert "review" not in catalog
        account = "account-b-adapter-1"
        assert visible() == {}
        assert methods.count("session/new") == 1
        assert "session/prompt" not in methods and "session/set_config_option" not in methods
        assert runtime.prompts == []


@pytest.mark.parametrize("reported_model", [None, SOL])
def test_unconfirmed_model_switch_keeps_that_models_advertised_efforts(tmp_path, reported_model):
    options = model_options()
    if reported_model is None:
        del options[0]["currentValue"]
    else:
        options[0]["currentValue"] = reported_model
    advertised = [{"value": "xxhigh", "name": "Xxhigh"}]
    with client(tmp_path) as http:
        catalogs = http.app.state.host.catalogs
        catalogs.remember("account-a", ASTRA, False, options, efforts_by_model={ASTRA: advertised})
        assert catalogs.preview("account-a")["writer"]["efforts"][ASTRA] == advertised


def test_cold_preview_is_independent_of_busy_native_session_and_scoped_to_login(tmp_path):
    runtime = Runtime()
    profile = "first"
    signed_in = True
    runtime.providers = lambda: [{"id": "codex", "available": signed_in, "_catalog_profile": profile}]
    entered, release = threading.Event(), threading.Event()
    calls = []

    async def exact(provider, model, review):
        entered.set()
        await asyncio.to_thread(release.wait, 5)
        return model_options()

    async def preview():
        calls.append(profile)
        effort = "high" if profile == "first" else "medium"
        return {"source": "catalog", "detail": "", "options": model_options(),
                "effortsByModel": {ASTRA: [{"value": effort, "name": effort.title()}]}}

    runtime.discover_options = exact
    runtime.codex_catalog_preview = preview
    endpoint = "/api/providers/codex/options"
    url = endpoint + "?preview=true"
    with client(tmp_path, runtime) as http:
        assert http.get(url, headers={"authorization": "Bearer wrong"}).status_code == 401
        assert calls == []

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(http.get, endpoint + "?model=" + SOL)
            try:
                assert entered.wait(2)
                response = pool.submit(http.get, url).result(timeout=2).json()
                assert response["source"] == "catalog"
                assert response["effortsByModel"][ASTRA][0]["value"] == "high"
                assert not pending.done()
            finally:
                release.set()
            assert pending.result().json()["source"] == "live"

        assert http.get(url).json()["source"] == "catalog"
        assert calls == ["first"]
        profile = "second"
        assert http.get(url).json()["effortsByModel"][ASTRA][0]["value"] == "medium"
        signed_in = False
        assert not http.get(url).json().get("effortsByModel")
        assert calls == ["first", "second"]


def test_unavailable_cold_preview_allows_normal_model_discovery(tmp_path):
    runtime = Runtime()
    runtime.providers = lambda: [{"id": "codex", "available": True, "_catalog_profile": "first"}]
    calls = []

    async def preview():
        raise RuntimeError("Native catalog unavailable")

    async def exact(provider, model, review):
        calls.append((provider, model))
        return model_options()

    runtime.codex_catalog_preview = preview
    runtime.discover_options = exact
    with client(tmp_path, runtime) as http:
        endpoint = "/api/providers/codex/options"
        assert http.get(endpoint + "?preview=true").json()["source"] == "unavailable"
        assert http.get(endpoint).json()["source"] == "live"
        assert calls == [("codex", "")]
