"""An optional, isolated illustration for a single assistant reply."""

import re
from html import escape
from pathlib import Path

from .acp_workspace import SECRET
from .interface_extensions import render_document
from .store import Problem


def validate(arguments):
    if not isinstance(arguments, dict) or arguments.keys() != {"title", "html"}:
        raise ValueError("Supply only a title and HTML fragment.")
    title, html = arguments["title"], arguments["html"]
    if not isinstance(title, str) or not title.strip() or len(title) > 80 or not title.isprintable():
        raise ValueError("Supply a short, single-line visual title.")
    if (not isinstance(html, str) or len(html.encode()) > 12_000 or not re.search(r"<[a-zA-Z]", html)
            or html.strip().startswith("```")):
        raise ValueError("Supply a self-contained HTML fragment up to 12 KB without Markdown fences.")
    if SECRET.search(title) or SECRET.search(html):
        raise ValueError("Remove credentials from the visual.")
    return {"title": title.strip(), "html": html}


def document(store, identifier):
    message = store.get("message", identifier)
    if message.get("role") != "assistant" or not message.get("visual_title") or message.get("imported"):
        raise Problem(404, "This reply has no visual.")
    run = store.get("run", message["run_id"])
    if run["status"] != "completed" or run.get("origin") != "user" or run.get("final_message_id") != identifier:
        raise Problem(404, "This reply has no visual.")
    visual = store.get("chat_visual", identifier)
    # No extension context, page access, or host actions. Only the frame can render the source.
    preamble = Path(__file__).with_name("chat_visual.html").read_text(encoding="utf-8")
    # The direct parent of the untrusted document must forbid frame navigation.
    # The workspace itself permits local previews, so keep this boundary separate.
    wrapper = Path(__file__).with_name("chat_visual_frame.html").read_text(encoding="utf-8")
    source = preamble + visual["html"]
    return render_document({"html": wrapper.replace("{{source}}", escape(source))}, {})
