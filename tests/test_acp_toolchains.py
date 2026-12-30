import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from chaathans import acp_codex, acp_toolchains


def test_codex_private_profile_uses_windows_sandbox_only_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(acp_codex, "probe", lambda *a, **kw: True)
    monkeypatch.setenv("SystemDrive", "C:")
    env = {}
    acp_codex.configure(sys.executable, tmp_path, env, review=True)
    profile = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    if os.name == "nt":
        assert profile["windows"]["sandbox"] == "mxc"
        assert env["SystemDrive"] == "C:"
    else:
        assert "windows" not in profile
        assert "SystemDrive" not in env
    assert profile["permissions"][acp_codex.PROFILE]["network"]["enabled"] is False
    assert profile["permissions"][acp_codex.PROFILE]["filesystem"][":workspace_roots"]["."] == "read"


@pytest.mark.skipif(os.name != "nt", reason="Windows Codex discovery")
def test_codex_desktop_preferred_over_stale_launcher_only(monkeypatch, tmp_path):
    from chaathans import agent_runtime

    launcher = executable(tmp_path / "Programs/OpenAI/Codex/bin/codex.exe")
    desktop = str(tmp_path / "desktop/codex.exe")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("PATH", str(launcher.parent))
    monkeypatch.setattr(agent_runtime, "windows_desktop_codex", lambda: desktop)
    assert agent_runtime.executable("codex") == desktop
    custom = executable(tmp_path / "custom/codex.exe")
    monkeypatch.setenv("PATH", str(custom.parent))
    assert agent_runtime.executable("codex") == str(custom)
    monkeypatch.setattr(agent_runtime, "windows_desktop_codex", lambda: None)
    monkeypatch.setenv("PATH", str(launcher.parent))
    assert agent_runtime.executable("codex") == str(launcher)


@pytest.mark.skipif(os.name != "nt", reason="Windows Codex discovery")
def test_codex_store_update_refreshes_registry_path(tmp_path, monkeypatch):
    import winreg
    from contextlib import nullcontext
    from chaathans import agent_runtime

    names = []
    monkeypatch.setattr(winreg, "OpenKey", lambda key, name: nullcontext(name))
    monkeypatch.setattr(winreg, "QueryInfoKey", lambda key: (len(names), 0, 0))
    monkeypatch.setattr(winreg, "EnumKey", lambda key, index: names[index])
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, value: (str(tmp_path / key), winreg.REG_SZ))
    for version in (9, 10):
        name = f"OpenAI.Codex_{version}.0_x64__2p2nqsd0c76g0"
        names.append(name)
        cli = executable(tmp_path / name / "app/resources/codex.exe")
        assert agent_runtime.windows_desktop_codex() == str(cli)
    cli.unlink()
    assert agent_runtime.windows_desktop_codex() == str(tmp_path / names[0] / "app/resources/codex.exe")


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture")
    path.chmod(0o700)
    return path


@pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("CHAATHANS_TEST_NATIVE_CODEX") != "1",
    reason="opt-in installed Codex on a Linux kernel with user namespaces",
)
def test_linux_codex_can_run_in_a_git_project(tmp_path):
    from chaathans.agent_runtime import base_env, executable as which

    project, home = tmp_path / "project", tmp_path / "session/codex"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    home.mkdir(parents=True)
    (project / "greeting").write_text("hello\n")
    env = {**base_env(), "HOME": str(home.parent), "CODEX_HOME": str(home)}
    acp_codex.configure(which("codex"), home, env, review=False, foreground_project=project)
    read = subprocess.run(
        [env["CODEX_PATH"], "sandbox", "-P", acp_codex.PROFILE, "-C", str(project), "--", "/bin/cat", "greeting"],
        cwd=project, env=env, capture_output=True, text=True, timeout=25,
    )
    assert read.returncode == 0 and read.stdout == "hello\n", read.stderr


def test_project_and_path_cannot_select_outside_data(tmp_path, monkeypatch):
    owner, project, session = [tmp_path / n for n in ("owner", "project", "session")]
    session.mkdir()
    private = executable(owner / ".private/bin/python3.13")
    venv = project / ".venv/bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(private)
    hostile = executable(project / "bin/node")
    monkeypatch.setenv("PATH", str(hostile.parent))
    monkeypatch.setattr(sys, "executable", str(private))
    (owner / ".local/bin").mkdir(parents=True)
    (owner / ".local/bin/node").symlink_to(hostile)
    _, grants = acp_toolchains.foreground_tools(project, session, owner=owner)
    assert private not in grants and hostile not in grants
    assert (session / "tool-bin/node").resolve() != hostile
    assert (session / "tool-bin/python").resolve() != private


