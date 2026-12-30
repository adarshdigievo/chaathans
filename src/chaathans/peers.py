"""Handle native agents' workspace requests and read-only peer assignments."""

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path

from . import model_catalogs, reviewers
from .store import Problem

PEER_POLL_SECONDS = 120


async def peer_models(host, writer, provider):
    """Discover reviewer models using the same signed-in ACP catalog as Settings."""
    rows = [row for row in await host.providers() if row.get("subscription_available", row["available"])
            and row.get("review", True)]
    if provider is None:
        return {"connectors": [{"id": row["id"], "name": row.get("name") or row["id"]} for row in rows],
                "profiles": host.reviewer_profiles(writer)}
    if not isinstance(provider, str) or not any(row["id"] == provider for row in rows):
        raise Problem(422, "This connector is unavailable for independent reviews. Use list_peer_models for connected reviewers.")
    catalog = await host.provider_options(provider, "", True, False)
    option = next((item for item in catalog.get("options", []) if isinstance(item, dict) and item.get("category") == "model"), {})
    models = model_catalogs.choices(option)
    if catalog.get("source") != "live" or not models:
        raise Problem(409, f"The {provider} reviewer has not reported its current models. Check its connection in Settings.")
    return {"provider": provider, "models": [{"id": model["value"], "name": model["name"]} for model in models]}


async def peer_target(host, writer, args):
    if "model" not in args and "provider" not in args:
        return reviewers.named(host.reviewer_profiles(writer), args.get("profile"))
    model, provider = args.get("model"), args.get("provider")
    if args.get("profile") or not isinstance(model, str) or not model.strip() or not isinstance(provider, str):
        raise Problem(422, "Choose either a named profile or a connector and model from list_peer_models.")
    catalog = await peer_models(host, writer, provider)
    selected = next((item for item in catalog["models"] if item["id"] == model), None)
    if selected is None:
        matches = [item for item in catalog["models"] if item["name"].casefold() == model.strip().casefold()]
        selected = matches[0] if len(matches) == 1 else None
    if selected is None:
        raise Problem(422, f"{provider} does not advertise an exact match for {model!r}. Use list_peer_models and ask before substituting another model.")
    return {"name": selected["name"], "provider": provider, "model": selected["id"]}


async def ask(host, writer, arguments, *, source=None):
    """Run the named profile within the host's normal concurrency limit."""
    if (
        writer.get("review_of")
        or writer.get("review_parent_id")
        or writer.get("source_run_id")
        or writer["origin"] not in {"user", "goal"}
    ):
        return {"error": "Only an interactive writer may start a helper."}
    if goal_id := writer.get("goal_id"):
        goal = host.store.get("goal", goal_id)
        if goal["status"] != "active":
            return {"error": "This goal is no longer active."}
        if goal.get("last_run_id") != writer["id"] or goal.get("chat_id") != writer["chat_id"]:
            return {"error": "This checkpoint no longer owns the goal."}

    if arguments.get("list_models") is True:
        try:
            return await peer_models(host, writer, arguments.get("provider"))
        except Problem as exc:
            return {"error": str(exc)}
    if "run_id" in arguments:
        identifier = arguments["run_id"]
        unavailable = {"error": "This helper does not belong to this turn or goal."}
        if set(arguments) != {"run_id"} or not isinstance(identifier, str) or not 0 < len(identifier) <= 80:
            return unavailable
        try:
            helper = host.store.get("run", identifier)
            if (not helper.get("helper_of") or helper.get("origin") not in {None, "helper"}
                    or helper.get("chat_id") != writer["chat_id"]):
                return unavailable
            parent = host.store.get("run", helper.get("helper_of"))
        except Problem:
            return unavailable
        same_goal = goal_id and parent.get("goal_id") == goal_id
        if (
            parent.get("chat_id") != writer["chat_id"]
            or parent.get("project_id") != writer.get("project_id")
            or helper.get("project_id") != writer.get("project_id")
            or (parent["id"] != writer["id"] and not same_goal)
        ):
            return unavailable
        return peer_result(host, helper)
    if "requests" in arguments:
        requests = arguments["requests"]
        if not isinstance(requests, list) or not requests or not all(isinstance(item, dict) for item in requests):
            return {"error": "Provide at least one named peer assignment."}
        results = await asyncio.gather(*(_ask_one(host, writer, item, source=source) for item in requests))
        return {"results": results}
    return await _ask_one(host, writer, arguments, source=source)


