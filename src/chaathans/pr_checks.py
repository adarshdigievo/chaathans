"""Stage pinned pull request source and execute owner-configured container checks on request."""

import asyncio
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import uuid

from . import acp_workspace, artifacts, browser_evidence, github_drafts, github_inbox, pr_review_source
from .github_roles import current_assignment
from .github_source import REPOSITORY, SourceError

MIB = 1 << 20


class RunnerUnavailable(SourceError):
    """The selected local execution service can be retried later."""


async def bounded(argv, *, cwd, env, seconds, stdout_cap, stderr_cap=32768, stdin=asyncio.subprocess.DEVNULL):
    if not argv[0]:
        raise SourceError("The required local executable is unavailable.")
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def read(stream, cap):
        chunks = bytearray()
        while chunk := await stream.read(65536):
            chunks.extend(chunk)
            if len(chunks) > cap:
                raise SourceError("The command exceeded the recorded output limit.")
        return bytes(chunks)

    tasks = [
        asyncio.create_task(coro)
        for coro in (
            read(process.stdout, stdout_cap),
            read(process.stderr, stderr_cap),
            process.wait(),
        )
    ]
    try:
        async with asyncio.timeout(seconds):
            stdout, stderr, code = await asyncio.gather(*tasks)
            return code, stdout, stderr
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await process.communicate()


def source_record(raw):
    try:
        text = raw.decode("utf8")
    except UnicodeError:
        return None
    if "\0" in text:
        return None
    return {"text": text, "sha256": hashlib.sha256(raw).hexdigest()}


def archive_blobs(data, revision, accept_path, max_size, budget, limit):
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
        plain = archive.read(32 * MIB + 1)
    if len(plain) > 32 * MIB:
        raise SourceError("The expanded PR archive exceeds 32 MiB.")
    files = {}
    omitted = size = 0
    prefix = None
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:") as archive:
        for index, member in enumerate(archive):
            if index >= 5000:
                raise SourceError("The PR archive exceeds 5,000 entries.")
            top, _, name = member.name.partition("/")
            if prefix is None:
                prefix = top
                suffix = top.rsplit("-", 1)[-1]
                if not re.fullmatch(
                    "[0-9a-f]{7,40}", suffix
                ) or not revision.startswith(suffix):
                    raise SourceError(
                        "The GitHub archive did not identify the requested revision."
                    )
            if top != prefix:
                raise SourceError("The PR archive contains inconsistent roots.")
            if member.isdir():
                continue
            if (
                not member.isfile()
                or not accept_path(name)
                or member.size > max_size
            ):
                omitted += 1
                continue
            if name in files:
                raise SourceError("The PR archive contains duplicate paths.")
            with archive.extractfile(member) as stream:
                raw = stream.read()
            size += len(raw)
            if size > budget or len(files) >= limit:
                raise SourceError("The PR source exceeds the workspace snapshot limit.")
            files[name] = (raw, bool(member.mode & 0o111))
    if not files:
        raise SourceError("No eligible source files in this revision.")
    return files, omitted


async def github_archive(repo, revision, root):
    if not REPOSITORY.fullmatch(repo) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise SourceError("The GitHub source or commit is invalid.")
    code, archive, _ = await bounded(
        [
            github_inbox.gh_executable(),
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            f"/repos/{repo}/tarball/{revision}",
        ],
        env=github_inbox.gh_environment(),
        cwd=root,
        seconds=40,
        stdout_cap=8 * MIB,
    )
    if code:
        raise RunnerUnavailable("The verified GitHub archive is unavailable. Check access to this commit.")
    return archive


