"""Build a Windows x64 portable package on a host with npm and uv."""
import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

if os.environ.get("CHAATHANS_PUBLIC_BUILD") == "1" or os.environ.get("CHAATHANS_RELEASE_CHANNEL"):
    raise SystemExit("Use native Windows Forge to build a signed release. The portable and NSIS builders produce local packages.")

desktop = Path(__file__).resolve().parents[1]
root = desktop.parent
build = desktop / "build"
cache = build / "windows-cache"
cache.mkdir(parents=True, exist_ok=True)
parser = argparse.ArgumentParser()
parser.add_argument("--use-built-ui", action="store_true", help="Use the existing production UI from the same release build.")
options = parser.parse_args()
package = json.loads((desktop / "package.json").read_text())
python_version = "3.14.10"
node_version = package["devDependencies"]["node"]
electron_version = package["devDependencies"]["electron"]


def fetch(url, digest):
    target = cache / url.rsplit("/", 1)[1]
    if not target.is_file() or sha256(target) != digest:
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as fp:
            partial = Path(fp.name)
        try:
            with urllib.request.urlopen(url, timeout=180) as response, partial.open("wb") as output:
                shutil.copyfileobj(response, output)
            if sha256(partial) != digest:
                raise ValueError(f"Official checksum mismatch for {target.name}")
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    return target


def sha256(file):
    with file.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def run(*args, cwd=root):
    subprocess.run(args, cwd=cwd, check=True)


def verify_pe(file):
    with file.open("rb") as executable:
        assert executable.read(2) == b"MZ", file
        executable.seek(0x3C)
        executable.seek(struct.unpack("<I", executable.read(4))[0])
        assert executable.read(6) == b"PE\0\0\x64\x86", f"Expected Windows x64 PE in {file}"


npm = shutil.which("npm")
if not npm:
    raise RuntimeError("Install npm before preparing the Windows portable package.")
python_zip = fetch(f"https://www.python.org/ftp/python/{python_version}/python-{python_version}-embed-amd64.zip",
                   "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159")
node_zip = fetch(f"https://nodejs.org/dist/v{node_version}/node-v{node_version}-win-x64.zip",
                 "7df0bc9375723f4a86b3aa1b7cc73342423d9677a8df4538aca31a049e309c29")
electron_zip = f"electron-v{electron_version}-win32-x64.zip"
checksums = json.loads((desktop / "node_modules/electron/checksums.json").read_text())
electron_archive = fetch(f"https://github.com/electron/electron/releases/download/v{electron_version}/{electron_zip}", checksums[electron_zip])
if options.use_built_ui:
    if not (root / "src/chaathans/web/index.html").is_file():
        raise SystemExit("Build the production UI before requesting --use-built-ui.")
else:
    run(npm, "run", "build", cwd=root / "ui")
with tempfile.TemporaryDirectory(dir=build, prefix="portable-") as temp:
    stage = Path(temp)
    runtime = stage / "runtime"
    agents = runtime / "agents"
    agents.mkdir(parents=True)
    for name in ("package.json", "package-lock.json"):
        shutil.copy2(root / "agents" / name, agents / name)
    run(npm, "ci", "--os=win32", "--cpu=x64", "--omit=optional", "--ignore-scripts", "--no-audit", "--no-fund", cwd=agents)
    bin_links = agents / "node_modules/.bin"
    if bin_links.exists():
        shutil.rmtree(bin_links)
    with zipfile.ZipFile(node_zip) as archive:
        for name, destination in (("node.exe", "node.exe"), ("LICENSE", "Node-LICENSE")):
            with archive.open(f"node-v{node_version}-win-x64/{name}") as source, (runtime / destination).open("wb") as target:
                shutil.copyfileobj(source, target)
    python = runtime / "python"
    with zipfile.ZipFile(python_zip) as archive:
        archive.extractall(python)
    stdlib, = python.glob("python3??.zip")
    pth, = python.glob("python3??._pth")
    pth.write_text(f"{stdlib.name}\n.\nLib/site-packages\n", encoding="ascii")
    requirements = stage / "requirements.txt"
    run("uv", "export", "--locked", "--no-dev", "--no-emit-project", "--format", "requirements-txt", "--output-file", requirements, "--quiet")
    target = python / "Lib/site-packages"
    flags = ["--target", target, "--python-platform", "x86_64-pc-windows-msvc", "--python-version", python_version,
             "--only-binary", ":all:", "--no-deps"]
    run("uv", "pip", "install", *flags, "--require-hashes", "-r", requirements)
    run("uv", "build", "--wheel", "--no-sources", "--out-dir", stage)
    wheel, = stage.glob("chaathans-*.whl")
    # This pure-Python wheel installs entirely into site-packages. Extracting it
    # keeps the source checkout path out of the portable distribution metadata.
    with zipfile.ZipFile(wheel) as project_wheel:
        if any(".data/" in name for name in project_wheel.namelist()):
            raise ValueError("The portable installer needs an installation scheme for .data entries.")
        project_wheel.extractall(target)
    (target / ".lock").unlink(missing_ok=True)
    # uv-generated command launchers inherit their host platform. The app starts
    # embedded python.exe -m chaathans.cli; portable mode needs no CLI wrappers.
    for wrappers in (target / "bin", target / "Scripts"):
        if wrappers.exists():
            shutil.rmtree(wrappers)
    with zipfile.ZipFile(electron_archive) as electron:
        for origin, name in (("LICENSE", "Electron-LICENSE.txt"), ("LICENSES.chromium.html", "LICENSES.chromium.html")):
            with electron.open(origin) as src, (runtime / name).open("wb") as dest:
                shutil.copyfileobj(src, dest)
    run(sys.executable, desktop / "scripts/release-notices.py", "--runtime", runtime, "--site-packages", target,
        "--python-license", python / "LICENSE.txt")
    run("node", desktop / "scripts/win-packager.mjs", runtime, cache, cwd=desktop)
app = desktop / "out/Chaathans-win32-x64"
run("node", desktop / "scripts/check-win-identity.mjs", "app", app / "Chaathans.exe", cwd=desktop)
embedded = app / "resources/runtime/python/Lib/site-packages"
for name in ("chaathans/web/index.html", "chaathans/workspace_mcp.cjs", "chaathans/claude_usage.cjs", "chaathans/claude_history.cjs", "chaathans/mcp_env.cjs", "tzdata/zoneinfo/Asia/Kolkata"):
    assert (embedded / name).is_file(), name
assert (app / "resources/app.asar").is_file()
assert list((embedded / "pydantic_core").glob("*.pyd")) and list((embedded / "rpds").glob("*.pyd"))
files = [file for file in app.rglob("*") if file.is_file()]
native = [file for file in files if file.suffix.lower() in (".exe", ".dll", ".pyd", ".node")]
for file in native:
    verify_pe(file)
output = desktop / "out/make/zip/win32/x64" / f"Chaathans-{package['version']}-win32-x64-portable.zip"
output.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(output.with_suffix(".partial"), "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
    for file in sorted(files):
        archive.write(file, str(Path("Chaathans") / file.relative_to(app)))
os.replace(output.with_suffix(".partial"), output)
print(f"Verified {len(native)} Windows x64 PE files. {output}\nSHA-256 {sha256(output)}")