def test_frozen_service_finds_an_installed_python_for_a_plain_project(tmp_path, monkeypatch):
    owner, project, session = [tmp_path / n for n in ("owner", "project", "session")]
    project.mkdir()
    session.mkdir()
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    store = owner / ".local/share/uv/python"
    release = store / f"cpython-{minor}.4-macos-aarch64-none"
    binary = executable(release / f"bin/python{minor}")
    (release / "bin/python3").symlink_to(binary)
    (release / f"lib/python{minor}").mkdir(parents=True)
    (store / f"cpython-{minor}-macos-aarch64-none").symlink_to(release, target_is_directory=True)
    monkeypatch.setattr(sys, "executable", str(executable(tmp_path / "chaathans-service")))
    monkeypatch.setenv("PATH", str(project))
    env, grants = acp_toolchains.foreground_tools(project, session, owner=owner)
    assert (session / "tool-bin/python3").resolve() == binary
    assert grants[binary] == "read" and grants[release / f"lib/python{minor}/site-packages"] == "deny"
    assert store not in grants and str(store) not in env["PATH"]


def test_ruby_uses_pinned_runtime_and_vendored_gems_without_other_installs(tmp_path, monkeypatch):
    owner, project, session = [tmp_path / n for n in ("owner", "project", "session")]
    session.mkdir()
    (project / "vendor/bundle").mkdir(parents=True)
    pin = project / ".ruby-version"
    pin.write_text("3.3.10\n")
    prefix = owner / ".rbenv/versions/3.3.10"
    ruby = executable(prefix / "bin/ruby")
    bundle = executable(prefix / "bin/bundle")
    (prefix / "lib/ruby/3.3.0").mkdir(parents=True)
    monkeypatch.setattr(acp_toolchains, "homebrew_libraries", lambda _: set())
    settings, grants = acp_toolchains.foreground_tools(project, session, owner=owner)
    assert (session / "tool-bin/ruby").resolve() == ruby
    assert (session / "tool-bin/bundle").resolve() == bundle
    assert settings["GEM_HOME"] == str(project / "vendor/bundle/ruby/3.3.0")
    assert settings["BUNDLE_PATH"] == str(project / "vendor/bundle")
    assert grants[ruby] == grants[bundle] == grants[prefix / "lib/ruby/3.3.0"] == "read"
    assert prefix not in grants and owner not in grants
    pin.write_text("../../sensitive\n")
    assert acp_toolchains.ruby_tools(project, owner) == ({}, set(), {})
    pin.unlink()
    pin.symlink_to(owner / "private-version")
    (owner / "private-version").write_text("3.3.10")
    assert acp_toolchains.ruby_tools(project, owner) == ({}, set(), {})


def test_go_uses_selected_distribution_and_session_cache(tmp_path, monkeypatch):
    cellar = tmp_path / "brew/Cellar"
    keg = cellar / "go/1.26.5"
    sdk = keg / "libexec"
    go = executable(sdk / "bin/go")
    gofmt = executable(sdk / "bin/gofmt")
    for name in ("src/runtime", "pkg/tool", "lib"):
        (sdk / name).mkdir(parents=True)
    opt = cellar.parent / "opt"
    opt.mkdir()
    (opt / "go").symlink_to(keg, target_is_directory=True)
    monkeypatch.setattr(acp_toolchains, "HOMEBREW_CELLARS", (cellar,))
    session = tmp_path / "session"
    session.mkdir()
    settings, grants = acp_toolchains.foreground_tools(tmp_path / "project", session)
    assert (session / "tool-bin/go").resolve() == go
    assert (session / "tool-bin/gofmt").resolve() == gofmt
    assert settings["GOROOT"] == str(sdk)
    assert Path(settings["GOCACHE"]).parent == Path(settings["GOPATH"]).parent == Path(settings["TMPDIR"])
    assert settings["GOTOOLCHAIN"] == "local" and settings["GOPROXY"] == "off"
    assert grants[sdk / "pkg"] == "read" and sdk not in grants and cellar not in grants