def docker_command():
    cli = shutil.which("docker")
    home = Path.home()
    if not cli:
        directories = [home / ".docker/bin", home / ".rd/bin", "/opt/homebrew/bin", "/usr/local/bin"]
        if sys.platform == "darwin":
            directories += ["/Applications/Docker.app/Contents/Resources/bin",
                            "/Applications/Rancher Desktop.app/Contents/Resources/resources/darwin/bin"]
        elif os.name == "nt" and (programs := os.environ.get("ProgramFiles")):
            directories += [Path(programs) / "Docker/Docker/resources/bin"]
        cli = shutil.which("docker", path=os.pathsep.join(map(str, directories)))
    if not cli:
        raise RunnerUnavailable(
            "The Docker CLI is unavailable. Install Docker Desktop or a compatible local Docker engine."
        )
    if os.name == "nt":
        return [cli, "--host", "npipe:////./pipe/docker_engine"]
    for socket in (
        Path("/var/run/docker.sock"),
        home / ".docker/run/docker.sock",
        home / ".rd/docker.sock",
        home / ".docker/desktop/docker.sock",
        home / ".colima/default/docker.sock",
        home / ".orbstack/run/docker.sock",
        Path("/run/user") / str(os.getuid()) / "docker.sock",
    ):
        if socket.is_socket():
            return [cli, "--host", "unix://" + str(socket)]
    raise RunnerUnavailable("The local Docker engine is unavailable.")


async def container_check(recipe, work):
    root = work.parent
    docker = docker_command()
    env = {k: os.environ[k] for k in ("SystemRoot", "PATH") if k in os.environ}
    env.update(HOME=str(root), DOCKER_CONFIG=str(root / "client"))
    image = recipe["image"]
    code, info, err = await bounded(
        [
            *docker,
            "image",
            "inspect",
            "--format",
            '{{.Os}} {{with index .Config "Volumes"}}{{len .}}{{else}}0{{end}} {{.Id}}',
            image,
        ],
        cwd=root,
        env=env,
        seconds=8,
        stdout_cap=512,
    )
    if code and any(msg in err.lower() for msg in (b"cannot connect", b"error during connect", b"failed to connect", b"connection refused", b"pipe/docker_engine")):
        raise RunnerUnavailable("The local Docker engine is unavailable.")
    if code or info.decode().strip() != f"linux 0 {image}":
        raise SourceError(
            "The approved image must be installed locally, use Linux and declare no volumes."
        )
    name = "chaathans-check-" + uuid.uuid4().hex
    args = [
        *docker,
        "run",
        "--rm",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--ipc=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--no-healthcheck",
        "--pids-limit=48",
        "--cpus=1",
        "--memory=384m",
        "--memory-swap=384m",
        "--log-driver=none",
        "--ulimit",
        "nofile=128:128",
        "--user",
        "65534:65534",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
        "--mount",
        f"type=bind,source={work},target=/workspace,readonly",
        "--workdir=/workspace",
        "--entrypoint=/usr/bin/timeout",
        image,
        "-k",
        "2",
        "45",
        "/usr/bin/env",
        "-i",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "HOME=/tmp",
        "TMPDIR=/tmp",
        *recipe["argv"],
    ]
    try:
        result = await bounded(
            args,
            cwd=root,
            env=env,
            seconds=52,
            stdout_cap=3 * MIB if recipe["output"] == "image" else 32768,
        )
        if result[0] == 125:
            raise SourceError("Docker could not start the approved command. " + redacted(result[2]))
        return result
    finally:
        with contextlib.suppress(OSError, TimeoutError, SourceError):
            await bounded(
                [*docker, "rm", "-f", name],
                cwd=root,
                env=env,
                seconds=5,
                stdout_cap=512,
            )


def redacted(value):
    return acp_workspace.SECRET.sub(
        "[redacted]", value.decode("utf8", "replace")
    ).strip()[:12000]


def checkout_matches(project, watch, repository):
    from .role_watches import github_remotes

    remotes = set(github_remotes(project).values())
    return repository.lower() in remotes or (
        watch.get("resolve_fork_parent") and watch.get("repository") == repository
        and watch.get("checkout_repository") in remotes
    )


