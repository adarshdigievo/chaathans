"""Owner-reviewed styles and isolated HTML tools for the workspace interface."""

import hashlib
import json
from pathlib import Path

import tinycss2
from fastapi import Request
from fastapi.responses import HTMLResponse, Response

from . import interface_styles, project_sidebar
from .store import Problem
from .models import Preferences

PLACEMENTS = ("sidebar", "toolbar", "settings", "response")
READS = ("runs", "response")
HOST_ACTIONS = {
    "open_project_diff": "Open project diff",
    "open_project_files": "Browse project files",
    "draft_project_review": "Draft a project review",
}
LIFECYCLE_OPERATIONS = ("enable", "disable", "restore")
PAGE_ACCESS = " This tool can read and edit its own Markdown pages. Chats in scope can edit pages. Each schedule can save results to a page you select."
NULLABLE_APPEARANCE_KEYS = {"sidebar_width", "inspector_width", "sidebar_chat_page_size"}
APPEARANCE_KEYS = NULLABLE_APPEARANCE_KEYS | {"next_prompt_suggestions", "show_top_tabs", "typography", "theme", "color_palette", "interface_density", "custom_theme", "ide_pinned", "editor", "projects_group",
                   "chats_group", "projects_sort", "chats_sort", "sidebar_recent_chats", "sidebar_chats_first"}
GUIDE = {
    "project_sidebar": {"notes": "Call describe_interface with surface project_sidebar for saved projects. Follow next_offset with the initial revision. Match approximate names to the project name, folder and repository. When a named repository has multiple checkouts, ask which folders to keep before drafting, unless the owner specified a folder or asked for all copies. Propose the exact visible project IDs via customize_interface. Hidden projects keep their chats, files, watches and pins. New projects appear by default."},
    "settings":{"config":{"show_top_tabs":False, "typography":{"chat_size":16}},
                "keys":sorted(APPEARANCE_KEYS), "notes":"Use existing Appearance and navigation settings first. Only submitted keys change. Set interface_density to full or compact. For built-in colors, use color_palette (classic, slate, iris or tide) with theme system, light or dark. For a custom palette use theme custom and custom_theme with name, mode (light or dark), background and accent (six-digit hex). Prefer a quiet neutral background. The interface adjusts colors for contrast. Set sidebar_chats_first to true to place One-off chats above Projects. sidebar_chat_page_size is the number of chats initially shown per list (one-off, each project, or Recent) and added by Show more. Set it to null to restore default sizes."},
    "style": {"config": {"button_accent": "#a673fb"},
              "selectors": [".shell", ".sidebar", ".workbar", ".workspace-heading", ".workspace-content", ".chat-view",
                            ".message.user", ".message.assistant", ".response-actions", ".run", ".composer",
                            ".inspector-side", ".settings-page", ".page", ".dialog"],
              "tokens": ["--bg", "--sidebar", "--surface", "--text", "--muted", "--accent", "--border", "--control-radius"],
              "notes":"For button colors, set button_accent to a six-digit hex color. Primary actions including Send get the fill and a contrasting label. Secondary actions get a subtle tint. Navigation, icons, status, approvals and disabled controls retain their roles. Add optional self-contained css for other surfaces, gradients, or individual components. Apply workspace colors to :root so dialogs and popovers inherit them, including --text, --muted and --on-accent for legible labels. For gradients use button.primary:not(:disabled):not(.approve-action):not(.danger) or .send. Only style named sidebar rows, toolbar icons, selection or statuses when requested. Keep focus visible and preserve readable hover and disabled states. View > Manage interface customizations temporarily pauses custom styles and offers disable and restore controls."},
    "view": {"config":{"html":"<button id='b'>Count</button><output>0</output><script>b.onclick=()=>document.querySelector('output').textContent=++n;let n=0</script>",
                        "placements": list(PLACEMENTS), "reads": []},
             "notes":"Supply self-contained HTML with inline JS and CSS for new interactive tools. Each placement opens the same isolated tool. Optional reads are runs (up to 200 summaries in scope) and response (text of the reply used to open the tool). Access these via JSON.parse(document.querySelector('#chaathans-context').textContent). No host credentials, network or desktop bridge."},
    "actions": {
        "catalog": HOST_ACTIONS,
        "notes": "Declare the required names in config.actions on a view or notebook. Use a button with data-chaathans-action set to a catalog name to position it in your HTML. Chaathans supplies buttons for actions without a custom control. Each action follows a user click. Project tools use the current project or ask the user to choose one. Drafting a review opens an unsent chat draft. A pending proposal has a runnable preview with sample data.",
        "example": {"template":"notebook", "pages":True, "placements":["sidebar"], "actions":["open_project_diff"]},
    },
    "notebook": {
        "kind":"view", "config":{"template":"notebook", "pages":True, "placements":["sidebar"]},
        "notes":"This template provides nested Markdown pages, editing, preview, search and durable storage. Add optional html with a <style> targeting .notebook, .page-list, .page-title or .markdown-preview for a custom design. Omit template and supply html for a fully custom UI. Retain pages:true in later versions to keep access. window.chaathans.pages exposes async list(), get(id), create({title,markdown,parent_id}), update(id,revision,{title,markdown,parent_id}), append(id,markdown), delete(id,revision). list returns {pages}, get and writes return {page}; delete returns {deleted}. Use notebook_pages in a chat to read and write approved notebooks. An owner can assign a specific page to a schedule with notebook_target:{extension_id,page_id}; completed results appear there automatically.",
    },
}
DOCUMENT_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; "
    "frame-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)


