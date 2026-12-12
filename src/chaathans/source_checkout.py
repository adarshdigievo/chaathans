"""Find a source tree without searching outside the user's open projects."""

import json
import tomllib
from pathlib import Path

from .paths import project_file, read_file
from .project_picker import selectable
from .store import Problem

REPOSITORY = "https://github.com/adarshdigievo/chaathans"


def is_source(path):
    project = {"path": str(path)}
    try:
        if not project_file(project, "ui/src/App.tsx").is_file():
            return False
        if not project_file(project, "src/chaathans/api.py").is_file():
            return False
        desktop = json.loads(read_file(project, "desktop/package.json"))
        package = tomllib.loads(read_file(project, "pyproject.toml").decode())
        return (
            isinstance(desktop, dict) and desktop.get("name") == "chaathans-desktop"
            and isinstance(package.get("project"), dict) and package["project"].get("name") == "chaathans"
        )
    except (Problem, OSError, RuntimeError, ValueError, RecursionError):
        return False


def discover(project_paths, service_dir):
    # Editable installs can find their own checkout. A packaged install's resource
    # directory has no source tree and should never be used for development.
    candidates = [*project_paths, Path(__file__).resolve().parents[2]]
    for raw in candidates:
        try:
            path = Path(raw).resolve(strict=True)
            if selectable(path, service_dir) and is_source(path):
                return str(path)
        except (OSError, RuntimeError, ValueError):
            continue
    return None