def issue_source(project, watch, repository):
    """Expose only eligible, committed files from a checkout matched to this GitHub item."""
    from .project_inspect import _git

    if not checkout_matches(project, watch, repository):
        return {}, "No matching local Git checkout. The issue report is available for triage."
    root = Path(project["path"])
    try:
        raw_sha, _, _ = _git(root, "rev-parse", "--verify", "HEAD", limit=80)
        revision = raw_sha.decode("ascii").strip()
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", revision):
            raise ValueError
        tree, _, overflow = _git(root, "ls-tree", "-rz", revision)
        if overflow:
            raise ValueError
        tracked = {}
        for entry in tree.split(b"\0"):
            metadata, sep, path = entry.partition(b"\t")
            if sep and metadata.split()[:2] in ([b"100644", b"blob"], [b"100755", b"blob"]):
                tracked[os.fsdecode(path)] = metadata.split()[-1]
        source = {}
        for name, record in acp_workspace.snapshot(root, paths=tracked).items():
            oid = tracked[name]
            body = record["text"].encode("utf8")
            algo = hashlib.sha256 if len(oid) == 64 else hashlib.sha1
            if algo(f"blob {len(body)}\0".encode() + body).hexdigest().encode() == oid:
                source[name] = record
            elif os.name == "nt" and b"\r\n" in body:
                # A clean Windows checkout may use CRLF for an LF blob. Only
                # provide canonical bytes if the full committed object ID agrees.
                canonical = body.replace(b"\r\n", b"\n")
                if algo(f"blob {len(canonical)}\0".encode() + canonical).hexdigest().encode() == oid:
                    source[name] = pr_review_source.tree_record(name, canonical)
    except (OSError, ValueError, RuntimeError):
        return {}, "Could not verify committed source in the project's local checkout."
    return source, f"Included {len(source)} eligible, unchanged tracked files at local HEAD {revision}."


async def local_pr_blobs(project, repositories, revision, accept_path, max_size, budget, limit):
    """Read verified Git objects without using the working tree, replacements or lazy network fetches."""
    from .role_watches import github_remotes

    if not re.fullmatch("[0-9a-f]{40}", revision):
        return None
    remotes = await asyncio.to_thread(github_remotes, project)
    if repositories.isdisjoint(remotes.values()):
        return None
    git = [shutil.which("git"), "--no-replace-objects"]
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR") if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
               GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    command = {"cwd": project["path"], "env": env, "seconds": 8}
    try:
        code, tree, _ = await bounded([*git, "ls-tree", "-rlz", revision], **command, stdout_cap=2 * MIB)
        count = tree.count(b"\0")
        if code or count > 5000:
            return None
        entries = []
        for line in tree.split(b"\0"):
            if not line:
                continue
            metadata, path = line.split(b"\t", 1)
            mode, kind, oid, size = metadata.split()
            if mode not in (b"100644", b"100755") or kind != b"blob":
                continue
            name = os.fsdecode(path)
            size = int(size)
            if not accept_path(name) or size > min(max_size, budget):
                continue
            if len(entries) >= limit:
                break
            entries.append((name, mode, oid, size))
            budget -= size
        if not entries:
            return {}, count
        with tempfile.TemporaryFile() as ids:
            ids.writelines(oid + b"\n" for _, _, oid, _ in entries)
            ids.seek(0)
            cap = sum(size + 100 for _, _, _, size in entries)
            code, output, _ = await bounded([*git, "cat-file", "--batch"], **command, stdin=ids, stdout_cap=cap)
        if code:
            return None
        data = io.BytesIO(output)
        files = {}
        for name, mode, oid, size in entries:
            if data.readline().split() != [oid, b"blob", str(size).encode()]:
                return None
            raw = data.read(size)
            if len(raw) != size or data.read(1) != b"\n":
                return None
            if hashlib.sha1(f"blob {size}\0".encode() + raw).hexdigest().encode() != oid:
                return None
            files[name] = (raw, mode == b"100755")
        return files, count - len(files)
    except (OSError, SourceError, TimeoutError, ValueError):
        return None


test_source_path = pr_review_source.repository_path