def source(value, key):
    text = value.get(key)
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > 48000:
        raise Problem(422, f"Supply a nonempty {key.upper()} source of up to 48 KB.")
    return text


def style_config(value):
    colors = {"button_accent": interface_styles.button_accent(value["button_accent"])} if "button_accent" in value else {}
    if colors and (value.get("css") is None or isinstance(value["css"], str) and not value["css"].strip()):
        return colors
    css = source(value, "css")

    def check(tokens, depth=0):
        if depth > 32:
            raise Problem(422, "The stylesheet is nested too deeply.")
        for token in tokens:
            if token.type == "error":
                raise Problem(422, "The stylesheet contains an invalid CSS rule.")
            if token.type == "url" or getattr(token, "lower_at_keyword", "") in {"import", "namespace"} or (
                getattr(token, "lower_name", "") in {"url", "src", "image", "image-set", "-webkit-image-set", "paint"}
            ):
                raise Problem(422, "Interface styles must be self-contained. Remove external assets and imports.")
            for key in ("arguments", "content", "prelude"):
                if children := getattr(token, key, None):
                    check(children, depth + 1)

    try:
        check(tinycss2.parse_stylesheet(css, skip_comments=True, skip_whitespace=True))
    except RecursionError as exc:
        raise Problem(422, "The stylesheet is nested too deeply.") from exc
    return {"css": css, **colors}


def options(value, allowed, default):
    if value is None:
        return default
    if not isinstance(value, list) or len(value) > len(allowed) or not all(isinstance(s, str) and s in allowed for s in value):
        raise Problem(422, "Choose from " + ", ".join(allowed) + ".")
    return list(dict.fromkeys(value))


def document_config(value):
    places = options(value.get("placements"), PLACEMENTS, ["sidebar"])
    reads = options(value.get("reads"), READS, [])
    if not places or ("response" in reads and "response" not in places):
        raise Problem(422, "Choose a placement. Reading a selected reply requires a response action.")
    actions = options(value.get("actions"), HOST_ACTIONS, [])
    pages = value.get("pages", False)
    template = value.get("template")
    if type(pages) is not bool or (template is not None and (template != "notebook" or not pages)):
        raise Problem(422, "The notebook template requires page access.")
    html = "" if template and value.get("html", "") == "" else source(value, "html")
    return {"layout": "document", "html": html, "placements": places, "reads": reads,
            **({"actions":actions} if actions else {}), **({"pages":True} if pages else {}), **({"template":template} if template else {})}


def existing(store, name, kind, project_id):
    return next((e for e in store.items("extension", project_id=project_id)
                 if e["kind"] == kind and e["name"].casefold() == name.casefold()), None)


def describe(store, run, args):
    if args.get("surface") == "style":
        return GUIDE["style"]
    if run.get("review_of") or run.get("source_run_id"):
        return {"error":"Interface editing is available in an interactive chat."}
    if args.get("surface") == "actions":
        return GUIDE["actions"]
    if args.get("surface") == "project_sidebar":
        try:
            return project_sidebar.describe(store, run, args)
        except Problem as exc:
            return {"error": str(exc)}
    from .host import DEFAULTS
    effective = {**DEFAULTS, **store.setting("preferences", {})}
    settings = {k: effective[k] for k in sorted(APPEARANCE_KEYS) if k in effective}
    if args.get("surface") == "settings":
        return {**GUIDE["settings"], "current_settings": settings}
    visible = [r for r in store.items("extension") if r["kind"] in {"style", "view"} and r.get("project_id") in (None, run.get("project_id"))]
    if name := args.get("name"):
        return {"matches":[{"name":r["name"], "kind":r["kind"], "scope":r.get("scope"), "config":r.get("config", {}),
                            "enabled":r["enabled"], "has_previous":isinstance(r.get("previous_config"), dict)}
                           for r in visible if r["name"].casefold() == str(name).casefold()]}
    return {"guides": GUIDE, "current_settings":settings,
            "installed":[{"name":r["name"],"kind":r["kind"],"scope":r.get("scope"),
                                           "enabled":r["enabled"]} for r in visible],
            "apply":"Use customize_interface with name, kind, scope and config. Read the guide for the selected kind. To revise a style or view, inspect the named customization first. To enable, disable or restore a style or view, send its name, kind, scope and operation without config. The owner approves the exact proposal. Native OS integrations and new privileged host actions require an application source change."}


