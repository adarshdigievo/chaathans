"""Rendezvous between the current owner turn and this host's Electron browser."""

import re
from urllib.parse import urlsplit, urlunsplit

from .desktop_requests import DesktopRequests
from .store import Problem


RESOURCE_TYPES = {"script", "css", "link", "img", "image", "fetch", "xmlhttprequest", "font", "audio", "video"}
LOOPBACK = {"localhost", "localhost.", "127.0.0.1", "::1"}
ACTION_ROLES = {"click": ("button", "checkbox", "radio", "switch", "tab"), "fill": ("textbox", "searchbox", "spinbutton")}
CONTROL_ROLES = ACTION_ROLES["click"] + ACTION_ROLES["fill"]


def control_name(name):
    return isinstance(name, str) and name.isprintable() and bool(name.strip()) and len(name) <= 100


def error_traces(raw):
    traces = []
    for trace in (raw[:8] if isinstance(raw, list) else []):
        if not isinstance(trace, dict) or not isinstance(trace.get("frames"), list):
            continue
        frames = []
        for frame in trace["frames"][:10]:
            if not isinstance(frame, dict):
                continue
            source = frame.get("source")
            if not (isinstance(source, str) and source.isprintable() and 0 < len(source) <= 400
                    and not any(c in source for c in "\\?#:%")
                    and all(p not in {"", ".", ".."} for p in source.split("/"))
                    and all(type(n := frame.get(k)) is int and 0 < n <= 2**31 for k in ("line", "column"))
                    and type(frame.get("mapped")) is bool):
                continue
            location = {k: frame[k] for k in ("source", "line", "column", "mapped")}
            symbol = frame.get("function")
            if isinstance(symbol, str) and re.fullmatch(r"[\w$.#<>-]{1,96}", symbol, re.ASCII):
                location["function"] = symbol
            frames.append(location)
        if frames:
            traces.append({"frames": frames})
    return traces


def resource_failures(groups):
    if not isinstance(groups, list):
        return []
    failures = []
    for group in groups[:12]:
        if not isinstance(group, dict):
            continue
        kind, status, count = group.get("type"), group.get("status"), group.get("count")
        if (isinstance(kind, str) and kind in RESOURCE_TYPES and type(status) is int and 400 <= status <= 599
                and type(count) is int and 1 <= count <= 250):
            failures.append({"type": kind, "status": status, "count": count})
    return failures


def canonical_origin(site):
    return site.scheme, site.hostname, site.port or (443 if site.scheme == "https" else 80)


def web_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError
    if "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError
    url = urlsplit(value)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.password is not None:
        raise ValueError
    # Accessing port also rejects out-of-range or malformed ports.
    if url.port == 0:
        raise ValueError
    return url


