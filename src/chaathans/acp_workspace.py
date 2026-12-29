"""Bounded source copies for isolated experiments, reviews and imported skills."""

import os
import re
import stat
from pathlib import Path

from . import pr_review_source

TEXT = frozenset(
    [".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".css", ".scss", ".html", ".vue", ".svelte", ".rb", ".go", ".rs", ".swift", ".kt", ".java", ".c", ".h", ".cpp", ".hpp", ".md", ".rst", ".txt", ".toml", ".json", ".yaml", ".yml", ".sh", ".sql", ".xml", ".graphql"]
)
SKIP = frozenset(
    ["node_modules", "vendor", "dist", "build", "target", "coverage", "__pycache__", "site-packages", "Pods", "DerivedData"]
)
PRIVATE = re.compile(
    r"credential|password|secret|(^|[-_.])(?:auth|token|key|private|cookie|session|keyring|passwd|npmrc|netrc)(?:$|[-_.])",
    re.IGNORECASE,
)
SECRET = re.compile(
    # Scan each dotted or hyphenated label once, even on long encoded lines.
    # Look for the keyword separately so a failed delimiter cannot backtrack
    # through every combination of label prefix and suffix.
    r"(?i:(?<![\w.-])(?=[\w.-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret))"
    r"[\w.-]+[\"']?\s*[:=]\s*[\"']?[\w+/=.@-]{12,})|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b|"
    r"(?i:\bbearer\s+[A-Za-z0-9_.+/=-]{16,})"
)
MAX_FILE = 8 * 1024 * 1024
MAX_SNAPSHOT = 32 * 1024 * 1024


def permitted(part: str) -> bool:
    return bool(
        part
        and not part.startswith(".")
        and part not in SKIP
        and len(part) <= 200
        and not PRIVATE.search(part)
        and all(c.isprintable() and c not in "/\\:" for c in part)
    )


def permitted_path(value: str) -> bool:
    parts = value.split("/")
    return len(parts) <= 24 and len(value) <= 1000 and all(map(permitted, parts))


def project_entry(part: str) -> bool:
    # These directories hold local state or executable agent configuration.
    if part.casefold() in {".git", ".env", ".venv", ".ssh", ".aws", ".gnupg", ".codex", ".claude",
                          "token.txt", "credentials.json", ".copilot", ".cursor", ".agents", ".npmrc", ".netrc", ".mcp.json",
                          ".pytest_cache", ".ruff_cache", ".idea", ".ds_store"} or part in SKIP:
        return False
    return (not part.startswith(".") or part.casefold() in {".github", ".gitignore", ".gitattributes", ".dockerignore",
            ".editorconfig", ".python-version", ".ruby-version", ".nvmrc", ".env.example", ".env.sample"}
            ) and Path(part).suffix.lower() not in {".pem", ".p12", ".pfx", ".key", ".kdbx", ".sqlite", ".sqlite3", ".db", ".env"}


def source_path(value: str) -> bool:
    from .pr_review_source import repository_path
    return repository_path(value) and all(project_entry(part) for part in value.split("/"))


def selected_directories(paths):
    return {parent.as_posix() for name in paths for parent in Path(name).parents} if paths is not None else None


def snapshot(project: str, *, max_files=5000, max_bytes=MAX_SNAPSHOT, paths=None, review=False, committed=False) -> dict:
    if os.name == "nt":
        from . import windows_source

        return windows_source.snapshot(project, max_files=max_files, max_bytes=max_bytes, paths=paths, review=review, committed=committed)
    root = Path(project).resolve(strict=True)
    if not root.is_dir() or root == Path.home() or root == Path(root.anchor):
        raise RuntimeError("Choose a project directory to share with the agent.")
    path_allowed = pr_review_source.repository_path if committed else source_path
    files = {}
    directories = selected_directories(paths)
    budget = min(max_bytes, MAX_SNAPSHOT)
    visited = 0
    for directory, dirs, names, fd in os.fwalk(root, follow_symlinks=False):
        visited += 1
        if visited > 5000 or budget <= 0 or len(files) >= max_files:
            break
        relative = Path(directory).relative_to(root)
        dirs[:] = (
            sorted(d for d in dirs if path_allowed((relative / d).as_posix()) and (directories is None or (relative / d).as_posix() in directories))
            if len(relative.parts) < 22 else []
        )
        for name in sorted(names):
            path = (relative / name).as_posix()
            if (paths is not None and path not in paths) or not path_allowed(path):
                continue
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_size > min(MAX_FILE, budget)
                ):
                    continue
                with os.fdopen(
                    os.open(
                        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
                    ),
                    "rb",
                ) as stream:
                    opened = os.fstat(stream.fileno())
                    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                        continue
                    raw = stream.read(min(MAX_FILE, budget) + 1)
                if len(raw) > min(MAX_FILE, budget):
                    continue
                item = pr_review_source.tree_record(path, raw) if committed else pr_review_source.record(path, raw)[0]
                if item is None:
                    continue
            except (OSError, UnicodeError):
                continue
            files[path] = item
            if opened.st_mode & stat.S_IXUSR:
                files[path]["executable"] = True
            budget -= len(raw)
            if budget <= 0 or len(files) >= max_files:
                break
    return files


def materialize(files, destination, *, writable=False):
    """Project only the selected text into an initially empty private worker cwd."""
    from .pr_review_source import file_bytes, repository_path
    for relative, item in files.items():
        if not repository_path(relative):
            raise ValueError("Invalid repository path in workspace.")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(file_bytes(item))
        mode = 0o600 if writable else 0o400
        target.chmod(mode | (0o100 if item.get("executable") else 0))


def confirmed_removal(root, relative):
    """A filtered, unreadable or linked entry is not proof that the agent deleted it."""
    current = root
    for part in Path(relative).parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return False
