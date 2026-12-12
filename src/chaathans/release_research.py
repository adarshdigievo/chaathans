"""Look up public provider releases without sending any workspace material to search."""

import asyncio
import json
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import github_source

PRODUCTS = {"claude": "Claude and Claude Code", "codex": "OpenAI coding models and Codex", "copilot": "GitHub Copilot CLI"}
REPOSITORIES = {"claude": "anthropics/claude-code", "codex": "openai/codex", "copilot": "github/copilot-cli"}
DOMAINS = {
    "claude": {"www.anthropic.com", "anthropic.com", "code.claude.com", "platform.claude.com", "claude.com"},
    "codex": {"openai.com", "developers.openai.com", "platform.openai.com", "help.openai.com", "learn.chatgpt.com"},
    "copilot": {"github.blog", "docs.github.com"},
}
LINK = re.compile(r"""https://[^\s<>"'\\)\]]+""")


def last_checks(store):
    return {
        provider: {k: state[k] for k in ("checked_at", "found")}
        for provider in PRODUCTS
        if (state := store.setting("release-research:" + provider, {})) and "found" in state
    }


def official(provider, url):
    if (not isinstance(url, str) or not url.startswith("https://") or len(url) > 1600
            or any(ord(c) < 33 or c == "\\" for c in url)):
        return False
    try:
        parsed = urlsplit(url)
        if parsed.username or parsed.password or parsed.port or not parsed.path.strip("/") or parsed.query:
            return False
        path = unquote(parsed.path)
        if ("%" in path or "\\" in path or any(ord(c) < 32 for c in path)
                or any(part in {".", ".."} for part in path.split("/"))):
            return False
        return parsed.hostname in DOMAINS[provider] or (
            parsed.hostname == "github.com" and parsed.path.startswith("/" + REPOSITORIES[provider] + "/releases/")
        )
    except ValueError:
        return False


def research_prompt(provider, today):
    return (
        f"Today is {today}. Use native web search to find one dated official release note from the past "
        f"30 days about a {PRODUCTS[provider]} capability that a developer could test. Search only public "
        "vendor announcements, documentation or the official GitHub release page. Include an exact URL "
        "from a search result. Return a JSON object with date (YYYY-MM-DD), title, url and finding "
        "(one concrete change). Return {} if no recent release can be sourced. No other text."
    )


async def search(runtime, provider, instant, model, effort):
    calls = {}

    async def observe(event):
        if event.get("type") == "tool" and event.get("id"):
            call = calls.setdefault(event["id"], {})
            call.update({k: event[k] for k in ("kind", "status", "input", "result") if event.get(k)})

    with tempfile.TemporaryDirectory(prefix="chaathans-public-release-") as folder:
        result = await asyncio.wait_for(runtime.run_agent(
            provider=provider, prompt=research_prompt(provider, instant.date()), cwd=Path(folder),
            emit=observe, review=True, background=True, planning=True, public_research=True,
            credential_source="subscription", model=model, effort=effort,
        ), timeout=120)
    raw = result.get("text", "").strip()
    # Native clients can put progress text before the JSON and append their own source list.
    if not raw or len(raw) > 16000 or "{" not in raw:
        return None
    item, _ = json.JSONDecoder().raw_decode(raw[raw.index("{"):])
    if not isinstance(item, dict) or not official(provider, item.get("url")):
        return None
    if any(not isinstance(item.get(k), str) or not 0 < len(item[k].strip()) <= limit
           for k, limit in (("title", 180), ("finding", 700), ("date", 10))):
        return None
    published = date.fromisoformat(item["date"])
    if not instant.date() - timedelta(days=30) <= published <= instant.date():
        return None
    # Only retain a reference if a completed native tool reported that same source.
    links = set()
    for call in calls.values():
        if call.get("status") != "completed" or call.get("kind") not in {"search", "fetch"}:
            continue
        links.update(link.rstrip(".,;") for link in LINK.findall(call.get("result", "")))
    if item["url"] not in links:
        return None
    return {k: item[k].strip() for k in ("url", "date", "title", "finding")} | {
        "provider": provider, "checked_at": instant.isoformat(timespec="seconds"), "method": "native_search",
    }


def native_available(provider):
    # These launch profiles expose public search in an isolated, empty session.
    return provider in {"codex", "claude", "copilot"}


async def lookup(runtime, provider, instant, model=None, effort=None):
    if runtime is not None and native_available(provider):
        try:
            result = await search(runtime, provider, instant, model, effort)
            if result:
                return result
        except (ValueError, RuntimeError, OSError, TimeoutError):
            pass
    try:
        row, _ = await asyncio.to_thread(github_source.latest, REPOSITORIES[provider], None)
    except github_source.SourceError:
        return None
    if not row or not row.get("published_at"):
        return None
    notes = (row.get("notes") or "").strip()
    if not any(line.strip(" #*:-.").casefold() not in {
        "", "fixes and changes", "changes", "release notes", row["published_at"][:10],
    } for line in notes.splitlines()):
        return None
    published = date.fromisoformat(row["published_at"][:10])
    if not instant.date() - timedelta(days=30) <= published <= instant.date():
        return None
    return {"url": row["url"], "date": published.isoformat(), "title": row["name"], "finding": notes[:1800],
            "provider": provider, "checked_at": instant.isoformat(timespec="seconds"), "method": "release_feed"}
