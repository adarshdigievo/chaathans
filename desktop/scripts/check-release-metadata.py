"""Check desktop release identity against the Python project before packaging."""
import json
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[2]


def check(root=ROOT):
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    desktop = json.loads((root / "desktop/package.json").read_text(encoding="utf-8"))
    lock = json.loads((root / "desktop/package-lock.json").read_text(encoding="utf-8"))
    urls = {key.lower(): value for key, value in project.get("urls", {}).items()}
    authors = [person["name"] for person in project.get("authors", []) if "name" in person]

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    root_lock = lock["packages"][""]
    require(project["name"] == desktop["productName"].lower(), "Python and desktop product names differ.")
    require(desktop["name"] == root_lock["name"] == lock["name"], "Desktop package lock has a different package name.")
    require(re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", project["version"]),
            "Native installers and stable release feeds require a three-part release version.")
    require(project["version"] == desktop["version"] == root_lock["version"] == lock["version"], "Release versions differ.")
    require(project["description"] == desktop["description"], "Python and desktop product descriptions differ.")
    require(desktop["author"] in authors, "Desktop publisher is missing from Python project authors.")
    require(isinstance(project.get("license"), str) and desktop["license"] == project["license"] == root_lock.get("license"),
            "Python, desktop and lockfile license declarations differ.")
    require(desktop["homepage"] == urls.get("homepage"), "Desktop homepage is missing from Python project URLs.")
    require(desktop["repository"]["url"].removeprefix("git+").removesuffix(".git") == urls.get("repository"),
            "Python and desktop source repositories differ.")
    require(desktop["bugs"]["url"] == urls.get("issues"), "Desktop issue tracker is missing from Python project URLs.")
    require(desktop["copyright"] in (root / "LICENSE").read_text(encoding="utf-8").replace("(c)", "©"),
            "Desktop legal copyright differs from the root LICENSE.")
    require(json.loads((root / "desktop/app/release.json").read_text(encoding="utf-8")) == {"manifest": None, "publicKey": None},
            "Keep the source release channel disabled. Inject public distribution configuration at build time.")
    return project["name"], project["version"]


if __name__ == "__main__":
    try:
        name, version = check()
    except (ValueError, OSError, KeyError) as error:
        raise SystemExit(str(error))
    print(f"Verified {name} {version} release metadata.")
