"""Private maintainer worktrees and offline comparisons of repository tests."""

import asyncio
import json
import math
import os
from pathlib import Path
import shutil
import re
import subprocess
import sys
import tempfile

from . import acp_toolchains, acp_workspace
from .github_source import SourceError
from .pr_checks import bounded


def maintained_snapshot(project, *, include=(), include_untracked=False):
    """Read working files from Git's index, optionally including new, nonignored source."""
    from .project_inspect import _git, checkout_root

    root = Path(project).resolve(strict=True)
    checkout = next((p for p in (root, *root.parents) if os.path.lexists(p / ".git")), None)
    if checkout is None:
        return acp_workspace.snapshot(root)
    relative = root.relative_to(checkout)
    try:
        options = ("--others", "--exclude-standard") if include_untracked else ()
        paths, _, _ = _git(checkout_root(checkout), "ls-files", "--cached", *options, "-z", "--", relative.as_posix())
    except ValueError as exc:
        if include_untracked:
            # An interactive project can still be opened as a plain folder without a usable Git index.
            return acp_workspace.snapshot(root)
        raise RuntimeError("Could not inspect the maintained project files.") from exc
    # Only complete NUL-delimited records participate when the index exceeds the inspection budget.
    prefix = "" if root == checkout else relative.as_posix() + "/"
    names = (os.fsdecode(raw) for raw in paths.split(b"\0")[:-1])
    selected = {name[len(prefix):] for name in names if name.startswith(prefix)}
    return acp_workspace.snapshot(root, paths=selected.union(include))

# One process runs the native test runner. Test files and their dependencies
# are read-only. Never execute a project shell script or install dependencies.
MAC_POLICY = """(version 1)(deny default)
(import "dyld-support.sb")
(allow process-exec (literal (param "BINARY")))
(allow file-map-executable (literal (param "BINARY")) (subpath "/usr/lib") (subpath "/System/Library"))
(allow file-read* (literal (param "BINARY")) (subpath (param "SOURCE"))
    (subpath "/System/Library") (subpath "/usr/lib") (literal "/dev/null")
    (literal "/dev/urandom") (literal "/dev/random"))
(allow sysctl-read)
"""