def write_test_tree(blobs, destination):
    destination.mkdir(mode=0o700)
    for name, (raw, executable) in blobs.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(raw)
        target.chmod(0o555 if executable else 0o444)
    # Only the staged subtree is mounted; the enclosing temporary directory stays owner-private.
    for directory, _, _ in os.walk(destination):
        Path(directory).chmod(0o755)


async def stage_review_tree(project, repo, pull, revision, destination):
    """Stage an immutable, runner checkout separately from the agent's text workspace."""
    if (not re.fullmatch("[0-9a-f]{40}", revision) or not REPOSITORY.fullmatch(repo)
            or (pull.get("head") or {}).get("sha") != revision):
        raise SourceError("The test source does not match the reviewed commit.")
    repositories = {repo.casefold()}
    base = ((pull.get("base") or {}).get("repo") or {}).get("full_name")
    if base is not None and (not isinstance(base, str) or base.casefold() != repo.casefold()):
        raise SourceError("The test source does not belong to the reviewed repository.")
    if target := github_drafts.target(pull):
        repositories.add(target["repository"])
    result = await local_pr_blobs(project, repositories, revision, test_source_path, 8 * MIB, 32 * MIB, 5000)
    origin = "local Git objects"
    if result is None:
        if not base:
            raise SourceError("GitHub did not confirm the repository for the complete review checkout.")
        origin = "GitHub commit archive"
        archive = await github_archive(repo, revision, destination.parent)
        result = await asyncio.to_thread(archive_blobs, archive, revision, test_source_path, 8 * MIB, 32 * MIB, 5000)
    blobs, omitted = result
    if not blobs:
        raise SourceError("There are no eligible test inputs at the reviewed commit.")
    await asyncio.to_thread(write_test_tree, blobs, destination)
    scope = {"origin":origin, "files":len(blobs), "omitted":omitted}
    if os.name == "nt":
        # Windows chmod cannot retain the Git executable bit in the staged tree.
        scope["executables"] = {name for name, (_, executable) in blobs.items() if executable}
    return scope


async def prepare_owner_pr_feedback(store, run):
    """Keep a private follow-up on the revision the owner actually reviewed."""
    from . import orchestration
    from .github_roles import pull_material

    sensor = orchestration.source_record(store, run)
    proposal = store.get("approval", run["github_feedback_approval_id"])
    value = proposal["value"]
    repo, number, revision = sensor["repository"], sensor["subject_number"], sensor["revision"]
    if (repo.casefold() != value["repository"].casefold() or number != value["number"]
            or not revision or revision.casefold() != str(value.get("revision", "")).casefold()):
        raise SourceError("The feedback no longer matches the repository and commit in the original review.")
    if sensor.get("account"):
        actor, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        if str(actor.get("login") or "").casefold() != sensor["account"].casefold():
            raise SourceError("Restore the GitHub account used for this review, then retry the feedback.")
    row, _ = await asyncio.to_thread(github_inbox.gh_json, f"/repos/{repo}/pulls/{number}")
    url = f"https://github.com/{repo}/pull/{number}".casefold()
    if (not isinstance(row, dict) or row.get("number") != number or str(row.get("html_url") or "").casefold() != url
            or row.get("state") != "open" or (row.get("head") or {}).get("sha") != revision.lower()):
        raise SourceError("This pull request closed or its head changed. Review the current revision before requesting edits.")
    evidence = list(sensor.get("evidence", []))
    fixture = sensor.get("source_fixture")
    if not fixture:
        material, files, current = await asyncio.to_thread(pull_material, repo, number, row)
        if current != revision.lower():
            raise SourceError("GitHub could not confirm the reviewed revision while collecting its source.")
        fixture = artifacts.save(store.directory, json.dumps(files).encode())
        evidence.extend(material)
    target = github_drafts.target(row)
    access = await asyncio.to_thread(github_drafts.maintainer_edits, row, repo.casefold())
    test_scope = {}
    if watch_id := sensor.get("watch_id"):
        from . import pr_review
        watch = pr_review.active_maintainer_watch(store, {**run, "pr_test_watch_id": watch_id})
        if (watch
                and (watch.get("account") or "").casefold() == (sensor.get("account") or "").casefold()
                and ((watch.get("repository") or "").casefold() == repo.casefold()
                     or (watch.get("organization") or "").casefold() == repo.partition("/")[0].casefold())):
            test_scope = {"pr_test_watch_id": watch_id, "pr_review_revision": revision}
            if recipe := watch.get("project_check"):
                test_scope["pr_check_grant"] = {"watch_id": watch_id, "recipe": recipe, "revision": revision}
    with store.transaction():
        sensor = store.update("github_feedback_source", sensor["id"], source_fixture=fixture, evidence=evidence,
                     feedback_target=target)
        store.update("run", run["id"], github_maintainer_edits=access, **test_scope)
    if run.get("project_id"):
        await prepare_review_source(store, run, sensor, row, revision)


