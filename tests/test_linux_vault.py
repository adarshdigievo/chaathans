import subprocess

import pytest

from chaathans import linux_vault, serpapi_plugin
from chaathans.store import Problem


def test_linux_vault_passes_credentials_only_via_stdin(monkeypatch):
    monkeypatch.setattr(linux_vault.shutil, 'which', lambda *a, **kw: '/usr/bin/secret-tool')
    monkeypatch.setattr(linux_vault.sys, 'frozen', True, raising=False)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/a/frozen/private/dir')
    monkeypatch.setenv('LD_LIBRARY_PATH_ORIG', '/system/libs')
    calls = []
    secret = 'disposable-synthetic-value'

    def run(argv, **kwargs):
        calls.append(argv)
        assert secret not in repr(argv)
        assert kwargs['input'] == (secret.encode() if argv[1] == 'store' else b'')
        assert kwargs['env']['LD_LIBRARY_PATH'] == '/system/libs'
        assert argv[-4:] == ['service', 'Chaathans SerpApi MCP', 'username', 'opaque-ref']
        return subprocess.CompletedProcess(argv, 0, secret.encode() if argv[1] == 'lookup' else b'', b'')

    monkeypatch.setattr(linux_vault.subprocess, 'run', run)
    vault = linux_vault.LinuxVault()
    args = ('Chaathans SerpApi MCP', 'opaque-ref')
    vault.set_password(*args, secret)
    assert vault.get_password(*args) == secret
    vault.delete_password(*args)
    assert [argv[1] for argv in calls] == ['store', 'lookup', 'clear']


def test_linux_missing_client_keeps_session_storage_available(monkeypatch):
    monkeypatch.setattr(linux_vault.shutil, 'which', lambda *a, **kw: None)
    monkeypatch.setattr(serpapi_plugin, 'vault', linux_vault.LinuxVault)
    with pytest.raises(Problem, match='libsecret-tools'):
        serpapi_plugin.store_key('opaque', 'synthetic-test', 'system')
    serpapi_plugin.store_key('opaque', 'synthetic-test', 'session')
    assert serpapi_plugin.load_key('opaque', 'session') == 'synthetic-test'
    serpapi_plugin.remove_key({'ref': 'opaque', 'storage': 'session'})
    with pytest.raises(Problem, match='Reconnect'):
        serpapi_plugin.load_key('opaque', 'session')


@pytest.mark.parametrize('code,out,err,deleted', [(0, b'', b'', True), (0, b'locked item', b'', False), (1, b'', b'no bus', False)])
def test_linux_delete_confirms_absence_after_ambiguous_clear(monkeypatch, code, out, err, deleted):
    monkeypatch.setattr(linux_vault.shutil, 'which', lambda *a, **kw: '/usr/bin/secret-tool')
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[1])
        if argv[1] == 'clear':
            return subprocess.CompletedProcess(argv, 1, b'', b'')
        return subprocess.CompletedProcess(argv, code, out, err)

    monkeypatch.setattr(linux_vault.subprocess, 'run', run)
    vault = linux_vault.LinuxVault()
    if deleted:
        vault.delete_password('service', 'opaque-ref')
    else:
        with pytest.raises(linux_vault.SecretServiceUnavailable):
            vault.delete_password('service', 'opaque-ref')
    assert calls == ['clear', 'search']