def test_homebrew_venv_grants_exact_framework_and_keeps_unrelated_files_private(tmp_path, monkeypatch):
    cellar = tmp_path / "brew/Cellar"
    keg = cellar / "python@3.14/3.14.4"
    framework = keg / "Frameworks/Python.framework/Versions/3.14"
    binary = executable(framework / "bin/python3.14")
    stdlib = framework / "lib/python3.14"
    stdlib.mkdir(parents=True)
    (keg / "bin").mkdir()
    (keg / "bin/python3.14").symlink_to(binary)
    opt, project, session = tmp_path / "brew/opt", tmp_path / "project", tmp_path / "session"
    opt.mkdir()
    (opt / "python@3.14").symlink_to(keg)
    (opt / "private").write_text("unrelated file")
    (project / ".venv/bin").mkdir(parents=True)
    (project / ".venv/pyvenv.cfg").write_text("include-system-site-packages = false")
    (project / ".venv/bin/python").symlink_to(opt / "python@3.14/bin/python3.14")
    session.mkdir()
    monkeypatch.setattr(acp_toolchains, "HOMEBREW_CELLARS", (cellar,))
    monkeypatch.setattr(acp_toolchains, "homebrew_libraries", lambda _: set())
    env, grants = acp_toolchains.foreground_tools(project, session, owner=tmp_path / "owner")
    assert grants[binary] == grants[opt] == grants[stdlib] == "read"
    assert grants[opt / "private"] == grants[stdlib / "site-packages"] == "deny"
    assert cellar not in grants and keg not in grants
    assert env["VIRTUAL_ENV"] == str(project / ".venv")


def test_known_runtime_aliases_and_installed_dependencies_are_scoped(
    tmp_path, monkeypatch
):
    owner, project, session = [tmp_path / n for n in ("owner", "project", "session")]
    session.mkdir()
    store = owner / ".local/share/uv/python"
    distribution = store / "cpython-3.13.12-macos-aarch64-none"
    binary = executable(distribution / "bin/python3.13")
    (distribution / "lib/python3.13").mkdir(parents=True)
    alias = store / "cpython-3.13-macos-aarch64-none"
    alias.symlink_to(distribution)
    (project / ".venv/bin").mkdir(parents=True)
    (project / ".venv/bin/python").symlink_to(alias / "bin/python3.13")
    other = store / "unrelated"
    other.write_text("dummy")
    node_root = owner / ".nvm/versions/node/v22.0.0"
    node = executable(node_root / "bin/node")
    npm = executable(node_root / "lib/node_modules/npm/bin/npm-cli.js")
    monkeypatch.setenv("PATH", str(node.parent))
    if os.name == "nt":
        # This macOS toolchain fixture uses extensionless commands.
        monkeypatch.setattr(acp_toolchains.shutil, "which", lambda name: str(node) if name == "node" else None)
    settings, grants = acp_toolchains.foreground_tools(project, session, owner=owner)
    assert settings["PATH"].rsplit(":", 2) == [
        str(session / "tool-bin"),
        "/usr/bin",
        "/bin",
    ]
    assert (session / "tool-bin/python").resolve() == binary
    assert (session / "tool-bin/node").resolve() == node
    assert (session / "tool-bin/npm").resolve() == npm
    assert grants[distribution / "lib/python3.13/site-packages"] == "deny"
    assert grants[other] == "deny" and grants[node] == "read"
    assert grants[Path(settings["TMPDIR"])] == "write"
    assert owner not in grants and node.parent not in grants
    assert settings["UV_OFFLINE"] == "1" and settings["NPM_CONFIG_OFFLINE"] == "true"
    online, online_grants = acp_toolchains.foreground_tools(project, session, owner=owner, allow_downloads=True)
    assert not {"UV_OFFLINE", "UV_PYTHON_DOWNLOADS", "UV_NO_CACHE", "NPM_CONFIG_OFFLINE"} & online.keys()
    assert Path(online["UV_CACHE_DIR"]).parent == Path(online["NPM_CONFIG_CACHE"]).parent == Path(online["TMPDIR"])
    assert online_grants == grants


