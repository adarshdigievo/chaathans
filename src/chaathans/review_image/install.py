"""Install the release-pinned Linux Copilot CLI in the independent review image."""
import hashlib
import os
import platform
import shutil
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen

PACKAGES = {
    "x86_64": ("x64", "c9ec5266742fda0c9f0bcdf7c68bb5a8cb85780ebbcbf58108f2070fd1f47de6"),
    "aarch64": ("arm64", "64cd036c115c1accb2a4bf5225e2c1656b4afe46554d69004d12ab46b7c45db8"),
}


def main():
    arch, digest = PACKAGES[platform.machine()]
    url = f"https://github.com/github/copilot-cli/releases/download/v1.0.122/copilot-linux-{arch}.tar.gz"
    with tempfile.TemporaryFile() as tmp:
        with urlopen(url, timeout=120) as response:
            shutil.copyfileobj(response, tmp)
        tmp.seek(0)
        if hashlib.file_digest(tmp, "sha256").hexdigest() != digest:
            raise ValueError("The Copilot download did not match the release checksum")
        tmp.seek(0)
        with tarfile.open(fileobj=tmp) as archive:
            binary, = [m for m in archive if m.isfile() and Path(m.name).name == "copilot"]
            with archive.extractfile(binary) as src, open("/usr/local/bin/copilot", "wb") as dest:
                shutil.copyfileobj(src, dest)
    os.chmod("/usr/local/bin/copilot", 0o755)


if __name__ == "__main__":
    main()
