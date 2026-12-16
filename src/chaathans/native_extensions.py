"""The host-owned tools propose changes. The host applies only a reviewed proposal."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .models import Palette
from . import interface_extensions, memory_proposals
from .experiment_results import proposal_status
from .store import Problem, now, project_policy

FIELDS = ("title", "status", "project", "provider", "origin", "updated_at")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")


def workspace_server(session_dir):
    from .agent_runtime import agents_dir, node

    inbox = Path(session_dir) / "workspace-proposals"
    inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        "name": "chaathans-workspace",
        "command": str(node()),
        "args": [
            str(Path(__file__).with_name("workspace_mcp.cjs")),
            str(agents_dir()),
            str(inbox),
        ],
        "env": [],
    }


def drain_proposals(session_dir):
    inbox = Path(session_dir) / "workspace-proposals"
    for path in sorted(inbox.glob("*.json"), key=lambda p: p.name):
        try:
            if not path.is_symlink() and path.stat().st_size <= 64000:
                doc = json.loads(path.read_bytes())
                if isinstance(doc, dict):
                    yield doc
        finally:
            path.unlink(missing_ok=True)


def view_config(value):
    layout = value.get("layout")
    if layout == "document":
        return interface_extensions.document_config(value)
    fields = value.get("fields", ["title", "status", "project"])
    if layout not in ("board", "table", "list"):
        raise Problem(422, "Choose a board, table or list.")
    if (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= len(FIELDS)
        or not all(isinstance(f, str) and f in FIELDS for f in fields)
    ):
        raise Problem(422, "Choose supported task fields.")
    return {
        "layout": layout,
        "fields": list(dict.fromkeys(["title", *fields])),
        "status": str(value.get("status") or "")[:80],
    }


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]{0,127})\}")


def mcp_config(name, value):
    if (
        not isinstance(value, dict)
        or not isinstance(name, str)
        or not NAME.fullmatch(name)
        or name == "chaathans-workspace"
    ):
        raise Problem(
            422,
            "Choose a unique MCP name using letters, digits, dots, underscores or dashes.",
        )
    if any(
        value.get(key)
        for key in (
            "enabled_tools",
            "disabled_tools",
            "includeTools",
            "excludeTools",
            "allowedTools",
            "deniedTools",
        )
    ):
        raise Problem(
            422,
            "This server specifies per-tool access rules. Import a server with an equivalent dedicated endpoint.",
        )
    value = dict(value)
    if "http_headers" in value:
        if "headers" in value:
            raise Problem(422, "Use one set of MCP headers.")
        value["headers"] = value.pop("http_headers")
    if "env_vars" in value:
        names = value["env_vars"]
        if (
            not isinstance(names, list)
            or not all(isinstance(key, str) for key in names)
            or "env_refs" in value
        ):
            raise Problem(422, "Use a list of host environment variable names.")
        value["env_refs"] = {name: name for name in names}
    server_type = value.get("type", "http" if value.get("url") else "stdio")
    if server_type in ("http", "sse"):
        from urllib.parse import urlsplit

        url = str(value.get("url") or "")
        parsed = urlsplit(url)
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not (
                parsed.scheme == "https"
                or parsed.scheme == "http"
                and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        ):
            raise Problem(
                422, "Use HTTPS or a loopback HTTP URL without embedded credentials."
            )
        bearer = value.get("bearer_env", value.get("bearer_token_env_var"))
        headers = value.get("headers")
        if headers:
            if not isinstance(headers, dict) or len(headers) != 1:
                raise Problem(
                    422,
                    "Use an Authorization bearer token from a named environment variable.",
                )
            key, raw = next(iter(headers.items()))
            match = re.fullmatch(
                r"Bearer \$\{([A-Za-z_][A-Za-z0-9_]{0,127})\}", str(raw)
            )
            if key.lower() != "authorization" or not match or bearer:
                raise Problem(
                    422,
                    "Use an environment reference for the bearer token, such as ${SERVICE_TOKEN}.",
                )
            bearer = match[1]
        if bearer is not None and (
            not isinstance(bearer, str) or not ENV_NAME.fullmatch(bearer)
        ):
            raise Problem(
                422,
                "Enter the name of the host environment variable that holds the bearer token.",
            )
        return {
            "type": server_type,
            "name": name,
            "url": url,
            "headers": [],
            **({"bearer_env": bearer} if bearer else {}),
        }
    command, args = value.get("command"), value.get("args", [])
    if (
        server_type != "stdio"
        or not isinstance(command, str)
        or not command.strip()
        or not isinstance(args, list)
        or not all(isinstance(s, str) for s in args)
    ):
        raise Problem(
            422, "A local MCP server needs one command and a JSON array of arguments."
        )
    refs = value.get("env_refs", {})
    if not isinstance(refs, dict):
        raise Problem(422, "Use named environment references for the local command.")
    refs = dict(refs)
    source = value.get("env") or {}
    if not isinstance(source, dict):
        raise Problem(422, "Use a JSON object for server environment variables.")
    for key, raw in source.items():
        match = ENV_REF.fullmatch(str(raw))
        if not match or key in refs:
            raise Problem(
                422,
                "Use an environment reference such as ${SERVICE_TOKEN} instead of a stored secret.",
            )
        refs[key] = match[1]
    if len(refs) > 32 or any(
        not isinstance(key, str)
        or not isinstance(ref, str)
        or not ENV_NAME.fullmatch(key)
        or not ENV_NAME.fullmatch(ref)
        for key, ref in refs.items()
    ):
        raise Problem(422, "Use valid names for server and host environment variables.")
    return {
        "name": name,
        "command": command,
        "args": args,
        "env": [],
        **({"env_refs": refs} if refs else {}),
    }


def delivery(row, provider, mode):
    if row["kind"] == "plugin":
        return "Components listed separately"
    if row["kind"] == "style":
        return "Chaathans interface"
    if row["kind"] == "view" and (row.get("config") or {}).get("layout") == "document":
        return "Chaathans " + ", ".join(row["config"]["placements"])
    if row["kind"] in ("view", "kanban"):
        return "Chaathans sidebar"
    if mode != "chat" and row["kind"] == "skill":
        return "Instructions available when requested by a matching memory"
    if mode != "chat":
        tools = unattended_tools(row)
        if not tools or provider not in {"codex", "claude", "copilot"}:
            return "No tools enabled for this run type"
        return "Selected tools: " + ", ".join(tools)
    if row["kind"] == "skill":
        if provider.startswith(("registry-", "custom-")):
            return "Available through matching memory instructions"
        if provider == "antigravity":
            return "Use skills installed in Antigravity CLI"
        return "Native SKILL.md loader"
    if row.get("config", {}).get("type") == "sse" and provider == "codex":
        return "Codex requires HTTP or stdio"
    if provider == "antigravity" and row.get("config", {}).get("type") in {"http", "sse"}:
        return "Available when Antigravity advertises this transport"
    return "ACP session/new" if provider in {"claude", "copilot", "antigravity"} else "Native MCP configuration"


def scope_rows(store, project_id):
    rows = [r for r in store.items("extension") if r.get("project_id") in (None, project_id)]
    overrides = {(r["kind"], r["name"]) for r in rows if r.get("project_id")}
    return rows, overrides


def unattended_tools(row):
    tested = set(row.get("tested_tools") or [])
    return [n for n in dict.fromkeys(row.get("unattended_tools") or [])
            if n in tested and re.fullmatch(r"[A-Za-z0-9_-]+", n)]


def catalog_preview(store, project_id, provider, mode):
    if not provider or mode not in (
        "chat",
        "watch",
        "review",
    ):
        raise Problem(422, "Choose a supported agent and run type.")
    if project_id:
        store.get("project", project_id)
    rows, overrides = scope_rows(store, project_id)
    result = []
    for row in rows:
        label = delivery(row, provider, mode)
        if not row.get("enabled"):
            label = "Disabled"
        elif (
            not row.get("project_id")
            and (row["kind"], row["name"]) in overrides
            and row["kind"] in {"mcp", "skill"}
        ):
            label = "Project setting takes precedence"
        result.append(
            {
                "name": row["name"],
                "kind": row["kind"],
                "scope": "Project" if row.get("project_id") else "Global",
                "delivery": label,
            }
        )
    from . import serpapi_plugin
    if serpapi_plugin.status(store)["enabled"]:
        label = ("Search in schedules with web research" if mode == "watch" and provider in {"claude", "codex", "copilot"}
                 else delivery({"kind":"mcp","config":{"type":"http"}}, provider, mode))
        result.append({"name":"SerpApi","kind":"mcp","scope":"Global",
                       "delivery":label})
    return result


def recalled_skills(store, project_id, rules, native_names):
    names = {name.casefold(): name for rule in rules for name in rule.get("skills", [])}
    if not names:
        return []
    # Background and generic ACP agents can use the text of an enabled skill even
    # when their harness doesn't load SKILL.md. Companion tools retain their own permissions.
    rows = store.db.execute("""
        SELECT json_extract(data,'$.name'), json_extract(data,'$.instructions')
        FROM objects WHERE kind='extension' AND json_extract(data,'$.kind')='skill'
        AND json_extract(data,'$.enabled')=1
        AND json_extract(data,'$.workspace_removed_at') IS NULL
        AND lower(json_extract(data,'$.name')) IN (SELECT value FROM json_each(?))
        AND (json_extract(data,'$.project_id') IS NULL OR json_extract(data,'$.project_id')=?)
        ORDER BY json_extract(data,'$.project_id') IS NOT NULL, seq
    """, (json.dumps(list(names)), project_id))
    enabled = {name.casefold(): body for name, body in rows if name.casefold() in names and body}
    result = []
    for key, name in names.items():
        if key in native_names:
            result.append({"name": name, "delivery": "Use the native skill when its rule applies."})
        elif key in enabled:
            result.append({"name": name, "delivery": "Apply these installed skill instructions when its rule applies.",
                           "instructions": enabled[key]})
        else:
            result.append({"name": name, "delivery": "No enabled Chaathans copy. If your native client has this skill, load it. Otherwise report it as unavailable when needed."})
    return result


def runtime_extensions(store, project_id, provider=None, mode="chat"):
    rows, overrides = scope_rows(store, project_id)
    servers, skills = {}, {}
    for row in rows:
        if not row.get("enabled") or not row.get("project_id") and (row["kind"], row["name"]) in overrides:
            continue
        selected = unattended_tools(row) if mode != "chat" else []
        if mode != "chat" and (row["kind"] != "mcp" or not selected or provider not in {"claude", "codex", "copilot"}):
            continue
        if row["kind"] == "mcp" and row.get("config"):
            config = mcp_config(row["name"], row["config"])
            if selected:
                config["enabled_tools"] = selected
            servers[row["name"]] = config
        elif row["kind"] == "skill" and row.get("instructions"):
            skills[row["name"]] = {
                "name": row["name"],
                "instructions": row["instructions"],
                # Session bindings include these fields. Re-stage older text-only skill bundles.
                **({"source": row["source"], "bundle_version": 2} if row.get("source") else {}),
            }
    from . import serpapi_plugin
    if mode == "chat" and provider in (None, "claude", "codex", "copilot", "antigravity") and (builtin := serpapi_plugin.server(store)):
        servers[serpapi_plugin.NAME] = builtin
    if provider == "codex":
        servers = {
            name: cfg for name, cfg in servers.items() if cfg.get("type") != "sse"
        }
    if mode != "chat":
        return {"mcp_servers": list(servers.values())} if servers else {}
    return {"mcp_servers": list(servers.values()), "skills": list(skills.values())}


def project_repo(store, project_id, repository):
    if not project_id or not REPOSITORY.fullmatch(repository):
        raise Problem(422, "Choose a repository attached to this project.")
    for watch in store.items("watch", project_id=project_id):
        if (watch.get("repository") or "").casefold() == repository.casefold():
            return True
        if watch.get("organization") == repository.casefold().split("/")[0]:
            # Only repositories for which this watch actually observed a matching thread.
            if store.setting("github-observed:"+watch["id"]+":"+repository.casefold(),False):
                return True
    project = store.get("project", project_id)
    result = subprocess.run(
        [
            "git",
            "-C",
            project["path"],
            "config",
            "--local",
            "--get",
            "remote.origin.url",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    remote = result.stdout.strip().removesuffix(".git").lower()
    return remote in {
        "https://github.com/" + repository.lower(),
        "git@github.com:" + repository.lower(),
        "ssh://git@github.com/" + repository.lower(),
    }


def proposal_details(store, run, tool, args):
    name = str(args.get("name") or "").strip()[:100]
    scope = args.get("scope", "global")
    allowed_scopes = ("global", "project", "chat") if tool == "propose_rule" else ("global", "project")
    if (
        scope not in allowed_scopes
        or scope == "chat" and not run.get("chat_id")
        or scope == "project"
        and not run.get("project_id")
    ):
        raise Problem(422, "Choose an available extension scope.")
    if tool == "draft_git_action":
        from .git_actions import proposal_details as git_proposal

        return git_proposal(store, run, args)
    if tool == "propose_project_automation":
        if (not run.get("project_id") or run.get("origin") != "user" or not run.get("message_id")
                or any(run.get(field) for field in ("source_run_id", "review_of", "helper_of", "goal_id", "auto_review"))):
            raise Problem(422, "Change project automation from an interactive project chat.")
        allowed = {"local_experiments": ("inherit", "on", "off"), "role": ("Contributor", "Maintainer")}
        if not args or any(field not in allowed or value not in allowed[field] for field, value in args.items()):
            raise Problem(422, "Choose a local experiment setting or a GitHub role for this project.")
        project = store.get("project", run["project_id"])
        before = {field: project[field] for field in allowed if field in args}
        changes = {field: args[field] for field in before}
        if before == changes:
            raise Problem(409, "This project already has these automation settings.")
        details = []
        if "local_experiments" in changes:
            labels = {"inherit": "Use the project default for local experiments.",
                      "on": "Turn on local experiments.", "off": "Turn off local experiments."}
            details.append(labels[changes["local_experiments"]])
            if changes["local_experiments"] != "off" and store.setting("preferences", {}).get("initiative") == "no":
                details.append("Workspace initiative is Off. Automatic work is paused.")
        if "role" in changes:
            role = changes["role"]
            details.append(f"Use the {role} role.")
            if project.get("github_role_watch", True):
                details.append("On GitHub, follow reviews on your own pull requests." if role == "Contributor" else
                               "On GitHub, follow incoming issues and pull requests, plus reviews on your own pull requests.")
            else:
                details.append("The role watch is turned off.")
            level = store.setting("preferences", {}).get("initiative", "medium")
            policy = project_policy({**project, **changes}, level)
            if policy["local_experiments"] == "inherit" and policy["experiments_enabled"] != project["experiments_enabled"]:
                details.append("This role also makes the project eligible for local experiments." if policy["experiments_enabled"]
                               else "This role also turns off local experiments by default.")
        return "Change automation for " + project["name"], " ".join(details), {
            "scope": "project", "before": before, "changes": changes,
        }
    if tool == "customize_interface":
        return interface_extensions.proposal(store, run, args, name, scope)
    if tool == "propose_view" and name:
        if args.get("layout") == "document":
            return interface_extensions.proposal(store, run, {**args, "kind":"view", "config":args}, name, scope)
        project_id = run.get("project_id") if scope == "project" else None
        value = interface_extensions.extension_value(store, "view", name, args.get("description"),
                                                    scope, view_config(args), project_id)
        action = "Update" if value["based_on"] else "Add"
        return action + " " + name, f"{action} this view in the {scope} sidebar.", value
    if tool == "propose_watch":
        if args.get("project_check"):
            raise Problem(422, "Only the owner can configure a revision command in New watch.")
        if "chat_id" in args or "project_id" in args:
            raise Problem(422, "The current chat determines where the watch runs.")
        from .models import WatchCreate

        project_id = run.get("project_id")
        destination = {"project_id": project_id}
        if not project_id:
            if args.get("kind") != "schedule":
                raise Problem(422, "Choose a scheduled instruction for this chat. File and repository watches need a project.")
            chat = store.get("chat", run["chat_id"])
            if chat.get("archived") or chat.get("project_id"):
                raise Problem(409, "The chat changed while this watch was being drafted. Request it again from the current chat.")
            destination["chat_id"] = chat["id"]
        value = WatchCreate.model_validate(
            {**args, **destination}
        ).model_dump(exclude_none=True)
        detail = "Enable this watch for the current project." if project_id else "Post each scheduled report in this chat."
        if value.get("notebook_target"):
            from .notebook_pages import target_label
            if value["kind"] != "schedule":
                raise Problem(422, "Only a scheduled instruction can have a result page.")
            label = target_label(store, value["notebook_target"], project_id)
            detail += f" Append each completed result to {label}."
        if value["kind"] == "schedule":
            from .schedules import next_occurrence
            from datetime import datetime, timezone

            if not value.get("prompt"):
                raise Problem(422, "A scheduled task needs an instruction.")
            if value.get("web_research", bool(value.get("chat_id"))):
                detail += " Allow public web research using the agent’s search and SerpApi when enabled."
            next_occurrence(
                value.get("cron"), value["timezone"], datetime.now(timezone.utc)
            )
        return (
            "Start watch: " + (name or value["kind"]),
            detail,
            value,
        )
    if tool == "propose_theme":
        if scope != "global":
            raise Problem(422, "Themes apply to the whole workspace.")
        try:
            palette = Palette.model_validate({k: v for k, v in args.items() if k != "scope"}).model_dump()
        except ValueError as exc:
            raise Problem(
                422, "Choose a theme name, mode and two six-digit hex colors."
            ) from exc
        value = interface_extensions.settings_value(store, {"theme": "custom", "custom_theme": palette})
        return "Use " + palette["name"], "Apply this workspace palette.", value
    if tool == "propose_ide_shortcut" and isinstance(args.get("enabled"), bool):
        from .workspace_commands import EDITOR_NAMES, editor_shortcut

        editor = args.get("editor")
        if scope != "global":
            raise Problem(422, "The editor shortcut applies to every desktop project toolbar.")
        if editor is not None and (not isinstance(editor, str) or editor not in EDITOR_NAMES):
            raise Problem(422, "Choose an editor from Settings.")
        preview = editor_shortcut(args["enabled"], editor)
        config = {"ide_pinned": args["enabled"]}
        if preview.get("editor"):
            config["editor"] = editor
        return (
            preview["title"],
            preview["description"],
            interface_extensions.settings_value(store, config),
        )
    if tool == "propose_memory_suggestions" and isinstance(args.get("enabled"), bool):
        if scope != "global":
            raise Problem(422, "Rule suggestions are a workspace-wide setting.")
        return (
            ("Enable" if args["enabled"] else "Turn off") + " rule suggestions",
            "Change whether agents may suggest new rules across this workspace. Explicitly saved rules still apply.",
            {"enabled": args["enabled"]},
        )
    if tool == "propose_rule":
        return memory_proposals.details(store, run, args, scope)
    if tool == "draft_github_reply":
        repo, number, body = (
            args.get("repository", ""),
            args.get("number"),
            args.get("body"),
        )
        action, revision = args.get("action"), args.get("revision", "")
        if (
            not isinstance(repo, str)
            or not project_repo(store, run.get("project_id"), repo)
            or type(number) is not int
            or number < 1
            or not isinstance(body, str)
            or not 0 < len(body.strip()) <= 60000
        ):
            raise Problem(
                422,
                "Choose a watched or origin repository, an issue or PR number, and a message.",
            )
        watched_pr_comment = action == "comment" and run.get("github_work") in {"feedback_fix", "pr_review"}
        if (
            action not in ("comment", "review")
            or (action == "review" or watched_pr_comment)
            and not (isinstance(revision, str) and re.fullmatch("[0-9a-fA-F]{40}", revision))
        ):
            raise Problem(422, "A PR review needs the exact tested commit SHA.")
        return (
            f"Post {action} on {repo}#{number}",
            "Send the exact text below to GitHub using your local account.",
            {
                "repository": repo,
                "number": number,
                "body": body,
                "action": action,
                "revision": revision,
                **({"require_pr_head": True} if watched_pr_comment else {}),
            },
        )
    raise Problem(422, "Unsupported workspace proposal.")


def record_proposal(store, run, proposal):
    try:
        args, tool = proposal["arguments"], proposal["tool"]
        if tool == "propose_rule" and (receipt := memory_proposals.previous_feedback(store, run, args)):
            return receipt
        title, description, value = proposal_details(store, run, tool, args)
    except (KeyError, TypeError, ValueError, AttributeError, Problem) as exc:
        return {"error": str(exc)}
    content = json.dumps(value, indent=2, ensure_ascii=False)
    key = hashlib.sha256((tool + content).encode()).hexdigest()
    for row in store.items("approval", run_id=run["id"]):
        if row.get("fingerprint") == key:
            return {"approval_id": row["id"], "status": row["status"]}
    if tool == "propose_rule":
        try:
            if receipt := memory_proposals.automatic_save(store, run, args, value):
                return receipt
        except Problem as exc:
            return {"error": str(exc)}
    row = store.add(
        "approval",
        kind="workspace_change",
        tool=tool,
        value=value,
        fingerprint=key,
        content=content,
        description=description,
        title=title,
        status=proposal_status(store, run),
        chat_id=run["chat_id"],
        project_id=run.get("project_id"),
        run_id=run["id"],
    )
    store.event(
        run["id"], {"type": "approval", "approval_id": row["id"], "text": title}
    )
    return {"approval_id": row["id"], "status": row["status"]}


def gh_json(endpoint, data=None):
    gh = shutil.which(
        "gh",
        path=os.pathsep.join(
            [os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"]
        ),
    )
    if not gh:
        raise Problem(409, "Install GitHub CLI and sign in before publishing.")
    args = [gh, "api", "--hostname", "github.com", endpoint]
    if data is not None:
        args.extend(["--method", "POST", "--input", "-"])
    try:
        p = subprocess.run(
            args,
            input=json.dumps(data) if data is not None else "",
            capture_output=True,
            text=True,
            timeout=35,
        )
        if p.returncode:
            raise Problem(
                409,
                "GitHub CLI could not confirm this request. Check the account and GitHub item.",
            )
        return json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise Problem(
            409,
            "GitHub did not return a confirmed response. Check the destination before retrying.",
        ) from exc


async def publish_reviewed(store, identifier):
    import asyncio

    row = store.get("approval", identifier)
    if row["status"] != "pending":
        return row
    v = row["value"]
    repository, number = v["repository"], v["number"]
    if not project_repo(store, row["project_id"], repository):
        raise Problem(409, "The repository no longer belongs to this project.")
    store.update("approval", identifier, status="checking")
    if v["action"] == "review" or v.get("require_pr_head"):
        try:
            pull = await asyncio.to_thread(
                gh_json, f"repos/{repository}/pulls/{number}"
            )
        except Exception:
            store.update("approval", identifier, status="pending")
            raise
        if pull.get("state") == "closed" or pull.get("head", {}).get("sha", "").lower() != v["revision"].lower():
            store.update("approval", identifier, status="stale")
            raise Problem(409, "The PR revision changed. Request a fresh review.")
    if v["action"] == "review":
        endpoint = f"repos/{repository}/pulls/{number}/reviews"
        body = {"event": "COMMENT", "commit_id": v["revision"], "body": v["body"]}
    else:
        endpoint = f"repos/{repository}/issues/{number}/comments"
        body = {"body": v["body"]}
    store.update("approval", identifier, status="sending")
    try:
        result = await asyncio.to_thread(gh_json, endpoint, body)
    except Exception:
        store.update("approval", identifier, status="unconfirmed")
        raise
    return store.update(
        "approval",
        identifier,
        status="approved",
        decided_at=now(),
        url=result.get("html_url"),
    )


def decide_workspace(store, identifier, approve, *, update_preferences=None):
    row = store.get("approval", identifier)
    if row["status"] != "pending":
        return row
    if not approve:
        return store.update("approval", identifier, status="rejected", decided_at=now())
    v, tool = row["value"], row["tool"]
    project_id = row["project_id"] if v.get("scope") in ("project", "chat") else None
    with store.transaction():
        if tool in ("customize_interface", "propose_theme", "propose_ide_shortcut", "propose_view"):
            # Normalize approvals saved before the aliases carried versioned interface values.
            if "kind" not in v:
                if tool == "propose_theme":
                    v = {"kind": "settings", "config": {"theme": "custom", "custom_theme": v}}
                elif tool == "propose_ide_shortcut":
                    config = {"ide_pinned": v["enabled"]}
                    if v["enabled"] and v.get("editor"):
                        config["editor"] = v["editor"]
                    v = {"kind": "settings", "config": config}
                elif tool == "propose_view":
                    v = {"kind": "view", "scope": v["scope"], "name": v["name"],
                         "description": v.get("description", ""), "config": view_config(v), "based_on": None}
            interface_extensions.apply(store, v, project_id, update_preferences)
        elif tool == "propose_project_automation":
            project = store.get("project", project_id)
            if store.get("chat", row["chat_id"]).get("project_id") != project_id:
                raise Problem(409, "The chat moved. Request these settings again in the intended project.")
            changes = v["changes"]
            if any(project[field] not in (v["before"][field], desired) for field, desired in changes.items()):
                raise Problem(409, "These project settings changed. Review them and request a fresh proposal.")
            delta = {field: value for field, value in changes.items() if project[field] != value}
            if delta:
                store.update("project", project_id, **delta)
        elif tool == "propose_rule":
            saved = memory_proposals.apply(store, row)
            store.update("approval", identifier, memory_id=saved["id"], touch=False)
        elif tool == "propose_memory_suggestions":
            pref = store.setting("preferences", {})
            if v["enabled"] and not pref.get("suggest_rules", True):
                pref.setdefault("auto_save_preferences", False)
            pref["suggest_rules"] = v["enabled"]
            store.set_setting("preferences", pref)
        else:
            raise Problem(422, "Unsupported workspace proposal.")
        return store.update("approval", identifier, status="approved", decided_at=now())


async def check_mcp(extension, *, verify_serpapi_key=None):
    import asyncio
    import contextlib
    from .agent_runtime import agents_dir, node

    cfg = mcp_config(extension["name"], extension["config"])
    env = None
    if verify_serpapi_key is not None:
        from .serpapi_plugin import ENDPOINT
        if cfg.get("url") != ENDPOINT:
            raise Problem(422, "Invalid SerpApi endpoint.")
        cfg.update(verify_serpapi=True, bearer_env="CHAATHANS_SERPAPI_CHECK")
        env = {"CHAATHANS_SERPAPI_CHECK":verify_serpapi_key, **{k:os.environ[k] for k in ("PATH","SYSTEMROOT","TMPDIR") if k in os.environ}}
    # npx may have to download a native tool before the server can answer.
    launcher = Path(cfg.get("command", "")).name.lower()
    if launcher in {"npx", "npx.cmd", "npx.exe"}:
        timeout = 120
    elif verify_serpapi_key is not None:
        # Validation also executes a live search after MCP discovery.
        timeout = 65
    else:
        timeout = 18
    proc = await asyncio.create_subprocess_exec(
        node(),
        str(Path(__file__).with_name("workspace_mcp.cjs")),
        str(agents_dir()),
        "--list-tools",
        str(timeout),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
        start_new_session=os.name == "posix",
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(json.dumps(cfg).encode()), timeout)
        if verify_serpapi_key and proc.returncode:
            raise Problem(409, "SerpApi could not complete the test search. Check the key, account allowance and connection.")
        if proc.returncode or len(out) > 64000:
            raise Problem(
                409,
                "The MCP server did not return a tool list. Check its command, URL and sign-in.",
            )
        return json.loads(out)
    except asyncio.TimeoutError as exc:
        raise Problem(408, "The MCP server timed out.") from exc
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                if os.name == "posix":
                    import signal

                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            await proc.wait()
