"""Launch explicitly connected registry clients with their native user profile."""

import os
import sys
from collections import Counter
from pathlib import Path

from .acp_transport import AgentError
from .model_catalogs import choices
from .project_shell import shell_environment
from .store import Problem


REVIEW_EDITS_MESSAGE = ("This registry agent uses its native file permissions. To use it here, select Native in "
                        "Project settings → Project file edits. You can also choose an agent that supports review mode.")

MODE_CATEGORIES = ("mode", "permissions")
LEGACY_MODE_ID = "_legacy_mode"


def mode_options(config, legacy=None, previous=()):
    """Keep agent-defined IDs, labels and meanings; prefer modern configuration when present."""
    items = [o for o in config or [] if isinstance(o, dict) and isinstance(o.get("id"), str)]
    ids = Counter(o["id"] for o in items)
    selectors = [o for o in items if o.get("category") == "permissions"] or [
        o for o in items if o.get("category") == "mode"
    ]
    if selectors:
        rows = []
        for option in selectors:
            if (option["id"] and ids[option["id"]] == 1 and option.get("type") == "select"
                    and isinstance(option.get("options"), list) and (entries := choices(option))):
                rows.append({**option, "options": entries})
        return rows
    if LEGACY_MODE_ID in ids:
        return []
    if legacy is None:
        return [o for o in previous if o.get("type") == "legacy_mode"]
    if not isinstance(legacy, dict):
        return []
    values = [{"value": row["id"], "name": row.get("name") or row["id"],
               **({"description": row["description"]} if isinstance(row.get("description"), str) else {})}
              for row in legacy.get("availableModes") or [] if isinstance(row, dict)
              and isinstance(row.get("id"), str) and row["id"]]
    if not values:
        return []
    return [{"id": LEGACY_MODE_ID, "type": "legacy_mode", "category": "mode", "name": "Session mode",
             "currentValue": legacy.get("currentModeId"), "options": values}]


def selected_mode(options, selection):
    return next((o for o in options if o.get("id") == selection["config_id"] and o.get("category") in MODE_CATEGORIES
                 and any(c["value"] == selection["value"] for c in choices(o))), None)


def mode_for_message(chat, request, provider):
    saved = chat.get("registry_mode") if chat.get("permission_provider") == provider else None
    if "registry_mode" in request.model_fields_set:
        expected = request.registry_mode.model_dump() if request.registry_mode else None
        if expected != saved:
            raise Problem(409, "The agent’s session mode changed. Check chat permissions before sending.")
    return saved


def revision(agent):
    installation = agent.get("connection_id") or f"{agent['id']}:{agent['version']}:{agent['created_at']}"
    return installation + (":" + agent["auth_revision"] if agent.get("auth_revision") else "")


def launcher_available(agent):
    path = Path(agent["path"])
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        return False
    if agent.get("distribution") == "npx" and not path.is_relative_to(agent["install_dir"]):
        # JavaScript packages use a shared Node executable and a private entry script.
        args = agent.get("argv") or []
        return bool(args and Path(args[0]).is_relative_to(agent["install_dir"]) and Path(args[0]).is_file())
    return True


def provider_rows(store):
    for agent in store.items("registry_agent"):
        from .custom_adapters import platform_runner
        available = launcher_available(agent)
        scoped = available and bool(agent.get("install_dir")) and bool(platform_runner())
        yield {
            "id": agent["id"], "name": agent["name"], "registry_id": agent["registry_id"],
            "version": agent["version"], "catalog_revision": revision(agent),
            "available": available, "background": scoped, "review": scoped,
            "allowance_supported": False, "queue": True,
            "status": "connected" if available else "unavailable",
            "detail": "" if available else "Reconnect this agent in the ACP registry to restore its launcher.",
        }


def launch(agent):
    path = Path(agent["path"])
    if not launcher_available(agent):
        raise AgentError("The registry agent's launcher is missing. Reconnect it in Settings.")
    env = shell_environment()
    env.update({key: value for key, value in os.environ.items() if key.upper() in {
        "XDG_CACHE_HOME", "XDG_STATE_HOME", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
        "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    }})
    env.update(agent.get("env", {}))
    return [str(path), *agent["argv"]], env


def scoped_launch(agent, work, session, *, writable=False):
    """Launch a connected ACP executable against only its install and its task workspace."""
    from .custom_adapters import platform_runner

    command, env = launch(agent)
    binary = Path(command[0]).resolve(strict=True)
    if not agent.get("install_dir"):
        raise AgentError("Reconnect this adapter to select its isolated installation directory.")
    install = Path(agent["install_dir"]).resolve(strict=True)
    if install in {Path(install.anchor), Path.home().resolve()} or not install.is_dir():
        raise AgentError("The isolated adapter installation directory is unavailable.")
    runner = platform_runner()
    if not runner:
        raise AgentError("This system has no isolated process runner for the selected adapter.")
    home = session / "adapter-home"
    home.mkdir(mode=0o700, exist_ok=True)
    env = {k: env[k] for k in ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in env}
    env.update(agent.get("env", {}))
    env.update(HOME=str(home), TMPDIR=str(home), XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home))
    # Network is used by the adapter's own model connection. Host account homes and
    # live checkouts are never mounted in this process.
    if sys.platform == "darwin":
        policy = """(version 1)(deny default)(import "system.sb")
(allow process-fork)(allow process-exec)(allow sysctl-read)(allow network-outbound)
(allow file-read-metadata)(allow file-read* file-map-executable (subpath "/System") (subpath "/usr")
  (subpath "/Library/Apple") (subpath "/opt/homebrew") (subpath "/bin") (subpath "/private/etc")
  (literal "/dev/null") (literal "/dev/urandom") (literal (param "BIN")) (subpath (param "INSTALL"))
  (subpath (param "WORK")) (subpath (param "HOME")))
(allow file-write* (subpath (param "HOME")))"""
        if writable:
            policy += '(allow file-write* (subpath (param "WORK")))'
        return [runner, "-D", "BIN=" + str(binary), "-D", "INSTALL=" + str(install), "-D", "WORK=" + str(work),
                "-D", "HOME=" + str(home), "-p", policy, *command], env
    argv = [runner, "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp"]
    for directory in ("/usr", "/bin", "/lib", "/lib64", "/etc/ssl", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf"):
        if Path(directory).exists():
            argv.extend(["--ro-bind", directory, directory])
    argv.extend(["--ro-bind", str(install), str(install)])
    if not binary.is_relative_to(install):
        argv.extend(["--ro-bind", str(binary), str(binary)])
    return [*argv, "--bind", str(home), str(home), "--bind" if writable else "--ro-bind",
            str(work), str(work), "--chdir", str(work), "--", *command], env


def auth_methods(hello):
    return [
        {"id": item["id"], "type": item.get("type") or "agent",
         "name": str(item.get("name") or item["id"])[:240],
         "description": str(item.get("description") or "")[:1000]}
        for item in hello.get("authMethods") or []
        if isinstance(item, dict) and isinstance(item.get("id"), str) and 0 < len(item["id"]) <= 240
    ]
