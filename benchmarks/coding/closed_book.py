"""Run a pinned local coding task through Chaathans with optional caller verification."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from chaathans import acp_codex, agent_runtime

MODEL = "gpt-6.2-sol"
VERIFICATION = (
    "Before finishing, run the reporter's example unchanged when available and verify one affected "
    "caller's observable result. Recheck the implementation if either result is missing or disagrees. "
    "Report exactly what you verified and any gap."
)


def declare_cases(dataset, excluded, count, seed, *, repos=(), versions=()):
    candidates = [d for d in dataset if d["difficulty"] in ("1-4 hours", ">4 hours")
                  and d["instance_id"] not in excluded and (not repos or d["repo"] in repos)
                  and (not versions or d["version"] in versions)]
    ranked = sorted(candidates, key=lambda d: hashlib.sha256((seed + "/" + d["instance_id"]).encode()).digest())
    if not 0 < count <= len(ranked):
        raise ValueError("Insufficient eligible held-out cases for this draw.")
    manifest = []
    for case in ranked[:count]:
        row = {k: case[k] for k in ("instance_id", "base_commit", "difficulty", "repo", "version")}
        if "patch" in case:
            row["reference_sha256"] = hashlib.sha256(case["patch"].encode()).hexdigest()
        manifest.append(row)
    if len({r["instance_id"] for r in manifest}) != count:
        raise ValueError("The dataset contains duplicate cases in the draw.")
    return manifest


def check_config(home):
    config = tomllib.loads((home / "config.toml").read_text())
    profile = config.get("permissions", {}).get(acp_codex.PROFILE, {})
    if (config.get("default_permissions") != acp_codex.PROFILE or config.get("approval_policy") != "never"
            or profile.get("network", {}).get("enabled") is not False or config.get("web_search") != "disabled"
            or config.get("mcp_servers") or config.get("features", {}).get("plugins") is not False):
        raise ValueError("The writer's configuration did not qualify for the local-only benchmark.")


def preflight(project, home, command):
    check_config(home)
    cli = agent_runtime.executable("codex")
    result = subprocess.run([cli, "sandbox", "-P", acp_codex.PROFILE, "-C", str(project), "--", *command],
                            cwd=project, env={**agent_runtime.base_env(), "HOME": str(home.parent), "CODEX_HOME": str(home)},
                            capture_output=True, text=True, timeout=180)
    return {"argv": command, "exit": result.returncode, "output": (result.stdout + result.stderr)[-2000:]}


def usage_from_rollout(files, *, project=None):
    counters = None
    requests = 0
    response_ids = set()
    observed_model = False
    calls = 0
    for path in files:
        # Permission and parented helper sessions are not part of the writer's usage.
        with path.open() as stream:
            first = json.loads(next(stream))
            meta = first.get("payload", {})
            if meta.get("parent_thread_id") or isinstance(meta.get("source"), dict) and "subagent" in meta["source"]:
                continue
            if counters is not None:
                raise ValueError("Expected a single writer rollout per trial.")
            last_usage = None
            for line in stream:
                row = json.loads(line)
                event = row.get("payload", {})
                if row["type"] == "turn_context":
                    if (event.get("model"), event.get("effort")) != (MODEL, "high"):
                        raise ValueError("Writer model or effort differs from the declared configuration.")
                    if project is not None and (event.get("cwd") != str(project)
                            or event.get("approval_policy") != "never"
                            or (event.get("active_permission_profile") or {}).get("id") != acp_codex.PROFILE
                            or (event.get("sandbox_policy") or {}).get("network_access") is not False):
                        raise ValueError("The effective writer sandbox differs from the closed-book profile.")
                    observed_model = True
                if row["type"] == "token_usage_record" and event.get("response_id"):
                    response_ids.add(event["response_id"])
                kind = event.get("type")
                if row["type"] == "response_item" and kind in ("function_call", "custom_tool_call"):
                    calls += 1
                if kind == "web_search_call" or (kind in ("function_call", "custom_tool_call") and
                        event.get("name") in ("web_search", "web.run", "web__run")):
                    raise ValueError("External search detected in a local-only trial.")
                if row["type"] == "event_msg" and kind == "token_count":
                    info = event.get("info") or {}
                    total = info.get("total_token_usage")
                    if total and total != last_usage:
                        requests += 1
                        last_usage = total
            counters = last_usage
    if counters is None or not observed_model:
        raise ValueError("The provider did not report writer usage and model settings.")
    return {"uncached_input": counters["input_tokens"] - counters["cached_input_tokens"],
            "cached_input": counters["cached_input_tokens"], "output": counters["output_tokens"],
            "model_requests": len(response_ids) or requests, "tool_calls": calls}


async def run(project, output, task, verify):
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    session = agent_runtime.Session("codex", project, output, False, False, {"benchmark_local_only": True})
    async def emit(event):
        return None
    result = {"case": task["instance_id"], "base_commit": task["base_commit"], "model": MODEL,
              "effort": "high", "arm": "caller-check" if verify else "baseline"}
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=project, text=True).strip()
        if head != task["base_commit"] or subprocess.check_output(["git", "status", "--porcelain"], cwd=project):
            raise ValueError("The writer requires a clean checkout of the manifest revision.")
        checks = task["preflight"]
        if set(checks) != {"imports", "public_test"} or any(
            not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command)
            for command in checks.values()
        ):
            raise ValueError("Provide interpreter/import and public test argv arrays.")
        await session.open(None, emit)
        if session.work != project:
            raise ValueError("The writer opened a different checkout.")
        home = output / "codex"
        result["preflight"] = []
        for command in (checks["imports"], checks["public_test"]):
            receipt = await asyncio.to_thread(preflight, project, home, command)
            result["preflight"].append(receipt)
            if receipt["exit"]:
                raise ValueError("Preflight command failed inside the writer sandbox.")
        prompt = task["problem_statement"] + "\nWork in this checkout, using only its local source and installed dependencies."
        if verify:
            prompt += "\n" + VERIFICATION
        result["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
        start = time.monotonic()
        result["status"] = "writer_error"
        await asyncio.wait_for(session.turn(prompt, MODEL, "high", emit, None, None, "new"), timeout=2700)
        result["seconds"] = round(time.monotonic() - start, 3)
        check_config(home)
        result["usage"] = usage_from_rollout(home.glob("sessions/**/rollout*.jsonl"), project=project)
        # Capture new source files as well as tracked edits from this disposable checkout.
        subprocess.run(["git", "add", "-N", "--", "."], cwd=project, check=True)
        patch = subprocess.check_output(["git", "diff", "--no-ext-diff", "--binary", "--"], cwd=project)
        result["patch_sha256"] = hashlib.sha256(patch).hexdigest()
        (output / "submission.patch").write_bytes(patch)
        result.update(status="completed", protocol="closed-book-v1")
    except (KeyError, OSError, ValueError, RuntimeError, TimeoutError, subprocess.SubprocessError) as exc:
        result.setdefault("status", "setup_error")
        result["error"] = str(exc)
    finally:
        try:
            await session.close()
        finally:
            (output / "receipt.json").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    if sys.argv[1:2] == ["draw"]:
        parser = argparse.ArgumentParser(description="Freeze a new held-out manifest before starting any writers.")
        parser.add_argument("dataset", type=Path, help="SWE-bench records in a JSON array")
        parser.add_argument("excluded_ids", type=Path, help="JSON array of previously used instance IDs")
        parser.add_argument("output", type=Path)
        parser.add_argument("--count", required=True, type=int)
        parser.add_argument("--seed", required=True)
        parser.add_argument("--repo", action="append", default=[])
        parser.add_argument("--version", action="append", default=[])
        opts = parser.parse_args(sys.argv[2:])
        selection = declare_cases(json.loads(opts.dataset.read_text()), set(json.loads(opts.excluded_ids.read_text())),
                                  opts.count, opts.seed, repos=opts.repo, versions=opts.version)
        with opts.output.open("x") as handle:
            json.dump(selection, handle, indent=2)
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=Path, help="Writer-visible task JSON with instance_id, base_commit, problem_statement and preflight argv arrays")
    parser.add_argument("project", type=Path, help="Disposable checkout at the pinned revision")
    parser.add_argument("output", type=Path, help="Fresh private directory outside the checkout")
    parser.add_argument("--caller-check", action="store_true")
    args = parser.parse_args()
    project = args.project.resolve(strict=True)
    output = args.output.resolve()
    if output.is_relative_to(project):
        parser.error("Keep the session and receipt outside the writer checkout.")
    task = json.loads(args.task.read_text())
    receipt = asyncio.run(run(project, output, task, args.caller_check))
    print(json.dumps(receipt))
    raise SystemExit(0 if receipt["status"] == "completed" else 1)
