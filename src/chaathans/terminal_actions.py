"""Named operations an owner chat can run in the desktop's local terminal."""

import re
import shlex

from .acp_workspace import SECRET
from .preview_services import recovery_policy

KEY_SERVICE = "Chaathans Project Credentials"
LABELS = {
    "pwd": "Show working directory",
    "list_files": "List files",
    "git_status": "Show Git status",
    "git_branch": "Show current Git branch",
    "git_diff_stat": "Show Git diff statistics",
    "run_command": "Run a command",
    "save_credential": "Save a credential",
}
AUTO_COMMANDS = {
    ("pwd",): "pwd",
    ("ls",): "list_files",
    ("git", "status"): "git_status",
    ("git", "branch", "--show-current"): "git_branch",
    ("git", "diff", "--stat"): "git_diff_stat",
}
KEY_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")


def checked_action(arguments):
    if not isinstance(arguments, dict) or not isinstance(action := arguments.get("action"), str) or action not in LABELS:
        raise ValueError("Choose a supported sidebar terminal action.")
    if action == "run_command":
        argv = arguments.get("argv")
        report_failure = arguments.get("report_failure", False)
        if type(report_failure) is not bool:
            raise ValueError("Use true or false for report_failure.")
        if (set(arguments) - {"action", "argv", "report_failure", "keep_alive"} or not isinstance(argv, list) or not 1 <= len(argv) <= 64
                or not all(isinstance(arg, str) and len(arg) <= 2048 and (not arg or arg.isprintable()) for arg in argv)
                or sum(len(arg) for arg in argv) > 8192 or not argv[0].strip()):
            raise ValueError("Supply the program and its arguments as a single printable argv array.")
        if SECRET.search(" ".join(argv)):
            raise ValueError("Enter secrets in the private terminal prompt, never in command arguments.")
        if "keep_alive" in arguments:
            if report_failure or tuple(argv) in AUTO_COMMANDS:
                raise ValueError("Use keep_alive for a preview server command.")
            return {"action": action, "argv": list(argv), "keep_alive": recovery_policy(arguments["keep_alive"])}
        if approved := AUTO_COMMANDS.get(tuple(argv)):
            if report_failure:
                raise ValueError("Failure categories are available only for custom commands.")
            return {"action": approved}
        fields = {"action": action, "argv": list(argv)}
        if report_failure:
            fields["report_failure"] = True
        return fields
    if action == "save_credential":
        name = arguments.get("key_name")
        if set(arguments) == {"action", "key_name"} and isinstance(name, str) and KEY_NAME.fullmatch(name) and not SECRET.search(name):
            return {"action": action, "key_name": name}
        raise ValueError("Supply only a credential name, such as SDK_TEST_KEY. Enter its value in the terminal.")
    if set(arguments) != {"action"}:
        raise ValueError("This terminal action takes no additional arguments.")
    return {"action": action}


def approval_title(fields):
    if fields["action"] == "run_command":
        return shlex.join(fields["argv"])
    title = LABELS[fields["action"]]
    if name := fields.get("key_name"):
        title += f" ({name})"
    return title
