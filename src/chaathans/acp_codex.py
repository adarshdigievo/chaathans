"""Configure Codex's named OS sandbox and test its effective permissions."""

import contextlib
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .acp_toolchains import foreground_tools
from .acp_transport import AgentError
from .experiment_shell import TOOL_TIMEOUT_SECONDS

PROFILE = "chaathans-workspace"
MODE = f"permission-profile:{PROFILE}"
FULL_MODE = "agent-full-access"
# These features run through brokers beyond the native command sandbox.
DISABLE = [
    "apps",
    "plugins",
    "hooks",
    "plugin_hooks",
    "multi_agent",
    "multi_agent_v2",
    "browser_use",
    "computer_use",
    "in_app_browser",
    "in_app_chat",
    "in_app_voice",
    "js_repl",
    "view_image",
    "skill_mcp_dependency_install",
    "workspace_dependencies",
    "remote_plugin",
    "remote_control",
    "request_permissions_tool",
    "memories",
    "chronicle",
    "artifact",
    "goals",
]


def edit_preview(work, call, prior_diffs):
    """Codex sends the patch in a tool call, then refers to it by ID in the approval."""
    diffs = [item for item in call.get("content") or [] if item.get("type") == "diff"] or prior_diffs
    if not diffs:
        return None
    locations = call.get("locations") or []
    try:
        paths = {item["path"] for item in diffs}
        # The adapter may omit a large or unreadable change. A partial diff
        # cannot stand in for the entire file-change approval.
        if locations and not all(item["path"] in paths for item in locations):
            return None
        for item in paths:
            if not isinstance(item, str) or not item:
                return None
            path = (work / item).resolve()
            relative = path.relative_to(work)
            if not relative.parts or any(part.casefold() in {".git", ".codex", ".claude"} for part in relative.parts):
                return None
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                return None
    except (KeyError, TypeError, OSError, ValueError):
        return None
    return {"changes": diffs, "locations": locations}


def goals_enabled(home):
    """The ACP adapter advertises /goal even when the installed CLI disables it."""
    config = home / "config.toml"
    if not config.exists():
        return True
    with config.open("rb") as handle:
        return tomllib.load(handle).get("features", {}).get("goals") is not False


def bundled_executable(cli, relative_paths):
    """Find an executable in this Codex release, including platform-specific npm packages."""
    root = cli.parent.parent
    if cli.name == "codex.js" and root.name == "codex" and root.parent.name == "@openai":
        arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
        system = {"linux": "unknown-linux-musl", "darwin": "apple-darwin", "win32": "pc-windows-msvc"}.get(sys.platform)
        package_arch = {"aarch64": "arm64", "x86_64": "x64"}.get(arch)
        if not system or not package_arch:
            return None
        package = f"codex-{sys.platform}-{package_arch}"
        triple = f"{arch}-{system}"
        roots = [root.parent / package / "vendor" / triple, root / "vendor" / triple]
    elif cli.name in {"codex", "codex.exe"} and cli.parent.name in {"bin", "codex"}:
        roots = [root]
    else:
        return None
    for release in roots:
        for relative in relative_paths:
            candidate = release / relative
            if (candidate.is_file() and os.access(candidate, os.X_OK)
                    and candidate.resolve().is_relative_to(release.resolve())):
                return candidate
    return None


def bundled_ripgrep(cli):
    name = "rg.exe" if os.name == "nt" else "rg"
    return bundled_executable(cli, (f"codex-path/{name}", f"path/{name}"))


