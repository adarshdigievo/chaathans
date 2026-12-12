"""Check the service binary contains the frontend that Forge just built."""

import sys
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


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


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