async def prepare_review_source(store, run, sensor, row, revision):
    """Provide the reviewer's project files without executing any submitted code."""
    if (sensor.get("verified_source_revision") == revision and sensor.get("source_fixture")
            and sensor.get("review_source_version") == 3 and sensor.get("review_source_complete")):
        return
    project = store.get("project", run["project_id"])
    with tempfile.TemporaryDirectory(prefix="chaathans-pr-review-") as temp:
        root = Path(temp).resolve()
        source = root / "source"
        original = sensor.get("source_fixture")
        captured = json.loads(artifacts.read(store.directory, original)) if original else {}
        try:
            scope = await stage_review_tree(project, sensor["repository"], row, revision, source)
        except (SourceError, OSError, TimeoutError, tarfile.TarError, EOFError, ValueError) as exc:
            detail = f"Could not stage test inputs for {revision}. {str(exc) or type(exc).__name__}. The original changed-file capture remains available."
            verified = pr_review_source.original_records(captured)
            if (len(verified) < len(captured) or not captured) and sensor.get("subject_number"):
                # A historic masked or empty receipt cannot supply original bytes.
                # Large repositories can exceed the archive limit even for a small relevant change.
                from .github_roles import pull_material
                _, verified, _ = await asyncio.to_thread(pull_material, sensor["repository"],
                                                         sensor["subject_number"], row, source_limit=64)
            fixture = artifacts.save(store.directory, json.dumps(verified).encode())
            add_review_coverage(store, run, sensor, detail + f" {len(verified)} verified files are readable.",
                                source_fixture=fixture, verified_source_revision=revision if verified and sensor.get("source_conflict_revision") != revision else None,
                                review_source_version=3, review_source_complete=False)
            return
        try:
            await asyncio.to_thread(verify_captured_files, source, captured, partial=bool(scope['omitted']))
        except SourceError as exc:
            add_review_coverage(store, run, sensor, str(exc), verified_source_revision=None, source_conflict_revision=revision,
                                review_source_complete=False, review_source_version=3)
            return
        coverage = next((e for e in sensor.get("evidence", []) if e.get("title") == "PR patch coverage"), {})
        changed = coverage.get("changed_paths")
        if changed is None:
            # Old receipts listed eligible changed files below the patch summary.
            changed = coverage.get("content", "").partition("\n")[2].split(", ")
        shared, notes = await asyncio.to_thread(
            pr_review_source.project, source, captured, set(filter(None, changed)),
            executables=scope.get("executables"),
        )
        fixture = artifacts.save(store.directory, json.dumps(shared).encode())
        detail = (f"Review workspace at {revision}: {len(shared)} readable files. "
                  f"Tests use the original {scope['files']} regular files from {scope['origin']} "
                  f"({scope['omitted']} entries excluded during staging). Read files by their repository paths. "
                  "Files contain the committed text. Report any gaps that affect a finding.")
        configuration = await asyncio.to_thread(review_configuration, source)
        add_review_coverage(store, run, sensor, "\n".join([detail, *notes]) + configuration,
                            source_fixture=fixture, verified_source_revision=revision, source_conflict_revision=None,
                            review_source_version=3, review_source_complete=not scope["omitted"])


