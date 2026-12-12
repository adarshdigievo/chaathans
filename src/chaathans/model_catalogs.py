"""Small account- and adapter-specific previews of native ACP model choices."""

import json
import re
import time

KEY = "native-model-catalogs"
MAX_SCOPES = 12
RETENTION = 7 * 86400


def choices(option):
    rows = []
    seen = set()
    for entry in option.get("options") or []:
        if not isinstance(entry, dict):
            continue
        items = entry.get("options")
        group = (entry.get("name") or entry.get("group")) if isinstance(items, list) else None
        for item in items if isinstance(items, list) else [entry]:
            value = item.get("value") if isinstance(item, dict) else None
            if not isinstance(value, str) or not value or value in seen:
                continue
            seen.add(value)
            name = item.get("name")
            choice = {"value": value, "name": name if isinstance(name, str) and name else value}
            if isinstance(group, str) and group:
                choice["group"] = group
            if isinstance(item.get("description"), str) and item["description"]:
                choice["description"] = item["description"]
            rows.append(choice)
    return rows


def advertised_model(option, requested):
    """Resolve a pinned Claude version only when the adapter labels its alias with that version."""
    if not requested or not requested.startswith("claude-"):
        return requested
    models = choices(option)
    if any(item["value"] == requested for item in models):
        return requested
    requested_version = requested.replace(".", "-")
    matches = []
    for item in models:
        label = re.sub(r"[^a-z0-9]+", "-", item["name"].casefold()).strip("-").removeprefix("claude-")
        alias = item["value"].removeprefix("claude-")
        if "claude-" + label == requested_version and re.fullmatch(re.escape(alias) + r"-[0-9].*", label):
            matches.append(item["value"])
    if len(matches) == 1:
        return matches[0]
    return requested


def codex_efforts(options, models):
    """The pinned Codex ACP adapter also advertises one modelId[effort] per supported pair."""
    if not isinstance(models, dict):
        return {}
    base = next((o for o in options if o.get("category") == "model"), {})
    names = {item["value"] for item in choices(base)}
    by_model = {}
    for row in models.get("availableModels") or []:
        value = row.get("modelId") if isinstance(row, dict) else None
        match = re.fullmatch(r"([^\[\]]+)\[([^\[\]]+)\]", value) if isinstance(value, str) else None
        if match and match[1] in names:
            effort = match[2]
            by_model.setdefault(match[1], {})[effort] = {
                "value": effort, "name": effort[:1].upper() + effort[1:],
            }
    return {model: list(levels.values()) for model, levels in by_model.items()}


class Catalogs:
    def __init__(self, store):
        self.store = store
        self.entries = store.setting(KEY, {})

    def preview(self, key):
        record = self.entries.get(key, {})
        cutoff = time.time() - RETENTION
        visible = {}
        for role, data in record.items():
            if data["time"] > cutoff:
                visible[role] = {
                    "models": data["models"], "default_model": data.get("default_model")
                    if data["efforts"].get("", {}).get("time", 0) > cutoff else None,
                    "efforts": {m: value["choices"] for m, value in data["efforts"].items() if value["time"] > cutoff},
                }
        return visible

    def remember(self, key, model, review, options, *, efforts_by_model=None):
        if not key or key.startswith("live:"):
            return
        model_option = next((o for o in options if o.get("category") == "model"), None)
        if not model_option:
            return
        role = "review" if review else "writer"
        scope = self.entries.get(key, {})
        previous = scope.get(role, {})
        models = choices(model_option)
        names = {m["value"] for m in models}
        if model and advertised_model(model_option, model) not in names:
            return
        now = time.time()
        current = model_option.get("currentValue")
        default = previous.get("default_model") if model else current
        efforts = {m:v for m,v in previous.get("efforts", {}).items()
                   if (not m or m in names) and v["time"] > now - RETENTION}
        for name, levels in (efforts_by_model or {}).items():
            if name in names:
                efforts[name] = {"time": now, "choices": levels}
        effort = next((o for o in options if o.get("category") == "thought_level"), {})
        exact = {"time": now, "choices": choices(effort)}
        if not model:
            efforts[""] = exact
        if current in names:
            efforts[current] = exact
        data = {"time":now,"models":models,"default_model":default if default in names else None,"efforts":efforts}
        if len(json.dumps(data)) > 128 * 1024:
            return
        self.entries.pop(key, None)
        self.entries[key] = {**scope, role:data}
        while len(self.entries) > MAX_SCOPES:
            del self.entries[next(iter(self.entries))]
        self.store.set_setting(KEY, self.entries)
