"""On-demand Playwright and a checksum-pinned Chromium inside a disposable Linux worker."""

import asyncio
import hashlib
import os
import tempfile
from pathlib import Path

from . import review_engine
from .acp_registry_install import open_download
from .pr_checks import RunnerUnavailable

VERSION = "158.0.1"
PACKS = {
    "aarch64": (
        "arm64",
        69795840,
        "30000a9cf258b2d933cb2a319325d8625281be2bbf97b239445e5119310a5956",
    ),
    "x86_64": (
        "x64",
        76482560,
        "7974ca7a4afb807d6f83dbceb7f1635cd5d06bdff656c26a13f2c71c98a55801",
    ),
}
GUEST = "/tmp/chaathans-browser"
LAUNCH = """module.exports = async () => {
    process.env.AWS_EXECUTION_ENV = "AWS_Lambda_nodejs22.x";
    const {default: chromium} = await import("@sparticuz/chromium-min");
    const executablePath = await chromium.executablePath(__dirname);
    return require("playwright-core").chromium.launch({executablePath, args: chromium.args});
};
"""


def browser_pack(root, arch):
    if arch not in PACKS:
        raise RunnerUnavailable("This Linux CPU has no supported browser pack.")
    target, size, digest = PACKS[arch]
    name = f"chromium-v{VERSION}-pack.{target}.tar"
    cache = root / name

    def valid(path):
        if not path.is_file() or path.stat().st_size != size:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest

    if not valid(cache):
        url = (
            f"https://github.com/Sparticuz/chromium/releases/download/v{VERSION}/{name}"
        )
        with tempfile.TemporaryDirectory(dir=root) as directory:
            staged = Path(directory) / name
            with (
                open_download(url, timeout=90) as response,
                staged.open("xb") as output,
            ):
                while chunk := response.read(1024 * 1024):
                    if output.tell() + len(chunk) > size:
                        raise RunnerUnavailable(
                            "The browser download exceeded its pinned size."
                        )
                    output.write(chunk)
            if not valid(staged):
                raise RunnerUnavailable("The browser download failed its checksum.")
            os.replace(staged, cache)
    return cache


async def prepare(worker):
    run = review_engine.command
    _, arch, _ = await run(worker.command_args(["uname", "-m"]), worker.root)
    pack = await asyncio.to_thread(browser_pack, worker.root, arch.decode().strip())
    # Only the fixed distribution is streamed into the guest. Host caches, profiles,
    # cookies and browser credentials are outside its filesystem.
    with pack.open("rb") as stream:
        await run(
            worker.command_args(["sh", "-c", f"mkdir {GUEST} && tar -xf - -C {GUEST}"]),
            worker.root,
            input_file=stream,
            seconds=120,
        )
    await run(
        worker.command_args(
            [
                "npm",
                "install",
                "--prefix",
                GUEST,
                "--no-audit",
                "--no-fund",
                "--ignore-scripts",
                f"@sparticuz/chromium-min@{VERSION}",
                "playwright-core@1.65.2",
            ]
        ),
        worker.root,
        seconds=180,
    )
    launcher = GUEST + "/launch.cjs"
    await run(
        worker.command_args(["sh", "-c", 'cat > "$1"', "sh", launcher]),
        worker.root,
        data=LAUNCH.encode(),
    )
    return launcher
