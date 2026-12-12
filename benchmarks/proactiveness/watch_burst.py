"""Measure real scheduler delivery when many local file checks fall due at once."""
import argparse
import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import platform
import statistics
import tempfile
import time

from chaathans.host import Host
from chaathans.store import Store, now


async def exercise(directory, total, due):
    with closing(Store(directory / "profile")) as store:
        folder = directory / "project"
        folder.mkdir()
        store.set_setting("preferences", {"initiative": "low", "auto_suggestions": False})
        project = store.add("project", name="SDK", role="Contributor", path=str(folder))
        content = b'{"type":"string"}'
        revision = hashlib.sha256(content).hexdigest()
        completions = []
        with store.transaction():
            for i in range(total):
                path = f"schema-{i}.json"
                (folder / path).write_bytes(content)
                store.add("watch", kind="local", name=str(i), project_id=project["id"], path=path,
                          enabled=True, interval_seconds=3600, last_hash=revision, last_status="baseline",
                          next_check_at=now() if i < due else "2099-01-01T00:00:00+00:00")
        store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        wal = store.directory / "workspace.sqlite3-wal"
        peak_wal = 0
        host = Host(store, None)
        done = asyncio.Event()
        original = host.watches.on_checked
        def checked(result):
            nonlocal peak_wal
            original(result)
            peak_wal = max(peak_wal, wal.stat().st_size)
            assert result["status"] == "unchanged"
            completions.append((result["watch"]["id"], time.perf_counter() - start))
            if len(completions) == due:
                done.set()
        host.watches.on_checked = checked
        start = time.perf_counter()
        cpu = time.process_time()
        host.start()
        try:
            await asyncio.wait_for(done.wait(), timeout=300)
        finally:
            await host.stop()
        elapsed = completions[-1][1]
        assert len({identifier for identifier, _ in completions}) == due and not store.items("run")
        return dict(platform=platform.system(), total=total, due=due, checked=len(completions), seconds=elapsed,
                    checks_per_second=due / elapsed, peak_wal_bytes=peak_wal, process_cpu_seconds=time.process_time() - cpu,
                    median_delivery_seconds=statistics.median(t for _, t in completions))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--total", type=int, default=5000)
    parser.add_argument("--due", type=int, default=200)
    opts = parser.parse_args()
    if not 1 <= opts.due <= opts.total:
        parser.error("Choose at least one due watch and enough total watches.")
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(asyncio.run(exercise(Path(temp).resolve(), opts.total, opts.due))))
