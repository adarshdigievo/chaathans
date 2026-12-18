import subprocess
import threading
from datetime import datetime, timedelta, timezone

from chaathans import agent_runtime, agent_updates
from test_core_api import Runtime, client, eventually


def test_probes_version_only_for_installed_agents_and_follows_vendor_channels(tmp_path, monkeypatch):
    commands = []
    outputs = {"codex":b"codex-cli 0.166.0\n", "claude":b"2.1.330 (Claude Code)\n",
               "copilot":b"GitHub Copilot CLI 1.0.115-2.\nRun 'copilot update' to check for updates."}
    def run(argv, **options):
        cli, flag = argv
        assert flag == "--version" and options["stdin"] == subprocess.DEVNULL
        commands.append(tuple(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=outputs[cli])
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text('{"autoUpdatesChannel":"stable"}')
    tags = {"@openai%2Fcodex":{"latest":"0.171.0","alpha":"0.180.0-alpha.1"},
            "@anthropic-ai%2Fclaude-code":{"latest":"2.1.340","stable":"2.1.329"},
            "@github%2Fcopilot":{"latest":"1.0.114","prerelease":"1.0.115-10"}}
    monkeypatch.setattr(agent_updates, "published_versions", tags.__getitem__)
    assert agent_updates.inspect_release("codex", lambda _:None, {}) is None
    assert not commands
    check = lambda name: agent_updates.inspect_release(name, lambda _:name, {})
    assert check("codex")["latest_version"] == "0.171.0"
    assert check("claude")["status"] == "current"
    report = check("copilot")
    assert (report["installed_version"], report["channel"], report["status"]) == ("1.0.115-2","prerelease","update_available")
    tags["@github%2Fcopilot"]["latest"] = "1.0.115"
    assert check("copilot")["latest_version"] == "1.0.115"
    tags["@openai%2Fcodex"]["latest"] = "not a version"
    assert check("codex")["status"] == "unknown"
    monkeypatch.setattr(agent_updates, "published_versions", lambda _: (_ for _ in ()).throw(OSError("offline")))
    assert check("claude")["installed_version"] == "2.1.330" and check("claude")["latest_version"] is None


class UpdateRuntime(Runtime):
    def __init__(self):
        super().__init__()
        self.probes = []

    def inspect_agent_release(self, provider):
        self.probes.append(provider)
        if provider == "claude":
            return None
        return {"provider":provider, "installed_version":"1.0.0","latest_version":"1.0.1","status":"update_available",
                "channel":"latest","url":"https://example.invalid"}


def test_opening_updates_rechecks_local_versions_without_contacting_registry(tmp_path, monkeypatch):
    runtime = Runtime()
    runtime.inspect_installed_release = agent_runtime.inspect_installed_release
    monkeypatch.setenv("CHAATHANS_AGENT_UPDATE_CHECKS", "0")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    cached = {"checked_at":"2026-11-22T00:00:00+00:00", "agents":[
        {"provider":provider, "installed_version":"1.0.0", "latest_version":"1.1.0",
         "status":"update_available", "channel":"latest"} for provider in agent_updates.RELEASES
    ]}
    versions = {"claude":"1.2.0", "copilot":"1.0.1"}
    def version(argv, **options):
        assert argv[1:] == ["--version"]
        assert options["env"]["DISABLE_AUTOUPDATER"] == "1" and options["env"]["COPILOT_AUTO_UPDATE"] == "false"
        return subprocess.CompletedProcess(argv, 0, stdout=versions[argv[0]].encode())
    def unexpected_registry_check(package):
        raise AssertionError(f"Unexpected registry check for {package}")
    with client(tmp_path / "profile", runtime) as http:
        store = http.app.state.host.store
        store.set_setting("agent-release-report", cached)
        monkeypatch.setattr(agent_runtime, "executable", lambda name: name if name in versions else None)
        monkeypatch.setattr(subprocess, "run", version)
        monkeypatch.setattr(agent_updates, "published_versions", unexpected_registry_check)
        monkeypatch.setattr(agent_updates.provider_commands, "command_info", lambda action: {"id":action})
        claude, copilot = http.get("/api/agents/updates").json()["agents"]
        assert (claude["installed_version"], claude["status"]) == ("1.2.0", "current")
        assert "update_action" not in claude
        assert copilot["installed_version"] == "1.0.1" and copilot["update_action"]["id"] == "copilot.update"
        versions["copilot"] = "1.0.1-2"
        changed = http.get("/api/agents/updates").json()["agents"][-1]
        assert changed["status"] == "unknown" and "update_action" not in changed
        assert store.setting("agent-release-report", {}) == cached


def test_daily_report_is_async_batched_and_notice_is_claimed_once_across_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("CHAATHANS_AGENT_UPDATE_CHECKS", raising=False)
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF","test-proof")
    runtime = UpdateRuntime()
    today = datetime(2026,11,22,10,tzinfo=timezone.utc)
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        host.agent_updates.clock = lambda: today
        http.get("/api/state").raise_for_status()
        eventually(lambda: http.get("/api/agents/updates").json()["checked_at"])
        notice = http.get("/api/state").json()["agent_update_notice"]
        assert notice == {"id":"agent-updates-2026-11-22","providers":["codex","copilot"]}
        assert len(runtime.probes) == 3
        http.patch("/api/preferences",json={"availability":"sleeping"}).raise_for_status()
        claim = "/api/agents/updates/notice/seen"
        assert not http.get("/api/state").json()["agent_update_notice"]
        assert not http.post(claim,json={"id":notice["id"]}).json()["claimed"]
        http.patch("/api/preferences",json={"availability":"available"}).raise_for_status()
        assert http.post(claim,json={"id":notice["id"]}).json()["claimed"]
        assert not http.post(claim,json={"id":notice["id"]}).json()["claimed"]
        http.patch("/api/preferences",json={"desktop_notifications":True}).raise_for_status()
        assert http.get("/api/desktop/activity").json()["notifications"] == []
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        host.agent_updates.clock = lambda: today
        assert not http.get("/api/state").json()["agent_update_notice"]
        assert http.get("/api/desktop/activity").json()["notifications"] == []
        assert len(runtime.probes) == 3
        host.agent_updates.clock = lambda: today + timedelta(days=1)
        activity = lambda: http.get("/api/desktop/activity").json()["notifications"]
        eventually(lambda: any(n["kind"] == "agent_updates" for n in activity()))
        [native] = activity()
        assert native["id"] == "agent-updates-2026-11-23" and native["providers"] == ["codex","copilot"]
        assert len(runtime.probes) == 6
        payload = {"id":native["id"],"surface":"desktop"}
        assert not http.post(claim,json=payload).json()["claimed"]
        assert http.post(claim,json=payload,headers={"x-chaathans-desktop":"test-proof"}).json()["claimed"]
        assert not http.post(claim,json=payload,headers={"x-chaathans-desktop":"test-proof"}).json()["claimed"]
        assert activity() == [native]
        http.patch("/api/preferences",json={"desktop_notifications":False}).raise_for_status()
        assert not http.get("/api/state").json()["agent_update_notice"]


def test_refresh_after_install_rechecks_versions_when_it_joins_a_daily_probe(tmp_path, monkeypatch):
    monkeypatch.delenv("CHAATHANS_AGENT_UPDATE_CHECKS", raising=False)
    runtime = UpdateRuntime()
    sampled = threading.Event()
    release = threading.Event()
    probe = runtime.inspect_agent_release

    def daily_probe(provider):
        row = probe(provider)
        if provider == "codex":
            if release.is_set():
                return {**row, "installed_version": row["latest_version"], "status": "current"}
            sampled.set()
            assert release.wait(15)
        return row

    runtime.inspect_agent_release = daily_probe
    monkeypatch.setattr(agent_updates.provider_commands, "command_info", lambda action: {"id": action})
    with client(tmp_path, runtime) as http:
        http.get("/api/state").raise_for_status()
        assert sampled.wait(10)
        updates = http.app.state.host.agent_updates
        check = updates.check

        def join(*, force=False):
            task = check(force=force)
            if force:
                assert task is updates.task and not task.done()
                release.set()
            return task

        monkeypatch.setattr(updates, "check", join)
        try:
            result = http.post("/api/agents/updates/check", json={}).json()
        finally:
            release.set()
        codex = next(row for row in result["agents"] if row["provider"] == "codex")
        assert runtime.probes.count("codex") == 2
        assert codex in updates.report()["agents"]
        assert (codex["installed_version"], codex["status"]) == ("1.0.1", "current")
        assert "update_action" not in codex


def test_manual_refresh_joins_daily_check_and_headless_can_claim_with_os_alerts_enabled(tmp_path, monkeypatch):
    monkeypatch.delenv("CHAATHANS_AGENT_UPDATE_CHECKS", raising=False)
    monkeypatch.delenv("CHAATHANS_DESKTOP_PROOF", raising=False)
    runtime = UpdateRuntime()
    release = threading.Event()
    probe = runtime.inspect_agent_release
    def slow(provider):
        assert release.wait(5)
        return probe(provider)
    runtime.inspect_agent_release = slow
    with client(tmp_path,runtime) as http:
        updates = http.app.state.host.agent_updates
        http.patch("/api/preferences",json={"desktop_notifications":True}).raise_for_status()
        http.get("/api/state").raise_for_status()
        async def verify_inflight():
            assert updates.check(force=True) is updates.task
            assert not updates.task.done()
        http.portal.call(verify_inflight)
        release.set()
        eventually(lambda: http.get("/api/agents/updates").json()["checked_at"])
        assert len(runtime.probes) == 3
        assert http.post("/api/agents/updates/check",json={}).json()["agents"]
        assert len(runtime.probes) == 6
        notice = http.get("/api/state").json()["agent_update_notice"]
        assert http.post("/api/agents/updates/notice/seen",json={"id":notice["id"]}).json()["claimed"]
