"""Owner-only routes for the optional account-wide GitHub dashboard."""

from typing import Literal

from fastapi import Query
from pydantic import StrictBool

from .models import Input
from .store import Problem

SETTING = "builtin:github-watcher"
PREFIX = "/api/builtins/github-watcher"


class Toggle(Input):
    enabled: StrictBool


def enabled(store):
    return store.setting(SETTING, False) is True


def register(app, db, host, create_project):
    from .github_dashboard import Dashboard
    from .github_work_items import register_work_items

    def require_enabled():
        if not enabled(db()):
            raise Problem(409, "Enable GitHub Watcher in Settings → Extensions.")
        owner = host()
        if getattr(owner, "github_dashboard", None) is None:
            owner.github_dashboard = Dashboard()
        return owner.github_dashboard

    @app.get(PREFIX)
    async def status():
        return {"enabled": enabled(db())}

    @app.patch(PREFIX)
    async def configure(request: Toggle):
        db().set_setting(SETTING, request.enabled)
        if not request.enabled and (dashboard := getattr(host(), "github_dashboard", None)):
            dashboard.clear()
            host().github_dashboard = None
        return {"enabled": request.enabled}

    @app.get(PREFIX + "/setup")
    async def setup():
        dashboard = require_enabled()
        result = await dashboard.setup()
        if dashboard is not require_enabled():
            raise Problem(409, "GitHub Watcher settings changed. Refresh this view.")
        setup_id = {"missing_cli": "gh.install", "signed_out": "gh.signin"}.get(result["status"])
        if setup_id:
            from .provider_commands import command_info

            result = {**result, "setup_action": command_info(setup_id)}
        return result

    @app.get(PREFIX + "/items")
    async def items(
        view: Literal["mentions", "assigned", "reviews", "authored"],
        kind: Literal["all", "issue", "pr"] = "all",
        state: Literal["open", "closed", "all"] = "open",
        search: str = Query("", max_length=240),
        repository: str = Query("", max_length=140),
        owner: str = Query("", max_length=40),
        sort: Literal["updated", "created", "comments"] = "updated",
        order: Literal["asc", "desc"] = "desc",
        page: int = Query(1, ge=1, le=1000),
        refresh: bool = False,
    ):
        dashboard = require_enabled()
        result = await dashboard.page(view=view, kind=kind, state=state, search=search,
                                      repository=repository, owner=owner, sort=sort, order=order, page=page, refresh=refresh)
        if dashboard is not require_enabled():
            raise Problem(409, "GitHub Watcher settings changed. Refresh this view.")
        return result

    register_work_items(app, db, host, require_enabled, create_project)