async def _ask_one(host, writer, arguments, *, source=None):
    question = arguments.get("question")
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 3000:
        return {"error": "Enter a helper question of up to 3,000 characters."}
    paths = arguments.get("paths") or []
    if (
        not isinstance(paths, list)
        or len(paths) > 8
        or not all(isinstance(p, str) and len(p) <= 500 for p in paths)
    ):
        return {"error": "Choose up to eight source paths from this project."}
    def writer_running():
        signal = host.cancel_events.get(writer["id"])
        return host.store.get("run", writer["id"])["status"] == "running" and signal is not None and not signal.is_set()

    named = arguments.get("profile")
    explicit_model = arguments.get("model")
    explicit_provider = arguments.get("provider")

    def siblings():
        return [run for run in host.store.items("run", chat_id=writer["chat_id"]) if run.get("helper_of") == writer["id"]]

    def previous(rows):
        for run in reversed(rows):
            if run["helper_question"] != question or run.get("helper_paths", []) != paths:
                continue
            if isinstance(named, str) and not (explicit_model or explicit_provider or run.get("helper_requested_model")):
                if run["reviewer_name"].casefold() == named.strip().casefold():
                    return run
            elif not named and run.get("helper_requested_model") and explicit_provider == run.get("provider"):
                if explicit_model in (run["helper_requested_model"], run.get("model"), run.get("reviewer_name")):
                    return run
        return None

    run = previous(siblings())
    if not run:
        if not writer_running():
            return {"error": "This writer is no longer running."}
        if host.draining:
            return paused_helper()
        try:
            profile = await peer_target(host, writer, arguments)
        except Problem as exc:
            return {"error": str(exc), "retryable": False}
        run = previous(siblings())
        inputs = {}
        if not run and source is not None:
            from . import acp_workspace, artifacts
            from .orchestration import verified_pr_fixture
            committed = bool(verified_pr_fixture(host.store, writer))
            records = await asyncio.to_thread(acp_workspace.snapshot, source, committed=committed)
            # Concurrent callers share the assignment and wait for the same answer.
            run = previous(siblings())
            if not run and not host.draining:
                inputs["helper_verified_pr"] = committed
                inputs["helper_source"] = artifacts.save(host.store.directory, json.dumps(records).encode())
    if not run:
        owner = host.store.get("run", writer["id"])
        if not writer_running():
            return {"error": "This writer is no longer running."}
        # Model discovery and the source snapshot can overlap an update request.
        if host.draining:
            return paused_helper()
        if owner.get("goal_id"):
            goal = host.store.get("goal", owner["goal_id"])
            if goal["status"] != "active" or goal.get("last_run_id") != owner["id"]:
                return {"error": "This checkpoint no longer owns the goal."}
        run = host.store.add(
            "run", **inputs,
            origin="helper",
            helper_of=writer["id"],
            review_of=writer["id"],
            helper_question=question,
            helper_paths=paths,
            **({"helper_requested_model": explicit_model} if explicit_model else {}),
            reviewer_name=profile["name"],
            title=question[:140],
            project_id=writer.get("project_id"),
            chat_id=writer["chat_id"],
            provider=profile["provider"],
            model=profile.get("model"),
            effort=profile.get("effort"),
            summary="",
            evidence=[],
            started_at=None,
            finished_at=None,
            started_on_desktop=False,
            status="queued",
        )
        host.store.event(
            writer["id"],
            {
                "type": "helper",
                "text": question,
                "profile": profile["name"],
                "child_id": run["id"],
            },
        )
        if host.helper_has_capacity():
            host.launch(run)
        else:
            host.wake.set()
    task = host.active.get(run["id"])
    if task:
        try:
            await asyncio.wait_for(asyncio.shield(task), PEER_POLL_SECONDS)
        except asyncio.TimeoutError:
            # A finished answer can already be stored while the task cleans up.
            pass
        except asyncio.CancelledError:
            signal = host.cancel_events.get(run["id"])
            # Closing a checkpointed writer's tool inbox only ends its wait.
            # The host owns the helper and still waits for it before backup.
            if writer["id"] in host.deferred_questions and not (signal and signal.is_set()):
                raise
            if signal:
                signal.set()
            if not task.done():
                task.cancel()
            raise
    return peer_result(host, host.store.get("run", run["id"]))


