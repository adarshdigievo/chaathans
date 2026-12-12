"""Verify the frozen service before Forge spends time creating installers."""

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def check_windows_shell(service):
    with tempfile.TemporaryDirectory(prefix="Chaathans frozen shell ") as directory:
        project = Path(directory).resolve()
        (project / "check.cjs").write_text("require('node:fs').writeFileSync('test.txt', 'ok')")
        env = {**os.environ, "PATH": str(service.parent) + os.pathsep + os.environ["PATH"]}
        with subprocess.Popen(
            [service, "_desktop-shell", project, "38", "20"], cwd=service.parent, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as worker:
            output = bytearray()

            def read():
                while data := worker.stdout.read1(4096):
                    output.extend(data)

            sent = False
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            result = project / "test.txt"
            try:
                for _ in range(450):
                    if worker.poll() is not None or result.exists():
                        break
                    if not sent and b">" in output:
                        worker.stdin.write(json.dumps({"type": "input", "data": "node check.cjs\r"}).encode() + b"\n")
                        worker.stdin.flush()
                        sent = True
                    reader.join(0.1)
            finally:
                worker.stdin.close()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    raise
                reader.join(5)
            if not result.exists() or result.read_bytes() != b"ok":
                print("Frozen shell failed", worker.returncode)
                if os.environ.get("GITHUB_ACTIONS") == "true":
                    print("Test project terminal", worker.stderr.read()[-1200:], bytes(output[-800:]))
                raise RuntimeError("The packaged Windows shell could not run a project command.")
            print("Verified interactive input with the packaged Windows service.")


def main(service, web):
    archive = CArchiveReader(str(service))
    if not (web / "index.html").is_file() or not any((web / "assets").glob("index-*.js")):
        raise ValueError(f"Incomplete frontend in {web}")
    for file in sorted(web.rglob("*")):
        if file.is_file():
            name = "chaathans/web/" + file.relative_to(web).as_posix()
            # PyInstaller records paths in the native platform's format.
            key = name if name in archive.toc else str(Path(name))
            if key not in archive.toc or archive.extract(key) != file.read_bytes():
                raise ValueError(f"Missing or outdated in packaged service: {name}")
    if sys.platform == "win32":
        check_windows_shell(service.resolve())


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
