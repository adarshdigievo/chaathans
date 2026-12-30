"""Authenticated HTTP interface shared by the desktop and local browser."""

import asyncio
import sys
import contextlib
import hashlib
import os
import secrets
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import __version__, auto_archive, chat_lifecycle, project_lifecycle, release_research, schedules, suggestions
from .account_usage import PROVIDERS as ALLOWANCE_PROVIDERS
from .agent_updates import NoticeClaim
from . import role_watches, watch_chats
from . import experiment_patterns, experiment_results
from . import copilot_history, elicitation, queued_turns, transcript
from . import memory, memory_markdown
from . import orchestration, permission_modes, reviewers
from .drafts import decide_draft, decide_project_files, preserve_recovery_fork
from .host import Host
from .native_date_repair import repair_native_dates
from .models import (
    GitHubDraftFeedback,
    ChatCreate,
    ChatEdit,
    ExperimentFeedback,
    ExperimentRoutineChoice,
    ExtensionCreate,
    ExtensionEdit,
    ExtensionImport,
    MemoryCreate,
    MemoryEdit,
    MessageCreate,
    OpenFolders,
    Preferences,
    ProviderAvailability,
    ProjectCreate,
    ProjectEdit,
    ProjectFilesDecision,
    ProjectPermissionCheck,
    RegistrySignIn,
    ReviewCreate,
    SourceCheckout,
    SuggestionDismiss,
    WatchCreate,
    WatchEdit,
)
from .paths import git_project
from . import chat_files, chat_visual, chat_worktrees, project_picker, source_checkout, visual_attachments
from .store import Problem, Store, now
from .watches import deadline