def setting_changes(store, config):
    """Yield the current and proposed values of only the fields the owner would apply."""
    from .host import DEFAULTS

    saved = store.setting("preferences", {})
    for key, proposed in config.items():
        current = saved.get(key, DEFAULTS.get(key))
        if isinstance(proposed, dict):
            current = {**(DEFAULTS.get(key) or {}), **(current or {})}
            for field, value in proposed.items():
                yield f"{key}.{field}", current.get(field), value
        else:
            yield key, current, proposed


def revision(row, *, legacy=False):
    if not row:
        return None
    fields = [row["id"], row.get("config"), row.get("enabled")]
    if not legacy:
        fields.extend([row.get("name"), row.get("description")])
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    return digest if legacy else "v2:" + digest


def settings_value(store, config, scope="global"):
    if scope != "global" or not config or config.keys() - APPEARANCE_KEYS or any(
        value is None and key not in NULLABLE_APPEARANCE_KEYS for key, value in config.items()
    ):
        raise Problem(422, "Choose supported workspace appearance settings.")
    if config.get("theme") == "custom" and not (config.get("custom_theme") or store.setting("preferences", {}).get("custom_theme")):
        raise Problem(422, "Supply a custom theme palette.")
    changes = Preferences.model_validate(config).model_dump(exclude_unset=True)
    before = {field: current for field, current, _ in setting_changes(store, changes)}
    return {"kind": "settings", "scope": scope, "config": changes, "based_on": before}


def appearance_patch(preferences, changes):
    if "typography" in changes:
        changes = {**changes, "typography": {**preferences["typography"], **changes["typography"]}}
    theme_keys = ("theme", "color_palette", "custom_theme")
    if any(key in changes and changes[key] != preferences[key] for key in theme_keys):
        changes = {**changes, "previous_theme": {key: preferences[key] for key in theme_keys}}
    return changes


def extension_value(store, kind, name, description, scope, config, project_id):
    old = existing(store, name, kind, project_id)
    return {"kind": kind, "name": name, "description": str(description or "")[:600],
            "scope": scope, "config": config, "based_on": revision(old)}


def proposal(store, run, args, name, scope):
    project_id = run.get("project_id") if scope == "project" else None
    kind = args.get("kind")
    config = args.get("config")
    operation = args.get("operation", "configure")
    if kind == "project_sidebar" and operation == "configure":
        return project_sidebar.proposal(store, run, config, scope)
    if operation != "configure":
        if run.get("review_of") or run.get("source_run_id"):
            raise Problem(422, "Manage interface customizations from an interactive chat.")
        if operation not in LIFECYCLE_OPERATIONS or kind not in ("style", "view") or args.get("scope") not in ("global", "project") or not name:
            raise Problem(422, "Choose a named style or view, its scope, and enable, disable or restore.")
        if config is not None and config != {}:
            raise Problem(422, "Edit the configuration in a separate proposal.")
        row = existing(store, name, kind, project_id)
        if not row:
            raise Problem(404, "No customization of that name and kind exists in this scope.")
        value = {"operation": operation, "kind": kind, "name": row["name"], "scope": scope, "based_on": revision(row)}
        if operation == "restore":
            if not isinstance(row.get("previous_config"), dict):
                raise Problem(409, "This customization has no earlier version.")
            value.update(config=row["previous_config"], description=row.get("previous_description", row.get("description", "")))
        elif operation == "enable":
            value["config"] = row["config"]
        where = "this project" if scope == "project" else "the workspace"
        action = {"enable": "Enable", "disable": "Disable", "restore": "Restore the previous version of"}[operation]
        detail = f"{action} this {kind} in {where}."
        if (value.get("config") or {}).get("pages"):
            detail += PAGE_ACCESS
        return f"{action} {row['name']}", detail, value
    if not name or scope not in {"project", "global"} or kind not in {"settings","style","view"} or not isinstance(config, dict):
        raise Problem(422, "Choose a name, a project or global scope, and a settings, style or view configuration.")
    if kind == "settings":
        return name, "Apply the selected workspace appearance settings.", settings_value(store, config, scope)
    cfg = style_config(config) if kind == "style" else document_config(config)
    value = extension_value(store, kind, name, args.get("description"), scope, cfg, project_id)
    action = "Update" if value["based_on"] else "Add"
    detail = ("Change the appearance and layout of this " + scope + " interface."
              if kind == "style" else "Open an isolated tool from " + ", ".join(cfg["placements"]) + ".")
    if kind == "view" and cfg["reads"]:
        detail += " It can read " + ", ".join(cfg["reads"]) + "."
    if kind == "view" and cfg.get("pages"):
        detail += PAGE_ACCESS
    if cfg.get("actions"):
        detail += " Controls: " + ", ".join(HOST_ACTIONS[key] for key in cfg["actions"]) + "."
    return f"{action} {name}", detail, value


