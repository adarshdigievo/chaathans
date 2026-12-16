"""Built-in operations a chat can request in the desktop terminal."""
import getpass
import json
import os
import re
import sys
import warnings
from pathlib import Path

from . import project_inspect
from .project_shell import PRIVATE_PROMPT
from .terminal_actions import KEY_SERVICE, checked_action


class ExecutableNotFound(Exception):
    """The reviewed program was absent from the project's executable search path."""


def executable_missing(program, directory):
    # PTY implementations can report one FileNotFoundError for an absent or
    # non-executable program. Require an actual missing-file result for every
    # candidate. An inaccessible directory or an existing script stays unknown.
    if not directory.is_dir():
        return False
    locations = [directory] if os.path.dirname(program) else [directory / p for p in os.get_exec_path()]
    names = [program]
    if os.name == "nt":
        locations.append(directory)
        names.extend(program + suffix for suffix in os.getenv("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if suffix)
    for folder in locations:
        for name in names:
            try:
                (folder / name).stat()
            except FileNotFoundError:
                continue
            except OSError:
                return False
            return False
    return True


def checked_request(action, directory, scope, key_name, argv_json=""):
    args = {"action": action}
    if key_name:
        args["key_name"] = key_name
    if argv_json:
        args["argv"] = json.loads(argv_json)
    operation = checked_action(args)
    if operation["action"] != action:
        raise ValueError("Use the resolved terminal action.")
    path = Path(directory)
    if not re.fullmatch(r"[a-f0-9]{32}", scope) or path != path.resolve(strict=True) or not path.is_dir():
        raise ValueError("The local workspace is unavailable.")
    return path, operation


def display(text):
    # A filename may contain an xterm control sequence.
    return "".join(ch if ch.isprintable() else ascii(ch)[1:-1] for ch in str(text))


def run_action(action, directory, scope, key_name):
    path, _ = checked_request(action, directory, scope, key_name)
    if action == "save_credential":
        from .system_vault import vault

        if not sys.stdin.isatty():
            raise ValueError("Use the private terminal prompt.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = getpass.getpass(PRIVATE_PROMPT)
        if not secret or len(secret) > 8192 or "\0" in secret:
            raise ValueError("No valid credential was entered.")
        vault().set_password(KEY_SERVICE, f"{scope}:{key_name}", secret)
    elif action == "pwd":
        print(display(path))
    elif action == "list_files":
        files = project_inspect.list_files(path)
        for item in files["entries"]:
            print(display(item["name"]) + ("/" if item["kind"] == "directory" else ""))
        if files["truncated"]:
            print("Additional entries omitted.")
    elif action == "git_branch":
        head = project_inspect.inspect_checkout(path, {"action": "head"})
        print(display(head["branch"] or head["commit"]))
    elif action == "git_status":
        status = project_inspect.inspect_checkout(path, {"action": "status"})
        for item in status["entries"]:
            print(f'{item["status"]:2} {display(item["path"])}')
        if status["truncated"]:
            print("Additional changes omitted.")
        elif not status["entries"]:
            print("No visible changes.")
    elif action == "git_diff_stat":
        changes = project_inspect.changes(project_inspect.checkout_root(path))
        unstaged = changes["groups"]["unstaged"]
        for item in unstaged:
            added, deleted = item.get("added"), item.get("deleted")
            counts = f"+{added} -{deleted}" if added is not None and deleted is not None else "—"
            print(f'{display(item["path"])}  {counts}')
        if changes["truncated"]:
            print("Additional changes omitted.")
        elif not unstaged:
            print("No visible unstaged changes.")
    else:
        raise ValueError("Unsupported terminal action.")


def start(action, directory, scope, key_name, argv_json, cols, rows, *, report_failure=False):
    from .project_shell import run

    path, operation = checked_request(action, directory, scope, key_name, argv_json)
    if action == "run_command":
        # This is a dedicated worker. The PTY library resolves argv[0] before
        # applying its cwd, including ./tools/check and relative PATH entries.
        os.chdir(path)
        try:
            argv = operation["argv"]
            if os.name == "nt" and not os.path.dirname(argv[0]) and Path(argv[0]).suffix.lower() in ("", ".exe"):
                # CreateProcess checks the service's executable directory before
                # PATH. Never run the embedded, isolated Python for a user command.
                name = argv[0] if argv[0].lower().endswith(".exe") else argv[0] + ".exe"
                for folder in os.get_exec_path():
                    candidate = Path(folder.strip('"')) / name
                    if candidate.is_absolute() and candidate.is_file():
                        argv = [str(candidate), *argv[1:]]
                        break
                else:
                    raise FileNotFoundError(name)
            return run(path, cols, rows, argv=argv, report_failure=report_failure)
        except FileNotFoundError:
            if report_failure and executable_missing(operation["argv"][0], path):
                raise ExecutableNotFound from None
            raise
    argv = [sys.executable]
    if not getattr(sys, "frozen", False):
        argv.extend(["-I", "-m", "chaathans.cli"])
    argv.extend(["_terminal-operation", action, str(directory), scope, key_name])
    return run(Path(sys.executable).resolve().parent, cols, rows, argv=argv,
               private_input=action == "save_credential")
