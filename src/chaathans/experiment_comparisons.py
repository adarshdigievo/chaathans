"""Run an agent-selected command on two controlled copies of an experiment."""

import asyncio
import tempfile
from pathlib import Path

from . import acp_workspace, experiment_shell, experiment_workspace
from .github_source import SourceError
from .orchestration import fingerprint


def valid_selection(value):
    if not isinstance(value, dict) or value.keys() != {"inputs", "changes"}:
        return False
    for paths in value.values():
        if (not isinstance(paths, list) or not paths or len(paths) > 1600
                or not all(isinstance(path, str) and acp_workspace.permitted_path(path) for path in paths)
                or len(set(paths)) != len(paths)):
            return False
    return set(value["inputs"]).isdisjoint(value["changes"])


def revision(files):
    return fingerprint(sorted((p, item["sha256"], bool(item.get("executable"))) for p, item in files.items()))


def unconfirmed_removals(work, baseline, candidate):
    return sorted(p for p in baseline.keys() - candidate.keys() if not acp_workspace.confirmed_removal(work, p))


async def measure(baseline, candidate, arguments, directory, project, number, progress):
    inputs, changes = arguments["compare"]["inputs"], arguments["compare"]["changes"]
    missing = [p for p in inputs if p not in candidate] + [p for p in changes if p not in baseline and p not in candidate]
    if missing:
        raise SourceError("Unavailable in the eligible source snapshots: " + ", ".join(missing[:10]))
    varied = {p for p in baseline.keys() | candidate.keys() if baseline.get(p) != candidate.get(p)}
    if not varied.intersection(changes):
        raise SourceError("No named implementation file changed. Run the ordinary check to verify a single revision.")
    if any(bool(baseline[p].get("executable")) != bool(candidate[p].get("executable"))
           for p in varied if p in baseline and p in candidate):
        raise SourceError("The private copy changed an existing executable bit that file proposals cannot apply.")
    unlisted = sorted(varied.difference(inputs, changes))
    if unlisted:
        raise SourceError("Classify every changed file as a fixed input or an implementation change, including "
                          + ", ".join(unlisted[:10]))
    # The candidate's exact tests, benchmarks and fixtures run on both sides,
    # including newly authored checks. All other differences are enumerated.
    original = {**baseline, **{p: candidate[p] for p in inputs}}
    label = f"Project check {number}"
    detail = "Fixed inputs: " + ", ".join(inputs) + ". Implementation paths: " + ", ".join(changes) + "."
    events, results = [], {}
    for phase, files in (("baseline", original), ("candidate", candidate)):
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            session = Path(temporary).resolve()
            work = session / "workspace"
            work.mkdir(mode=0o700)
            await asyncio.to_thread(acp_workspace.materialize, files, work, writable=True)
            result = await experiment_shell.run(work, session, project, arguments["command"],
                                                timeout_seconds=arguments.get("timeout_seconds", 60))
        results[phase] = result
        progress()
        event = {"type":"evidence", "kind":"check", "source":"experiment_eval", "phase":phase, "suite":label,
                 "title":phase.capitalize() + " · " + label, "content":detail}
        code, output = result["exit_code"], result["output"]
        if result["timed_out"]:
            event["content"] += " Command timed out."
        elif code in (125, 126, 127) or code < 0 or output.startswith(("sandbox-exec: sandbox_apply:", "bwrap:")):
            event["content"] += f" Command could not complete (exit {code})."
        else:
            event["exit_code"] = code
            event["content"] += f" Exit {code}."
            if code == 0 and not result["truncated"] and not acp_workspace.SECRET.search(output):
                if values := experiment_workspace.metrics(output.encode()):
                    event["metrics"] = values
        events.append(event)
    return results, events


async def record(records, baseline, final, work, emit):
    if not records:
        return
    # A command may import any file in the snapshot. Recheck the entire
    # original source before a human adopts one of its measured changes.
    await emit({"type":"experiment_inputs", "inputs":{"all_files":True, "entries":sorted(baseline),
                "executables":sorted(p for p, item in baseline.items() if item.get("executable")),
                "hashes":{p: item["sha256"] for p, item in baseline.items()}, "focus":None}})
    final_revision = revision(final)
    excluded = await asyncio.to_thread(unconfirmed_removals, work, baseline, final)
    for measured_revision, events in records.values():
        for event in events:
            if event["phase"] == "candidate" and (excluded or measured_revision != final_revision):
                event = {key: value for key, value in event.items() if key not in {"exit_code", "metrics"}}
                event["content"] += " The working copy changed after this comparison. The final revision was unmeasured."
            await emit(event)
