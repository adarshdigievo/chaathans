"""Import portable skills, MCP config and plugin manifests without launching them."""

import json
import os
import tomllib
from pathlib import Path

from .native_extensions import NAME, mcp_config, view_config
from .interface_extensions import style_config
from .store import Problem


def text_file(path, root):
    if (
        not path.resolve().is_relative_to(root)
        or not path.is_file()
        or path.stat().st_size > 160000
    ):
        raise Problem(
            422, "Choose a small regular manifest inside the selected folder."
        )
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise Problem(422, "Cannot read this manifest as UTF-8.") from exc


def json_file(path, root):
    try:
        value = json.loads(text_file(path, root))
    except ValueError as exc:
        raise Problem(422, "The selected file contains invalid JSON.") from exc
    if not isinstance(value, dict):
        raise Problem(422, "The manifest must be a JSON object.")
    return value


def skill(path, root):
    source = text_file(path, root)
    name = path.parent.name
    if not NAME.fullmatch(name) or not source.strip() or len(source) > 64000:
        raise Problem(
            422,
            "A skill needs a short directory name and a SKILL.md file of up to 64,000 characters.",
        )
    # The native harness interprets the skill frontmatter.
    return {"name": name, "kind": "skill", "instructions": source, "source": str(path)}


def discover_skills(project_root=None):
    if project_root is not None:
        roots = [Path(project_root) / ".agents" / "skills"]
    else:
        home = Path.home()
        config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        roots = [home / ".agents" / "skills", config / "agents" / "skills"]
    found = {}
    for directory in roots:
        for path in sorted(directory.glob("*/SKILL.md")):
            if path.is_file():
                found.setdefault(
                    path.resolve(), {"name": path.parent.name, "path": str(path)}
                )
            if len(found) >= 200:
                return list(found.values())
    return list(found.values())


def plugin_path(root, value):
    if not isinstance(value, str) or Path(value).is_absolute():
        raise Problem(422, "Plugin component paths must be relative to their folder.")
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise Problem(422, "The plugin component must be inside the selected plugin.")
    return path


def servers(config, root=None):
    if not isinstance(config, dict):
        raise Problem(422, "Choose a JSON object with named MCP servers.")
    items = config.get("mcpServers", config.get("servers", config))
    if not isinstance(items, dict) or len(items) > 32:
        raise Problem(422, "Use at most 32 named MCP servers.")
    rows = []
    for name, definition in items.items():
        if not isinstance(definition, dict):
            raise Problem(422, "Each MCP server needs a command or a URL.")
        value = dict(definition)
        if root:

            def local_path(item):
                for marker in (
                    "${CLAUDE_PLUGIN_ROOT}",
                    "${PLUGIN_ROOT}",
                    "${CODEX_PLUGIN_ROOT}",
                ):
                    if isinstance(item, str) and item.startswith(marker + "/"):
                        return str(plugin_path(root, item[len(marker) + 1 :]))
                return item

            if "command" in value:
                value["command"] = local_path(value["command"])
            if isinstance(value.get("args"), list):
                value["args"] = [local_path(arg) for arg in value["args"]]
        rows.append({"name": name, "kind": "mcp", "config": mcp_config(name, value)})
    return rows


def declared_paths(root, entries):
    if entries is None:
        return []
    values = entries if isinstance(entries, list) else [entries]
    if len(values) > 64:
        raise Problem(422, "Choose a plugin with at most 64 component directories.")
    return [plugin_path(root, value) for value in values]