def create_app(data_dir, token=None, *, runtime=None, desktop_child=False):
    from . import host_updates

    python_host = not desktop_child and not getattr(sys, "frozen", False)
    token = token or secrets.token_urlsafe(40)
    desktop_proof = os.environ.get("CHAATHANS_DESKTOP_PROOF", "").encode()
    cookie_secret = secrets.token_urlsafe(40)
    cookie_name = "chaathans_" + secrets.token_hex(8)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        if runtime is None:
            from . import agent_runtime as driver
        else:
            driver = runtime
        store = Store(data_dir, wait_for_desktop_shutdown=desktop_child)
        host = Host(store, driver)
        app.state.host = host
        if python_host:
            app.state.host_updates = host_updates.HostUpdates(store)
        reap_workers = None
        from . import review_engine, review_worker
        worker_root = store.directory / "review-worker"
        try:
            from .project_role_repair import repair_imported_roles
            repair_imported_roles(store)
            native_history.regroup_native_imports(store, add_project)
            repair_native_dates(store)
            for (key,) in store.db.execute("SELECT id FROM settings WHERE id GLOB 'cleanup-chat:*'").fetchall():
                chat_lifecycle.clean_files(store, key.removeprefix("cleanup-chat:"))
            stale = list((worker_root / "runs").glob("chaathans-review-*"))
            reap_workers = asyncio.create_task(review_worker.reap(worker_root, stale)) if stale else None
            if sys.platform == "darwin":
                from . import review_apple_worker
                review_apple_worker.reap((worker_root / "apple-runs").glob("*"))
            previous = review_engine.status(worker_root)
            if previous["state"] == "update":
                begin_worker_setup(previous["engine"])
            host.start()
            yield
        finally:
            if worker_setup and not worker_setup.done():
                worker_setup.cancel()
                await asyncio.gather(worker_setup, return_exceptions=True)
            if reap_workers:
                await asyncio.gather(reap_workers, return_exceptions=True)
            if python_host:
                await app.state.host_updates.close()
            await host.stop()
            try:
                if worker_shutdown and not worker_shutdown.done():
                    worker_shutdown.cancel()
                    await asyncio.gather(worker_shutdown, return_exceptions=True)
                await review_engine.stop_managed(worker_root)
            finally:
                store.close()

    app = FastAPI(
        title="Chaathans",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    web_root = Path(__file__).with_name("web").resolve()
    if python_host:
        from . import adapter_install
        adapter_install.register_routes(app)
        host_updates.register_routes(app)

    @app.middleware("http")
    async def authenticate(request, next_handler):
        authority = request.headers.get("host", "")
        try:
            hostname = urlsplit("//" + authority).hostname
        except ValueError:
            hostname = None
        if hostname not in ("localhost", "127.0.0.1", "::1"):
            return JSONResponse({"detail": "This host only accepts loopback requests."}, status_code=403)
        origin = request.headers.get("origin")
        if (
            (origin and origin != f"{request.url.scheme}://{authority}")
            or request.headers.get("sec-fetch-site") == "cross-site"
            and request.url.path.startswith("/api/")
        ):
            return JSONResponse({"detail": "Use the workspace on its original host."}, status_code=403)
        path = request.url.path
        if path.startswith("/api/") and path != "/api/health":
            supplied = request.headers.get("authorization", "")
            cookie = request.cookies.get(cookie_name, "")
            if not (
                secrets.compare_digest(supplied.encode(), f"Bearer {token}".encode())
                or secrets.compare_digest(cookie.encode(), cookie_secret.encode())
            ):
                return JSONResponse(
                    {"detail": "Open a signed-in host link to continue."}, status_code=401
                )
            if request.method not in ("GET", "HEAD") and request.headers.get("content-type", "").split(
                ";"
            )[0] in ("application/x-www-form-urlencoded", "multipart/form-data", "text/plain"):
                return JSONResponse({"detail": "Send this request from the workspace."}, status_code=415)
        response = await next_handler(request)
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Content-Security-Policy", (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; frame-src http://127.0.0.1:* http://localhost:* https://127.0.0.1:* https://localhost:*; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        ))
        if path.startswith(("/api/", "/auth/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        body = {"detail": str(exc)}
        if exc.code:
            body["code"] = exc.code
        return JSONResponse(body, status_code=exc.status)

    @app.exception_handler(OSError)
    async def filesystem_error(request, exc):
        return JSONResponse(
            {"detail": exc.strerror or "The host could not complete the file operation."}, status_code=409
        )

    @app.get("/auth/{credential}", include_in_schema=False)
    async def bootstrap(credential: str):
        if not secrets.compare_digest(credential.encode(), token.encode()):
            raise Problem(401, "This host link has expired.")
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(cookie_name, cookie_secret, httponly=True, samesite="strict", path="/api")
        return response

    @app.get("/api/browser-extension/download")
    async def download_tab_extension():
        import io
        import zipfile

        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in ("manifest.json", "popup.html", "popup.js", "icon.png"):
                path = web_root / "tab-share" / name
                if not path.is_file():
                    raise Problem(404, "Build the web client to install the tab extension.")
                archive.write(path, name)
        return Response(bundle.getvalue(), media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="chaathans-tab-share.zip"'
        })

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "version": __version__, "api_version": 1, "storage_version": db().storage_version}

    def from_desktop(request):
        return bool(desktop_proof) and secrets.compare_digest(
            request.headers.get("x-chaathans-desktop", "").encode(), desktop_proof
        )

    def host():
        return app.state.host

    def db():
        return host().store

    worker_setup = None
    worker_shutdown = None
    worker_error = ""

    def worker_state():
        from . import review_engine
        if worker_setup and not worker_setup.done():
            return {"state": "setting_up"}
        state = review_engine.status(db().directory / "review-worker")
        if worker_error:
            state["error"] = worker_error
        return state

    @app.get("/api/review-worker")
    async def get_review_worker():
        return worker_state()

    @app.post("/api/review-worker/setup")
    async def setup_review_worker():
        return begin_worker_setup("auto")

    def begin_worker_setup(mode):
        from . import review_engine
        nonlocal worker_setup, worker_error
        if worker_setup and not worker_setup.done():
            return worker_state()
        worker_error = ""
        root = db().directory / "review-worker"
        async def install():
            nonlocal worker_error
            try:
                if worker_shutdown:
                    await asyncio.shield(worker_shutdown)
                await review_engine.setup(root, mode)
            except Exception as exc:
                worker_error = str(exc)[:1600] or "Workspace setup stopped. Retry setup."
        worker_setup = asyncio.create_task(install())
        return worker_state()

    @app.delete("/api/review-worker")
    async def disable_review_worker():
        from . import review_engine
        nonlocal worker_error, worker_shutdown
        if worker_setup and not worker_setup.done():
            raise Problem(409, "Wait for the current setup to finish.")
        worker_error = ""
        root = db().directory / "review-worker"
        managed = review_engine.status(root).get("engine") == "managed"
        (root / "enabled.json").unlink(missing_ok=True)
        if managed:
            async def stop_when_idle():
                while not (worker_setup and not worker_setup.done()):
                    if not any((root / "runs").glob("chaathans-review-*")):
                        await review_engine.stop_managed(root)
                        return
                    await asyncio.sleep(0.5)
            worker_shutdown = asyncio.create_task(stop_when_idle())
        return worker_state()

    # Only validators are retained. Bodies belong to the authenticated client.
    validators = OrderedDict()

    def poll(request, revision, render, *, device_id=None):
        key = (request.url.path, device_id)
        vary = "Cookie, X-Chaathans-View" if device_id else "X-Chaathans-View"
        revision = (db().db.total_changes, revision)
        cached = validators.get(key)
        supplied = request.headers.get("if-none-match")
        if cached and cached[0] == revision and supplied == cached[1]:
            return Response(status_code=304, headers={"ETag": supplied, "Vary": vary})
        response = JSONResponse(render())
        digest = hashlib.blake2s(digest_size=16)
        if device_id:
            digest.update(device_id.encode())
        digest.update(response.body)
        tag = '"' + digest.hexdigest() + '"'
        validators[key] = (revision, tag)
        validators.move_to_end(key)
        if len(validators) > 64:
            validators.popitem(last=False)
        headers = {"ETag": tag, "Vary": vary}
        if supplied == tag:
            return Response(status_code=304, headers=headers)
        response.headers.update(headers)
        return response

    from . import github_watcher, pull_requests, serpapi_plugin
    serpapi_plugin.register(app, db)
    from . import custom_adapters, portable_migration
    from . import interface_extensions
    interface_extensions.register_routes(app, db)
    from . import notebook_pages
    notebook_pages.register(app, db)
    portable_migration.register_routes(app, db)
    from . import goals, tonight
    goals.register_routes(app, host)
    tonight.register_routes(app, host, from_desktop)
    custom_adapters.register_routes(app, host)
    from . import acp_registry
    acp_registry.register_routes(app, host)
    from . import project_cues, meeting_reminders
    project_cues.register(app, db)
    meeting_reminders.register(app, db)
    visual_attachments.register(app, db)
    chat_files.register(app, db)

    @app.get("/api/state")
    async def state(request: Request):
        host().agent_updates.check()
        if python_host:
            app.state.host_updates.check()
        github_retry = role_watches.active_github_retry(db(), now())
        if request.headers.get("x-chaathans-view") == "summary":
            providers, pending = await host().summary_providers()
            revision = JSONResponse([host().last_providers, pending, github_retry,
                                     sorted(host().account_usage.unverified)]).body
            return poll(request, revision, lambda: workspace_state(providers, summary=True, github_retry=github_retry, providers_pending=pending))
        return workspace_state(await host().providers(), summary=False, github_retry=github_retry)

    def workspace_state(providers, *, summary, github_retry, providers_pending=False):
        data = {
            name: db().items(kind)
            for name, kind in (
                ("projects", "project"),
                ("chats", "chat"),
                ("approvals", "approval"),
                ("watches", "watch"),
                ("extensions", "extension"),
            )
        }
        data["memories"] = db().memory_summaries() if summary else db().items("memory")
        if github_retry:
            data["watches"] = [role_watches.poll_schedule(watch, github_retry) for watch in data["watches"]]
        data["github_watcher_enabled"] = github_watcher.enabled(db())
        data["goals"] = goals.latest_by_chat(db()) if summary else db().items("goal")
        data["suggestions"] = suggestions.pending(db())
        for ext in data["extensions"]:
            if ext["kind"] == "style" or (ext.get("config") or {}).get("layout") == "document":
                ext["config"] = {k: v for k, v in ext["config"].items() if k not in ("css", "html")}
                ext["has_previous"] = bool(ext.pop("previous_config", None))
        data["release_checks"] = release_research.last_checks(db())
        data["removed_projects"] = project_lifecycle.removed_names(db())
        data["preferences"] = host().preferences()
        data["agent_update_notice"] = host().agent_updates.notice("app", bool(desktop_proof))
        if python_host:
            data["host_update"] = app.state.host_updates.report()
        data["visual_reminders"] = visual_attachments.notices(db())
        data["digest"] = host().morning_digest()
        data["providers"] = providers
        disabled = data["preferences"]["disabled_providers"]
        data["disabled_providers"] = [row for row in host().last_providers if row["id"] in disabled]
        if providers_pending:
            data["providers_pending"] = True
        data["allowances"] = {} if providers_pending else host().account_usage.for_state(providers)
        data["chats"].sort(key=chat_lifecycle.activity_order, reverse=True)
        runs = db().run_summaries() if summary else db().items("run")
        # Summary responses omit assignments. Compare stopped and recovered reports for
        # the current occurrence and expose their IDs, never the saved prompt.
        schedules.add_report_actions(db(), data["watches"], runs, summary=summary)
        data["runs"] = [elicitation.public_run(run) for run in reversed(runs)]
        return data

    @app.get("/api/responses/recent")
    async def recent_responses(request: Request):
        return poll(request, None, db().recent_responses)

    @app.get("/api/digest")
    async def morning_digest():
        return host().morning_digest()

    @app.delete("/api/digest")
    async def dismiss_digest(revision: str | None = None):
        with db().transaction():
            if revision is not None:
                current = host().morning_digest()
                if current and current["revision"] != revision:
                    return {"dismissed": False}
            db().set_setting("morning_digest", None)
            db().set_setting("morning_pending", {})
        return {"dismissed": True}

    @app.post("/api/desktop/update-drain")
    async def update_drain(request: Request, body: dict):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can prepare a service update.")
        if type(body.get("enabled")) is not bool:
            raise Problem(422, "Set enabled to true or false.")
        host().draining = body["enabled"]
        host().wake.set()
        return host().drain_activity()

    @app.post("/api/desktop/update-backup")
    async def update_backup(request: Request):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can back up before an update.")
        if not host().draining or host().drain_activity()["active_tasks"]:
            raise Problem(409, "Drain the service and wait for active work before backing up.")
        path = db().backup()
        return {"path": str(path), "storage_version": db().storage_version, "created_at": now()}

    @app.get("/api/agents/updates")
    async def agent_updates():
        return await host().agent_updates.with_commands()

    @app.post("/api/agents/updates/check")
    async def check_agent_updates():
        updates = host().agent_updates
        return await updates.refresh()

    @app.post("/api/agents/updates/notice/seen")
    async def claim_agent_update_notice(request: Request, value: NoticeClaim):
        if value.surface == "desktop" and not from_desktop(request):
            return {"claimed":False}
        return {"claimed":host().agent_updates.claim(value, bool(desktop_proof))}

    @app.post("/api/desktop/browser/next")
    async def claim_browser_request(request: Request):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can claim browser requests.")
        return {"request": host().desktop_browser.claim()}

    @app.post("/api/desktop/browser/{identifier}/active")
    async def browser_request_active(request: Request, identifier: str):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can verify browser requests.")
        run_id = host().desktop_browser.active_run(identifier)
        return {"active": bool(run_id and db().get("run", run_id)["status"] == "running")}

    @app.post("/api/desktop/browser/{identifier}/result")
    async def finish_browser_request(request: Request, identifier: str, value: dict):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can report browser results.")
        host().desktop_browser.finish(identifier, value)
        return {"received": True}

    @app.post("/api/desktop/terminal/next")
    async def claim_terminal_request(request: Request):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can claim terminal requests.")
        return {"request": host().desktop_terminal.claim()}

    @app.post("/api/desktop/terminal/{identifier}/active")
    async def terminal_request_active(request: Request, identifier: str, value: dict):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can verify terminal requests.")
        started = value.get("started", False)
        if type(started) is not bool:
            raise Problem(422, "Report whether the terminal has started.")
        terminal = host().desktop_terminal
        if run_id := terminal.active_run(identifier):
            run = db().get("run", run_id)
            if run["status"] in {"running", "waiting"} and not run.get("stop_requested"):
                if (run.get("pr_followup") or run.get("worktree")) and value.get("launching") is True:
                    from .github_drafts import followup_project

                    item = terminal.claimed_item(identifier)
                    try:
                        project = await asyncio.to_thread(followup_project, db(), run)
                        if item.command["directory"] != str(project["path"]):
                            raise Problem(409, "The requested terminal folder differs from this chat’s worktree.")
                    except Problem as exc:
                        if not item.result.done():
                            item.result.set_result({"error": str(exc)})
                        return {"active": False}
                return terminal.heartbeat(identifier, started)
            terminal.cancel_run(run_id)
        return {"active": False}

    @app.post("/api/desktop/terminal/{identifier}/result")
    async def finish_terminal_request(request: Request, identifier: str, value: dict):
        if not from_desktop(request):
            raise Problem(403, "Only this desktop launch can report terminal results.")
        host().desktop_terminal.finish(identifier, value)
        return {"received": True}

    @app.get("/api/desktop/activity")
    async def desktop_activity():
        active, desktop_runs = (
            db()
            .db.execute("""
            SELECT COUNT(*), COALESCE(SUM(
                json_extract(data,'$.status') = 'running' AND json_extract(data,'$.origin') = 'user'
                AND COALESCE(json_extract(data,'$.started_on_desktop'),0) = 1
            ),0) FROM objects WHERE kind = 'run'
            AND json_extract(data,'$.status') IN ('queued','running','waiting')
        """)
            .fetchone()
        )
        from .desktop_notices import pending

        preferences = host().preferences()
        updates = host().agent_updates
        updates.check()
        notifications = pending(db(), preferences)
        if notifications is not None and (reminder := tonight.evening_notice(db(), preferences, tonight.instant(now()))):
            notifications.append(reminder)
        if notifications is not None and (notice := updates.notice("desktop", bool(desktop_proof))):
            notifications.append({**notice, "kind":"agent_updates", "target":"agents"})
        return {
            "notifications": notifications,
            "sound_events": host().desktop_sounds.events(notifications),
            "keep_awake": preferences["keep_awake"],
            "tonight_awake_until": tonight.awake_until(db(), now()),
            "active_tasks": active,
            "active_user_tasks": desktop_runs,
            "terminal_pending": host().desktop_terminal.next_request() is not None,
            "browser_pending": host().desktop_browser.next_request() is not None,
            "draining": host().draining,
            "drain_tasks": host().drain_activity()["active_tasks"] if host().draining else active,
        }

    @app.get("/api/project-picker/folders")
    async def browse_project_folders(path: str = Query("", max_length=4096)):
        return await asyncio.to_thread(project_picker.folders, path, db().directory)

    @app.get("/api/project-picker/repositories")
    async def find_project_repositories(q: str = Query("", max_length=160)):
        return await asyncio.to_thread(project_picker.repositories, q)

    @app.get("/api/project-picker/chaathans-source")
    async def discover_source():
        paths = [project["path"] for project in db().items("project") if project.get("path")]
        path = await asyncio.to_thread(source_checkout.discover, paths, db().directory)
        return {"path": path, "repository": source_checkout.REPOSITORY}

    @app.post("/api/projects", status_code=201)
    async def create_project(request: ProjectCreate):
        path = Path(request.path).expanduser().resolve()
        records = db()
        if not project_picker.selectable(path, records.directory):
            raise Problem(422, "Choose a project folder separate from the home and service directories.")
        existing = project_lifecycle.by_folder(records, path)
        if existing:
            if not existing.get("workspace_removed_at"):
                raise project_lifecycle.ProjectAlreadyOpen(existing)
            if request.mode != "open":
                raise Problem(409, "Choose Open project to restore this folder and its history.")
        await git_project(request.mode, path, request.source)
        existing = project_lifecycle.by_folder(records, path)
        if existing:
            if existing.get("workspace_removed_at") and request.mode == "open":
                return project_lifecycle.reopen(records, existing)
            raise project_lifecycle.ProjectAlreadyOpen(existing)
        return add_project(request, path, (path / ".git").exists())

    def add_project(request, path, is_git):
        return db().add(
            "project",
            name=request.name or path.name,
            path=str(path),
            mode=request.mode,
            is_git=is_git,
            **request.model_dump(include={"role"}, exclude_unset=True),
        )

    github_watcher.register(app, db, host, create_project)
    pull_requests.register(app, db)

    def open_folder(path, is_git, request):
        records = db()
        existing = project_lifecycle.by_folder(records, path)
        if existing and existing.get("workspace_removed_at"):
            return project_lifecycle.reopen(records, existing)
        if existing:
            return records.get("project", existing["id"])
        return add_project(request, path, is_git)

    @app.post("/api/projects/open-folders")
    async def open_folders(request: OpenFolders):
        records = db()
        folders, errors = await asyncio.to_thread(project_picker.existing_folders, request.paths, records.directory)
        projects = []
        with records.transaction():
            for path, is_git in folders.items():
                spec = ProjectCreate(path=str(path), **request.model_dump(include={"role"}, exclude_unset=True))
                projects.append(open_folder(path, is_git, spec))
        return {"projects": projects, "errors": errors}

    @app.post("/api/projects/source-chat")
    async def open_source_chat(request: SourceCheckout):
        records = db()
        raw = Path(request.path).expanduser()
        if not raw.is_absolute():
            raise Problem(422, "Enter an absolute folder path or start with ~.")
        path = raw.resolve()
        if not project_picker.selectable(path, records.directory):
            raise Problem(422, "Choose a project folder separate from the home and service directories.")
        if request.mode == "clone":
            if project_lifecycle.by_folder(records, path):
                raise Problem(409, "This folder is already a project. Open the existing checkout or choose an empty destination.")
            await git_project("clone", path, source_checkout.REPOSITORY)
        if not await asyncio.to_thread(source_checkout.is_source, path):
            raise Problem(422, "Choose the root of a Chaathans source checkout. It contains pyproject.toml, desktop, and ui.")
        with records.transaction():
            project = open_folder(path, (path / ".git").exists(), ProjectCreate(path=str(path), mode=request.mode))
            chat = next((c for c in records.items("chat", project_id=project["id"])
                         if c.get("source_customization") and not c.get("archived")), None)
            if chat is None:
                chat = records.add(
                    "chat", **ChatCreate(project_id=project["id"], title="Customize Chaathans").model_dump(),
                    archived=False, origin="user", author="You", source_customization=True,
                )
        return {"project": project, "chat": chat}

    @app.delete("/api/projects/{identifier}")
    async def remove_project(identifier: str):
        if host().creating_chats[identifier]:
            raise Problem(409, "Wait for chat setup to finish before removing this project.")
        return project_lifecycle.remove(host(), identifier)

    from . import native_history
    native_history.register(app, host, create_project)

    @app.patch("/api/projects/{identifier}")
    async def edit_project(identifier: str, request: ProjectEdit):
        delta = request.model_dump(exclude_unset=True, exclude_none=True)
        for field in {"personality", "file_edits", "provider", "model", "effort", "reviewer_provider", "reviewer_model", "reviewer_effort"} & request.model_fields_set:
            delta[field] = getattr(request, field)
        if "review_loop" in request.model_fields_set and request.review_loop is None:
            delta["review_loop"] = None
        if "reviewer_profiles" in request.model_fields_set and request.reviewer_profiles is None:
            delta.update(
                reviewer_profiles=None, reviewer_provider=None, reviewer_model=None, reviewer_effort=None
            )
        with db().transaction():
            delta = orchestration.selection_patch(db().get("project", identifier), delta)
            result = db().update("project", identifier, **delta)
            if reviewers.SETTINGS.intersection(delta):
                host().refresh_github_reviews(identifier)
        host().wake.set()
        return result

    @app.get("/api/projects/{identifier}")
    async def project(identifier: str, chat_id: str | None = None):
        entry = db().get("project", identifier)
        return await chat_worktrees.for_chat(db(), entry, chat_id) if chat_id is not None else entry

    @app.post("/api/projects/{identifier}/check-permissions")
    async def check_project_permissions(identifier: str, request: ProjectPermissionCheck):
        project = db().get("project", identifier)
        await permission_modes.validate_new_chat(request.permission_mode, request.provider, project, host().preferences())
        await host().check_permission_support(request.provider, request.permission_mode)
        return {}

    async def inspect(identifier, method, *args, chat_id=None):
        from . import project_inspect

        entry = await project(identifier, chat_id)
        try:
            return await asyncio.to_thread(getattr(project_inspect, method), entry["path"], *args)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise Problem(404, "The selected file or folder no longer exists. Choose another path.") from exc
        except PermissionError as exc:
            raise Problem(403, "Chaathans cannot read this file or folder. Check its permissions.") from exc
        except OSError as exc:
            raise Problem(400, "Chaathans could not read this file or folder.") from exc
        except ValueError as exc:
            raise Problem(400, str(exc)) from exc

    @app.get("/api/projects/{identifier}/files")
    async def project_files(identifier: str, path: str = "", chat_id: str | None = None):
        return await inspect(identifier, "list_files", path, chat_id=chat_id)

    @app.get("/api/projects/{identifier}/file")
    async def project_file(identifier: str, path: str, chat_id: str | None = None):
        return await inspect(identifier, "read_file", path, chat_id=chat_id)

    @app.get("/api/projects/{identifier}/screenshot")
    async def project_screenshot(identifier: str, path: str, chat_id: str | None = None):
        data, mime = await inspect(identifier, "read_image", path, chat_id=chat_id)
        return Response(data, media_type=mime)

    @app.get("/api/runs/{identifier}/screenshots/{digest}")
    async def run_screenshot(identifier: str, digest: str):
        db().get("run", identifier)
        row = db().db.execute("SELECT mime,data FROM run_images WHERE run_id=? AND digest=?", (identifier, digest)).fetchone()
        if not row:
            raise Problem(404, "This image was not recorded for this run.")
        return Response(row[1], media_type=row[0])

    @app.get("/api/projects/{identifier}/diff")
    async def project_diff(identifier: str, path: str, scope: str = "all", base: str = "", chat_id: str | None = None):
        return await inspect(identifier, "diff", path, scope, base, chat_id=chat_id)

    @app.get("/api/projects/{identifier}/changes")
    async def project_changes(identifier: str, base: str = "", chat_id: str | None = None):
        return await inspect(identifier, "changes", base, chat_id=chat_id)

    @app.post("/api/suggestions/{identifier}/start")
    async def start_suggestion(identifier: str):
        from . import suggestion_freshness
        item = db().get("suggestion", identifier)
        if item["status"] == "pending":
            suggestions.resolve_sources(db(), item["project_id"], item["chat_id"], item["sources"])
            item = suggestion_freshness.bind_sources(db(), item)
        if item["status"] == "pending" and item.get("requires_open_url"):
            await suggestion_freshness.refresh_remote(db(), [item])
            current = db().get("suggestion", identifier)
            if current["status"] == "pending" and current.get("github_state") != "open":
                raise Problem(409, "GitHub could not verify this item. Try again after reconnecting.")
        if item["status"] == "pending" and (item.get("source_review") or {}).get("finding"):
            try:
                await suggestion_freshness.refresh_finding(db(), item)
            except (OSError, ValueError, RuntimeError):
                raise Problem(409, "Could not verify the cited code. Reopen its checkout and try again.")
        if item["status"] == "pending" and item.get("checkout_fingerprint"):
            try:
                await suggestion_freshness.refresh_checkout(db(), item["project_id"], [item])
            except (OSError, UnicodeError):
                raise Problem(409, "Could not verify the project checkout. Reopen it and try again.")
        return suggestions.start(db(), identifier)

    @app.post("/api/suggestions/{identifier}/dismiss")
    async def dismiss_suggestion(identifier: str, request: SuggestionDismiss | None = None):
        return suggestions.dismiss(db(), identifier, request.feedback if request else None)

    @app.post("/api/chats", status_code=201)
    async def create_chat(request: ChatCreate):
        entry = db().get("project", request.project_id) if request.project_id else None
        values = request.model_dump()
        if "title" in request.model_fields_set:
            values["title_source"] = "manual"
        # Projectless chats can still queue messages while the host drains.
        # Admit project setup before its first await and keep the reservation
        # through Git completion and the transaction that binds the checkout.
        if entry and host().draining:
            raise Problem(409, "The host is preparing an update. Try again after it restarts.")
        creating_chats = host().creating_chats
        creating_chats[request.project_id] += 1
        try:
            await host().configure_permissions({}, values)
            setup = chat_worktrees.create(db(), entry) if entry else contextlib.nullcontext()
            async with setup as binding:
                if entry:
                    current = db().get("project", entry["id"])
                    if binding:
                        values["worktree"] = binding
                        current = {**current, "path": binding["path"]}
                    # HEAD or edit policy may have changed during setup.
                    if values.get("permission_mode") == "full":
                        permission_modes.validate("full", values["permission_provider"], current, host().preferences())
                    if values.get("registry_mode"):
                        host().check_registry_mode(current["id"])
                return db().add("chat", **values, archived=False, origin="user", author="You")
        finally:
            creating_chats[request.project_id] -= 1
            if not creating_chats[request.project_id]:
                del creating_chats[request.project_id]

    @app.get("/api/search/messages")
    async def search_messages(q: str = Query(max_length=160)):
        from .message_search import search

        return search(db(), q)

    @app.get("/api/chats/{identifier}")
    async def chat(identifier: str, request: Request):
        if request.headers.get("x-chaathans-view") == "summary":
            return poll(request, host().reply_preview_revision, lambda: host().chat(identifier, summary=True))
        return host().chat(identifier)

    @app.get("/api/chats/{identifier}/task-files")
    async def task_file(identifier: str, path: str = Query(max_length=1000), preview: bool = False):
        from . import project_inspect
        from .task_download import TaskFileDownload

        store = db()
        store.get("chat", identifier)
        root = store.directory.resolve() / "task-workspaces" / identifier / "workspace"
        if root.resolve() != root or not root.is_dir():
            raise Problem(404, "This chat has no available task files.")
        try:
            if preview:
                data, mime = await asyncio.to_thread(project_inspect.read_image, root, path)
                return Response(data, media_type=mime)
            return TaskFileDownload(root, path)
        except (OSError, ValueError):
            raise Problem(404, "This task file is unavailable.")

    @app.post("/api/chats/{identifier}/side-chat")
    async def open_side_chat(identifier: str):
        return chat_lifecycle.open_side_chat(db(), identifier)

    @app.post("/api/chats/{identifier}/previews/{preview_id}/stop")
    async def stop_preview(identifier: str, preview_id: str):
        return await host().previews.stop(identifier, preview_id)

    @app.post("/api/chats/{identifier}/results/{run_id}/seen")
    async def seen_result(identifier: str, run_id: str):
        from .desktop_notices import acknowledge_findings

        # A stale tab must never clear a newer finding or reorder the chat.
        records = db()
        with records.transaction():
            updated = records.db.execute("""
                UPDATE objects SET data=json_set(data,'$.seen_result_id',?)
                WHERE kind='chat' AND id=? AND json_extract(data,'$.latest_result_id')=?
                  AND json_extract(data,'$.seen_result_id') IS NOT ?
            """, (run_id, identifier, run_id, run_id))
            if updated.rowcount:
                acknowledge_findings(records, identifier)
        return {"changed": bool(updated.rowcount)}

    @app.patch("/api/chats/{identifier}")
    async def edit_chat(identifier: str, request: ChatEdit):
        current = db().get("chat", identifier)
        delta = orchestration.selection_patch(current, request.model_dump(exclude_unset=True))
        model_edit = any(k in delta for k in ("provider", "model", "effort"))
        selection_names = delta.pop("selection_names", None) or {}
        defaults = await host().model_defaults() if model_edit else {}
        await host().configure_permissions(current, delta)
        if current != db().get("chat", identifier):
            raise Problem(409, "The chat changed while loading agent settings. Try again.")
        if delta.get("archived") and not current.get("archived"):
            if reason := chat_lifecycle.archive_block(db(), identifier):
                raise Problem(409, reason + " before archiving.")
            delta["archived_at"] = now()
        elif delta.get("archived") is False:
            project_id = delta.get("project_id", current.get("project_id"))
            if project_id:
                db().get("project", project_id)
            if current.get("archived"):
                delta["restored_at"] = now()
            delta["archived_at"] = None
            if current.get("archive_reason"):
                delta["archive_reason"] = None
        if "project_id" in delta:
            chat_lifecycle.check_move(db(), current, delta)
        if "title" in delta and not delta["title"]:
            raise Problem(422, "Enter a chat title.")
        if "title" in delta:
            delta.update(title_source="manual", title_updated_by_run_id=None)
        with db().transaction():
            if model_edit:
                transcript.record_selection(db(), current, delta, defaults, selection_names)
            if "project_id" in delta and delta["project_id"] != current.get("project_id"):
                chat_lifecycle.detach_side_chats(db(), identifier)
            if (delta.get("archived") and not current.get("archived")) or (
                "project_id" in delta and delta["project_id"] != current.get("project_id")
            ):
                chat_lifecycle.pause_schedules(db(), identifier, delta.get("project_id", current.get("project_id")))
            return db().update("chat", identifier, touch=not current.get("native_import"), **delta)

    @app.delete("/api/chats/{identifier}")
    async def delete_chat(identifier: str, confirm: str = "", archive_first: bool = False):
        bindings = chat_lifecycle.remove(db(), identifier, confirm, archive_first=archive_first)
        host().current_sessions.difference_update(bindings)
        close = getattr(host().runtime, "close_chat_sessions", None)
        if close:
            await close(db().directory / "sessions" / identifier)
        chat_lifecycle.clean_files(db(), identifier)
        return {"deleted": True}

    @app.post("/api/chats/{identifier}/messages/{message_id}/workspace-preview")
    async def refresh_command_preview(identifier: str, message_id: str):
        return host().refresh_command_preview(identifier, message_id)

    @app.post("/api/chats/{identifier}/messages")
    async def send_message(identifier: str, body: MessageCreate, request: Request):
        return await host().message(identifier, body, from_desktop(request), owner_submitted=True)

    @app.get("/api/messages/{identifier}/visual")
    async def visual(identifier: str, request: Request):
        if request.headers.get("sec-fetch-dest") != "iframe" or not host().saved_preferences()["dynamic_chat_ui"]:
            raise Problem(404, "Open a visual in a chat with Dynamic chat UI enabled.")
        return chat_visual.document(db(), identifier)

    @app.post("/api/messages/{identifier}/undo-memory")
    async def undo_learned_preference(identifier: str, memory_id: str | None = None):
        from .memory_proposals import undo_feedback
        return undo_feedback(db(), identifier, memory_id)

    @app.get("/api/runs/{identifier}")
    async def run(identifier: str, after: int = Query(default=0, ge=0)):
        result = elicitation.public_run(db().get("run", identifier))
        if "memory_refs" in result:
            result["memory_snapshot"] = memory.recalled_memories(db(), result)
            result.pop("memory_refs")
        return {**result, "events": db().events(identifier, after)}

    @app.get("/api/runs/{identifier}/memories")
    async def run_memories(identifier: str):
        return memory.recalled_memories(db(), db().get("run", identifier))

    @app.get("/api/runs/{identifier}/events")
    async def run_events(identifier: str, after: int = Query(default=0, ge=0),
                         view: Literal["activity", "tools"] | None = None):
        store = db()
        run = store.get("run", identifier)
        if not view:
            return store.events(identifier, after)
        page = store.event_page(identifier, after, view)
        if view == "activity" and not after and run.get("finished_at"):
            from .transcript import legacy_timeline

            page.update(legacy_timeline(store.db, run))
        return page

    @app.get("/api/runs/{identifier}/evidence")
    async def run_evidence(identifier: str):
        return db().get("run", identifier).get("evidence", [])

    @app.post("/api/runs/{identifier}/replay")
    async def replay(identifier: str):
        return await host().watches.replay(identifier)

    @app.patch("/api/runs/{identifier}/queue")
    async def edit_queued(identifier: str, request: queued_turns.QueuedEdit):
        return queued_turns.edit(host(), identifier, request)

    @app.delete("/api/runs/{identifier}/queue")
    async def remove_queued(identifier: str):
        run = queued_turns.pending(host(), identifier)
        return host().finish(run, "cancelled", "You removed this queued follow-up.")

    @app.post("/api/runs/{identifier}/cancel")
    async def cancel(identifier: str, network_retry_at: str | None = Body(None, embed=True, min_length=1)):
        return host().cancel(identifier, network_retry_at=network_retry_at)

    @app.post("/api/runs/{identifier}/review")
    async def review(identifier: str, request: ReviewCreate | None = None):
        return host().request_review(
            db().get("run", identifier), request.model_dump(exclude_none=True) if request else {}
        )

    @app.post("/api/runs/{identifier}/resolve-reviews")
    async def resolve_reviews(identifier: str):
        from .reviewers import queue_watch_revision
        with db().transaction():
            revision = queue_watch_revision(db(), db().get("run", identifier), requested=True)
            if not revision:
                raise Problem(409, "This watch result has no eligible feedback to resolve.")
        host().wake.set()
        return revision

    @app.post("/api/runs/{identifier}/experiment-routine")
    async def experiment_routine(identifier: str, request: ExperimentRoutineChoice):
        return experiment_patterns.policy(db(), identifier, request.decision)

    @app.post("/api/runs/{identifier}/experiment-feedback")
    async def experiment_feedback(identifier: str, request: ExperimentFeedback):
        return experiment_results.feedback(db(), identifier, request.decision)

    @app.post("/api/runs/{identifier}/experiment-files")
    async def experiment_files(identifier: str, request: ProjectFilesDecision):
        return decide_project_files(db(), identifier, request.approval_ids, approve=request.decision == "approve", issue_fix=False)

    @app.post("/api/runs/{identifier}/issue-files")
    async def issue_files(identifier: str, request: ProjectFilesDecision):
        return decide_project_files(db(), identifier, request.approval_ids, approve=request.decision == "approve", issue_fix=True)

    @app.post("/api/runs/{identifier}/retry")
    async def retry(identifier: str, request: Request):
        run = db().get("run", identifier)
        if run.get("tonight_id"):
            raise Problem(409, "Create a new Tonight plan to retry with a new time window.")
        reassess = (run["status"] == "completed" and run.get("origin") == "watch"
                    and run.get("github_work") == "feedback_fix" and run.get("watch_id")
                    and run.get("source_run_id") and not run.get("review_of"))
        if run["status"] == "completed" and run.get("github_feedback_approval_id"):
            from . import github_feedback
            reassess = github_feedback.missing_draft(db(), run)
        if not reassess and run["status"] not in {"failed", "blocked", "interrupted", "cancelled"}:
            raise Problem(409, "Choose a stopped agent turn.")
        if run.get("goal_id"):
            goal = db().get("goal", run["goal_id"])
            if goal["last_run_id"] != identifier or goal["status"] not in goals.OPEN:
                raise Problem(409, "This checkpoint no longer controls the goal.")
            goal = goals.transition(host(), goal["id"], "resume")
            if goal["next_run_at"] is not None:
                db().update("goal", goal["id"], next_run_at=now())
            host().wake.set()
            return {"chat_id": run["chat_id"], "goal": db().get("goal", goal["id"]), "run": None}
        if run.get("helper_of"):
            from .peers import retry_assignment
            return retry_assignment(host(), run)
        if run.get("review_of"):
            return host().request_review(
                db().get("run", run["review_of"]),
                snapshot={
                    "name": run.get("reviewer_name"),
                    "provider": run["provider"],
                    "model": run.get("model"),
                    "effort": run.get("effort"),
                },
                retry=True,
            )
        if run.get("source_run_id"):
            defaults = await host().model_defaults()
            # Coalesce concurrent retry requests through one queued transition.
            run = db().get("run", identifier)
            if not reassess and run["status"] not in {"failed", "blocked", "interrupted", "cancelled"}:
                raise Problem(409, "Choose a stopped agent turn.")
            if run.get("experiment"):
                with db().transaction():
                    queued = orchestration.retry_experiment(db(), run, defaults)
                host().wake.set()
                return {"chat_id": run["chat_id"], "run": queued}
            if run.get("github_feedback_approval_id"):
                from . import github_feedback
                queued = github_feedback.retry(db(), identifier, defaults, from_desktop(request))
                host().wake.set()
                return {"chat_id": run["chat_id"], "run": queued}
            if run.get("github_work"):
                with db().transaction():
                    if prior := run.get("retry_run_id"):
                        return {"chat_id": run["chat_id"], "run": db().get("run", prior)}
                    watch = db().get("watch", run["watch_id"])
                    sensor = db().get("run", run["source_run_id"])
                    # A retry after retirement must be polled independently of the resolved source.
                    if reassess or (run.get("github_work") == "feedback_fix" and
                                    (sensor.get("github_resolved") or sensor.get("github_outdated_reason"))):
                        chat = db().get("chat", run["chat_id"])
                        if (chat.get("archived") or chat.get("project_id") != watch.get("project_id")
                                or sensor.get("project_id") != chat["project_id"] or sensor.get("watch_id") != watch["id"]
                                or not db().github_source(sensor) or sensor.get("chat_id") != chat["id"]
                                or sensor.get("remote_kind") != "pr"):
                            raise Problem(409, "Restore this PR chat in its original project to reassess the feedback.")
                        # The new observation needs its own status checks. Keep the GitHub identity
                        # and original feedback, but never inherit the previous revision's resolution.
                        keep = ("chat_id", "project_id", "watch_id", "remote_kind", "repository", "subject_number",
                                "account", "owner_authored", "revision", "github_work", "title", "evidence", "feedback_target",
                                "review_id", "feedback_group", "reviewer", "review_state", "review_sha", "remote_url")
                        sensor = db().add("run", **{key: sensor[key] for key in keep if key in sensor},
                                          provider="github-inbox", origin="watch", status="completed", reassessment_of=sensor["id"],
                                          summary="Original PR feedback selected for reassessment.")
                    queued = orchestration.queue_watch(db(), watch, sensor, manual_trigger=True)
                    if not queued:
                        raise Problem(409, "Enable the watch and project initiative before retrying.")
                    db().update("run", identifier, retry_run_id=queued["id"], touch=False)
                host().wake.set()
                return {"chat_id": run["chat_id"], "run": queued}
            project = db().get("project", run["project_id"]) if run.get("project_id") else {}
            chat = db().get("chat", run["chat_id"]) if run.get("schedule_owner_chat_id") else {}
            if run.get("watch_kind") == "schedule":
                schedule = schedules.current_report_watch(db(), run, retry=True)
                if not schedule:
                    raise Problem(409, "Only the current scheduled report can be retried.")
                if not run.get("requested_schedule") and not orchestration.watch_enabled(schedule, project, host().preferences()):
                    raise Problem(409, "Enable the schedule and workspace initiative before retrying.")
            if chat:
                watch = db().get("watch", run["watch_id"])
                if chat.get("archived") or chat.get("project_id") != run.get("project_id") or watch.get("chat_id") != chat["id"]:
                    raise Problem(409, "Run the schedule again in its current chat.")
            selection = orchestration.model_selection(run, defaults, project, chat)
            # Keep prior events in Activity. A scheduled retry must collect
            # its own source snapshot, evidence and writer review requests.
            with db().transaction():
                # Earlier repairs could leave a terminal revision on the failed report.
                copilot_history.retire_schedule_revision(db(), run)
                boundary = db().event(identifier, {"type": "queued", "text": "You retried the watch assessment."})
                queued = db().update(
                    "run",
                    identifier,
                    status="queued",
                    stop_requested=False,
                    stop_reason=None,
                    # This is still the original scheduled report for unread/result tracking.
                    **({"owner_retried": True, "proactive_outdated": None,
                        "final_message_id": None, "ended_with_activity": False, "session_id": None,
                        "review_digest": None, "review_source": None, "auto_review_recommended": False,
                        "requested_reviewers": {}, "structured_review_reason": None,
                        "evidence": [], "retry_event_seq": boundary}
                       if run.get("watch_kind") == "schedule" else {}),
                    **({"network_retries": 0, "network_retry_at": None} if run.get("network_retries") else {}),
                    started_at=None,
                    finished_at=None,
                    summary="",
                    question=None,
                    provider=selection.get("provider"),
                    model=selection.get("model"),
                    effort=selection.get("effort"),
                    pending_model_defaults=None,
                )
            host().wake.set()
            return {"chat_id": run["chat_id"], "run": queued}
        if not run.get("message_id"):
            raise Problem(409, "Choose an agent turn to retry.")
        chat = db().get("chat", run["chat_id"])
        if run.get("project_id") != chat.get("project_id"):
            raise Problem(409, "This chat moved since that turn. Send a new message for its current workspace.")
        msg = db().get("message", run["message_id"])
        return await host().message(
            run["chat_id"],
            MessageCreate(
                content=msg["content"],
                mode="queue",
                attachment_ids=[item["id"] for item in msg.get("attachments", [])],
                context_chat_ids=run.get("context_chat_ids") or run.get("related_chat_ids") or [],
                provider=run.get("provider"), model=run.get("model"), effort=run.get("effort"),
                permission_mode=permission_modes.for_retry(chat, run),
                registry_mode=run.get("registry_mode"),
                native_command=run.get("native_command"),
            ),
            from_desktop(request),
            retry_of=identifier,
        )

    @app.post("/api/runs/{identifier}/answer")
    async def answer(identifier: str, body: dict):
        return host().answer(identifier, body)

    @app.get("/api/schedules/preview")
    async def schedule_preview(cron: str = Query(max_length=256), zone: str = Query(max_length=128)):
        due = await asyncio.to_thread(schedules.next_occurrence, cron.strip(), zone.strip(), datetime.now(timezone.utc))
        return {"next_run": due}

    @app.post("/api/watches", status_code=201)
    async def create_watch(request: WatchCreate):
        if host().draining:
            raise Problem(409, "The host is preparing an update. Try again after it restarts.")
        return await host().watches.create(request)

    @app.patch("/api/watches/{identifier}")
    async def edit_watch(identifier: str, request: WatchEdit):
        delta = request.model_dump(exclude_none=True)
        if "notebook_target" in request.model_fields_set and request.notebook_target is None:
            delta["notebook_target"] = None
        watch = db().get("watch", identifier)
        lock = host().watches.locks.get(identifier)
        if lock and lock.locked():
            raise Problem(409, "Wait for this check to finish.")
        if watch.get("kind") == "schedule":
            return schedules.update(db(), watch, delta)
        if {"cron", "prompt", "timezone", "notebook_target", "web_research"} & delta.keys():
            raise Problem(422, "These settings apply to scheduled instructions.")
        if "interval_seconds" in delta:
            delta["next_check_at"] = deadline(delta["interval_seconds"])
        if watch.get("kind") == "initiative" and delta.get("enabled") and not watch["enabled"]:
            delta["next_check_at"] = now()
            host().wake.set()
        return db().update("watch", identifier, **delta)

    @app.delete("/api/watches/{identifier}")
    async def remove_watch(identifier: str):
        lock = host().watches.locks.get(identifier)
        if lock and lock.locked():
            raise Problem(409, "Wait for this check to finish.")
        with db().transaction():
            watch = db().get("watch", identifier)
            if watch.get("kind") == "initiative":
                db().update("project", watch["project_id"], local_experiments="off")
            elif watch.get("kind") == "schedule":
                schedules.retire_results(db(), watch)
            if watch.get("follows_project_role") and not watch.get("role_retired"):
                db().update("project", watch["project_id"], github_role_watch=False)
            preserve_recovery_fork(db(), watch)
            db().remove("watch", identifier)
            db().db.execute("DELETE FROM snapshots WHERE watch_id=?", (identifier,))
            if watch.get("kind") == "github_notifications":
                db().db.execute(
                    "DELETE FROM settings WHERE id=? OR id GLOB ?",
                    ("github-feedback-pending:" + identifier, "github-feedback-pages:" + identifier + ":*"),
                )
        return {"id": identifier}

    @app.post("/api/watches/{identifier}/chat")
    async def watch_chat(identifier: str):
        return watch_chats.open_chat(db(), identifier)

    @app.post("/api/watches/{identifier}/check")
    async def check(identifier: str):
        if host().draining:
            raise Problem(409, "The host is preparing an update. Try again after it restarts.")
        result = await host().watches.check(identifier, manual=True)
        host().wake.set()
        return result

    @app.post("/api/approvals/{identifier}/request-changes")
    async def request_draft_changes(identifier: str, body: GitHubDraftFeedback, request: Request):
        from .github_feedback import request_changes

        if host().draining:
            raise Problem(409, "The host is preparing an update. Try again after it restarts.")
        result = request_changes(db(), identifier, body.comment, desktop=from_desktop(request))
        host().wake.set()
        return result

    @app.post("/api/approvals/{identifier}/{decision}")
    async def decide(identifier: str, decision: str):
        if decision not in ("approve", "reject", "defer"):
            raise Problem(404, "Choose approve or reject.")
        item = db().get("approval", identifier)
        if decision == "defer" and not (item.get("followup_watch") and item.get("tool") == "propose_watch"):
            raise Problem(422, "Only a follow-up release watch can be deferred.")
        if item["status"] == "preparing" and db().get("run", item["run_id"]).get("github_work"):
            raise Problem(409, "Wait for the GitHub assessment and its configured reviews. Retry any failed review in the chat.")
        if (item["status"] == "preparing" or item["status"] == "pending" and item.get("run_id")
                and db().db.execute("""SELECT 1 FROM objects WHERE kind='run' AND id=?
                    AND json_extract(data,'$.experiment')=1 AND json_extract(data,'$.status')!='completed'""",
                    (item["run_id"],)).fetchone()):
            raise Problem(409, "Wait for the experiment report before deciding on its proposal.")
        if item.get("kind") == "workspace_change":
            if item.get("tool") == "draft_git_action" and decision == "approve":
                from .git_actions import decide as decide_git

                return await decide_git(db(), identifier)
            if item.get("followup_watch") and item.get("tool") == "propose_watch":
                from .followup_watches import decide as decide_followup
                result = decide_followup(db(), item, decision == "approve", defer=decision == "defer")
                if result["status"] == "stale":
                    raise Problem(409, result["description"])
                host().wake.set()
                return result
            if item.get("tool") == "propose_watch" and decision == "approve":
                if item["status"] != "pending":
                    return item
                if target := item["value"].get("chat_id"):
                    chat = db().get("chat", target)
                    if chat.get("archived") or chat.get("project_id") != item["value"].get("project_id"):
                        db().update("approval", identifier, status="stale")
                        raise Problem(409, "This chat changed since the schedule was proposed. Request a new schedule in the chat.")
                db().update("approval", identifier, status="applying")
                try:
                    watch = await host().watches.create(WatchCreate.model_validate(item["value"]))
                except Exception:
                    db().update("approval", identifier, status="unconfirmed")
                    raise
                host().wake.set()
                return db().update("approval", identifier, status="approved", watch_id=watch["id"])
            from .native_extensions import decide_workspace

            if item.get("tool") == "draft_github_reply" and decision == "approve":
                # Reserve the action on the main loop before handing any network I/O to a thread.
                from .native_extensions import publish_reviewed

                return await publish_reviewed(db(), identifier)
            result = decide_workspace(db(), identifier, decision == "approve", update_preferences=host().preferences_update)
            if item.get("tool") == "propose_project_automation" and decision == "approve":
                host().wake.set()
            return result
        if item.get("kind") == "file_edit":
            if item["status"] == "pending" and item.get("feedback_target") and decision == "approve":
                from .github_drafts import verify_remote

                await verify_remote(db(), item)
            return decide_draft(db(), identifier, approve=decision == "approve")
        return host().watches.decide(identifier, decision == "approve")

    @app.get("/api/auto-archive")
    async def archive_preview(response: Response, details: bool = False):
        matches, retry = await auto_archive.scan(db(), now())
        response.headers["X-Archive-Incomplete"] = str(retry != 0).lower()
        return {"matches": matches, "incomplete": retry != 0} if details else matches

    @app.post("/api/auto-archive")
    async def archive_selected(ids: list[str], response: Response, details: bool = False):
        count, incomplete = await auto_archive.apply(db(), now(), set(ids))
        response.headers["X-Archive-Incomplete"] = str(incomplete).lower()
        return {"archived": count, "incomplete": incomplete} if details else {"archived": count}

    @app.patch("/api/preferences")
    async def preferences(request: Preferences):
        return host().preferences_update(request.model_dump(exclude_unset=True))

    @app.post("/api/preferences/undo-theme")
    async def undo_theme():
        before = host().preferences()["previous_theme"]
        if not before:
            raise Problem(409, "There is no previous appearance to restore.")
        return host().preferences_update(before)

    @app.get("/api/providers")
    async def providers():
        return await host().providers()

    @app.post("/api/providers/refresh")
    async def refresh_providers():
        return await host().providers(refresh=True)

    @app.put("/api/providers/{provider}/enabled")
    async def enable_provider(provider: str, request: ProviderAvailability):
        return await host().set_provider_enabled(provider, request.enabled)

    @app.post("/api/providers/{provider}/test-connection")
    async def test_connection(provider: str, sha256: str | None = Query(default=None, pattern="^[a-f0-9]{64}$")):
        return await host().test_connection(provider, sha256)

    @app.post("/api/providers/{provider}/authenticate")
    async def authenticate_provider(provider: str, body: RegistrySignIn):
        return await host().test_connection(provider, auth_method=body.method_id)

    @app.get("/api/providers/{provider}/commands")
    async def commands(provider: str, chat_id: str | None = None, project_id: str | None = None,
                       model: str | None = None, effort: str | None = None):
        return await host().command_catalogs.read(provider, chat_id, project_id, model=model, effort=effort)

    @app.post("/api/providers/{provider}/check-sign-in")
    async def check_signin(provider: str):
        return await host().check_signin(provider)

    @app.get("/api/allowances/{provider}")
    async def account_allowance(provider: str):
        if provider.startswith("registry-"):
            db().get("registry_agent", provider)
        elif provider not in ALLOWANCE_PROVIDERS:
            raise Problem(404, "Unknown agent.")
        return await host().account_usage.get(provider)

    @app.get("/api/providers/{provider}/options")
    async def provider_options(provider: str, model: str = "", review: bool = False, automatic: bool = False, preview: bool = False):
        if len(model) > 240:
            raise Problem(422, "The model identifier is too long.")
        return await host().provider_options(provider, model, review, automatic, preview=preview)

    @app.get("/api/memories")
    async def list_memories():
        return db().items("memory")

    @app.get("/api/memories/export")
    async def export_memory_markdown():
        return memory_markdown.export_markdown(db())

    @app.post("/api/memories/import")
    async def import_memory_markdown(request: memory_markdown.MarkdownImport):
        return memory_markdown.import_markdown(db(), request)

    @app.get("/api/memories/{identifier}")
    async def get_memory(identifier: str):
        return db().get("memory", identifier)

    @app.post("/api/memories", status_code=201)
    async def create_memory(request: MemoryCreate):
        return memory.create_memory(db(), request.model_dump())

    @app.patch("/api/memories/{identifier}")
    async def edit_memory(identifier: str, request: MemoryEdit):
        return memory.revise_memory(db(), identifier, request.model_dump(exclude_none=True))

    @app.delete("/api/memories/{identifier}")
    async def remove_memory(identifier: str):
        db().remove("memory", identifier)
        return {"id": identifier}

    @app.get("/api/extensions")
    async def list_extensions():
        return db().items("extension")

    @app.post("/api/extensions", status_code=201)
    async def install_extension(request: ExtensionCreate):
        from .extension_catalog import register

        return register(db(), request.model_dump())

    @app.get("/api/extensions/effective")
    async def effective_extensions(provider: str, mode: str = "chat", project_id: str | None = None):
        from .native_extensions import catalog_preview
        return {"components": catalog_preview(db(), project_id, provider, mode)}

    @app.get("/api/extensions/discover")
    async def discover_skills(project_id: str | None = None):
        from .extension_catalog import discover_skills as discover
        root = db().get("project", project_id)["path"] if project_id else None
        return {"skills": await asyncio.to_thread(discover,root)}

    @app.post("/api/extensions/import")
    async def import_extensions(request: ExtensionImport):
        from .extension_catalog import import_components, scan

        items = await asyncio.to_thread(scan, request.path)
        if request.preview:
            result = {"components": [{"name": x["name"], "kind": x["kind"]} for x in items]}
            if request.scan_skills:
                from .skill_review import inspect_skills
                result["skill_review"] = await asyncio.to_thread(inspect_skills, items)
            return result
        return {"components": import_components(db(), items, request.project_id)}

    @app.post("/api/extensions/{identifier}/test")
    async def test_server(identifier: str):
        from .native_extensions import check_mcp

        ext = db().get("extension", identifier)
        if ext["kind"] != "mcp":
            raise Problem(422, "Choose an MCP server to test.")
        names = await check_mcp(ext)
        db().update("extension", identifier, tested_tools=names)
        return {"tools": names}

    @app.patch("/api/extensions/{identifier}")
    async def edit_extension(identifier: str, request: ExtensionEdit):
        changes = request.model_dump(exclude_none=True)
        if names := changes.get("unattended_tools"):
            row = db().get("extension", identifier)
            if row["kind"] != "mcp" or any(name not in row.get("tested_tools", []) for name in names):
                raise Problem(422, "Test the connection and choose tools the server currently reports.")
        return db().update("extension", identifier, **changes)

    @app.delete("/api/extensions/{identifier}")
    async def remove_extension(identifier: str):
        notebook_pages.remove_extension(db(), identifier)
        return {"id": identifier}

    # Paired devices: owner management under /api/companions and a scoped device surface.
    from .companions import install as install_companions

    install_companions(app, decide=decide, poll=poll)

    @app.get("/{asset:path}")
    async def web(asset: str):
        if asset.startswith(("api/", "auth/")):
            raise Problem(404, "This route does not exist.")
        candidate = (web_root / asset).resolve()
        if not candidate.is_relative_to(web_root):
            raise Problem(404, "This file does not exist.")
        if candidate.is_file():
            return FileResponse(candidate)
        index = web_root / "index.html"
        if index.is_file() and not Path(asset).suffix:
            return FileResponse(index)
        if asset:
            raise Problem(404, "This file does not exist.")
        return HTMLResponse(
            "<h1>Chaathans host is running</h1><p>Build the shared web client to open the workspace.</p>"
        )

    return app
