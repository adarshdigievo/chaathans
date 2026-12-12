"""Build the same hash-verified embedded CPython runtime for both Windows installers and the portable ZIP."""

import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

desktop = Path(__file__).resolve().parents[1]
root = desktop.parent
cache = desktop / "build/windows-cache"
python_version = "3.14.10"


def fetch(url, digest):
    cache.mkdir(parents=True, exist_ok=True)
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


def install_python(runtime, stage):
    python_zip = fetch(
        f"https://www.python.org/ftp/python/{python_version}/python-{python_version}-embed-amd64.zip",
        "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159",
    )
    python = stage / "python"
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
    # keeps the source checkout path out of the distribution metadata.
    with zipfile.ZipFile(wheel) as project_wheel:
        if any(".data/" in name for name in project_wheel.namelist()):
            raise ValueError("The Windows installer needs an installation scheme for .data entries.")
        project_wheel.extractall(target)
    (target / ".lock").unlink(missing_ok=True)
    # uv-generated command launchers inherit their host platform. The app starts
    # embedded python.exe -m chaathans.cli and needs no CLI wrappers.
    for wrappers in (target / "bin", target / "Scripts"):
        if wrappers.exists():
            shutil.rmtree(wrappers)
    web = root / "src/chaathans/web"
    for file in web.rglob("*"):
        if file.is_file() and (target / "chaathans/web" / file.relative_to(web)).read_bytes() != file.read_bytes():
            raise ValueError(f"Outdated web asset in the Windows wheel: {file.name}")
    destination = runtime / "python"
    if destination == desktop / "build/runtime/python" and destination.is_dir():
        shutil.rmtree(destination)
    python.rename(destination)
    return destination / "Lib/site-packages"


if __name__ == "__main__":
    runtime = desktop / "build/runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=runtime.parent, prefix="win-") as stage:
        install_python(runtime, Path(stage))
    (runtime / "chaathans-service.exe").unlink(missing_ok=True)