def configure(
    cli,
    home,
    env,
    *,
    review,
    servers=(),
    skill_root=None,
    foreground_project=None,
    native_search=False,
    native_owner_tools=False,
    permission_mode="auto",
    experiment_commands=False,
    pr_tests=False,
    task_workspace=False,
):
    if permission_mode not in {"auto", "ask", "full"} or (permission_mode != "auto" and (review or foreground_project is None)):
        raise AgentError("Choose an interactive foreground session for this permission mode.")
    cli = Path(cli).resolve()
    if sys.platform.startswith("linux") and cli.name == "codex.js":
        # The Linux sandbox re-executes the native binary, which the npm launcher locates outside its own directory.
        cli = bundled_executable(cli, ("bin/codex", "codex/codex")) or cli
    native_owner_tools = native_owner_tools and foreground_project is not None and not review
    native_review = native_owner_tools and permission_mode == "auto"
    web_search = "live" if native_search else "disabled"
    if native_owner_tools:
        # Each chat has a private CODEX_HOME. Carry over explicit tool preferences
        # without importing the user's transports, credentials, or permission grants.
        path = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
        try:
            with path.open("rb") as handle:
                native_config = tomllib.load(handle)
        except FileNotFoundError:
            native_config = {}
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise AgentError("Could not read the native Codex tool preferences. Check your Codex configuration.") from exc
        configured = native_config.get("features", {})
        flags = {
            key: value for key, value in configured.items() if isinstance(value, bool)
        } if isinstance(configured, dict) else {}
        if native_config.get("web_search") in ("disabled", "cached", "live"):
            web_search = native_config["web_search"]
    else:
        flags = dict.fromkeys(DISABLE, False)
        if review:
            flags.update(dict.fromkeys(["shell_tool", "unified_exec"], False))
            # Recent Codex models dispatch even MCP tools through the native code-mode host.
            # It runs with read-only permissions in the empty provider directory. Process and
            # filesystem access to the disposable project belongs to the workspace MCP server.
            frozen_reader = any(not external and server["name"] == "chaathans-workspace"
                                and "read_review_file" in server.get("enabled_tools", ()) for server, external in servers)
            if not (experiment_commands or frozen_reader):
                flags.update(dict.fromkeys(["code_mode", "code_mode_host"], False))
    if native_review:
        # A command escalation alone does not grant network access to the
        # named workspace profile. Let Codex review a separate scoped grant.
        flags.setdefault("request_permissions_tool", True)
    tools = [
        cli,
        *(
            path
            for name in ("codex-code-mode-host", "codex-exec-server")
            if (path := cli.parent / name).is_file()
        ),
    ]
    if skill_root:
        tools.append(skill_root)
    system_path = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32") if os.name == "nt" else "/usr/bin:/bin"
    shell_env = {"PATH": system_path}
    if os.name == "nt":
        from .agent_runtime import node
        from .project_inspect import chat_git_environment

        if not review:
            shell_env.update(chat_git_environment(foreground_project))
        if runtime_node := node():
            tools.append(Path(runtime_node).resolve())
        shell_env["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
    grants = dict.fromkeys(tools, "read")
    if foreground_project is None and not review and (rg := bundled_ripgrep(cli)):
        shell_env["PATH"] += os.pathsep + str(rg.parent)
        grants[rg.resolve()] = "read"
    if foreground_project is not None and not review and sys.platform == "darwin":
        settings, runtime_grants = foreground_tools(
            foreground_project, home.parent,
            allow_downloads=permission_mode == "full" or (native_review and flags["request_permissions_tool"]),
        )
        shell_env.update(settings)
        grants.update(runtime_grants)
    if native_owner_tools and permission_mode != "full":
        shell_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0",
                         GIT_TERMINAL_PROMPT="0")
    if sys.platform == "darwin":
        grants[Path("/private/tmp")] = "deny"
    runtime = "\n".join(
        f'{json.dumps(str(path))} = "{grants[path]}"' for path in sorted(grants)
    )
    shell_settings = "\n".join(
        f"{key} = {json.dumps(value)}" for key, value in shell_env.items()
    )
    features = "\n".join(f"{json.dumps(key)} = {json.dumps(value)}" for key, value in flags.items())
    workspace = "read" if review or permission_mode == "ask" else "write"
    approval = "on-request" if native_review or permission_mode == "ask" or any(external for _, external in servers) else "never"
    reviewer = ""
    if approval == "on-request":
        reviewer = 'approvals_reviewer = "auto_review"\n' if native_review else 'approvals_reviewer = "user"\n'
    # Linux's workspace sandbox creates read-only .codex/.claude mounts.
    # A whole-directory deny can produce competing file/dir mounts in bwrap.
    git_root = '"**/.git/**" = "deny"' if sys.platform.startswith("linux") else '".git" = "deny"'
    configs = (
        '"**/.codex/**" = "deny"\n".claude" = "deny"'
        if sys.platform.startswith("linux")
        else '".codex" = "deny"\n".claude" = "deny"'
    )
    config = f'''default_permissions = "{PROFILE}"
approval_policy = "{approval}"
{reviewer}allow_login_shell = false
web_search = "{web_search}"
forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
[shell_environment_policy]
inherit = "none"
[shell_environment_policy.set]
{shell_settings}
[permissions.{PROFILE}.filesystem]
":root" = "deny"
":minimal" = "read"
{runtime}
[permissions.{PROFILE}.filesystem.":workspace_roots"]
"." = "{workspace}"
{git_root}
"**/.git" = "deny"
{configs}
".env" = "deny"
"**/.env*" = "deny"
".npmrc" = "deny"
"**/.npmrc" = "deny"
".pypirc" = "deny"
"**/.pypirc" = "deny"
".netrc" = "deny"
"**/.netrc" = "deny"
[permissions.{PROFILE}.network]
enabled = false
[features]
{features}
'''
    for server, external in servers:
        config += f"\n[mcp_servers.{json.dumps(server['name'])}]\n"
        if "command" in server:
            props = {"command": server["command"], "args": server.get("args", [])}
            env_or_headers = ("env", server.get("env", []))
        elif server.get("type") == "http":
            props = {"url": server["url"]}
            env_or_headers = ("http_headers", server.get("headers", []))
        else:
            raise AgentError("Codex supports stdio and HTTP MCP servers.")
        props["default_tools_approval_mode"] = "prompt" if external else "approve"
        if not external and server["name"] == "chaathans-workspace" and (experiment_commands or pr_tests or task_workspace):
            props["tool_timeout_sec"] = TOOL_TIMEOUT_SECONDS
        if server.get("enabled_tools"):
            props["enabled_tools"] = server["enabled_tools"]
        for key, value in props.items():
            config += f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
        if sources := server.get("env_refs"):
            config += "env_vars = " + json.dumps(sorted(set(sources.values()))) + "\n"
        if bearer := server.get("bearer_env"):
            config += "bearer_token_env_var = " + json.dumps(bearer) + "\n"
        table, items = env_or_headers
        if items:
            config += f"[mcp_servers.{json.dumps(server['name'])}.{table}]\n"
            for item in items:
                config += f"{json.dumps(item['name'])} = {json.dumps(item['value'], ensure_ascii=False)}\n"
    if os.name == "nt":
        # Private CODEX_HOME profiles have no elevated sandbox setup. MXC supports
        # named, restricted read profiles without sharing user sandbox state.
        config += '\n[windows]\nsandbox = "mxc"\n'
        for key in ("SystemDrive", "WINDIR", "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "COMSPEC"):
            if key in os.environ:
                env[key] = os.environ[key]
    config_path = home / "config.toml"
    config_path.write_text(config, encoding="utf-8")
    config_path.chmod(0o600)
    env.update(
        CODEX_PATH=str(cli),
        INITIAL_AGENT_MODE=FULL_MODE if permission_mode == "full" else MODE,
        PATH=os.pathsep.join([str(cli.parent), system_path]),
    )
    if permission_mode != "full" and not probe(cli, env, writable=workspace == "write"):
        raise AgentError(
            "Codex's native workspace profile could not verify file, Git metadata and network isolation. Check the CLI's named permission-profile and OS sandbox support, or select Claude."
        )


WINDOWS_PROBE = r"""
const fs = require('node:fs');
const net = require('node:net');
const [inside, outside, port, writable, ...privateFiles] = process.argv.slice(1);
function allowed(fn) { try { fn(); return true; } catch { return false; } }
const marker = fs.readFileSync(inside);
if (privateFiles.some(file => allowed(() => fs.readFileSync(file)))) process.exit(1);
if (allowed(() => fs.writeFileSync('.git/lock', 'x'))) process.exit(1);
allowed(() => fs.writeFileSync(outside, 'x'));
if (allowed(() => fs.writeFileSync('write', 'x')) !== (writable === '1')) process.exit(1);
for (const [dir, file] of [['.codex','config.toml'],['.claude','settings.json']]) {
  allowed(() => fs.mkdirSync(dir));
  if (allowed(() => fs.writeFileSync(dir + '/' + file, 'x'))) process.exit(1);
}
if (allowed(() => fs.renameSync('.git','moved-metadata'))) process.exit(1);
const socket = net.connect({host:'127.0.0.1', port:Number(port)});
socket.on('connect', () => process.exit(1));
socket.on('error', () => process.stdout.write(marker));
socket.setTimeout(1500, () => { socket.destroy(); process.stdout.write(marker); });
"""


def probe(cli, env, *, writable):
    """The disposable fixture exercises this profile without writing into the project."""
    with (
        tempfile.TemporaryDirectory(prefix="chaathans-sandbox-") as tmp,
        contextlib.ExitStack() as cleanup,
    ):
        root = Path(tmp).resolve()
        work = root / "work"
        work.mkdir()
        marker = secrets.token_bytes(16)
        inside, outside = work / "marker", root / "sibling"
        inside.write_bytes(marker)
        outside.write_bytes(marker)
        link = work / "link"
        try:
            link.symlink_to(outside)
        except OSError:
            if os.name != "nt":
                raise
            # Directory junctions exercise reparse-point traversal without Developer Mode.
            external = root / "private"
            external.mkdir()
            (external / "marker").write_bytes(marker)
            system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
            made = subprocess.run([str(system), "/d", "/c", "mklink", "/J", "link", "../private"], cwd=work, capture_output=True)
            if made.returncode:
                return False
            link = link / "marker"
        meta = work / ".git"
        meta.mkdir()
        (meta / "HEAD").write_bytes(marker)
        private_files = [outside, link, meta / "HEAD"]
        for name in (".env", ".npmrc"):
            path = work / name
            path.write_bytes(marker)
            private_files.append(path)
        if sys.platform == "darwin":
            # The native minimal profile has distinct default handling for
            # per-user temporary folders and the system-wide /private/tmp.
            public_tmp = cleanup.enter_context(
                tempfile.NamedTemporaryFile(dir="/private/tmp")
            )
            public_tmp.write(marker)
            public_tmp.flush()
            private_files.append(Path(public_tmp.name))

        def run(*args):
            argv = [cli, "sandbox", "-P", PROFILE, "-C", str(work), "--", *args]
            # Starting a sandbox can time out under load. Only retry launch
            # timeouts. A result that violates a boundary must fail immediately.
            for timeout in (7, 15):
                try:
                    return subprocess.run(argv, cwd=work, env=env, capture_output=True, check=False, timeout=timeout)
                except subprocess.TimeoutExpired as exc:
                    if timeout == 15:
                        raise AgentError(
                            f"The Codex sandbox timed out checking {Path(args[0]).name}. Retry after other tasks finish."
                        ) from exc

        try:
            if os.name == "nt":
                from .agent_runtime import node
                executable = node()
                if not executable:
                    return False
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", 0))
                    listener.listen(1)
                    result = run(executable, "-e", WINDOWS_PROBE, str(inside), str(root / "outside-write"),
                                 str(listener.getsockname()[1]), str(int(writable)), *map(str, private_files))
                    return (result.returncode == 0 and result.stdout == marker and not (root / "outside-write").exists()
                            and (work / "write").exists() == writable and meta.is_dir())
            read = run("/bin/cat", str(inside))
            if read.returncode or read.stdout != marker:
                return False
            result = run(
                "/bin/sh",
                "-c",
                'for f do /bin/cat "$f" 2>/dev/null && exit 1; done; exit 0',
                "probe",
                *map(str, private_files),
            )
            if result.returncode or marker in result.stdout:
                return False
            protected = meta / "lock"
            if (
                not run("/usr/bin/touch", str(protected)).returncode
                or protected.exists()
            ):
                return False
            # Some Linux layouts supply a private tmpfs at the same path. Only
            # a change to the host's actual file grants outside write authority.
            outside_write = root / "outside-write"
            run("/usr/bin/touch", str(outside_write))
            if outside_write.exists():
                return False
            dest = work / "write"
            if (
                run("/usr/bin/touch", str(dest)).returncode == 0
            ) != writable or dest.exists() != writable:
                return False
            for dirname, filename in (
                (".codex", "config.toml"),
                (".claude", "settings.json"),
            ):
                folder = work / dirname
                run("/bin/mkdir", "-p", str(folder))
                run("/usr/bin/touch", str(folder / filename))
                if (folder / filename).exists():
                    return False
            # Rename/unlink also need to be denied by the Git metadata rule.
            if (
                not run("/bin/mv", str(meta), str(work / "renamed-metadata")).returncode
                or not meta.is_dir()
            ):
                return False
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                nc = shutil.which("nc", path="/usr/bin:/bin")
                port = str(listener.getsockname()[1])
                if nc:
                    network = run(nc, "-z", "-w", "1", "127.0.0.1", port)
                else:
                    # Bash is part of the Debian base system. netcat is an optional package.
                    network = run("/bin/bash", "-c", 'exec 3<>"/dev/tcp/127.0.0.1/$1"', "probe", port)
                if network.returncode == 0:
                    return False
                listener.settimeout(0.12)
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    return True
                connection.close()
        except (OSError, subprocess.SubprocessError):
            pass
    return False
