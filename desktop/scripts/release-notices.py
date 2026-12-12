"""Collect the notices that accompany the installed desktop runtime."""

import argparse
import json
import shutil
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
ROOT = DESKTOP.parent
TEXT_NAMES = ("license", "licence", "copying", "notice", "third-party-notice")
# These npm archives omit their upstream license files.
SUPPLEMENTS = {
    ("@openai/codex", "0.170.0"): ("codex-LICENSE.txt", "codex-NOTICE.txt"),
    ("standardwebhooks", "1.3.0"): ("standardwebhooks-LICENSE.txt",),
}


def section(title, paths):
    parts = [title, "=" * len(title)]
    for path in paths:
        parts.extend((path.name, path.read_text(encoding="utf-8-sig", errors="replace").strip()))
    return "\n\n".join(parts)


def node_notices(root):
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    for relative, entry in sorted(lock["packages"].items()):
        directory = root / relative
        if not relative or entry.get("dev") or not directory.exists():
            continue
        package = json.loads((directory / "package.json").read_text(encoding="utf-8"))
        name, version = package["name"], package["version"]
        paths = sorted(p for p in directory.iterdir() if p.is_file() and p.name.lower().startswith(TEXT_NAMES))
        paths.extend(DESKTOP / "licenses" / file for file in SUPPLEMENTS.get((name, version), ()))
        if not paths:
            raise ValueError(f"Missing license notice for installed dependency {name} {version}")
        yield section(f"{name} {version}", paths)


def python_notices(site_packages):
    packages = metadata.distributions(path=[str(site_packages)]) if site_packages else metadata.distributions()
    for package in sorted(packages, key=lambda dist: dist.metadata["Name"].lower()):
        name = package.metadata["Name"]
        if name.lower() == "chaathans":
            continue
        paths = sorted(package.locate_file(file) for file in package.files or ()
                       if file.name.lower().startswith(TEXT_NAMES)
                       or any(part.lower() == "licenses" for part in file.parts))
        if not paths:
            raise ValueError(f"Missing license notice for Python distribution {name} {package.version}")
        yield section(f"{name} {package.version}", paths)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--frontend-license", type=Path, default=ROOT / "src/chaathans/web/licenses/frontend.txt")
    parser.add_argument("--site-packages", type=Path)
    # Windows distributions can put LICENSE.txt next to python.exe, outside Lib.
    python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    if not python_license.is_file():
        python_license = Path(sys.base_prefix) / "LICENSE.txt"
    parser.add_argument("--python-license", type=Path, default=python_license)
    args = parser.parse_args()
    runtime = args.runtime
    if not args.site_packages:
        electron = DESKTOP / "node_modules/electron/dist"
        for origin, dest in (("LICENSE", "Electron-LICENSE.txt"), ("LICENSES.chromium.html", "LICENSES.chromium.html")):
            shutil.copyfile(electron / origin, runtime / dest)
    if not (runtime / "LICENSES.chromium.html").is_file():
        raise FileNotFoundError("The Chromium notices for the packaged platform are missing.")
    product = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    sections = [
        f"{product['productName']} {product['version']}\n{product['homepage']}\n\n"
        "The Chaathans source uses the MIT License. Each dependency has its own terms. "
        "Chromium notices are in LICENSES.chromium.html in this directory.",
        section("Chaathans", [ROOT / "LICENSE"]),
        section("Electron", [runtime / "Electron-LICENSE.txt"]),
        section("Node.js", [runtime / "Node-LICENSE"]),
        section("Python", [args.python_license]),
        section("Workspace and icons", [args.frontend_license,
                                         DESKTOP / "assets/Lucide-LICENSE",
                                         ROOT / "ui/public/licenses/Lobe-Icons-MIT.txt",
                                         ROOT / "ui/public/licenses/SVGL-MIT.txt"]),
        section("Geist Mono", [ROOT / "ui/public/licenses/Geist-Mono-OFL.txt"]),
        *python_notices(args.site_packages),
        *node_notices(DESKTOP),
        *node_notices(runtime / "agents"),
    ]
    (runtime / "THIRD-PARTY-NOTICES.txt").write_text("\n\n\n".join(sections) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
