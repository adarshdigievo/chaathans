"""Immutable, host-owned inputs for replaying local checks."""

import hashlib
import os
import re
import tempfile
from pathlib import Path

from .store import Problem


def save(directory, data):
    key = hashlib.sha256(data).hexdigest()
    folder = directory / "artifacts" / key[:2]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / key
    if target.is_file():
        return key
    fd, name = tempfile.mkstemp(dir=folder, prefix=".saving-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    return key


def read(directory, key):
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise Problem(422, "This snapshot identifier is invalid.")
    try:
        body = (directory / "artifacts" / key[:2] / key).read_bytes()
    except OSError as exc:
        raise Problem(409, "A saved snapshot is missing.") from exc
    if hashlib.sha256(body).hexdigest() != key:
        raise Problem(409, "A saved snapshot failed its integrity check.")
    return body