def review_configuration(source):
    # Source projections omit some repository-defined build files. Show their actual
    # contents as untrusted evidence; the reviewer decides whether a command applies.
    top = sorted(path for path in source.iterdir()
                 if not path.is_symlink() and path.is_file() and test_source_path(path.name))
    lines = ["At the repository root: " + ", ".join(path.name for path in top)[:1000]] if top else []
    workflows = source / ".github" / "workflows"
    candidates = []
    if not workflows.parent.is_symlink() and not workflows.is_symlink() and workflows.is_dir():
        candidates.extend(path for path in sorted(workflows.iterdir()) if path.suffix.lower() in {".yaml", ".yml"})
    candidates.extend(path for path in top if path.suffix == "" and not path.name.startswith("."))
    remaining = 2400 - sum(map(len, lines))
    for path in candidates[:64]:
        name = path.relative_to(source).as_posix()
        if path.is_symlink() or not path.is_file() or not test_source_path(name):
            continue
        with path.open("rb") as stream:
            raw = stream.read(32768)
        record, _ = pr_review_source.record(name, raw)
        if not record:
            continue
        text = record["text"].strip()
        if text:
            excerpt = f"Repository excerpt ({name}):\n{text[:1200]}"[:remaining]
            lines.append(excerpt)
            remaining -= len(excerpt)
            if remaining < 100:
                break
    return "\n" + "\n".join(lines) if lines else ""


def read_pinned_file(sensor, arguments):
    from urllib.parse import quote

    repo, revision = sensor.get("repository"), sensor.get("revision")
    path, offset = arguments.get("path"), arguments.get("offset", 0)
    if (not REPOSITORY.fullmatch(repo or "") or not re.fullmatch(r"[a-f0-9]{40}", revision or "")
            or not pr_review_source.repository_path(path) or type(offset) != int or offset < 0):
        return {"error":"Choose a repository file from the current PR review."}
    try:
        item, _ = github_inbox.gh_json(f"/repos/{repo}/contents/{quote(path, safe='/')}?ref={revision}")
        if not isinstance(item, dict) or item.get("path") != path or item.get("type") != "file":
            return {"error":"The verified revision has no regular file at this path."}
        blob = item.get("sha")
        size = item.get("size")
        if not re.fullmatch(r"[a-f0-9]{40}", blob or "") or type(size) != int or not 0 <= size <= acp_workspace.MAX_FILE:
            return {"error":"The requested file exceeds the review file limit or lacks a Git object ID."}
        if item.get("encoding") != "base64":
            item, _ = github_inbox.gh_json(f"/repos/{repo}/git/blobs/{blob}")
        raw = base64.b64decode("".join(item["content"].split()), validate=True)
        if len(raw) != size or hashlib.sha1(f"blob {size}\0".encode() + raw).hexdigest() != blob:
            return {"error":"The retrieved file disagrees with the pinned Git object."}
        record = pr_review_source.tree_record(path, raw)
        key = "text" if "text" in record else "base64"
        page = record[key][offset:offset + 16000]
        return {"path":path, "revision":revision, "blob":blob, key:page,
                "next":offset + len(page) if offset + len(page) < len(record[key]) else None}
    except (SourceError, OSError, ValueError, KeyError, TypeError) as exc:
        return {"error":f"Could not read this path at {revision[:12]}: {exc}"}


def verify_captured_files(source, captured, *, partial=False):
    for name, recorded in captured.items():
        if not pr_review_source.source_path(name):
            raise SourceError("A saved changed-file entry has an invalid path.")
        path = source / name
        # A bounded archive can omit a file already read from this exact commit.
        # Keep its independent capture, but always compare two sources when both exist.
        if partial and not path.exists() and not path.is_symlink():
            continue
        if not path.is_file() or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != recorded["sha256"]:
            raise SourceError("The staged commit did not match the verified changed-file capture.")