def apply(store, value, project_id, update_preferences=None):
    if value["kind"] == "project_sidebar":
        return project_sidebar.apply(store, value)
    if value["kind"] == "settings":
        before = value.get("based_on")
        needs_update = False
        for field, current, proposed in setting_changes(store, value["config"]):
            if current == proposed:
                continue
            if before is None or field not in before:
                raise Problem(409, "This older draft has no record of the original settings. Ask for a new preview.")
            if current != before[field]:
                raise Problem(409, f"{field} changed since this draft. Ask for a new preview.")
            needs_update = True
        if needs_update:
            if update_preferences is not None:
                update_preferences(value["config"])
            else:
                from .host import DEFAULTS
                saved = store.setting("preferences", {})
                patch = appearance_patch({**DEFAULTS, **saved}, value["config"])
                store.set_setting("preferences", {**saved, **patch})
        return
    old = existing(store, value["name"], value["kind"], project_id)
    operation = value.get("operation")
    if not operation and old and old["enabled"] and all(
        old.get(key) == value[key] for key in ("name", "description", "config")
    ):
        return
    baseline = value["based_on"]
    if revision(old, legacy=isinstance(baseline, str) and not baseline.startswith("v2:")) != baseline:
        raise Problem(409, "The customization has changed since this draft. Ask for a new preview.")
    if operation in LIFECYCLE_OPERATIONS:
        if operation == "restore":
            if old.get("previous_config") != value["config"] or old.get("previous_description", old.get("description", "")) != value["description"]:
                raise Problem(409, "The earlier version changed since this draft. Ask for a new preview.")
            restore_version(store, old)
        elif old["enabled"] != (operation == "enable"):
            store.update("extension", old["id"], enabled=operation == "enable")
        return
    fields = {k: value[k] for k in ("kind", "name", "description", "scope", "config")}
    fields.update(project_id=project_id, enabled=True)
    if old:
        fields.pop("kind")
        store.update("extension", old["id"], **fields, previous_config=old.get("config"),
                     previous_description=old.get("description",""))
    else:
        store.add("extension", **fields)


def restore_version(store, row):
    if row["kind"] not in {"style", "view"} or not isinstance(row.get("previous_config"), dict):
        raise Problem(409, "This customization has no earlier version.")
    return store.update("extension", row["id"], config=row["previous_config"], previous_config=row["config"],
                        description=row.get("previous_description", row.get("description", "")),
                        previous_description=row.get("description", ""))