@pytest.mark.parametrize("review,foreground", [(True, True), (False, False)])
def test_foreground_tools_are_absent_in_review_and_background(
    tmp_path, monkeypatch, review, foreground
):
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)

    def unexpected(*args):
        pytest.fail("foreground tool grants used in a restricted profile")

    monkeypatch.setattr(acp_codex, "foreground_tools", unexpected)
    acp_codex.configure(
        sys.executable,
        tmp_path,
        {},
        review=review,
        foreground_project=tmp_path if foreground else None,
    )
    profile = tomllib.loads((tmp_path / "config.toml").read_text())
    expected = {"PATH": "/usr/bin:/bin"}
    if os.name == "nt":
        root = os.environ["SystemRoot"]
        expected = {"PATH": str(Path(root) / "System32"), "SystemRoot": root}
    assert profile["shell_environment_policy"] == {"inherit": "none", "set": expected}
    assert profile["permissions"][acp_codex.PROFILE]["network"]["enabled"] is False


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("CHAATHANS_TEST_NATIVE_CODEX") != "1",
    reason="opt-in installed Codex sandbox and offline local runtime cache",
)
def test_installed_codex_can_run_offline_project_suites_and_protect_host(tmp_path):
    from chaathans.agent_runtime import base_env
    from chaathans.agent_runtime import executable as which

    project, home = tmp_path / "project", tmp_path / "session/codex"
    project.mkdir()
    home.mkdir(parents=True)
    (project / "test_total.py").write_text("def test_total():\n    assert 2 + 3 == 5\n")
    (project / "test.cjs").write_text(
        "require('node:test')('offline ledger',()=>require('node:assert').equal(2+3,5))"
    )
    (project / "package.json").write_text('{"scripts":{"test":"node --test test.cjs"}}')
    (project / "hello.c").write_text('#include <stdio.h>\nint main(void) { puts("native fixture"); }\n')
    (project / "Makefile").write_text("hello: hello.c\n\t$(CC) hello.c -o hello\n")
    # Exercise an empty project before its normal test environment exists.
    cli = which("codex")
    env = {**base_env(), "HOME": str(home.parent), "CODEX_HOME": str(home)}
    acp_codex.configure(cli, home, env, review=False, foreground_project=project)
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    created = subprocess.run(
        [cli, "sandbox", "-P", acp_codex.PROFILE, "-C", str(project), "--",
         "uv", "venv", "--offline", "--python", minor, "fresh-env"],
        cwd=project, env=env, capture_output=True, text=True, timeout=25,
    )
    assert created.returncode == 0, created.stderr
    assert (project / "fresh-env/pyvenv.cfg").is_file()
    for args in [
        ["venv", "--offline", "--python", str(Path(sys.executable).resolve()), ".venv"],
        ["pip", "install", "--offline", "--python", ".venv/bin/python", "pytest"],
    ]:
        subprocess.run(
            [which("uv"), *args],
            cwd=project,
            check=True,
            capture_output=True,
            timeout=30,
        )
    acp_codex.configure(cli, home, env, review=False, foreground_project=project)
    policy = tomllib.loads((home / "config.toml").read_text())[
        "shell_environment_policy"
    ]["set"]

    def run(*args):
        return subprocess.run(
            [cli, "sandbox", "-P", acp_codex.PROFILE, "-C", str(project), "--", *args],
            check=False,
            env={**env, **policy},
            cwd=project,
            capture_output=True,
            text=True,
            timeout=25,
        )

    heredoc = run("/bin/zsh", "-fc", "cat <<'END'\nledger input\nEND")
    assert heredoc.returncode == 0 and heredoc.stdout == "ledger input\n", heredoc.stderr
    assert "1 passed" in run(".venv/bin/python", "-m", "pytest", "-q").stdout
    assert "1 passed" in run("python", "-m", "pytest", "-q").stdout
    assert run("python3", "-c", "import sys; print(sys.prefix)").stdout.strip() == str(project / ".venv")
    assert run("git", "--version").stdout.startswith("git version ")
    (project / "checksum-input").write_bytes(b"test")
    checksum = run("/usr/bin/shasum", "-a", "256", "checksum-input")
    assert checksum.returncode == 0, checksum.stderr
    assert checksum.stdout.split()[0] == "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    (tmp_path / "PrivateModule.pm").write_text('print "host module loaded"; 1;')
    private_module = run("/usr/bin/perl", "-I", str(tmp_path), "-MPrivateModule", "-e", "1")
    assert private_module.returncode != 0 and "host module loaded" not in private_module.stdout
    if "SDKROOT" in policy:
        compile_result = run("make", "hello")
        assert compile_result.returncode == 0, compile_result.stderr
        assert run("./hello").stdout.strip() == "native fixture"
        for argv in (("gcc", "-c", "hello.c", "-o", "hello.o"), ("ar", "rc", "libhello.a", "hello.o"),
                     ("ranlib", "libhello.a"), ("cc", "libhello.a", "-o", "hello-from-lib")):
            built = run(*argv)
            assert built.returncode == 0, built.stderr
        assert run("./hello-from-lib").stdout.strip() == "native fixture"
    assert run("node", "--version").stdout.startswith("v")
    assert "# pass 1" in run("npm", "test").stdout
    masked = project / ".env"
    masked.write_text("synthetic fixture only")
    blocked = run("node", "-e", "require('node:fs').readFileSync('.env')")
    assert blocked.returncode and masked.read_text() not in blocked.stdout


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows")
def test_codex_only_enables_long_paths_in_chat_checkouts(tmp_path, monkeypatch):
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    work = tmp_path / "chat-worktrees" / "0123456789abcdef"
    work.mkdir(parents=True)
    (work / ".git").touch()
    acp_codex.configure(sys.executable, tmp_path, {}, foreground_project=work, review=False)
    profile = tomllib.loads((tmp_path / "config.toml").read_text())
    settings = profile["shell_environment_policy"]["set"]
    assert {k: v for k, v in settings.items() if k.startswith("GIT_CONFIG_")} == {
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.longpaths", "GIT_CONFIG_VALUE_0": "true",
    }