def retry_assignment(host, run):
    """Repeat the original scoped question with its original reviewer."""
    store = host.store
    with store.transaction():
        original = store.get("run", run["id"])
        if identifier := original.get("retry_run_id"):
            return store.get("run", identifier)
        if store.get("chat", original["chat_id"]).get("archived"):
            raise Problem(409, "Restore this chat to retry the assignment.")
        fields = {key: original.get(key) for key in ("helper_of", "review_of", "helper_question", "helper_paths",
                  "helper_source", "helper_verified_pr", "helper_requested_model", "reviewer_name", "provider", "model", "effort", "title",
                  "project_id", "chat_id")}
        fields["helper_paths"] = fields["helper_paths"] or []
        retried = store.add("run", **fields, origin="helper", status="queued", summary="", evidence=[],
                            started_at=None, finished_at=None, started_on_desktop=False)
        store.update("run", original["id"], retry_run_id=retried["id"])
        store.event(original["helper_of"], {"type": "helper", "text": original["helper_question"],
                    "profile": original["reviewer_name"], "child_id": retried["id"]})
    host.wake.set()
    return retried


def paused_helper():
    return {"error": "Helper dispatch is paused for a desktop update. Report the check as incomplete instead of waiting.",
            "retryable": False}


def peer_result(host, run):
    if host.draining and (run["status"] == "queued" or (run["status"] == "waiting" and run.get("detached"))):
        return {**paused_helper(), "run_id": run["id"]}
    result = {"profile": run["reviewer_name"], "provider": run.get("provider"), "model": run.get("model"),
              "run_id": run["id"], "status": run["status"]}
    if run["status"] in {"queued", "running", "waiting"}:
        return {**result, "message": "The helper is still working. Use read_peer with this run_id to collect its answer."}
    messages = host.store.items("message", run_id=run["id"])
    answer = next(
        (m["content"] for m in reversed(messages) if m["role"] == "assistant"),
        run["summary"],
    )
    return {
        **result,
        "result": answer[:24000],
        "truncated": len(answer) > 24000,
    }


def source_context(root, question, paths):
    from hashlib import sha256

    from .acp_workspace import MAX_FILE, snapshot, source_path
    from .project_inspect import read_file

    available = snapshot(root)
    selected = list(dict.fromkeys([*paths, *[p for p in available if p in question]]))
    files = {}
    remaining = 24000
    for path in selected[:8]:
        if not remaining:
            break
        item = available.get(path)
        if item is None:
            if not source_path(path):
                continue
            try:
                requested = read_file(root, path)
            except (OSError, ValueError):
                continue
            if requested["binary"] or requested["truncated"] or requested["size"] > MAX_FILE:
                continue
            content = requested["content"]
            item = {"text": content, "sha256": sha256(content.encode("utf-8")).hexdigest()}
        text = item["text"][: min(remaining, 10000)]
        files[path] = {
            "text": text,
            "truncated": len(text) < len(item["text"]),
            "sha256": item["sha256"],
        }
        remaining -= len(text)
    return {"files": files, "available_paths": list(dict.fromkeys([*files, *available]))[:140]}


def write_reply(path, response):
    temp = path.with_suffix(".reply-part")
    temp.write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path.with_suffix(".reply"))


