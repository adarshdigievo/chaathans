"""Measure one scheduler pass on real SQLite workspaces. Run with uv run python."""
import argparse
import asyncio
import json
import platform
import statistics
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from chaathans.host import Host
from chaathans.store import Store


class TickTimer(asyncio.Event):
    def __init__(self, count):
        super().__init__()
        self.remaining = count
        self.samples = []

    def clear(self):
        self.started = time.perf_counter_ns()
        super().clear()

    async def wait(self):
        self.samples.append((time.perf_counter_ns() - self.started) / 1_000_000)
        self.remaining -= 1
        if self.remaining == 0:
            raise asyncio.CancelledError
        await asyncio.sleep(0)


async def measure(folder, count, ticks, paused=False):
    with closing(Store(folder / "profile")) as store:
        if paused:
            store.set_setting("preferences", {"initiative": "no"})
        project = store.add("project", name="SDK", path=str(folder), role="Contributor")
        with store.transaction():
            for i in range(count):
                store.add("watch", name=f"Contract {i}", kind="local", path=f"schema-{i}.json",
                          project_id=project["id"], enabled=True, last_status="baseline",
                          next_check_at="2000-01-01T00:00:00+00:00" if paused else "2099-01-01T00:00:00+00:00",
                          interval_seconds=300)
        host = Host(store, None)
        host.role_watches.checked[project["id"]] = ((str(folder), "Contributor", True), time.monotonic())
        timer = TickTimer(ticks + 1)
        host.wake = timer
        try:
            await host.loop()
        except asyncio.CancelledError:
            if timer.remaining:
                raise
        finally:
            await host.stop()
        samples = sorted(timer.samples[1:])
        return {"watches": count, "passes": ticks, "median_ms": statistics.median(samples),
                "p95_ms": samples[(95 * ticks + 99) // 100 - 1], "runs": len(store.items("run"))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=int, nargs="+", default=[0, 100, 1000, 5000])
    parser.add_argument("--ticks", type=int, default=100)
    parser.add_argument("--paused", action="store_true", help="All watches are due with global initiative turned off.")
    options = parser.parse_args()
    if options.ticks < 1 or min(options.counts) < 0:
        parser.error("Use positive ticks and nonnegative watch counts.")
    for size in options.counts:
        with TemporaryDirectory() as tmp:
            result = asyncio.run(measure(Path(tmp), size, options.ticks, options.paused))
        print(json.dumps({"system": platform.system(), "machine": platform.machine(), **result}), flush=True)
