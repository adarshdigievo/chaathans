"""Validate the sdist and the installed wheel in a clean uv-managed environment."""
import argparse
import hashlib
import http.cookiejar
import json
import os
import queue
import subprocess
import tarfile
import tempfile
import threading
import tomllib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser()
parser.add_argument("--dist-dir", type=Path, default=root / "dist")
distribution = parser.parse_args().dist_dir.resolve()
wheel, = distribution.glob("*.whl")
sdist, = distribution.glob("*.tar.gz")
release_version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
web = root / "src/chaathans/web"
assets = sorted(path.relative_to(web).as_posix() for path in web.rglob("*") if path.is_file())
assert "index.html" in assets and any(asset.endswith(".js") for asset in assets)


def wheel_entries(archive):
    with zipfile.ZipFile(archive) as source:
        return {name: hashlib.sha256(source.read(name)).digest() for name in source.namelist()
                if ".dist-info/" not in name}


with tempfile.TemporaryDirectory(prefix="Chaathans wheel ") as temp:
    scratch = Path(temp)
    with tarfile.open(sdist) as archive:
        archive.extractall(scratch, filter="data")
    source, = [item for item in scratch.iterdir() if item.is_dir()]
    # Catch missing test fixtures and imports even when the wheel itself is intact.
    subprocess.run(["uv", "run", "--locked", "--python", "3.13", "pytest", "--collect-only", "-qq"],
                   cwd=source, check=True)
    subprocess.run(["uv", "build", "--wheel", "--no-sources", "--out-dir", str(scratch), str(source)], check=True)
    contents = wheel_entries(wheel)
    assert contents == wheel_entries(scratch / wheel.name), "The wheel rebuilt from the sdist differs."
    for resource in ["workspace_mcp.cjs", "claude_usage.cjs", "claude_history.cjs", "mcp_env.cjs", "adapter-manifest/package.json", "adapter-manifest/package-lock.json"]:
        assert "chaathans/" + resource in contents, f"Wheel lacks {resource}"
    venv = scratch / "venv"
    subprocess.run(["uv", "venv", "--python", "3.13", str(venv)], check=True)
    bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    subprocess.run(["uv", "pip", "install", "--python", str(python), str(wheel)], check=True)
    subprocess.run([str(python), "-Ic",
                    "import yaml; from croniter import croniter; from zoneinfo import ZoneInfo; "
                    "assert croniter.is_valid('0 9 * * 1-5'); assert ZoneInfo('Asia/Kolkata')"], cwd=scratch, check=True)
    cli = bin_dir / ("chaathans.exe" if os.name == "nt" else "chaathans")
    assert subprocess.check_output([str(cli), "--version"], cwd=scratch, text=True).strip() == release_version
    proc = subprocess.Popen([str(cli), "serve", "--host", "127.0.0.1", "--port", "0", "--data-dir", str(scratch/"data")],
                            cwd=scratch, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ,"CHAATHANS_AGENT_UPDATE_CHECKS":"0","CHAATHANS_DESKTOP_CHILD":"1"})
    try:
        lines = queue.Queue()
        threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
        info = json.loads(lines.get(timeout=35))
        assert info["version"] == release_version
        base = "http://127.0.0.1:" + str(info["port"])
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        try:
            client.open(base + "/api/state", timeout=15)
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("The headless state endpoint requires authentication.")
        client.open(info["url"], timeout=15).close()
        with client.open(base + "/api/state", timeout=20) as response:
            assert json.load(response)["projects"] == []
        for item in assets:
            with client.open(base + "/" + item, timeout=10) as response:
                assert response.read() == (web / item).read_bytes(), item
        print(f"Installed {wheel.name}; {len(assets)} client assets match the source build. Sdist rebuild and authenticated host passed.")
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        assert proc.returncode == 0