class DesktopBrowser(DesktopRequests):
    def __init__(self, timeout=45):
        super().__init__("browser", timeout)

    async def request(self, run, project, arguments):
        if not isinstance(arguments, dict) or not {"action", "url"} <= arguments.keys():
            return {"error": "Choose a browser action and an HTTP or HTTPS URL."}
        action = arguments["action"]
        if action not in ("open", "inspect", "sign_in", "click", "fill"):
            return {"error": "Choose open, inspect, sign_in, click, or fill."}
        extra = arguments.keys() - {"action", "url"}
        allowed = {"open": {"wait_for_server"}, "inspect": {"wait_for", "wait_for_heading_prefix"},
                   "fill": {"role", "name", "text"}, "click": {"role", "name"}}
        if not extra <= allowed.get(action, set()):
            return {"error": "These fields do not apply to the requested browser action."}
        try:
            target = web_url(arguments["url"])
        except ValueError:
            return {"error": "Enter an HTTP or HTTPS URL without embedded credentials."}
        project_path = project.get("path") if project else None
        if action == "sign_in" and not (project_path and target.hostname in {"localhost", "127.0.0.1", "::1"}):
            return {"error": "Local sign-in requires this project's loopback development server."}
        command = {"action": action, "url": target.geturl(), "project_path": project_path}
        if "wait_for_server" in arguments:
            if type(arguments["wait_for_server"]) is not bool or target.hostname not in LOOPBACK:
                return {"error": "Use wait_for_server only when opening a local development server."}
            command["wait_for_server"] = arguments["wait_for_server"]
        if action in ACTION_ROLES:
            if target.hostname not in LOOPBACK:
                return {"error": "Click and fill require an open local preview."}
            if arguments.get("role") not in ACTION_ROLES[action] or not control_name(arguments.get("name")):
                return {"error": "Inspect the current page and choose an exact role and accessible name."}
            command.update(role=arguments["role"], name=arguments["name"].strip())
            if action == "fill":
                value = arguments.get("text")
                if not isinstance(value, str) or len(value) > 2000:
                    return {"error": "Fill requires up to 2,000 characters of nonsecret text."}
                command["text"] = value
        if action == "inspect" and extra:
            if len(extra) != 1:
                return {"error": "Choose either an exact name or a heading prefix to wait for."}
            field, = extra
            label = arguments[field]
            if not control_name(label):
                return {"error": "Enter a heading or control name of 1 to 100 characters."}
            command[field] = label.strip()
        return await self.submit(run, command)

    def finish(self, identifier, reply):
        item = self.claimed_item(identifier)
        if reply.get("ok") is False:
            result = {"error": str(reply.get("error") or "The desktop browser could not complete this action.")[:400]}
        elif reply.get("ok") is True:
            try:
                page = web_url(reply.get("url"))
            except ValueError as exc:
                raise Problem(422, "A successful browser result requires the loaded page URL.") from exc
            result = {"ok": True, "url": urlunsplit((page.scheme, page.netloc, page.path, "", ""))}
            if isinstance(reply.get("title"), str):
                result["title"] = reply["title"][:256]
            for key in ("headings", "controls"):
                if isinstance(reply.get(key), list):
                    result[key] = [s[:160] for s in reply[key][:20] if isinstance(s, str)]
            same_origin = canonical_origin(web_url(item.command["url"])) == canonical_origin(page)
            action = item.command["action"]
            if action in ("inspect", "click", "fill") and not same_origin:
                result = {"error": "The page changed origin. Inspect its new address to read this page."}
                if action in ACTION_ROLES and reply.get("performed") is True:
                    result["performed"] = True
            elif action in ("inspect", "click", "fill") and page.hostname in LOOPBACK:
                if isinstance(reply.get("targets"), list):
                    result["targets"] = [{"role": t["role"], "name": t["name"]} for t in reply["targets"][:32]
                                         if isinstance(t, dict) and t.get("role") in CONTROL_ROLES
                                         and control_name(t.get("name"))]
                if action in ACTION_ROLES:
                    if reply.get("performed") is not True:
                        result = {"error": "The desktop did not confirm the interaction. Inspect the current page to check the outcome."}
                    else:
                        result["performed"] = True
                if result.get("ok") and action == "inspect":
                    if failures := resource_failures(reply.get("resource_failures")):
                        result["resource_failures"] = failures
                    errors = reply.get("uncaught_errors")
                    if type(errors) is int and 1 <= errors <= 100:
                        result["uncaught_errors"] = errors
                        if traces := error_traces(reply.get("error_traces")):
                            result["error_traces"] = traces
                        if isinstance(lines := reply.get("document_error_lines"), list):
                            result["document_error_lines"] = [n for n in lines[:8] if type(n) is int and 0 < n <= 2**31]
            elif item.command["action"] == "sign_in":
                if same_origin and reply.get("authenticated") is True:
                    result["authenticated"] = True
                elif same_origin and reply.get("submitted") is True:
                    result.update(authenticated=False, submitted=True,
                                  next_step="Open the requested protected page and check the final URL to verify access.")
                else:
                    result = {"error": "The desktop browser could not verify sign-in on the requested local server."}
        else:
            raise Problem(422, "Report whether the desktop browser action succeeded.")
        item.result.set_result(result)