def init_worktree(directory, *, isolated_commands=False):
    """Index the filtered baseline in an independent Git repository with no remotes or commits."""
    git = shutil.which("git.exe") if os.name == "nt" else shutil.which("git", path=os.defpath)
    if not git:
        return False
    env = {"PATH": os.defpath, "HOME": str(directory), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    if os.name == "nt":
        windows = os.environ.get("SystemRoot", r"C:\Windows")
        env.update(SystemRoot=windows, PATH=os.pathsep.join([str(Path(git).parent), str(Path(windows) / "System32")]))
    # The sandbox can see only this source tree. Older file-only agents instead
    # get a separate gitdir to keep Git objects out of their recursive searches.
    metadata = directory / ".git" if isolated_commands else Path(tempfile.mkdtemp(prefix="experiment-git-", dir=directory.parent))
    init = ["init", "-q", "--template="]
    if not isolated_commands:
        init.append("--separate-git-dir=" + str(metadata))
    try:
        for args in ([*init, "."], ["add", "-f", "--", "."]):
            subprocess.run([git, *args], cwd=directory, env=env, check=True, timeout=30,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(metadata, ignore_errors=True)
        if not isolated_commands:
            (directory / ".git").unlink(missing_ok=True)
        return False
    return True


def system_path(path):
    # macOS exposes these same system directories under two absolute spellings.
    # Keep every component below the system alias lexical so link/traversal checks still see it.
    path = Path(path)
    if sys.platform == "darwin" and path.is_absolute() and path.parts[1:2] in (("tmp",), ("var",), ("etc",)):
        alias = Path("/") / path.parts[1]
        target = Path("/private") / path.parts[1]
        if alias.resolve(strict=True) == target:
            return target.joinpath(*path.parts[2:])
    return path


def private_workspace(work, directory, project):
    """Only the host's own independent workspace can authorize unattended file tools."""
    try:
        work, directory, project = map(system_path, (work, directory, project))
        return (work == directory / "workspace" and work.resolve(strict=True) == work and work.is_dir()
                and not work.is_relative_to(project) and not project.is_relative_to(work))
    except (OSError, ValueError, RuntimeError):
        return False


def allowed_edit(work, raw):
    """Approve only a native single-file edit inside the prepared experiment."""
    if not isinstance(raw, dict) or not isinstance(raw.get("file_path"), str):
        return False
    try:
        root = Path(work).resolve(strict=True)
        path = root / system_path(raw["file_path"])
        # Check the lexical and canonical names to reject symlinks and traversal.
        relative = path.relative_to(root).as_posix()
        return (acp_workspace.source_path(relative) and path.resolve() == path
                and (not path.exists() or path.is_file() and path.stat().st_nlink == 1))
    except (OSError, ValueError, RuntimeError):
        return False


def allowed_patch(work, call, prior_content, *, cached_locations=None):
    """A Codex file-change request lists every touched path, including the source of a move."""
    content = call.get("content", prior_content)
    locations = call.get("locations") if call.get("locations") is not None else cached_locations
    if not isinstance(content, list) or not content or not isinstance(locations, list) or not locations:
        return False
    paths = set()
    for diff in content:
        if not isinstance(diff, dict) or diff.get("type") != "diff":
            return False
        meta = diff.get("_meta", {})
        if not isinstance(meta, dict) or meta.get("kind") not in (None, "add", "update"):
            return False
        if not isinstance(diff.get("newText"), str) or not diff["newText"]:
            return False
        path = diff.get("path")
        if not allowed_edit(work, {"file_path": path}):
            return False
        paths.add(system_path(work) / system_path(path))
    # Older adapters can omit the diff for an unreadable or oversized change.
    # An incomplete preview cannot authorize the batch, even if some files are in scope.
    if any(not isinstance(loc, dict) or not isinstance(loc.get("path"), str) for loc in locations):
        return False
    # Inherited paths must match the patch one-to-one, even after normalizing aliases.
    if cached_locations is not None and not len(paths) == len(content) == len(locations):
        return False
    return paths == {system_path(work) / system_path(loc["path"]) for loc in locations}


def allowed_claude_tool(work, kind, name, raw, locations):
    if kind in ("read", "search"):
        return allowed_read(work, name, raw)
    if kind != "edit" or name not in ("Write", "Edit") or not isinstance(raw, dict):
        return False
    fields = {"file_path", "content"} if name == "Write" else {"file_path", "old_string", "new_string", "replace_all"}
    if raw.keys() - fields or not allowed_edit(work, raw):
        return False
    root = system_path(work)
    target = root / system_path(raw["file_path"])
    return isinstance(locations, list) and all(
        isinstance(loc, dict) and isinstance(loc.get("path"), str) and root / system_path(loc["path"]) == target
        for loc in locations
    )


def allowed_read(work, name, raw, *, verified_pr=False):
    if not isinstance(raw, dict):
        return False
    if name == "Read" and not verified_pr:
        return allowed_edit(work, raw)
    if name not in ("Read", "Grep", "Glob"):
        return False
    pattern = raw.get("pattern") if name == "Glob" else raw.get("glob")
    if pattern is not None and (not isinstance(pattern, str) or os.path.isabs(pattern)
                                or ".." in Path(pattern).parts or "\\" in pattern):
        return False
    target = raw.get("file_path") if name == "Read" else raw.get("path", ".")
    if not isinstance(target, str):
        return False
    try:
        root = Path(work).resolve(strict=True)
        path = root / system_path(target)
        rel = path.relative_to(root)
        if path.resolve(strict=True) != path:
            return False
        if verified_pr:
            from .pr_review_source import source_path
            if path.is_file():
                return source_path(rel.as_posix()) and path.stat().st_nlink == 1
            return name != "Read" and path.is_dir() and source_path((rel / "file.py").as_posix())
        if not all(map(acp_workspace.project_entry, rel.parts)):
            return False
        return path.is_dir() or allowed_edit(work, {"file_path": str(path)})
    except (OSError, ValueError, RuntimeError):
        return False


def metrics(output):
    """Read a JSON measurement record or a single labelled accuracy count."""
    measurements = {}
    scores = []
    for line in output.splitlines():
        if len(line) > 2048:
            continue
        if not line.lstrip().startswith(b"{"):
            match = re.fullmatch(
                rb"(correct|passed|score|accuracy|tests passed|cases passed):\s*(\d{1,12})\s*/\s*(\d{1,12})",
                line.strip(), re.IGNORECASE,
            )
            if match:
                correct, total = int(match[2]), int(match[3])
                if total and correct <= total:
                    # A different sample size produces a different key and cannot be mistaken for an improvement.
                    scores.append((f"{match[1].decode().capitalize()} (out of {total})", correct))
            continue
        try:
            values = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(values, dict):
            continue
        record = {}
        for name, value in values.items():
            if (re.fullmatch(r"[A-Za-z][a-zA-Z0-9_. -]{0,47}", name)
                    and type(value) in (int, float) and abs(value) <= 1e100 and math.isfinite(value)):
                record[name] = value
                if len(record) == 8:
                    break
        if record:
            if measurements:
                return {}  # Several metric records have no unambiguous final value.
            measurements = record
    return measurements or (dict(scores) if len(scores) == 1 else {})


def standard_entrypoints(files):
    """Find explicit offline eval and benchmark programs, in stable preference order."""
    entries = {}
    extensions = ("py", "mjs", "cjs", "js")
    for family, directory, stems in (("eval", "evals", ("eval", "evals/run", "scripts/eval")),
                                     ("bench", "benchmarks", ("benchmark", "benchmarks/run", "scripts/benchmark"))):
        matches = [f"{stem}.{ext}" for stem in stems for ext in extensions if f"{stem}.{ext}" in files]
        for name in sorted(files):
            path = Path(name)
            if path.suffix[1:] not in extensions:
                continue
            named = path.stem.startswith((family + "_", family + "-")) and (
                len(path.parts) == 1 or path.parts[:-1] in {(directory,), ("scripts",)})
            nested = len(path.parts) == 3 and path.parts[0] == directory and path.stem == "run"
            if named or nested:
                matches.append(name)
        if matches:
            entries[family] = matches
    return entries


def suites(files, focus=None):
    nodes = sorted(path for path, item in files.items()
                   if path.endswith((".test.js", ".test.cjs", ".test.mjs", ".spec.js", ".spec.cjs", ".spec.mjs"))
                   and "node:test" in item["text"])
    python = sorted(path for path, item in files.items()
                    if Path(path).name.startswith("test") and path.endswith(".py")
                    and "unittest" in item["text"])
    checks = {label: entries for label, entries in (("node --test", nodes), ("python -m unittest", python)) if entries}
    groups = standard_entrypoints(files)
    if focus and focus != "project":
        for label, paths in checks.items():
            if focus in paths:
                return {label: [focus]}
        if any(focus in options for options in groups.values()):
            runner = "python" if focus.endswith(".py") else "node"
            return {f"{runner} {focus}": [focus]}
        # An old scheduled check may be missing or require a different runner.
        # Never report an unrelated suite's result as evidence for that target.
        return {}
    # A repository can supply a small offline evaluation alongside its tests.
    # Keep the chosen baseline entry point pinned for the candidate comparison.
    for options in groups.values():
        path = options[0]
        runner = "python" if path.endswith(".py") else "node"
        checks[f"{runner} {path}"] = [path]
    return checks


def suite_inputs(files, entries):
    """Keep test cases and conventional fixture directories fixed for a comparison."""
    fixture_dirs = ("fixtures", "__fixtures__", "testdata")
    roots = set(fixture_dirs)
    for entry in entries:
        directory = Path(entry).parent
        roots.update((directory / name).as_posix() for name in fixture_dirs)
        suite_root = next((p for p in (directory, *directory.parents)
                           if p.name in {"test", "tests", "evals", "benchmarks"}), None)
        if suite_root:
            roots.add((directory if suite_root.name in {"evals", "benchmarks"} else suite_root).as_posix())
            roots.update((suite_root / name).as_posix() for name in fixture_dirs)
    prefixes = tuple(root + "/" for root in roots)
    selected = set(entries)
    return {p: item for p, item in files.items() if p in selected or p.startswith(prefixes)}


def evaluation_inputs(baseline, *, candidate=None, focus=None, pinned=()):
    """Identify the checkout inputs used by the measured suites without storing their contents."""
    entries = set(pinned)
    for source in (baseline,) if candidate is None else (baseline, candidate):
        for paths in suites(source, focus).values():
            entries.update(paths)
    inputs = suite_inputs(baseline, entries) if entries else {}
    return {"entries": sorted(entries), "focus": focus, "hashes": {p: item["sha256"] for p, item in inputs.items()}}


# Load each test as a named unittest module; a file path need not be a package.
# The trusted stdlib is imported before exposing the project for test imports.
PYTHON_SUITE = """import importlib.util, pathlib, sys, unittest
root = pathlib.Path.cwd()
sys.path.insert(0, str(root))
suite = unittest.TestSuite()
for index, filename in enumerate(sys.argv[1:]):
    path = root / filename
    name = '.'.join(path.relative_to(root).with_suffix('').parts)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
if suite.countTestCases() == 0:
    raise SystemExit("No unittest cases discovered")
raise SystemExit(not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful())
"""


def command(label, entries, source, node):
    paths = ["./" + entry for entry in entries]
    if label.startswith("node "):
        binary = acp_toolchains.executable_file(Path(node)) if node else None
        options = ["--experimental-test-isolation=none", "--test"] if label == "node --test" else []
        args = ["--no-addons", "--max-old-space-size=192", *options, *paths]
        libs = []
    else:
        binary = None
        libs = []
        for entry in (sys.executable, shutil.which("python3"), "/usr/bin/python3"):
            if not entry:
                continue
            candidate = acp_toolchains.executable_file(Path(entry))
            if not candidate or not candidate.name.startswith("python3"):
                continue
            if sys.platform == "darwin":
                installation = acp_toolchains.python_installation(candidate, Path.home())
                if not installation:
                    continue
                libs = list(installation[0] - {candidate})
                prefix = candidate.parent.parent
                if prefix.parent == Path("/Library/Frameworks/Python.framework/Versions"):
                    # The python.org bin launcher spawns this executable. Run it directly
                    # so the offline check can keep its single-executable policy.
                    runner = prefix / "Resources/Python.app/Contents/MacOS/Python"
                    if acp_toolchains.executable_file(runner) != runner:
                        continue
                    candidate = runner
            elif not candidate.is_relative_to("/usr/bin"):
                continue
            binary = candidate
            break
        if label == "python -m unittest":
            script = PYTHON_SUITE
        else:
            script = ("import os, runpy, sys; p=sys.argv.pop(1); sys.argv[0]=p; "
                      "sys.path[:0]=[os.path.dirname(os.path.abspath(p)), os.getcwd()]; runpy.run_path(p, run_name='__main__')")
        args = ["-I", "-B", "-S", "-c", script, *paths]
    if not binary or binary.is_relative_to(source):
        raise SourceError("The local test interpreter is unavailable.")
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        policy = MAC_POLICY
        params = ["-D", "SOURCE=" + str(source), "-D", "BINARY=" + str(binary)]
        # Node canonicalizes each parent when resolving a test file. Grant its
        # directory metadata without exposing sibling files or directory listings.
        for index, parent in enumerate(source.parents):
            key = f"PARENT{index}"
            params += ["-D", key + "=" + str(parent)]
            policy += f'(allow file-read-metadata (literal (param "{key}")))\n'
        for index, lib in enumerate(libs):
            key = f"LIB{index}"
            params += ["-D", key + "=" + str(lib)]
            rule = "subpath" if lib.is_dir() else "literal"
            policy += f'(allow file-read* file-map-executable ({rule} (param "{key}")))\n'
            if lib.is_dir():
                policy += f'(deny file-read* file-map-executable (subpath (param "{key}_SITE")))\n'
                params += ["-D", key + "_SITE=" + str(lib / "site-packages")]
        return ["/usr/bin/sandbox-exec", *params, "-p", policy, str(binary), *args]
    if sys.platform.startswith("linux") and Path("/usr/bin/bwrap").is_file():
        box = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
               "--ro-bind", str(source), "/source", "--dir", "/bin", "--ro-bind", str(binary), "/bin/runner",
               "--proc", "/proc", "--dev", "/dev", "--chdir", "/source"]
        for lib in ("/usr/lib", "/usr/lib64", "/lib", "/lib64", "/etc/ld.so.cache"):
            if Path(lib).exists():
                box += ["--ro-bind", lib, lib]
        return [*box, "/bin/runner", *args]
    raise SourceError("No supported local test sandbox is available.")


async def evaluate(files, baseline, phase, directory, emit, *, node, focus=None):
    name = phase.capitalize()
    original = suites(baseline, focus)
    summaries = []
    def with_fixed_inputs(source, entries, fixed):
        previous = suite_inputs(source, entries)
        return {**{p: item for p, item in source.items() if p not in previous}, **fixed}

    checks, replays, revisions = [], [], []
    oversized = set()
    for label, entries in original.items():
        fixed = suite_inputs(baseline, entries)
        material = baseline if phase == "baseline" else with_fixed_inputs(files, entries, fixed)
        checks.append((phase, label, entries, "", material))
    if phase == "candidate":
        for label, entries in suites(files, focus).items():
            if len(entries) > 128:
                oversized.add(label)
            new = [p for p in entries if p not in baseline]
            existing = [p for p in entries if p in baseline]
            if new:
                # The check did not exist before the agent worked. Put its exact
                # tests and fixtures on the original source, then run them again
                # against the candidate. Keep all production files on their side.
                fixed = suite_inputs(files, new)
                original_source = with_fixed_inputs(baseline, new, fixed)
                replays.append(("baseline", label, new, " (new check)", original_source))
                checks.append(("candidate", label, new, " (new check)", files))
            if existing:
                # Changed test bodies or fixtures can only add a separate result.
                # Adding a new test alone already has its own paired comparison.
                previous = suite_inputs(baseline, existing)
                proposed = suite_inputs(files, existing)
                if previous != {p: item for p, item in proposed.items() if p not in new}:
                    revisions.append(("candidate", label, existing, " (proposed)", files))
    if not (checks or revisions):
        message = "No matching check was available for automatic replay in the private source snapshot."
        if focus and focus != "project":
            reason = ("is present but has no automatic replay runner" if focus in baseline
                      else "was absent from the original snapshot")
            message = (f"The selected check {focus} {reason}. Consult the project's instructions "
                       "for its verification command and record which checks you could run.")
        await emit({"type": "evidence", "kind": "check", "source": "experiment_eval", "phase": phase,
                    "title": name + " · No matching tests", "content": message})
        return message
    for measured_phase, label, entries, suffix, material in [*replays, *checks, *revisions]:
        suite_name = label + suffix
        heading = "Baseline replay" if phase == "candidate" and measured_phase == "baseline" else measured_phase.capitalize()
        event = {"type": "evidence", "kind": "check", "source": "experiment_eval",
                 "phase": measured_phase, "suite": suite_name, "title": heading + " · " + suite_name}
        try:
            if len(entries) > 128 or (suffix and label in oversized):
                raise SourceError("This suite exceeds the local limit of 128 test entry points.")
            with tempfile.TemporaryDirectory(dir=directory) as temp:
                source = Path(temp).resolve()
                await asyncio.to_thread(acp_workspace.materialize, material, source)
                argv = command(label, entries, source, node)
                env = {"PATH": os.defpath, "HOME": "/nonexistent", "LANG": "C", "LC_ALL": "C"}
                # The shell applies limits before handing control to the sandbox. Paths and test
                # names are positional argv; no part of the project is interpreted by this shell.
                limited = ["/bin/sh", "-c", 'ulimit -t 20 && ulimit -f 2048 && exec "$@"', "limit", *argv]
                code, out, err = await bounded(limited, cwd=source, env=env, seconds=25, stdout_cap=32000)
                output = acp_workspace.SECRET.sub("[redacted]", (out + b"\n" + err).decode("utf8", "replace")).strip()
                output = output.replace(str(source) + os.sep, "")
                if not out and code and any(x in output for x in ("sandbox_apply:", "bwrap:", "sandbox-exec:")):
                    raise SourceError("The operating system could not start the isolated test runner.")
                event.update(exit_code=code, content=f"Exit code {code}.\n{output[:12000]}")
                if code == 0 and label not in ("node --test", "python -m unittest") and (values := metrics(out)):
                    event["metrics"] = values
        except (SourceError, OSError, TimeoutError) as exc:
            event["content"] = "Check incomplete. " + (str(exc) or type(exc).__name__)
        await emit(event)
        summaries.append(event["title"] + "\n" + event["content"])
    return "\n".join(summaries)