def add_review_coverage(store, run, sensor, detail, **updates):
    title = "Project test workspace"
    collection = "github_feedback_source" if run.get("github_feedback_approval_id") else "run"
    with store.transaction():
        current = store.get(collection, sensor["id"])
        evidence = [entry for entry in current.get("evidence", []) if entry.get("title") != title]
        return store.update(collection, sensor["id"], evidence=[{"kind": "coverage", "title":title, "content":detail}, *evidence], **updates)


async def prepare(store, run):
    if run.get("github_feedback_approval_id"):
        from . import github_feedback, orchestration

        if orchestration.source_record(store, run).get("remote_kind") == "pr":
            await prepare_owner_pr_feedback(store, run)
        else:
            await github_feedback.prepare_issue_feedback(store, run)
        return
    sensor = store.get("run", run["source_run_id"])
    if not (number := sensor.get("subject_number")):
        return
    watch = store.get("watch", run["watch_id"])
    repo, revision = sensor["repository"], sensor["revision"]
    assigned = watch.get("inbox_mode") == "assigned"
    issue = run.get("github_work") == "issue_fix" and sensor.get("remote_kind") == "issue"
    feedback = run.get("github_work") == "feedback_fix" and sensor.get("remote_kind") == "pr"
    pull = watch.get("inbox_mode") == "maintainer" and sensor.get("remote_kind") == "pr"
    if not (assigned or pull or issue or feedback):
        return
    account, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
    login = str(account.get("login") or "")
    if not login or login.casefold() != str(watch.get("account")).casefold():
        raise SourceError("The watch's signed-in GitHub account has changed.")
    kind = "issues" if assigned or issue else "pulls"
    row, _ = await asyncio.to_thread(
        github_inbox.gh_json, f"/repos/{repo}/{kind}/{number}"
    )
    expected_url = (
        f"https://github.com/{repo}/{'issues' if assigned or issue else 'pull'}/{number}"
    )
    if (
        row.get("number") != number
        or str(row.get("html_url") or "").casefold() != expected_url
        or row.get("state") == "closed"
    ):
        raise SourceError(
            "The issue or pull request is no longer open at the recorded scope."
        )
    if assigned:
        event = await asyncio.to_thread(current_assignment, row, login, repo, number)
        if not event or event["id"] != sensor.get("assignment_event"):
            raise SourceError(
                "The issue was closed, unassigned or reassigned since collection."
            )
        if not issue:
            return
    if issue:
        if not sensor.get("source_fixture"):
            project = store.get("project", run["project_id"])
            files, detail = await asyncio.to_thread(issue_source, project, watch, repo)
            evidence = [*sensor.get("evidence", []), {"kind": "coverage", "title": "Local issue source", "content": detail}]
            store.update("run", sensor["id"], source_fixture=artifacts.save(store.directory, json.dumps(files).encode()),
                         evidence=evidence)
        return
    if feedback and watch.get("inbox_mode") == "contributor" and str((row.get("user") or {}).get("login", "")).casefold() != login.casefold():
        raise SourceError("This pull request no longer belongs to the signed-in contributor.")
    head = (row.get("head") or {}).get("sha")
    if head != revision and not feedback:
        raise SourceError("A newer PR head superseded this revision before dispatch.")
    if feedback and (head != revision or sensor.get("feedback_context_revision") != head):
        from .github_roles import feedback_context, pull_material

        discussion = [e for e in sensor["evidence"] if e.get("kind") in {"source", "request", "feedback", "comment"}]
        context, focus = [], []
        if type(row.get("commits")) is int:
            context, focus = await asyncio.to_thread(feedback_context, repo, number, row,
                                                     [e for e in discussion if e.get("kind") == "feedback"])
        material, source, current = await asyncio.to_thread(pull_material, repo, number, row, focus=focus, source_limit=64)
        if not current:
            raise SourceError("GitHub could not identify the current head for this review.")
        if current != revision:
            discussion.append({"kind": "coverage", "title": "PR updated since collection",
                               "content": f"Feedback arrived at {revision}. Validate it against the current head {current}."})
        # A status poll can finish while we fetch the new head. Retire the old
        # reason only if that poll verified exactly the revision we just read.
        latest = store.get("run", sensor["id"])
        if (latest.get("revision") != revision or latest.get("github_resolved")
                or (latest.get("github_outdated_reason") and latest.get("github_replacement_revision") != current.lower())):
            raise SourceError("The pull request changed during feedback preparation. Check its current status.")
        sensor = store.update("run", sensor["id"], revision=current, check_report=False,
                              github_outdated_reason=None, github_replacement_revision=None,
                              observed_revision=sensor.get("observed_revision") or revision,
                              source_fixture=artifacts.save(store.directory, json.dumps(source).encode()),
                              verified_source_revision=current if source else None,
                              review_source_version=None, feedback_context_revision=current,
                              evidence=[*discussion, *context, *material])
        revision = current
    if feedback:
        sensor = store.update("run", sensor["id"], feedback_target=github_drafts.target(row))
    if run.get("project_id") and feedback:
        await prepare_review_source(store, run, sensor, row, revision)
    if not pull or run.get("github_work") not in {"pr_review", "feedback_fix"}:
        return
    from . import orchestration, pr_ci

    # Save the identity and revision independently of all contributor-authored text.
    base = (row.get("base") or {}).get("repo") or {}
    target = github_drafts.target(row) if row.get("state") == "open" and str(base.get("full_name")).casefold() == repo.casefold() else None
    project = store.get("project", run["project_id"])
    grant = next((w for w in store.items("watch", project_id=project["id"])
                  if w.get("repository") == repo and w.get("inbox_mode") == "maintainer"
                  and str(w.get("account")).casefold() == login.casefold() and w.get("project_check")
                  and orchestration.watch_enabled(w, project, store.setting("preferences", {}))), None)
    if feedback and not grant:
        return
    configured = {"watch_id": grant["id"], "recipe": grant["project_check"], "revision": revision} if grant else None
    store.update("run", run["id"], verified_pr_target=target, pr_review_revision=revision, pr_check_grant=configured, touch=False)
    if not feedback:
        await prepare_review_source(store, run, sensor, row, revision)
        ci = await pr_ci.collect(repo, revision, login)
        with store.transaction():
            pr_ci.record(store, run, sensor, ci, login)
    return row