def register_routes(app, db):
    @app.get("/api/extensions/{identifier}/style.css")
    async def stylesheet(identifier: str):
        row = db().get("extension", identifier)
        if not row["enabled"] or row["kind"] != "style":
            raise Problem(404, "This interface style is disabled.")
        return Response(interface_styles.stylesheet(row["config"]), media_type="text/css")

    @app.post("/api/extensions/{identifier}/restore")
    async def restore(identifier: str):
        store = db()
        with store.transaction():
            return restore_version(store, store.get("extension", identifier))

    @app.get("/api/extensions/{identifier}/document")
    async def document(identifier: str, request: Request, message: str | None = None):
        store = db()
        row = store.get("extension", identifier)
        cfg = row.get("config") or {}
        if request.headers.get("sec-fetch-dest") != "iframe" or row["kind"] != "view" or not row["enabled"] or cfg.get("layout") != "document":
            raise Problem(404, "Open an enabled tool in the workspace.")
        ctx, scope = {}, row.get("project_id")
        if "runs" in cfg.get("reads", []):
            ctx["runs"] = [{k: r.get(k) for k in ("title","status","provider","origin","updated_at")}
                           for r in reversed(store.run_summaries()) if not scope or r.get("project_id") == scope][:200]
        if message and "response" in cfg.get("reads", []):
            reply = store.get("message", message)
            chat = store.get("chat", reply["chat_id"])
            if reply.get("role") != "assistant" or scope and chat.get("project_id") != scope:
                raise Problem(404, "This reply is outside the tool's scope.")
            ctx["response"] = str(reply.get("content") or "")[:64000]
        return render_document(cfg, ctx)

    @app.get("/api/extensions/{identifier}/actions/{action}")
    async def resolve_action(identifier: str, action: str, project: str | None = None, message: str | None = None):
        store = db()
        row = store.get("extension", identifier)
        cfg = row.get("config") or {}
        if (not row["enabled"] or row["kind"] != "view" or cfg.get("layout") != "document" or
                action not in HOST_ACTIONS or action not in cfg.get("actions", [])):
            raise Problem(404, "This action is no longer available in this view.")
        scope = row.get("project_id")
        if message:
            reply = store.get("message", message)
            chat = store.get("chat", reply["chat_id"])
            if ("response" not in cfg.get("placements", []) or reply.get("role") != "assistant" or
                    scope and scope != chat.get("project_id")):
                raise Problem(404, "This reply is outside the tool's scope.")
            scope = scope or chat.get("project_id")
        if scope and project and project != scope:
            raise Problem(409, "Reopen the view from its project.")
        target = scope or project
        if target:
            store.get("project", target)
        return {"project_id": target}

    @app.get("/api/approvals/{identifier}/interface-preview")
    async def preview(identifier: str, request: Request):
        row = db().get("approval", identifier)
        value = row.get("value") or {}
        cfg = value.get("config") or {}
        if (request.headers.get("sec-fetch-dest") != "iframe" or row["status"] != "pending" or
                row.get("tool") not in ("customize_interface", "propose_view") or value.get("kind") != "view" or cfg.get("layout") != "document"):
            raise Problem(404, "Open a pending view proposal to try its preview.")
        sample = {"runs": [{"title":"Review project changes","status":"completed","provider":"sample",
                            "origin":"user","updated_at":"2026-01-01T12:00:00Z"}],
                  "response": "The sample review is ready."}
        return render_document(cfg, {key: sample[key] for key in cfg.get("reads", []) if key in sample}, preview=True)


def render_document(cfg, ctx, *, preview=False):
    payload = json.dumps(ctx, ensure_ascii=True).replace("<", "\\u003c")
    preamble = ('<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1">'
                '<style>:root{color-scheme:light dark;font:14px/1.5 system-ui}body{margin:1rem}button,input,select{font:inherit}</style>'
                '<script type="application/json" id="chaathans-context">' + payload + '</script>')
    if cfg.get("pages") or cfg.get("actions"):
        preamble += ("<style>html:not([data-chaathans-actions-ready]) button[data-chaathans-action]{visibility:hidden}"
                     ".chaathans-project-actions{display:flex;flex-wrap:wrap;gap:.4rem;padding:.35rem .5rem;"
                     "color:var(--text,CanvasText);border-bottom:1px solid var(--border,GrayText)}"
                     ".chaathans-action-feedback{margin:.25rem 0 .4rem;font:inherit;line-height:1.4;"
                     "color:var(--text,CanvasText);text-align:start;overflow-wrap:anywhere}.chaathans-project-actions>.chaathans-action-feedback{flex:1 0 100%}"
                     "body:has(>.chaathans-project-actions):has(>.notebook){display:flex;flex-direction:column;height:100dvh}"
                     "body:has(>.chaathans-project-actions)>.notebook{flex:1;min-height:0;height:auto}</style>")
        capabilities = {"preview": preview, "pages": bool(cfg.get("pages")), "notebook": cfg.get("template") == "notebook",
                        "actions": {key: HOST_ACTIONS[key] for key in cfg.get("actions", []) if key in HOST_ACTIONS}}
        preamble += '<script type="application/json" id="chaathans-capabilities">' + json.dumps(capabilities) + '</script>'
        preamble += "<script>" + Path(__file__).with_name("pages_client.js").read_text(encoding="utf-8") + "</script>"
    if cfg.get("template") == "notebook":
        preamble += Path(__file__).with_name("notebook.html").read_text(encoding="utf-8")
    return HTMLResponse(preamble + cfg["html"], headers={
        "Content-Security-Policy": DOCUMENT_CSP, "X-Frame-Options":"SAMEORIGIN",
        "Permissions-Policy":"camera=(), microphone=(), geolocation=(), clipboard-read=(), clipboard-write=()",
    })