async def serve_turn(directory, emit, *, host_calls=True, experiment_command=None, task_workspace=False, checkout_root=None, pr_tests=False, pr_files=False, proposal_requests=False):
    """Only the workspace MCP and the host can access this session's private inbox."""
    inbox = Path(directory) / "workspace-proposals"
    workers = set()
    # JSON may escape each byte of a 12 KB visual as a six-character sequence.
    request_limits = {".pages": 256000, ".visual": 74000, ".customization": 64000, ".memory": 64000, ".watch": 64000}
    patterns = ["*.search", "*.interface", "*.customization", "*.pages", "*.browser", "*.terminal", "*.peer", "*.title", "*.visual"] if host_calls else []
    if proposal_requests:
        patterns.append("*.memory")
        if (inbox / "peer-capable").is_file():
            patterns.append("*.watch")
    if experiment_command:
        patterns.append("*.experiment")
    if task_workspace:
        patterns.append("*.task")
    if checkout_root:
        patterns.append("*.checkout")
    if pr_tests:
        patterns.extend(["*.prtests", "*.prfile", "*.frozen"])
    elif pr_files:
        patterns.append("*.prfile")
    test_lock = asyncio.Lock()

    async def answer(path, arguments):
        try:
            if path.suffix == ".experiment":
                result = await experiment_command(arguments)
            elif path.suffix == ".task":
                result = await emit({"type":"task_workspace", "arguments":arguments})
            elif path.suffix == ".frozen":
                result = await emit({"type": "read_review_file", "arguments": arguments})
            elif path.suffix == ".prfile":
                result = await emit({"type": "read_pr_file", "arguments": arguments})
            elif path.suffix == ".prtests":
                async with test_lock:
                    result = await emit({"type": "run_pr_tests", "arguments": arguments})
            elif path.suffix == ".checkout":
                from .project_inspect import inspect_checkout

                try:
                    result = await asyncio.to_thread(inspect_checkout, checkout_root, arguments)
                except ValueError as exc:
                    result = {"error": str(exc)}
            elif path.suffix in {".memory", ".watch"}:
                tool = "propose_watch" if path.suffix == ".watch" else "propose_rule"
                result = await emit({"type": "workspace_proposal", "proposal": {"tool": tool, "arguments": arguments}})
            elif path.suffix == ".customization":
                result = await emit({"type": "workspace_proposal", "proposal": {"tool": "customize_interface", "arguments": arguments}})
            else:
                kind = {".title":"set_chat_title", ".visual":"show_visual", ".search":"chat_search", ".interface":"describe_interface", ".pages":"notebook_pages",
                        ".terminal":"workspace_terminal", ".browser":"workspace_browser", ".peer":"helper_request"}[path.suffix]
                result = await emit({"type": kind, "arguments": arguments})
            write_reply(path, result or {"error": "The workspace request is unavailable."})
        except asyncio.TimeoutError:
            write_reply(path, {"error": "The helper did not finish in time."})
        except (ValueError, RuntimeError, OSError, Problem):
            write_reply(path, {"error": "The helper could not complete this request."})
        except Exception:
            # A failed callback still owes its caller a reply. Otherwise the
            # adapter waits for its full tool timeout before it can recover.
            logging.getLogger(__name__).exception("Workspace tool %s failed", path.suffix)
            write_reply(path, {"error": "The workspace tool failed. Retry the request or report the check as incomplete."})

    try:
        while True:
            for path in [p for pattern in patterns for p in inbox.glob(pattern)][:8]:
                try:
                    if path.is_symlink() or path.stat().st_size > request_limits.get(path.suffix, 16000):
                        continue
                    arguments = json.loads(path.read_bytes())
                    if isinstance(arguments, dict):
                        job = asyncio.create_task(answer(path, arguments))
                        workers.add(job)
                        job.add_done_callback(workers.discard)
                finally:
                    path.unlink(missing_ok=True)
            await asyncio.sleep(0.16)
    finally:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


@contextlib.asynccontextmanager
async def handle_calls(directory, emit, enabled, *, experiment_command=None, task_workspace=False, checkout_root=None, pr_tests=False, pr_files=False, proposal_requests=False):
    inbox = Path(directory) / "workspace-proposals"
    # Some ACP launches have no workspace MCP server (e.g. a registered read-only agent).
    proposal_requests = proposal_requests and inbox.is_dir()
    if not (enabled or experiment_command or task_workspace or pr_tests or pr_files or proposal_requests):
        yield
        return
    for pattern in ("*.task", "*.memory", "*.watch", "*.peer", "*.search", "*.interface", "*.customization", "*.pages", "*.browser", "*.terminal", "*.checkout", "*.experiment", "*.prtests", "*.prfile", "*.frozen", "*.title", "*.visual", "*.reply", "*.reply-part"):
        for old in inbox.glob(pattern):
            old.unlink(missing_ok=True)
    if proposal_requests:
        (inbox / "proposals-active").touch(mode=0o600)
    if task_workspace:
        (inbox / "task-active").touch(mode=0o600)
    if enabled:
        (inbox / "peer-enabled").touch(mode=0o600)
    if experiment_command:
        (inbox / "experiment-active").touch(mode=0o600)
    if pr_tests or pr_files:
        (inbox / "pr-tests-active").touch(mode=0o600)
    server = asyncio.create_task(serve_turn(directory, emit, host_calls=enabled, experiment_command=experiment_command, task_workspace=task_workspace,
                                            checkout_root=checkout_root, pr_tests=pr_tests, pr_files=pr_files, proposal_requests=proposal_requests))
    try:
        yield
    finally:
        (inbox / "task-active").unlink(missing_ok=True)
        (inbox / "experiment-active").unlink(missing_ok=True)
        (inbox / "pr-tests-active").unlink(missing_ok=True)
        (inbox / "proposals-active").unlink(missing_ok=True)
        (inbox / "peer-enabled").unlink(missing_ok=True)
        server.cancel()
        await asyncio.gather(server, return_exceptions=True)
