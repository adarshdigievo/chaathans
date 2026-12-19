import asyncio
import difflib
import hashlib
from io import StringIO
import os
import re
import shutil
import stat
from pathlib import Path
from urllib.parse import urlsplit

from .store import Problem


def digest(data):
    return hashlib.sha256(data).hexdigest()


def publish_new_file(staged, target):
    """Publish a complete staged file on the same volume without replacing an existing path."""
    if os.name == "nt":
        # Windows rename fails if the target exists, even on volumes without hard links.
        os.rename(staged, target)
    else:
        # POSIX rename could overwrite a file created since the last check.
        os.link(staged, target)


def file_patch(before, after, before_path, after_path):
    lines = difflib.unified_diff(StringIO(before).readlines(), StringIO(after).readlines(),
                                 fromfile=before_path, tofile=after_path)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def project_file(project, value):
    root = Path(project["path"])
    target = (root / value).resolve()
    if (
        root == target
        or not target.is_relative_to(root)
        or ".git" in target.relative_to(root).parts
    ):
        raise Problem(422, "Choose a regular project file outside the .git directory.")
    return target


def read_file(project, value):
    target = project_file(project, value)
    try:
        # O_NONBLOCK avoids hanging the service if a watched file becomes a pipe.
        fd = os.open(
            target,
            os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0),
        )
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Problem(422, "Choose a regular project file.")
            data = stream.read(1_048_577)
    except OSError as exc:
        raise Problem(422, f"Cannot read {Path(value).name}: {exc.strerror}.") from exc
    if len(data) > 1_048_576:
        raise Problem(422, "The file exceeds the 1 MiB watch limit.")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Problem(422, "Choose a UTF-8 text specification or example.") from exc
    return data


async def git_project(mode, path, source, *, github_auth=None):
    if mode == "open":
        if not path.is_dir():
            raise Problem(422, "Choose an existing folder.")
        return
    if not shutil.which("git"):
        raise Problem(
            422, "Install Git on this host to initialize or clone a repository."
        )
    credentials = []
    gh_cli = None
    if mode == "clone":
        if not source:
            raise Problem(422, "Choose a local repository or HTTPS clone URL.")
        parsed = urlsplit(source)
        if (
            parsed.scheme == "https"
            and parsed.hostname
            and not (
                parsed.username or parsed.password or parsed.query or parsed.fragment
            )
        ):
            origin = source
        elif Path(source).expanduser().is_dir():
            origin = str(Path(source).expanduser().resolve())
        elif re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9.-]*/[a-zA-Z0-9][a-zA-Z0-9_.-]*", source
        ):
            origin = f"https://github.com/{source}"
        else:
            raise Problem(
                422,
                "Use owner/repository, a local path or an HTTPS URL without credentials or query parameters.",
            )
        if path.exists() and (not path.is_dir() or any(path.iterdir())):
            raise Problem(409, "The clone destination must be empty.")
        if urlsplit(origin).hostname == "github.com":
            if github_auth is not None:
                from .github_inbox import gh_executable

                gh_cli = gh_executable()
                if not gh_cli:
                    raise Problem(409, "Install GitHub CLI before cloning with your signed-in account.")
            else:
                gh_cli = shutil.which("gh")
        if gh_cli:
            credentials = [
                "-c",
                "credential.https://github.com.helper=",
                "-c",
                "credential.https://github.com.helper=!gh auth git-credential",
            ]
        args = [
            "clone",
            "--no-local",
            "--no-recurse-submodules",
            "--template=",
            "--",
            origin,
            str(path),
        ]
    else:
        args = ["init", "--template=", "--", str(path)]
    inheritable = (
        "PATH",
        "SystemRoot",
        "WINDIR",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    )
    env = {k: os.environ[k] for k in inheritable if k in os.environ}
    if credentials:
        for key in (
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "XDG_CONFIG_HOME",
            "GH_CONFIG_DIR",
            "GH_TOKEN",
            "GITHUB_TOKEN",
        ):
            if key in os.environ:
                env[key] = os.environ[key]
        if github_auth is not None:
            env["GH_TOKEN"] = github_auth["GH_TOKEN"]
            env.pop("GITHUB_TOKEN", None)
            env["PATH"] = os.pathsep.join([str(Path(gh_cli).parent), env.get("PATH", os.defpath)])
            env["GH_HOST"] = "github.com"
        env["GH_PROMPT_DISABLED"] = "1"
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="https:file",
    )
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        f"core.hooksPath={os.devnull}",
        *credentials,
        *args,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=120)
    except (TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        if github_auth is not None:
            raise Problem(422, "Git could not clone this GitHub repository. Check access and choose an empty destination.")
        raise Problem(
            422,
            (err or b"Git could not prepare the folder.").decode(errors="replace")[
                -1000:
            ],
        )
