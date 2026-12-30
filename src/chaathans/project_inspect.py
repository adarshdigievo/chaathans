"""Read a registered project's source files and local working-tree status."""
import codecs
import json
import os
import stat
import subprocess
from pathlib import Path
from contextlib import contextmanager
from tempfile import TemporaryFile

from .acp_workspace import MAX_FILE, source_path
from . import windows_source


MAX_ENTRIES = 1000
SAFE_DOT_FILES = {".gitignore", ".gitattributes", ".editorconfig", ".dockerignore"}
LOCAL_GIT_ENV = {"GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"}
CHAT_WORKTREES = "chat-worktrees"
PRIVATE_SUFFIXES = {".pem", ".p12", ".pfx", ".key", ".jks", ".kdbx", ".sqlite", ".sqlite3", ".db", ".env"}


def chat_git_environment(directory):
    # Git in a child shell can silently omit modified files after the chat
    # checkout lengthens their paths. Leave the shared Git config untouched.
    if os.name == "nt" and directory is not None:
        path = Path(directory)
        if path.parent.name == CHAT_WORKTREES and (path / ".git").is_file():
            return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.longpaths", "GIT_CONFIG_VALUE_0": "true"}
    return {}


def _visible(path):
    return isinstance(path, str) and source_path(path.replace("\t", "_")) and Path(path).suffix.lower() not in PRIVATE_SUFFIXES


def _root(root):
    root = Path(root).absolute()
    if windows_source.reparse(root.lstat()) or not root.is_dir():
        raise ValueError("The registered project folder is unavailable.")
    return root.resolve(strict=True)


def _target(root, path, *, missing=False):
    if path and not _visible(path):
        raise ValueError("Choose a visible path inside the project.")
    candidate = root
    for part in path.split("/") if path else ():
        candidate = candidate / part
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            if missing:
                continue
            raise
        if windows_source.reparse(info):
            raise ValueError("Linked paths are not available in this view.")
        if not stat.S_ISDIR(info.st_mode) and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("Choose a regular project file.")
    return candidate


@contextmanager
def _directory(root, path):
    target = _target(root, path)
    if os.name == "nt":
        yield target
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in path.split("/") if path else ():
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def list_files(root, path=""):
    entries = []
    with _directory(_root(root), path) as directory, os.scandir(directory) as items:
        for item in items:
            relative = f"{path}/{item.name}" if path else item.name
            if not _visible(relative):
                continue
            try:
                # Windows scandir caches a zero link count even for ordinary files.
                info = os.lstat(item.path) if os.name == "nt" else item.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if windows_source.reparse(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                kind = "directory"
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                kind = "file"
            else:
                continue
            entries.append({"name": item.name, "path": relative, "kind": kind,
                            "size": info.st_size if kind == "file" else None})
    entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].casefold(), item["name"]))
    return {"path": path, "entries": entries[:MAX_ENTRIES], "truncated": len(entries) > MAX_ENTRIES}


def _open_posix_file(root, path):
    parent, _, name = path.rpartition("/")
    with _directory(root, parent) as directory:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        return os.fdopen(fd, "rb")