async def configured_check(store, sensor, recipe, source):
    """Run the stored exact-repository recipe. Agent input cannot replace its image or argv."""
    revision = sensor["revision"]
    code, out, err = await container_check(recipe, source)
    image_output = recipe["output"] == "image"
    message = redacted(err) if image_output else redacted(out + b"\n" + err)
    outcome = "passed" if code == 0 else "failed"
    if image_output and code == 0:
        if mime := browser_evidence.image_type(out):
            with store.transaction():
                image = browser_evidence.store_image(store, sensor["id"], {
                    "mime": mime, "data": base64.b64encode(out).decode(), "title": "Approved PR preview",
                })
                if image:
                    evidence = store.get("run", sensor["id"]).get("evidence", [])
                    store.update("run", sensor["id"], evidence=[*evidence, {**image, "content": f"Output of the approved preview command at {revision}."}])
        else:
            outcome, message = "failed", "The command did not produce a supported preview image."
    return {"outcome": outcome, "title": "Approved PR check",
            "content": f"{recipe['image']}\n{json.dumps(recipe['argv'])}\n{outcome.capitalize()} · exit {code}\n{message}"}


async def before_dispatch(store, run, stop):
    check = asyncio.create_task(prepare(store, run))
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait((check, stopped), return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            raise asyncio.CancelledError
        return await check
    finally:
        check.cancel()
        stopped.cancel()
        await asyncio.gather(check, stopped, return_exceptions=True)
