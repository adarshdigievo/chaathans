import json
import pytest
from chaathans import serpapi_plugin as plugin
from chaathans.agent_runtime import mcp_credentials
from chaathans.native_extensions import runtime_extensions
from chaathans.store import Problem
from test_core_api import client


def test_builtin_bearer_connections_and_rotation(tmp_path, monkeypatch):
    storage = {}
    class Vault:
        def set_password(self, service, ref, value): storage[ref] = value
        def get_password(self, service, ref): return storage.get(ref)
        def delete_password(self, service, ref): del storage[ref]
    monkeypatch.setattr(plugin, "vault", Vault)
    async def validate(key):
        if key == "invalid-key": raise Problem(409,"Test search failed.")
    monkeypatch.setattr(plugin,"validate",validate)
    url = "/api/builtins/serpapi"
    secret = "first-synthetic-private-key"
    with client(tmp_path) as http:
        assert not http.get(url).json()["connected"]
        assert http.put(url,json={"key":secret}).json()["enabled"]
        store=http.app.state.host.store
        config=runtime_extensions(store,None,"codex")["mcp_servers"][0]
        assert config["url"] == "https://mcp.serpapi.com/mcp"
        env={}
        codex=mcp_credentials(config,"codex",env)
        assert env[codex["bearer_env"]] == secret and secret not in json.dumps(codex)
        claude=mcp_credentials(config,"claude",{})
        assert claude["headers"]==[{"name":"Authorization","value":"Bearer "+secret}]
        assert http.put(url,json={"key":"invalid-key"}).status_code == 409
        assert http.get(url).json()["enabled"] and list(storage.values())==[secret]
        assert secret not in http.get("/api/state").text and secret not in str(store.setting(plugin.SETTING, {}))
        assert http.patch(url+"?enabled=false").is_success
        assert runtime_extensions(store,None,"codex")["mcp_servers"] == []
        assert http.patch(url+"?enabled=true").json()["enabled"]
        assert http.put(url,json={"key":"second-synthetic-key"}).is_success
        assert list(storage.values())==["second-synthetic-key"]
    with client(tmp_path) as http:
        assert http.get(url).json()["enabled"]
        assert http.delete(url).is_success
        assert not storage and not http.get(url).json()["connected"]


def test_session_key_and_bad_input_leave_no_workspace_secret(tmp_path,monkeypatch):
    async def validate(key): pass
    monkeypatch.setattr(plugin,"validate",validate)
    with client(tmp_path) as http:
        url="/api/builtins/serpapi"
        for body in ({"key":"bad\r\nkey"}, {"key":None}, [], {"key":123}):
            assert http.put(url,json=body).status_code==422
        result=http.put(url,json={"key":"temporary-private-example","storage":"session"}).json()
        assert result=={"enabled":True,"connected":True,"storage":"session"}
        cfg=plugin.server(http.app.state.host.store)
        with pytest.raises(Exception,match="Invalid built-in MCP configuration"):
            mcp_credentials({**cfg,"url":"https://example.org"},"claude",{})
        plugin._session_keys.clear()
        assert not http.get(url).json()["enabled"]
        assert http.patch(url+"?enabled=true").status_code==409