@contextmanager
def open_project_file(root, path):
    root = _root(root)
    if not path:
        raise ValueError("Choose a project file.")
    target = _target(root, path)
    reader = windows_source.open_source(target) if os.name == "nt" else _open_posix_file(root, path)
    with reader:
        info = os.fstat(reader.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or windows_source.reparse(info):
            raise ValueError("Choose a regular project file.")
        if os.name == "nt" and windows_source.final_handle_path(reader.fileno()) != target:
            raise ValueError("Choose a file inside the project.")
        yield reader, info


def read_image(root, path):
    from .browser_evidence import MAX_BYTES, image_type

    if Path(path).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError("Choose a PNG, JPEG or WebP screenshot.")
    with open_project_file(root, path) as (reader, info):
        if info.st_size > MAX_BYTES:
            raise ValueError("This screenshot exceeds the 3 MiB limit.")
        data = reader.read(MAX_BYTES + 1)
    mime = image_type(data)
    if not mime:
        raise ValueError("This image format or size is unavailable.")
    return data, mime


def read_file(root, path):
    with open_project_file(root, path) as (reader, info):
        data = reader.read(MAX_FILE + 1)
    truncated = len(data) > MAX_FILE
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(data[:MAX_FILE], final=not truncated)
        binary = "\x00" in text
    except UnicodeDecodeError:
        text, binary = "", True
    return {"path": path, "content": "" if binary else text, "binary": binary, "size": info.st_size,
            "truncated": truncated}


def _git(repo, *args, limit=4_000_000):
    env = {
        k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "TMPDIR", "TMP", "TEMP")
        if k in os.environ
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
               GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_LITERAL_PATHSPECS="1")
    command = ["git", "--no-pager", "--no-optional-locks", f"--work-tree={repo}",
               "-c", "core.quotePath=false", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
               "-c", f"core.hooksPath={os.devnull}"]

    def run(argv, maximum, *, environment=env):
        try:
            with TemporaryFile() as output:
                response = subprocess.run(argv, cwd=repo, env=environment, stdout=output, stderr=subprocess.DEVNULL,
                                          stdin=subprocess.DEVNULL, timeout=8)
                output.seek(0)
                data = output.read(maximum + 1)
                return response.returncode, data[:maximum], len(data) > maximum
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise ValueError("Git could not inspect this project in time.") from exc

    if os.name == "nt":
        # The chat checkout prefix can push files beyond MAX_PATH. Match the
        # option used by worktree add without changing the project's Git config.
        env.update(chat_git_environment(repo))
        # Keep Windows checkout line endings consistent with Git for Windows.
        # Import only this scalar setting, never the user's external diff or filters.
        config_env = {k: v for k, v in env.items() if k not in {"GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}}
        for key in ("USERPROFILE", "HOME", "XDG_CONFIG_HOME"):
            if key in os.environ:
                config_env[key] = os.environ[key]
        code, value, truncated = run(
            [*command, "config", "--no-includes", "--get", "core.autocrlf"], 16, environment=config_env
        )
        setting = value.strip().lower()
        if not code and not truncated and setting in (b"true", b"false", b"input"):
            command.extend(["-c", "core.autocrlf=" + setting.decode("ascii")])

    # A status refresh can execute a repository's clean/process filters. Reading
    # raw bytes keeps browsing local changes independent of those executables.
    code, filters, overflow = run([*command, "config", "--null", "--name-only", "--get-regexp",
                                   r"^filter\..*\.(clean|process|required)$"], 32_768)
    if code not in (0, 1) or overflow:
        raise ValueError("Git could not read the repository configuration.")
    for key in filters.decode("utf-8", "strict").split("\x00"):
        if key:
            command.extend(["-c", f"{key}=" + ("false" if key.endswith(".required") else "")])
    code, output, truncated = run([*command, *args], limit)
    if code:
        raise ValueError("Git could not read the working tree.")
    return output, bool(filters), truncated


DIFF_OPTIONS = ["--no-ext-diff", "--no-textconv", "--no-color", "--ignore-submodules=all", "--find-renames"]


def revision_file(root, revision, path):
    """Read one ordinary text blob from a verified commit without checking it out."""
    if len(revision) != 40 or any(char not in "0123456789abcdef" for char in revision) or not _visible(path):
        raise ValueError("Choose a reviewed commit and a visible project file.")
    entry, _, overflow = _git(root, "ls-tree", "-z", revision, "--", path, limit=4096)
    if not entry:
        return None
    metadata, _, name = entry.partition(b"\t")
    mode, kind, oid = metadata.split()
    if overflow or name != os.fsencode(path) + b"\0" or mode not in {b"100644", b"100755"} or kind != b"blob":
        raise ValueError("The reviewed path is not an ordinary file.")
    data, _, overflow = _git(root, "cat-file", "blob", oid.decode("ascii"), limit=MAX_FILE)
    if overflow or b"\0" in data:
        raise ValueError("The reviewed file exceeds the text preview limit or is binary.")
    text = data.decode("utf-8")
    return text


def _numstat(repo, scope, paths=(), revisions=(), *, renames=True):
    args = ["diff", *DIFF_OPTIONS, "--numstat", "-z"]
    if not renames:
        args.append("--no-renames")
    if scope == "staged":
        args.append("--cached")
    raw, _, truncated = _git(repo, *args, *revisions, "--", *paths)
    result = {}
    separate_paths = set()
    fields = iter(raw.split(b"\0")[:-1])
    for record in fields:
        add, deleted, name = record.split(b"\t", 2)
        if not name:
            old, name = next(fields, b""), next(fields, b"")
            if not name:
                break
            # A rename across the visibility boundary is represented only by
            # its visible addition or deletion. Don't expose the other path.
            source, dest = os.fsdecode(old), os.fsdecode(name)
            if _visible(source) != _visible(dest):
                separate_paths.add(source if _visible(source) else dest)
                continue
        binary = add == b"-" or deleted == b"-"
        result[os.fsdecode(name)] = {"added": None if binary else int(add), "deleted": None if binary else int(deleted),
                                     "binary": binary}
    if separate_paths:
        separate, overflow = _numstat(repo, scope, paths, revisions, renames=False)
        result.update({name: separate[name] for name in separate_paths if name in separate})
        truncated |= overflow
    return result, truncated


def _name_status(raw):
    fields = iter(raw.split(b"\0")[:-1])
    for field in fields:
        code = field[:1].decode("ascii")
        first = next(fields, None)
        if first is None:
            break
        if code == "R":
            dest = next(fields, None)
            if dest is None:
                break
            yield code, os.fsdecode(dest), os.fsdecode(first)
        else:
            yield code, os.fsdecode(first), None


def _visible_change(code, path, previous):
    if not previous:
        return (code, path, None) if _visible(path) else None
    old_visible, new_visible = _visible(previous), _visible(path)
    if old_visible and new_visible:
        return code, path, previous
    if new_visible:
        return code.replace("R", "A"), path, None
    if old_visible:
        return "".join("D" if flag == "R" else " " for flag in code), previous, None
    return None


def _patch_paths(repo, scope, path, revisions):
    args = ["--cached"] if scope == "staged" else []
    status, _, _ = _git(repo, "diff", *DIFF_OPTIONS, "--no-renames", *args, "--name-status", "-z", *revisions, "--", path)
    if not status.startswith(b"A\0"):
        return [path]
    # Git disables rename detection when only its destination is selected.
    names, _, _ = _git(repo, "diff", *DIFF_OPTIONS, *args, "--diff-filter=R", "--name-status", "-z", *revisions, "--")
    for _, dest, previous in _name_status(names):
        if dest == path and previous and _visible(previous):
            return [previous, path]
    return [path]


def _refs(repo):
    raw, _, truncated = _git(repo, "for-each-ref", "--sort=refname",
                             "--format=%(refname)%00%(HEAD)%00%(symref)%00%(objectname)", "refs/heads", "refs/remotes")
    refs = []
    current = remote_default = None
    for row in raw.splitlines():
        parts = row.split(b"\x00")
        if len(parts) != 4:
            continue
        ref, is_head, symbolic, oid = (os.fsdecode(v) for v in parts)
        if ref == "refs/remotes/origin/HEAD":
            remote_default = symbolic
        if symbolic or not all(c.isprintable() for c in ref) or len(ref) > 1024:
            continue
        name = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
        if is_head == "*":
            current = name
        else:
            refs.append({"id": ref, "name": name, "oid": oid})
    candidates = [remote_default, "refs/remotes/origin/main", "refs/heads/main",
                  "refs/remotes/origin/master", "refs/heads/master"]
    preferred = next((item for item in candidates if item and any(r["id"] == item for r in refs)), None)
    if preferred:
        refs.sort(key=lambda item: item["id"] != preferred)
    return {"head": current, "refs": refs[:256], "default_base": preferred,
            "truncated": truncated or len(refs) > 256}


def _comparison(repo, base, refs):
    selected = next((ref for ref in refs["refs"] if ref["id"] == base), None)
    if selected is None:
        raise ValueError("Choose an available local branch or remote-tracking branch.")
    head, _, _ = _git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    head = head.decode("ascii").strip()
    try:
        ancestor, _, _ = _git(repo, "merge-base", selected["oid"], head)
    except ValueError as exc:
        raise ValueError("A common ancestor could not be found for these revisions.") from exc
    return {"base": selected["name"], "base_ref": selected["id"], "head": refs["head"],
            "from_oid": ancestor.decode("ascii").strip(), "to_oid": head}


def _committed_changes(repo, compare):
    revisions = (compare["from_oid"], compare["to_oid"])
    raw, _, truncated = _git(repo, "diff", *DIFF_OPTIONS, "--name-status", "-z", *revisions, "--")
    stats, overflow = _numstat(repo, "committed", revisions=revisions)
    entries = []
    for code, path, previous in _name_status(raw):
        change = _visible_change(code, path, previous)
        if not change:
            continue
        code, path, previous = change
        if len(entries) == MAX_ENTRIES:
            truncated = True
            break
        entries.append({"path": path, "status": code, **({"previous_path": previous} if previous else {}), **stats.get(path, {})})
    return {"is_git": True, "entries": entries, "groups": {"committed": entries},
            "comparison": compare, "truncated": truncated or overflow}


def changes(root, base=""):
    repo = _root(root)
    groups = {"staged": [], "unstaged": [], "untracked": []}
    if not (repo / ".git").exists():
        return {"is_git": False, "entries": [], "groups": groups, "truncated": False}
    refs = _refs(repo)
    if base:
        return _committed_changes(repo, _comparison(repo, base, refs))
    result, filtered, truncated = _git(repo, "status", "--porcelain=v1", "-z", "--find-renames",
                                       "--ignore-submodules=all", "--untracked-files=all")
    entries = []
    fields = iter(result.split(b"\0")[:-1])
    for row in fields:
        if len(row) < 4:
            continue
        status = row[:2].decode("ascii")
        previous = next(fields, b"") if "R" in status else None
        if previous == b"":
            break
        change = _visible_change(status, os.fsdecode(row[3:]), os.fsdecode(previous) if previous else None)
        if not change:
            continue
        status, path, previous = change
        if len(entries) >= MAX_ENTRIES:
            truncated = True
            break
        try:
            _target(repo, path, missing=True)
        except (OSError, ValueError):
            continue
        x, y = status
        source = {"previous_path": previous} if previous else {}
        entries.append({"path": path, "status": status.strip(), **source})
        if x == "?":
            groups["untracked"].append({"path": path, "status": "?"})
        else:
            if x != " ":
                groups["staged"].append({"path": path, "status": x, **(source if x == "R" else {})})
            if y != " ":
                groups["unstaged"].append({"path": path, "status": y, **(source if y == "R" else {})})
    for group in ("staged", "unstaged"):
        if groups[group]:
            stats, overflow = _numstat(repo, group)
            truncated |= overflow
            for item in groups[group]:
                item.update(stats.get(item["path"], {}))
    # A new file has no Git blob. Bound the overview reads; selecting any other
    # new file still computes its counts on demand.
    budget = 1_000_000
    for item in groups["untracked"][:32]:
        try:
            size = (repo / item["path"]).stat().st_size
            if size > min(MAX_FILE, budget):
                continue
            body = read_file(repo, item["path"])
        except (ValueError, OSError):
            continue
        budget -= size
        content = body["content"]
        added = content.count("\n") + bool(content and not content.endswith("\n"))
        item.update(binary=body["binary"], added=None if body["binary"] or body["truncated"] else added,
                    deleted=None if body["binary"] else 0)
    return {"is_git": True, "entries": entries, "groups": groups, "truncated": truncated, "raw_files": filtered, "branches": refs}


def _added_diff(path, body):
    text = body["content"]
    lines = text.split("\n")
    if not lines[-1]:
        lines.pop()
    result = {**body, "untracked": True, "deleted": None if body["binary"] else 0,
              "added": None if body["truncated"] or body["binary"] else len(lines)}
    if body["truncated"]:
        return {**result, "preview_only": True}
    if body["binary"] or not lines:
        result["content"] = ""
        return result
    header_path = "b/" + path
    if any(char in header_path for char in ('"', "\t")):
        header_path = json.dumps(header_path, ensure_ascii=False)
    patch = [f"--- /dev/null\n+++ {header_path}\n@@ -0,0 +1,{len(lines)} @@\n"]
    patch.extend("+" + line + "\n" for line in lines)
    if not text.endswith("\n") and not body["truncated"]:
        patch.append("\\ No newline at end of file\n")
    result["content"] = "".join(patch)
    return result


def _patch_text(blob, truncated):
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    return decoder.decode(blob, final=not truncated)


def checkout_root(root):
    from . import git_actions

    repo = _root(root)
    meta = repo / ".git"
    if meta.is_symlink() or not (meta.is_dir() or meta.is_file()):
        raise ValueError("This project has no local Git checkout.")
    if meta.is_file():
        # A registered linked worktree's Git directory points back to its .git file.
        # An arbitrary project-controlled gitfile must not select another repository.
        location = git_actions.text(repo, "rev-parse", "--absolute-git-dir", env=LOCAL_GIT_ENV, optional=True)
        backref = Path(location) / "gitdir"
        if not location or backref.is_symlink() or not backref.is_file():
            raise ValueError("Git could not verify this linked worktree.")
        with backref.open("rb") as handle:
            path = os.fsdecode(handle.read(4097).rstrip(b"\r\n"))
        if len(path) > 4096 or (backref.parent / path).resolve() != meta:
            raise ValueError("Git could not verify this linked worktree.")
    return repo


def inspect_checkout(root, args):
    """Read local Git state for an owner turn. The agent cannot supply a repository path."""
    from . import git_actions

    repo = checkout_root(root)
    action = args.get("action")
    if action == "head" and set(args) == {"action"}:
        ref = git_actions.text(repo, "symbolic-ref", "--quiet", "--short", "HEAD", env=LOCAL_GIT_ENV, optional=True)
        commit = git_actions.text(repo, "rev-parse", "--verify", "--quiet", "HEAD", env=LOCAL_GIT_ENV, optional=True)
        if not (ref or commit):
            raise ValueError("Git could not read the current checkout.")
        value = {"branch": ref or None, "commit": commit or None}
    elif action == "status" and set(args) == {"action"}:
        status = changes(repo)
        value = {"entries": status["entries"][:100], "truncated": status["truncated"] or len(status["entries"]) > 100}
    elif (action == "diff" and set(args) <= {"action", "path", "scope"}
          and isinstance(args.get("path"), str) and args.get("scope", "all") in ("all", "staged", "unstaged", "untracked")):
        patch = diff(repo, args["path"], args.get("scope", "all"))
        content = patch["content"]
        value = {"path": args["path"], "content": content[:16000], "truncated": bool(patch.get("truncated") or len(content) > 16000)}
    else:
        raise ValueError("Choose head, status, or diff for one visible project file.")
    return {"source": "Chaathans Git inspector", **value}


def diff(root, path, scope="all", base=""):
    if not _visible(path) or scope not in {"all", "staged", "unstaged", "untracked", "committed"}:
        raise ValueError("Choose a visible project file and a valid diff scope.")
    repo = _root(root)
    if not (repo / ".git").exists():
        raise ValueError("Choose a Git project to view a diff.")
    if scope == "committed":
        compare = _comparison(repo, base, _refs(repo))
        revisions = (compare["from_oid"], compare["to_oid"])
        paths = _patch_paths(repo, scope, path, revisions)
        patch, _, truncated = _git(repo, "diff", *DIFF_OPTIONS, *revisions, "--", *paths, limit=MAX_FILE)
        text = _patch_text(patch, truncated)
        stats, _ = _numstat(repo, scope, paths, revisions=revisions)
        return {"path": path, "scope": scope, "content": text, "truncated": truncated,
                "comparison": compare, **stats.get(path, {})}
    target = _target(repo, path, missing=True)
    if scope == "untracked":
        found, _, _ = _git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", path)
        if not found or path not in [os.fsdecode(item) for item in found.split(b"\0")]:
            raise ValueError("This path is no longer an untracked file.")
        return _added_diff(path, read_file(repo, path))
    scopes = ("staged", "unstaged") if scope == "all" else (scope,)
    sections = []
    truncated = False
    for which in scopes:
        args = ["--cached"] if which == "staged" else []
        paths = _patch_paths(repo, which, path, ())
        blob, _, overflow = _git(repo, "diff", *args, *DIFF_OPTIONS, "--", *paths, limit=MAX_FILE)
        truncated |= overflow
        if not blob:
            continue
        text = _patch_text(blob, overflow)
        if scope == "all":
            text = ("Staged" if which == "staged" else "Working tree") + "\n" + text
        sections.append(text)
    if scope != "all":
        stats, _ = _numstat(repo, scope, paths)
        return {"path": path, "scope": scope, "content": "\n\n".join(sections), "truncated": truncated, **stats.get(path, {})}
    if not sections and target.is_file():
        found, _, _ = _git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", path)
        if found:
            return {**read_file(repo, path), "untracked": True}
    return {"path": path, "content": "\n\n".join(sections) or "No current diff.", "truncated": truncated}