def scan(path):
    path = Path(path).expanduser().resolve(strict=True)
    root = path if path.is_dir() else path.parent
    if path.is_file():
        if path.name == "SKILL.md":
            return [skill(path, root)]
        if path.suffix.lower() == ".toml":
            try:
                values = tomllib.loads(text_file(path, root)).get("mcp_servers")
            except tomllib.TOMLDecodeError as exc:
                raise Problem(
                    422, "The MCP configuration contains invalid TOML."
                ) from exc
            return servers(values)
        if path.name == "plugin.json":
            return scan(
                path.parent.parent
                if path.parent.name in (".plugin", ".claude-plugin", ".codex-plugin")
                else path.parent
            )
        return servers(json_file(path, root))
    if (path / "SKILL.md").is_file():
        return [skill(path / "SKILL.md", root)]
    manifest = next(
        (
            path / k
            for k in (
                "plugin.json",
                ".plugin/plugin.json",
                ".claude-plugin/plugin.json",
                ".codex-plugin/plugin.json",
            )
            if (path / k).is_file()
        ),
        None,
    )
    if manifest:
        config = json_file(manifest, root)
        name = config.get("name") or path.name
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Problem(422, "Use a valid plugin name.")
        items = []
        skill_paths = declared_paths(root, config.get("skills")) or [path / "skills"]
        files = set()
        for directory in skill_paths:
            if directory.name == "SKILL.md":
                files.add(directory)
            elif (directory / "SKILL.md").is_file():
                files.add(directory / "SKILL.md")
            else:
                files.update(directory.glob("*/SKILL.md"))
        items.extend(skill(p, root) for p in sorted(files)[:64])
        declared = config.get("mcpServers")
        if isinstance(declared, dict):
            items.extend(servers(declared, root))
        mcp_paths = (
            declared_paths(root, declared)
            if declared and not isinstance(declared, dict)
            else []
        )
        if not mcp_paths:
            mcp_paths = [
                p for p in (path / ".mcp.json", path / "mcp.json") if p.is_file()
            ][:1]
        for spec in mcp_paths:
            items.extend(servers(json_file(spec, root), root))
        view = (
            config.get("chaathans", {}).get("view")
            if isinstance(config.get("chaathans"), dict)
            else None
        )
        if isinstance(view, dict):
            items.append(
                {
                    "kind": "view",
                    "name": str(view.get("name") or name)[:100],
                    "config": view_config(view),
                }
            )
        style = (config.get("chaathans") or {}).get("style") if isinstance(config.get("chaathans"), dict) else None
        if isinstance(style, dict):
            items.append({"kind":"style", "name":str(style.get("name") or name)[:100], "config":style_config(style)})
        if not items:
            raise Problem(
                422,
                f"{name} contains no skills, MCP servers, Chaathans views or styles to import. "
                "Install provider-specific components through their native agent.",
            )
        return [
            {
                "kind": "plugin",
                "name": name,
                "description": str(config.get("description") or "")[:600],
                "source": str(manifest),
                "components": [item["name"] for item in items],
            },
            *items,
        ]
    matches = sorted(path.glob("*/SKILL.md"))
    if not matches:
        raise Problem(
            422, "Choose a plugin folder, skill directory, SKILL.md, or MCP JSON file."
        )
    return [skill(p, root) for p in matches[:64]]


def register(store, fields):
    fields = dict(fields)
    if fields.get("scope") == "global":
        fields["project_id"] = None
    project = fields.get("project_id")
    if fields.get("scope") == "project" and not project:
        raise Problem(422, "Choose a project for this extension.")
    if project:
        store.get("project", project)
    fields["scope"] = "project" if project else "global"
    fields.setdefault("enabled", True)
    if fields["kind"] == "mcp":
        from .serpapi_plugin import NAME
        if fields["name"].casefold() == NAME:
            raise Problem(409, "Use the built-in SerpApi settings for this server name.")
        fields["config"] = mcp_config(fields["name"], fields.get("config") or {})
    if fields["kind"] == "view":
        fields["config"] = view_config(fields.get("config") or {})
    if fields["kind"] == "style":
        fields["config"] = style_config(fields.get("config") or {})
    if fields["kind"] == "skill" and not fields.get("instructions"):
        raise Problem(422, "Enter instructions or import SKILL.md.")
    for existing in store.items("extension", project_id=project):
        if existing["kind"] == fields["kind"] and (
            existing["name"].casefold() == fields["name"].casefold()
            or fields["kind"] == "kanban"
        ):
            # Re-imports cannot replace trusted configuration behind the user's back.
            if fields["kind"] != "kanban" and any(
                fields.get(k) and fields[k] != existing.get(k)
                for k in ("config", "instructions")
            ):
                raise Problem(
                    409,
                    f"An extension named {fields['name']} has a different configuration. Remove the old entry to replace it.",
                )
            return existing
    return store.add("extension", **fields)


def import_components(store, items, project_id):
    """Import a complete set or roll back, including any duplicate-name conflict."""
    with store.transaction():
        return [
            register(
                store,
                {**item, "project_id": project_id, "enabled": item["kind"] not in {"mcp","style"}
                 and (item.get("config") or {}).get("layout") != "document"},
            )
            for item in items
        ]
