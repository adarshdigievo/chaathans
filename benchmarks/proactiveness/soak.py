"""Exercise unattended checks on wall-clock time, including owner pauses and host restarts."""
import argparse
import asyncio
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import platform
import statistics
import tempfile
import time

from chaathans.host import Host
from chaathans.models import WatchCreate
from chaathans.store import Store


async def exercise(root, seconds, interval, watch_count):
    project = root / "sdk"
    project.mkdir()
    counters = Counter()
    latencies = []
    pending = {}
    start = time.monotonic()
    ids = []
    examples = []
    with closing(Store(root / "profile")) as db:
        db.set_setting("preferences", {"initiative": "low", "auto_suggestions": False})
        owner = db.add("project", path=str(project), name="Local producer", role="Contributor")
        host = Host(db, None)
        for i in range(watch_count):
            schema = project / f"contract-{i}.json"
            schema.write_text('{"type":"object","required":["seq"]}')
            example = project / f"event-{i}.json"
            example.write_text('{"seq":0}')
            examples.append(example)
            watch = await host.watches.create(WatchCreate(project_id=owner["id"], path=schema.name,
                                                         sample_path=example.name, interval_seconds=interval))
            ids.append(watch["id"])
        def attach(current):
            callback = current.watches.on_checked
            def checked(result):
                callback(result)
                counters["checks"] += 1
                w = result["watch"]
                if w["id"] in pending:
                    revision, expected, at = pending[w["id"]]
                    proof = w.get("example_check") or {}
                    if (proof.get("sample_hash"), proof.get("outcome")) == (revision, expected):
                        latencies.append(time.monotonic() - at)
                        del pending[w["id"]]
            current.watches.on_checked = checked
            current.start()
        attach(host)
        event = 0
        period = max(2 * interval, 30)
        end = start + seconds
        try:
            while time.monotonic() + 2 * interval + 5 < end:
                index = event % watch_count
                key = ids[index]
                if event and event % 20 == 0:
                    await host.stop()
                    host = Host(db, None)
                    attach(host)
                    counters["host_restarts"] += 1
                paused = event % 12 == 6
                if paused:
                    db.update("watch", key, enabled=False)
                content = json.dumps({"id" if event % 3 == 0 else "seq": event + 1})
                expected = "failed" if event % 3 == 0 else "passed"
                examples[index].write_text(content)
                at = time.monotonic()
                if paused:
                    old = db.get("watch", key)["last_checked_at"]
                    await asyncio.sleep(interval + 1)
                    assert db.get("watch", key)["last_checked_at"] == old
                    db.update("watch", key, enabled=True)
                    host.wake.set()
                    counters["pauses"] += 1
                    at = time.monotonic()
                pending[key] = (hashlib.sha256(content.encode()).hexdigest(), expected, at)
                counters["changes"] += 1
                event += 1
                await asyncio.sleep(min(period, max(0, end - time.monotonic())))
                if key in pending:
                    raise AssertionError(f"missed {expected} producer receipt on event {event}")
                if event % 20 == 0:
                    print(json.dumps({"progress": dict(counters), "elapsed_s": round(time.monotonic()-start)}), flush=True)
            if time.monotonic() < end:
                await asyncio.sleep(end - time.monotonic())
            if host.dispatch.done():
                host.dispatch.result()
        finally:
            await host.stop()
        runs = db.items("run")
        assert not pending and not runs and len(latencies) == counters["changes"]
        print(json.dumps({"platform": platform.system(), "seconds": round(time.monotonic() - start, 2),
                          **counters, "agent_runs": len(runs), "watch_count": watch_count,
                          "median_delivery_s": statistics.median(latencies),
                          "max_delivery_s": max(latencies)}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--watches", type=int, default=12)
    opts = parser.parse_args()
    if opts.seconds < opts.interval * 2 + 10 or opts.interval < 5 or opts.watches < 1:
        parser.error("Allow time for two polls, a minimum five-second interval and at least one watch.")
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(exercise(Path(folder).resolve(), opts.seconds, opts.interval, opts.watches))
