"""Run an unchanged project on real timers and measure the scheduler's CPU and delivery."""
import argparse
import asyncio
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import platform
import resource
import statistics
import tempfile
import time

from chaathans.host import Host
from chaathans.store import Store


def percentile(samples, percent):
    return sorted(samples)[(len(samples) * percent + 99) // 100 - 1]


async def measure(root, duration, active, idle, interval):
    project = root / "project"
    project.mkdir()
    body = b'{"type":"integer"}'
    digest = hashlib.sha256(body).hexdigest()
    previous_due = {}
    delivered = Counter()
    lateness = []
    with closing(Store(root / "state")) as store:
        store.set_setting("preferences", {"initiative": "low", "auto_suggestions": False})
        owner = store.add("project", name="SDK", path=str(project), role="Contributor")
        with store.transaction():
            for number in range(active + idle):
                name = f"contract-{number}.json"
                (project / name).write_bytes(body)
                w = store.add("watch", name=name, kind="local", path=name, project_id=owner["id"],
                              interval_seconds=interval, enabled=True, last_hash=digest, last_status="baseline",
                              next_check_at="2099-01-01T00:00:00+00:00")
                if number < active:
                    previous_due[w["id"]] = number * interval / active
        start = datetime.now(timezone.utc)
        with store.transaction():
            for identifier, offset in previous_due.items():
                due = start + timedelta(seconds=offset)
                previous_due[identifier] = due
                store.update("watch", identifier, next_check_at=due.isoformat(timespec="milliseconds"))
        host = Host(store, None)
        callback = host.watches.on_checked
        def receive(result):
            callback(result)
            row = result["watch"]
            identifier = row["id"]
            assert result["status"] == "unchanged" and identifier in previous_due, (result["status"], row.get("last_error"), row.get("name"))
            stamp = datetime.fromisoformat(row["last_checked_at"])
            lateness.append((stamp - previous_due[identifier]).total_seconds())
            previous_due[identifier] = datetime.fromisoformat(row["next_check_at"])
            delivered[identifier] += 1
        host.watches.on_checked = receive
        started_cpu, started = time.process_time(), time.monotonic()
        host.start()
        try:
            while (remaining := started + duration - time.monotonic()) > 0:
                await asyncio.sleep(min(remaining, 120))
                if host.dispatch.done():
                    host.dispatch.result()
        finally:
            await host.stop()
        runtime = time.monotonic() - started
        cpu = time.process_time() - started_cpu
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        all_counts = [delivered[identifier] for identifier in previous_due]
        return {"platform": platform.system(), "seconds": round(runtime, 3), "active": active, "idle": idle,
                "interval_s": interval, "receipts": len(lateness), "distinct": len(delivered),
                "minimum_per_active_watch": min(all_counts), "maximum_per_active_watch": max(all_counts),
                "agent_runs": len(store.items("run")), "cpu_s": round(cpu, 3), "single_core_percent": round(100*cpu/runtime, 3),
                "process_peak_rss_mib": round(rss / (1024**2 if platform.system() == "Darwin" else 1024), 2),
                "lateness_median_s": statistics.median(lateness) if lateness else None,
                "lateness_p95_s": percentile(lateness, 95) if lateness else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=1800)
    parser.add_argument("--active", type=int, default=120)
    parser.add_argument("--idle", type=int, default=880)
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    if args.active < 1 or args.idle < 0 or args.interval < 5 or args.seconds < args.interval:
        parser.error("Provide at least one active watch, a five-second interval and one full polling period.")
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(asyncio.run(measure(Path(folder).resolve(), args.seconds, args.active, args.idle, args.interval))))
