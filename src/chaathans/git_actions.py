"""Review exact Git changes and perform only the action recorded in an approval."""

import asyncio
import contextlib
import difflib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .acp_workspace import MAX_FILE, SECRET, source_path
from .memory import scoped_memories
from .project_inspect import open_project_file
from .store import Problem, now

RUNNING = set()
LIMIT = 250_000
TRAILER = re.compile(
    r"(?im)^\s*Co-authored-by:\s*([^<>\r\n]+?)\s*<([^\s<>@]+@[^\s<>@]+)>\s*$"
)


class Stale(Problem):
    def __init__(self):
        super().__init__(
            409,
            "The working tree, index, branch or destination changed. Request a fresh Git preview.",
        )


def git(root, *args, data=None, env=None, optional=False, timeout=12):
    git_env = {
        k: os.environ[k]
        for k in ("HOME", "LANG", "TMPDIR", "USER", "SystemRoot")
        if k in os.environ
    }
    executable = "git"
    search_path = "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"
    if os.name == "nt":
        executable = shutil.which("git.exe")
        if not executable:
            raise Problem(409, "Install Git for Windows to use this action.")
        locations = [str(Path(executable).parent)]
        if windows := os.environ.get("SystemRoot"):
            locations.append(str(Path(windows) / "System32"))
        search_path = os.pathsep.join(locations)
    git_env.update(
        PATH=search_path,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_LITERAL_PATHSPECS="1",
        **(env or {}),
    )
    cmd = [
        executable,
        "--no-pager",
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.untrackedCache=false",
        "-c",
        "core.splitIndex=false",
        "-c",
        "gc.auto=0",
        "-c",
        "core.attributesFile=" + os.devnull,
        "-c",
        "diff.algorithm=myers",
        # A linked checkout can push nested .gitattributes beyond MAX_PATH.
        # Git must read the same attributes for staging as for the Files diff.
        *(["-c", "core.longpaths=true"] if os.name == "nt" else []),
        "-C",
        str(root),
        *args,
    ]
    try:
        result = subprocess.run(
            cmd,
            input=data,
            stdin=subprocess.DEVNULL if data is None else None,
            capture_output=True,
            check=False,
            env=git_env,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise Problem(409, "Git could not confirm the operation.") from exc
    if result.returncode:
        if optional:
            return b""
        raise Problem(
            409,
            "Git declined the operation. Check the repository, branch and native Git sign-in.",
        )
    return result.stdout


def text(root, *args, **opts):
    return git(root, *args, **opts).decode("utf-8", "strict").strip()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def viewable(raw):
    if len(raw) > LIMIT or b"\0" in raw:
        raise Problem(
            422,
            "This change exceeds the text preview limit. Review it directly in Git.",
        )
    try:
        value = raw.decode("utf-8")
    except UnicodeError as exc:
        raise Problem(422, "Binary changes need review directly in Git.") from exc
    if (
        SECRET.search(value)
        or "GIT binary patch" in value
        or re.search(r"(?m)^Binary files .+ differ$", value)
    ):
        raise Problem(
            422,
            "This change contains binary or credential-like data. Review it directly in Git.",
        )
    return value


def worktree(path):
    root = Path(path).resolve(strict=True)
    if Path(text(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise Problem(422, "Open the Git working tree root for this action.")
    return root


def local_refs(root):
    ref = text(root, "symbolic-ref", "--quiet", "HEAD", optional=True)
    if not ref.startswith("refs/heads/"):
        raise Problem(409, "Check out a local branch before requesting this action.")
    return ref, text(root, "rev-parse", "--verify", "HEAD", optional=True)


def stage_state(root, names, current):
    state, contents, diff = [], {}, []
    for path in names:
        if not isinstance(path, str) or not source_path(path):
            raise Problem(422, "Select ordinary project source paths.")
        target = root / path
        if target.resolve() != target or target.is_symlink():
            raise Problem(422, "Select regular files inside the working tree.")
        old = current.get(path)
        original = b""
        if old:
            if int(text(root, "cat-file", "-s", old[1])) > MAX_FILE:
                raise Problem(
                    422, "The staged version exceeds the source preview limit."
                )
            original = git(root, "cat-file", "blob", old[1])
        try:
            with open_project_file(root, path) as (stream, st):
                if st.st_size > MAX_FILE:
                    raise Problem(422, "A selected file exceeds the source preview limit.")
                new = stream.read(MAX_FILE + 1)
        except FileNotFoundError:
            if not old:
                raise Problem(
                    422, "A selected path exists in neither the index nor the checkout."
                )
            mode, oid, new = None, None, b""
        except (ValueError, OSError) as exc:
            raise Problem(422, "Select regular, single-link files inside the working tree.") from exc
        else:
            if len(new) > MAX_FILE:
                raise Problem(422, "A selected file exceeds the source preview limit.")
            if not old and git(root, "check-ignore", "-z", "--", path, optional=True):
                raise Problem(422, "The selected file is ignored by Git.")
            # Preserve the actual staged bytes. A repository filter may execute code
            # or transform the preview, so send such paths to the ordinary Git workflow.
            attrs = git(root, "check-attr", "-z", "filter", "--", path).split(b"\0")
            if attrs[2] not in (b"unspecified", b"unset"):
                raise Problem(
                    422,
                    "This path uses a Git filter driver. Stage it with the repository’s Git workflow.",
                )
            mode = "100755" if st.st_mode & 0o100 else "100644"
            if os.name == "nt":
                mode = "100755" if old and old[0] == "100755" else "100644"
            with tempfile.TemporaryDirectory() as objects:
                tmp_env = {"GIT_OBJECT_DIRECTORY": objects}
                oid = text(
                    root,
                    "hash-object",
                    "-w",
                    "--stdin",
                    "--path=" + path,
                    data=new,
                    env=tmp_env,
                )
                new = git(root, "cat-file", "blob", oid, env=tmp_env)
            contents[path] = new
        state.append(
            {
                "path": path,
                "old_mode": old[0] if old else None,
                "old_oid": old[1] if old else None,
                "mode": mode,
                "oid": oid,
            }
        )
        before, after = viewable(original), viewable(new)
        diff.extend(
            difflib.unified_diff(
                before.splitlines(True),
                after.splitlines(True),
                fromfile="a/" + path if old else "/dev/null",
                tofile="b/" + path if mode else "/dev/null",
            )
        )
    return state, contents, viewable("".join(diff).encode())


def index(root):
    raw = git(root, "ls-files", "--stage", "-z")
    result = {}
    for line in raw.rstrip(b"\0").split(b"\0") if raw else ():
        meta, name = line.split(b"\t", 1)
        mode, oid, stage = meta.decode().split()
        if stage != "0":
            raise Problem(
                409, "Resolve the conflicted index before proposing a Git change."
            )
        result[name.decode()] = (mode, oid)
    return digest(raw), result


def destination(root):
    urls = text(root, "remote", "get-url", "--push", "--all", "origin").splitlines()
    if len(urls) != 1:
        raise Problem(422, "Choose a repository with one origin push destination.")
    url = urls[0]
    parsed = urlsplit(url)
    safe = (
        parsed.scheme in ("https", "ssh")
        and parsed.hostname
        and not parsed.query
        and not parsed.fragment
        and not parsed.password
        and (not parsed.username or parsed.scheme == "ssh" and parsed.username == "git")
    )
    if not safe and not re.fullmatch(r"git@[a-zA-Z0-9.-]+:[a-zA-Z0-9_./-]+", url):
        raise Problem(
            422, "Use an HTTPS or Git SSH origin without embedded credentials."
        )
    return url


def config_identity(root):
    # Native Git resolves the current author's configured name/email. No helpers
    # or hooks participate in this read, and the final values appear in the preview.
    def setting(key):
        result = subprocess.run(
            ["git", "-C", str(root), "config", "--get", key],
            capture_output=True,
            check=False,
            timeout=5,
        )
        return result.stdout.decode().strip() if result.returncode == 0 else ""

    name, email = setting("user.name"), setting("user.email")
    if not name or not email or any(c in name + email for c in "\n\r<>"):
        raise Problem(
            422, "Configure your Git user.name and user.email for this repository."
        )
    return {"name": name, "email": email}


DIFF = [
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--full-index",
    "--submodule=short",
    "--no-renames",
]


def draft(path, args, trailers=()):
    root = worktree(path)
    ref, head = local_refs(root)
    action = args.get("action")
    value = {
        "action": action,
        "branch": ref.removeprefix("refs/heads/"),
        "revision": head or None,
        "scope": "project",
    }
    if action == "stage":
        paths = args.get("paths")
        if (
            not isinstance(paths, list)
            or not 1 <= len(paths) <= 32
            or not all(isinstance(p, str) for p in paths)
        ):
            raise Problem(422, "Select up to 32 source paths.")
        paths = sorted(set(paths))
        fingerprint, current = index(root)
        files, _, patch = stage_state(root, paths, current)
        if all(f["old_mode"] == f["mode"] and f["old_oid"] == f["oid"] for f in files):
            raise Problem(422, "The selected files already match the index.")
        value.update(paths=paths, files=files, index_sha256=fingerprint, diff=patch)
    elif action == "commit":
        message = args.get("message")
        if (
            not isinstance(message, str)
            or not 1 <= len(message.strip()) <= 12000
            or "\x00" in message
        ):
            raise Problem(422, "Supply the complete commit message.")
        message = message.strip()
        coauthors = [author for rule in trailers for author in TRAILER.findall(rule)]
        if coauthors:
            existing = text(root, "interpret-trailers", "--parse", "--no-divider", data=message.encode())
            known = {email.casefold() for _, email in TRAILER.findall(existing)}
            additions = []
            for name, email in coauthors:
                if email.casefold() not in known:
                    additions.append(f"Co-authored-by: {name.strip()} <{email}>")
                    known.add(email.casefold())
            if additions:
                message += ("\n" if existing else "\n\n") + "\n".join(additions)
        fingerprint, _ = index(root)
        patch = viewable(git(root, "diff", "--cached", *DIFF))
        if not patch:
            raise Problem(422, "Stage changes before proposing a commit.")
        gitdir = Path(text(root, "rev-parse", "--absolute-git-dir"))
        if any(
            (gitdir / marker).exists()
            for marker in (
                "MERGE_HEAD",
                "CHERRY_PICK_HEAD",
                "REVERT_HEAD",
                "rebase-merge",
                "rebase-apply",
                "sequencer",
                "BISECT_LOG",
            )
        ):
            raise Problem(
                409, "Finish the active Git operation before proposing a commit."
            )
        value.update(
            message=message,
            author=config_identity(root),
            index_sha256=fingerprint,
            diff=patch,
        )
    elif action == "push":
        branch = args.get("branch") or value["branch"]
        if (
            not head
            or not isinstance(branch, str)
            or branch.startswith("-")
            or len(branch) > 240
        ):
            raise Problem(422, "Choose a branch and an existing local commit.")
        git(root, "check-ref-format", "refs/heads/" + branch)
        remote = destination(root)
        base = text(
            root,
            "rev-parse",
            "--verify",
            f"refs/remotes/origin/{branch}",
            optional=True,
        )
        if base == head:
            raise Problem(
                422, "The locally known origin branch already points to this revision."
            )
        if base:
            git(root, "merge-base", "--is-ancestor", base, head)
        start = base or text(root, "hash-object", "-t", "tree", "--stdin", data=b"")
        value.update(
            destination=remote,
            target_ref="refs/heads/" + branch,
            remote_revision=base or None,
            diff=viewable(git(root, "diff", *DIFF, start, head)),
            commits=viewable(
                git(
                    root,
                    "log",
                    "--no-decorate",
                    "--format=%H %s",
                    base + ".." + head if base else head,
                )
            ),
            commit_diffs=viewable(
                git(
                    root,
                    "log",
                    "--root",
                    "--diff-merges=separate",
                    "-p",
                    *DIFF,
                    "--format=commit %H%n%B",
                    base + ".." + head if base else head,
                )
            ),
        )
    else:
        raise Problem(422, "Choose stage, commit or push.")
    return value


def proposal_details(store, run, args):
    from .github_drafts import followup_project

    project = followup_project(store, run)
    if not project:
        raise Problem(422, "Choose a project for a Git action.")
    rules = []
    if args.get("action") == "commit":
        rules = [
            r["content"] for r in scoped_memories(store, project["id"], run.get("chat_id"))
            if r.get("kind") == "rule"
        ]
    value = draft(project["path"], args, rules)
    action = value["action"]
    return (
        {
            "stage": "Stage selected files",
            "commit": "Commit the staged changes",
            "push": "Push the reviewed revision",
        }[action],
        "Approve this exact Git action. Git hooks and content filters will not run. A push performs an ordinary fast-forward update.",
        value,
    )


@contextlib.contextmanager
def locked_index(root):
    path = Path(
        text(root, "rev-parse", "--path-format=absolute", "--git-path", "index")
    )
    lock = Path(str(path) + ".lock")
    try:
        file = lock.open("xb")
    except FileExistsError as exc:
        raise Problem(
            409, "Git is using the index. Wait for the current operation."
        ) from exc
    owned = os.fstat(file.fileno())
    try:
        with file, tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "index"
            if path.exists():
                shutil.copyfile(path, copy)
            yield {"GIT_INDEX_FILE": str(copy)}, copy, file, lock, path
    finally:
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(owned, lock.stat()):
                lock.unlink()


def apply_local(path, value):
    root = worktree(path)
    with locked_index(root) as (env, private, handle, lock, actual):
        args = {
            "action": value["action"],
            "paths": value.get("paths"),
            "message": value.get("message"),
        }
        try:
            matches = draft(root, args) == value
        except Problem as exc:
            raise Stale() from exc
        if not matches:
            raise Stale()
        if value["action"] == "stage":
            _, current = index(root)
            files, contents, _ = stage_state(root, value["paths"], current)
            if files != value["files"]:
                raise Stale()
            lines = []
            for item in files:
                name, oid = item["path"], item["oid"]
                if oid and (
                    text(
                        root,
                        "hash-object",
                        "-w",
                        "--no-filters",
                        "--stdin",
                        data=contents[name],
                    )
                    != oid
                ):
                    raise Stale()
                lines.append(
                    f"{item['mode'] or 0} {oid or '0' * len(item['old_oid'])}\t{name}\0".encode()
                )
            git(
                root,
                "update-index",
                "-z",
                "--index-info",
                data=b"".join(lines),
                env=env,
            )
            handle.write(private.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(lock, actual)
            return
        tree = text(root, "write-tree", env=env)
        identity = value["author"]
        for role in ("AUTHOR", "COMMITTER"):
            env["GIT_" + role + "_NAME"] = identity["name"]
            env["GIT_" + role + "_EMAIL"] = identity["email"]
        parent = value["revision"]
        sha = text(
            root,
            "-c",
            "commit.gpgsign=false",
            "commit-tree",
            tree,
            *(["-p", parent] if parent else []),
            "-F",
            "-",
            data=(value["message"] + "\n").encode(),
            env=env,
        )
        git(
            root,
            "update-ref",
            "-m",
            "Chaathans: approved commit",
            "refs/heads/" + value["branch"],
            sha,
            parent or "0" * len(sha),
        )
        return sha


def transport(root, value, *, send):
    """A fresh transport repo avoids local remote helpers, push options, URL rewrites and hooks."""
    url, ref, head = value["destination"], value["target_ref"], value["revision"]
    with tempfile.TemporaryDirectory(prefix="chaathans-git-") as tmp:
        # Use native GitHub CLI only as the credential helper for a GitHub HTTPS origin.
        opts = [
            "-c",
            "protocol.allow=never",
            "-c",
            "protocol.https.allow=always",
            "-c",
            "protocol.ssh.allow=always",
        ]
        parsed = urlsplit(url)
        if (
            parsed.hostname == "github.com"
            and parsed.scheme == "https"
            and shutil.which("gh")
        ):
            opts += ["-c", "credential.helper=!gh auth git-credential"]
        env = {"GIT_SSH_COMMAND": "ssh -oBatchMode=yes -oStrictHostKeyChecking=yes"}
        if os.environ.get("SSH_AUTH_SOCK"):
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        if not send:
            result = text(
                tmp, *opts, "ls-remote", "--refs", "--", url, ref, env=env, timeout=25
            )
            return result.split("\t")[0] if result else None
        fmt = text(root, "rev-parse", "--show-object-format")
        git(tmp, "init", "--bare", "--template=", "--object-format=" + fmt)
        env["GIT_OBJECT_DIRECTORY"] = text(
            root, "rev-parse", "--path-format=absolute", "--git-path", "objects"
        )
        git(
            tmp,
            *opts,
            "push",
            "--porcelain",
            "--no-force",
            "--no-follow-tags",
            "--no-verify",
            "--recurse-submodules=no",
            "--",
            url,
            head + ":" + ref,
            env=env,
            timeout=45,
        )


async def decide(store, identifier):
    key = (id(store), identifier)
    row = store.get("approval", identifier)
    status = row["status"]
    if key in RUNNING or status not in (
        "pending",
        "checking",
        "applying",
        "sending",
        "unconfirmed",
    ):
        return row
    from .github_drafts import followup_project

    # Older project actions have no run binding. New actions use the same
    # verified checkout on approval as they did when collecting the staged diff.
    source = store.get("run", row["run_id"]) if row.get("run_id") else row
    v = row["value"]
    RUNNING.add(key)
    try:
        root = Path((await asyncio.to_thread(followup_project, store, source))["path"])
        if status in ("applying", "sending", "unconfirmed"):
            # A lost acknowledgement must never trigger a second publication.
            if v["action"] == "push" and (
                await asyncio.to_thread(transport, root, v, send=False) == v["revision"]
            ):
                return store.update(
                    "approval", identifier, status="approved", decided_at=now()
                )
            return store.update("approval", identifier, status="stale")
        store.update("approval", identifier, status="checking")
        if v["action"] != "push":
            store.update("approval", identifier, status="applying")
            result = await asyncio.to_thread(apply_local, root, v)
        else:
            args = {
                "action": "push",
                "branch": v["target_ref"].removeprefix("refs/heads/"),
            }
            try:
                matches = await asyncio.to_thread(draft, root, args) == v
            except Problem as exc:
                raise Stale() from exc
            if (
                not matches
                or await asyncio.to_thread(transport, root, v, send=False)
                != v["remote_revision"]
            ):
                raise Stale()
            store.update("approval", identifier, status="sending")
            await asyncio.to_thread(transport, root, v, send=True)
            result = v["revision"]
        return store.update(
            "approval",
            identifier,
            status="approved",
            decided_at=now(),
            git_revision=result,
        )
    except Stale:
        store.update("approval", identifier, status="stale")
        raise
    except Exception:
        current = store.get("approval", identifier)["status"]
        store.update(
            "approval",
            identifier,
            status="unconfirmed"
            if current in ("sending", "unconfirmed", "applying")
            else "pending",
        )
        raise
    finally:
        RUNNING.discard(key)
