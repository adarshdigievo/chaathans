"""Read Codex model and effort choices without opening an agent session."""

import asyncio
import os
import re
import tempfile
from pathlib import Path

from . import __version__
from .acp_transport import Connection, process_group


async def _catalog(conn):
    await conn.request("initialize", {
        "clientInfo": {"name": "chaathans", "version": __version__},
        "capabilities": {"experimentalApi": True},
    })
    await conn.send({"method": "initialized"})
    models = {}
    efforts = {}
    cursor = None
    seen = set()
    for _ in range(8):
        page = await conn.request("model/list", {"cursor": cursor, "limit": 100, "includeHidden": False})
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            return {}
        for row in page["data"]:
            if not isinstance(row, dict) or row.get("hidden"):
                continue
            model = row.get("id")
            if not isinstance(model, str) or not model or model in models:
                continue
            name = row.get("displayName")
            if not isinstance(name, str) or not name:
                name = model
            # Match the pinned adapter's formatModelDisplayName for GPT aliases.
            if name[:4].lower() == "gpt-":
                name = " ".join(p[:1].upper() + p[1:] for p in re.split(r"[-/]+", name[4:]) if p)
            models[model] = {"value": model, "name": name or model}
            levels = row.get("supportedReasoningEfforts")
            if isinstance(levels, list):
                values = dict.fromkeys(item["reasoningEffort"] for item in levels if isinstance(item, dict)
                                       and isinstance(item.get("reasoningEffort"), str) and item["reasoningEffort"])
                efforts[model] = [{"value": v, "name": v[:1].upper() + v[1:]} for v in values]
        cursor = page.get("nextCursor")
        if cursor is None:
            break
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            return {}
        seen.add(cursor)
    else:
        return {}
    if not models:
        return {}
    return {
        "source": "catalog", "detail": "",
        "options": [{"id": "model", "category": "model", "options": list(models.values())}],
        "effortsByModel": efforts,
    }


async def codex_catalog_preview():
    from .agent_runtime import base_env, codex_auth_file, executable

    cli = executable("codex")
    auth = codex_auth_file()
    if os.name != "posix" or not cli or not auth.is_file():
        return {}

    async def ignore(_method, _params):
        pass

    async def deny(method, _params):
        raise KeyError(method)

    try:
        with tempfile.TemporaryDirectory(prefix="chaathans-models-") as tmp:
            # Same subscription binding as the foreground session and quota probe.
            # No repo config, API key, MCP server, or model turn is involved.
            (Path(tmp) / "auth.json").symlink_to(auth.absolute())
            conn = None
            try:
                async with asyncio.timeout(8):
                    process = await asyncio.create_subprocess_exec(
                        cli, "app-server", "--listen", "stdio://", cwd=tmp,
                        env={**base_env(), "CODEX_HOME": tmp, "HOME": tmp},
                        stdin=-1, stdout=-1, stderr=-3, **process_group(), limit=4 * 1024 * 1024,
                    )
                    conn = Connection(process, ignore, deny, versioned=False)
                    return await _catalog(conn)
            finally:
                if conn is not None:
                    await conn.close()
    except (OSError, RuntimeError, TimeoutError):
        return {}
