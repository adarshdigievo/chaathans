"""Stream a task file from the same handle that passed the workspace checks."""

import os
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote

from fastapi.responses import StreamingResponse

from . import project_inspect


def _chunks(stream, info):
    remaining = info.st_size
    while remaining:
        chunk = stream.read(min(remaining, 256 * 1024))
        if not chunk:
            raise OSError("The file was truncated during download.")
        remaining -= len(chunk)
        if not remaining:
            # Withhold the last chunk if the source changed. A short response
            # must not look like a successful download to the client.
            current = os.fstat(stream.fileno())
            if current.st_size != info.st_size or current.st_mtime_ns != info.st_mtime_ns:
                raise OSError("The file changed during download.")
        yield chunk


class TaskFileDownload(StreamingResponse):
    def __init__(self, root, path):
        # Open before sending headers so invalid paths still return a 404.
        with ExitStack() as files:
            stream, info = files.enter_context(project_inspect.open_project_file(root, path))
            super().__init__(
                _chunks(stream, info),
                media_type="application/octet-stream",
                headers={
                    "Content-Length": str(info.st_size),
                    "Content-Disposition": "attachment; filename*=UTF-8''" + quote(Path(path).name, safe=""),
                },
            )
            self.files = files.pop_all()

    async def __call__(self, scope, receive, send):
        # Close even if the user cancels or sending a chunk fails.
        with self.files:
            await super().__call__(scope, receive, send)
