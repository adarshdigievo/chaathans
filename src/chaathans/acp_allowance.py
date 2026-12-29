"""Read account limits from signed-in provider CLIs without starting a model turn."""

import asyncio
import contextlib
import json
import math
import os
import signal
import stat
import subprocess
import tempfile
import time
from datetime import UTC, date, datetime
from pathlib import Path

from . import __version__
from .account_usage import UsageUnsupported
from .acp_transport import process_group, stop_process_group


def event(provider, windows, source):
    if not windows:
        return None
    return {
        "type": "allowance",
        "provider": provider,
        "observed_at": time.time(),
        "windows": windows,
        "source": source,
        # The Windows CLI selects its current login again at session start.
        # A balance can inform the user, but cannot bind unattended work
        # to the account that supplied it.
        **({"reset_eligible": False} if os.name == "nt" and provider in ("codex", "claude") else {}),
    }


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def window(name, used, resets, duration=None):
    item = {"name": str(name)}
    if number(used) and 0 <= used <= 100:
        item.update(
            remaining_percent=100 - used,
            status="exhausted" if used >= 100 else "allowed",
        )
    if isinstance(resets, str):
        with contextlib.suppress(ValueError, OverflowError, OSError):
            parsed = datetime.fromisoformat(resets)
            if parsed.tzinfo:
                resets = parsed.timestamp()
    if number(resets) and resets > 0:
        item["resets_at"] = int(resets)
    if number(duration) and duration > 0:
        item["duration_minutes"] = duration
    return item if "remaining_percent" in item or "resets_at" in item else None


def codex_event(data):
    by_id = data.get("rateLimitsByLimitId") or {"codex": data.get("rateLimits")}
    windows = []
    for key, limits in by_id.items():
        if not isinstance(limits, dict):
            continue
        for tier in ("primary", "secondary"):
            raw = limits.get(tier)
            if isinstance(raw, dict) and (
                item := window(
                    f"{key}/{tier}",
                    raw.get("usedPercent"),
                    raw.get("resetsAt"),
                    raw.get("windowDurationMins"),
                )
            ):
                windows.append(item)
    return event("codex", windows, "Codex account/rateLimits/read")


def claude_event(data):
    windows = []
    for key, raw in data.items():
        if (
            key
            in {
                "five_hour",
                "seven_day",
                "seven_day_oauth_apps",
                "seven_day_opus",
                "seven_day_sonnet",
            }
            and isinstance(raw, dict)
            and (item := window(key, raw.get("utilization"), raw.get("resets_at")))
        ):
            windows.append(item)
        if key == "model_scoped" and isinstance(raw, list):
            for model in raw:
                if isinstance(model, dict) and (
                    item := window(
                        model.get("display_name", "model"),
                        model.get("utilization"),
                        model.get("resets_at"),
                    )
                ):
                    windows.append(item)
    return event("claude", windows, "Claude Code /usage")


def claude_rate_update(raw):
    if not isinstance(raw, dict) or raw.get("status") not in {
        "allowed_warning",
        "allowed",
        "rejected",
    }:
        return None
    # This event and the structured /usage response have different units. Only
    # the latter's documented percentage is exposed as remaining_percent.
    name = raw.get("rateLimitType")
    if not name:
        return None
    item = {
        "name": name,
        "status": {
            "rejected": "exhausted",
            "allowed_warning": "warning",
            "allowed": "allowed",
        }[raw["status"]],
    }
    if number(raw.get("resetsAt")):
        item["resets_at"] = int(raw["resetsAt"])
    return event("claude", [item], "Claude ACP rate-limit event")


def copilot_event(data):
    snapshots = data.get("quotaSnapshots")
    if not isinstance(snapshots, dict):
        return None
    windows = []
    # Put the plan entitlement first, ahead of chat/completion entitlements.
    order = sorted(snapshots, key=lambda key: (key != "premium_interactions", key))
    for name in order:
        raw = snapshots[name]
        if not isinstance(raw, dict):
            continue
        unlimited = raw.get("isUnlimitedEntitlement") is True or raw.get("entitlementRequests") == -1
        remaining = raw.get("remainingPercentage")
        used = 100 - remaining if number(remaining) and not unlimited else None
        label = "ai_credits" if name == "premium_interactions" and raw.get("tokenBasedBilling") else name
        item = window(label, used, raw.get("resetDate"))
        if unlimited:
            item = {**(item or {"name": label}), "status": "unlimited"}
            # Some CLI versions use the instant of retrieval as a placeholder.
            if item.get("resets_at", 0) <= time.time():
                item.pop("resets_at", None)
        elif item and "remaining_percent" in item:
            item["remaining_percent"] = remaining
        if item:
            windows.append(item)
    return event("copilot", windows, "Copilot account.getQuota")


def copilot_subscription(data, login):
    if not isinstance(data, dict) or str(data.get("login", "")).casefold() != login.casefold():
        return None
    snapshots = data.get("quota_snapshots")
    if not isinstance(snapshots, dict):
        return None
    period_end = data.get("quota_reset_date_utc")
    if not period_end and isinstance(data.get("quota_reset_date"), str):
        with contextlib.suppress(ValueError):
            period_end = datetime.combine(date.fromisoformat(data["quota_reset_date"]), datetime.min.time(), UTC).timestamp()
    windows = []
    for name in sorted(snapshots, key=lambda key: (key != "premium_interactions", key)):
        raw = snapshots[name]
        if not isinstance(raw, dict):
            continue
        unlimited = raw.get("unlimited") is True or raw.get("entitlement") == -1
        remaining = raw.get("percent_remaining")
        reset = raw.get("quota_reset_at") or period_end
        used = 100 - remaining if number(remaining) and not unlimited else None
        item = window(name, used, reset) or {"name": name}
        if unlimited:
            item["status"] = "unlimited"
        elif "remaining_percent" in item:
            item["remaining_percent"] = remaining
        if name == "premium_interactions" and raw.get("token_based_billing", data.get("token_based_billing")) is True:
            item["name"] = "ai_credits"
            credits = raw.get("credits_used")
            if number(credits) and credits >= 0:
                item["credits_used"] = credits
        if "status" in item or "credits_used" in item:
            windows.append(item)
    return event("copilot", windows, "GitHub Copilot subscription")


def github_subscription(gh, login, directory, env):
    # gh retains ownership of its credential. Keep only subscription fields and
    # bind the response login before exposing any account data.
    fields = "{login, quota_reset_date, quota_reset_date_utc, token_based_billing, quota_snapshots}"
    try:
        result = subprocess.run(
            [gh, "api", "--hostname", "github.com", "/copilot_internal/user", "--jq", fields],
            cwd=directory, env={**env, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=4, check=True,
        )
        return copilot_subscription(json.loads(result.stdout), login)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


async def copilot_quota(cli, directory):
    from . import copilot_adapter
    from .agent_runtime import executable

    argv, env, opts = copilot_adapter.launch(cli, directory, directory)
    argv[argv.index("--acp")] = "--headless"
    selected = copilot_adapter.selected_account()
    if not selected:
        return None
    if gh := executable("gh"):
        gh_env = {**env, **{k: os.environ[k] for k in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME") if k in os.environ}}
        report = await asyncio.to_thread(github_subscription, gh, selected["login"], directory, gh_env)
        if report:
            return report
    # With no matching gh subscription, ask the Copilot CLI itself. Its SDK
    # reports entitlements but can omit credit use on token-based plans.
    process = await asyncio.create_subprocess_exec(
        *argv, cwd=opts["cwd"], env=env, stdin=-1, stdout=-1, stderr=-3, **process_group()
    )
    async def rpc(identifier, method):
        body = json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": {}}).encode()
        process.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        await process.stdin.drain()
        for _ in range(12):
            header = await process.stdout.readuntil(b"\r\n\r\n")
            headers = dict(line.split(b":", 1) for line in header.lower().splitlines() if b":" in line)
            size = int(headers.get(b"content-length", b"0"))
            if not 0 < size <= 262144:
                return {}
            reply = json.loads(await process.stdout.readexactly(size))
            if reply.get("id") == identifier:
                return reply.get("result") or {}
        return {}

    try:
        auth = await rpc(1, "auth.getStatus")
        host = str(auth.get("host", "")).lower().removeprefix("https://").rstrip("/")
        if (not auth.get("isAuthenticated") or host != "github.com"
                or str(auth.get("login", "")).casefold() != selected["login"].casefold()):
            return None
        return copilot_event(await rpc(2, "account.getQuota"))
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 1)
        except TimeoutError:
            # This restricted CLI performs only two account RPCs, with no tool sessions or children.
            if os.name == "posix":
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            else:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            await process.wait()


def probe_records():
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    # The desktop migrator must be able to publish ChaathansData atomically.
    return local / ".Chaathans-usage-probes"


def record_stage(pending, stage):
    # A redirected login can disappear before the next launch. Persist only
    # the location and filesystem identity of our new, empty directory.
    from .windows_data import check_path

    records = probe_records()
    records.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_path(records)
    info = check_path(pending)
    if not info.st_ino or not stage.is_absolute() or len(stage.drive) != 2:
        raise RuntimeError("The usage directory has no stable file ID.")
    record = json.dumps([str(stage), info.st_dev, info.st_ino]).encode()
    if len(record) > 32768:
        raise RuntimeError("The usage directory path is too long to recover.")
    with tempfile.NamedTemporaryFile(dir=records, suffix=".pending", delete=False) as file:
        name = Path(file.name)
        file.write(record)
        file.flush()
        os.fsync(file.fileno())
    ticket = name.with_suffix(".json")
    name.rename(ticket)
    return ticket


def registered_stages():
    from .windows_data import check_path

    records = probe_records()
    with contextlib.suppress(OSError, RuntimeError):
        check_path(records)
        for ticket in records.glob("*.json"):
            with contextlib.suppress(OSError, RuntimeError, ValueError, TypeError, OverflowError):
                info = check_path(ticket)
                if info.st_nlink != 1 or not stat.S_ISREG(info.st_mode) or info.st_size > 32768:
                    continue
                name, device, inode = json.loads(ticket.read_bytes())
                if not isinstance(name, str) or type(device) is not int or type(inode) is not int or not inode:
                    continue
                stage = Path(name)
                if (stage.is_absolute() and len(stage.drive) == 2 and ".." not in stage.parts
                        and stage.name == "probe" and stage.parent.name == ".chaathans-usage"):
                    yield ticket, stage, (device, inode)


def clear_probe(stage):
    from .windows_data import check_path, remove_stage

    for entry in stage.iterdir():
        if entry.name == "auth.json" and entry.is_symlink():
            # Unlink the staged login itself, never traverse its target.
            entry.unlink()
        elif stat.S_ISDIR(check_path(entry).st_mode):
            remove_stage(entry)
        else:
            unlink_probe_file(entry)


def delete_probe(stage, expected, *, recovery=False):
    from .windows_data import check_path
    from .windows_probe import pinned_directory

    check_path(stage.parent)
    with pinned_directory(stage) as opened:
        info = check_path(stage)
        if (not stat.S_ISDIR(opened.st_mode) or not os.path.samestat(opened, info)
                or (opened.st_dev, opened.st_ino) != expected):
            raise RuntimeError("The recorded usage directory was replaced.")
        if recovery:
            # Preserve other files on sign-out. A nonempty directory keeps
            # its ticket until the next regular probe can reclaim it.
            unlink_probe_file(stage / "auth.json")
        else:
            clear_probe(stage)


def remove_registered_stage(stage):
    # Caller holds the lease. Select the matching record again on each retry.
    from .windows_data import check_path

    for ticket, folder, identity in registered_stages():
        if folder == stage:
            check_path(stage.parent)
            current = stage.lstat()
            if identity == (current.st_dev, current.st_ino):
                delete_probe(stage, identity)
                ticket.unlink(missing_ok=True)
                return
    raise RuntimeError("Cannot verify the existing usage directory.")


def unlink_probe_file(path):
    from .windows_data import check_path

    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        info = check_path(path)
        # A read-only hard link protects the original login, too. Only a
        # private file left behind after login rotation can be made writable.
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY):
            raise
        path.chmod(info.st_mode | stat.S_IWRITE)
        path.unlink()


@contextlib.contextmanager
def windows_probe_path(parent, *, expected=None):
    if parent is None:
        yield tempfile.mkdtemp(prefix="chaathans-allowance-")
        return
    from .store import lock_workspace
    from .windows_data import check_path, remove_stage

    # One recovery slot per resolved login directory. The lease is separate
    # from the CLI home so a crash releases it without losing the marker.
    root = parent / ".chaathans-usage"
    marker = root / "owner"
    stage = root / "probe"
    signature = b"Chaathans Codex usage v1"
    # A redirected volume may be offline. Let missing paths fail recovery
    # so the caller keeps its record until the slot can be inspected.
    if expected is None and not root.exists():
        # Only publish a fully marked slot. Windows rename cannot overwrite
        # another host's directory if it wins the race.
        pending = Path(tempfile.mkdtemp(prefix=".chaathans-usage-init-", dir=parent))
        try:
            with (pending / "owner").open("xb") as stream:
                stream.write(signature)
                stream.flush()
                os.fsync(stream.fileno())
            pending.rename(root)
        except FileExistsError:
            remove_stage(pending)
        except BaseException:
            remove_stage(pending)
            raise
    check_path(root)
    if check_path(marker).st_nlink != 1:
        raise RuntimeError("Unexpected usage probe marker.")
    with marker.open("r+b") as lease:
        lock_workspace(lease)
        if lease.read(len(signature) + 1) != signature:
            raise RuntimeError("Unknown usage probe marker.")
        if expected is not None:
            # A crash between registration and rename leaves no published
            # probe. Retire its ticket only under the verified owner lease.
            try:
                stage.lstat()
            except FileNotFoundError:
                check_path(root)
            else:
                delete_probe(stage, expected, recovery=True)
            yield None
            return
        if stage.exists():
            remove_registered_stage(stage)
        # Register the final path with the empty directory's stable file ID
        # before exposing it. A crash before publication can only strand an
        # empty, uniquely named directory, never an unregistered probe.
        pending = Path(tempfile.mkdtemp(prefix="probe-init-", dir=root))
        try:
            ticket = record_stage(pending, stage)
            try:
                pending.rename(stage)
            except OSError:
                ticket.unlink(missing_ok=True)
                raise
        except BaseException:
            with contextlib.suppress(OSError):
                pending.rmdir()
            raise
        yield str(stage)


def recover_windows_probe():
    # The login may have moved or disappeared. Only the exact recorded slot
    # under its original owner lease is eligible for recovery.
    for ticket, stage, identity in registered_stages():
        with contextlib.suppress(OSError, RuntimeError):
            with windows_probe_path(stage.parent.parent, expected=identity):
                pass
            ticket.unlink(missing_ok=True)


def windows_login(auth_file):
    if not auth_file.is_file():
        recover_windows_probe()
        return None
    resolved = auth_file.resolve(strict=True)
    if resolved.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
        recover_windows_probe()
        return None
    return resolved


@contextlib.asynccontextmanager
async def probe_directory(parent):
    if os.name != "nt":
        with tempfile.TemporaryDirectory(prefix="chaathans-allowance-") as tmp:
            yield tmp
        return
    from .windows_data import remove_stage

    # TemporaryDirectory can chmod the target of a hard link during cleanup.
    remove_directory = remove_registered_stage if parent is not None else remove_stage

    async def remove(tmp):
        # Job termination can briefly leave the last child's cwd locked.
        for delay in (0.01, 0.03, 0.1, 0.25, 0.5):
            try:
                await asyncio.to_thread(remove_directory, Path(tmp))
                return
            except OSError as error:
                if getattr(error, "winerror", None) not in (5, 32, 145):
                    raise
                await asyncio.sleep(delay)
        try:
            await asyncio.to_thread(remove_directory, Path(tmp))
        except PermissionError:
            # A login made read-only during the query protects both names.
            # Keep the recovery record and never chmod the owner's file.
            def protected_login():
                from .windows_data import check_path
                info = check_path(Path(tmp) / "auth.json")
                return info.st_nlink > 1 and info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY

            if parent is None or not await asyncio.to_thread(protected_login):
                raise

    # Shield entry too. Cancellation must not release the lease while a
    # background operation is still publishing or cleaning the slot.
    stack = contextlib.ExitStack()
    tmp = None

    async def enter():
        nonlocal tmp
        tmp = await asyncio.to_thread(stack.enter_context, windows_probe_path(parent))

    async def close():
        try:
            if tmp is not None:
                await remove(tmp)
        finally:
            await asyncio.to_thread(stack.close)

    try:
        await finish_cleanup(enter())
        yield tmp
    finally:
        await finish_cleanup(close())


async def stop_probe(process, job=None):
    if job is not None:
        from . import windows_probe
        windows_probe.close(job)
    if stdin := getattr(process, "stdin", None):
        with contextlib.suppress(OSError):
            stdin.close()

    async def discard_output():
        # An oversized response can pause the pipe. asyncio may then keep
        # wait() pending even after the OS has terminated the entire job.
        if process.stdout is not None:
            try:
                async with asyncio.timeout(2):
                    while await process.stdout.read(65536):
                        pass
            except (TimeoutError, OSError):
                # An unrelated descendant can retain a writer after the
                # process group exits. StreamReader has no public close().
                transport = getattr(process.stdout, "_transport", None)
                if transport is not None:
                    transport.close()

    async def reap():
        stop = process.wait() if job is not None else stop_process_group(process)
        await asyncio.gather(stop, discard_output())

    await finish_cleanup(reap())


async def finish_cleanup(operation):
    teardown = asyncio.create_task(operation)
    # The outer usage timeout can fire while the CLI is already shutting down.
    # Keep the directory alive until the child has actually been reaped.
    cancelled = None
    while not teardown.done():
        try:
            await asyncio.shield(teardown)
        except asyncio.CancelledError as exc:
            cancelled = exc
    teardown.result()
    if cancelled is not None:
        raise cancelled


async def spawn_reader(*argv, **kwargs):
    if os.name == "nt":
        from .windows_probe import gated_command
        argv = gated_command(argv)
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    return await asyncio.create_subprocess_exec(*argv, **kwargs)


async def inspect(provider, cli, node, agents, env, auth_file):
    if provider == "copilot":
        with tempfile.TemporaryDirectory(prefix="chaathans-quota-") as tmp:
            try:
                async with asyncio.timeout(12):
                    return await copilot_quota(cli, Path(tmp))
            except (OSError, ValueError, KeyError, RuntimeError, EOFError, asyncio.LimitOverrunError, TimeoutError):
                return None
    if not cli or provider not in ("claude", "codex") or os.name not in ("nt", "posix"):
        return None
    if provider == "codex" and os.name != "nt" and not auth_file.is_file():
        return None
    # Keep the leased Windows probe location so abandoned stages from
    # previous versions are reclaimed before checking the login.
    parent = None
    if provider == "codex" and os.name == "nt":
        auth_file = await asyncio.to_thread(windows_login, auth_file)
        if auth_file is None:
            return None
        parent = auth_file.parent
    async with probe_directory(parent) as tmp:
        if provider == "codex":
            link = Path(tmp) / "auth.json"
            if os.name == "nt":
                # Even a read-only account query may refresh the sign-in.
                # Codex cannot replace a multiply linked Windows account file.
                try:
                    if (await asyncio.to_thread(auth_file.stat)).st_nlink != 1:
                        raise UsageUnsupported(
                            "The Codex sign-in has a hard link. Close other Codex sessions, "
                            "sign out of Codex and sign in again to check usage."
                        )
                    await finish_cleanup(asyncio.to_thread(link.symlink_to, auth_file))
                except OSError as exc:
                    if getattr(exc, "winerror", None) == 1314 or isinstance(exc, PermissionError):
                        raise UsageUnsupported(
                            "Codex usage requires permission to create symbolic links. "
                            "Check Windows Developer Mode and folder permissions."
                        ) from exc
                    return None
            else:
                link.symlink_to(auth_file.absolute())
            env.update(CODEX_HOME=tmp, HOME=tmp)
            argv = [cli, "app-server", "--listen", "stdio://"]
        else:
            env.update(CLAUDE_CODE_SAFE_MODE="1", DISABLE_AUTOUPDATER="1")
            argv = [
                node,
                str(Path(__file__).with_name("claude_usage.cjs")),
                str(agents),
                cli,
            ]
        process = job = None
        launch = process_group()
        try:
            async with asyncio.timeout(12):
                process = await spawn_reader(
                    *argv,
                    cwd=tmp,
                    env=env,
                    stdin=-1,
                    stdout=-1,
                    stderr=-3,
                    **launch,
                )
                if os.name == "nt":
                    from . import windows_probe
                    job = windows_probe.start(process.pid)
                    process.stdin.write(b"!")
                    await process.stdin.drain()
                if provider == "claude":
                    process.stdin.close()
                    stdout = bytearray()
                    while chunk := await process.stdout.read(8192):
                        stdout.extend(chunk)
                        if len(stdout) > 262144:
                            return None
                    raw = json.loads(stdout)
                    return claude_event(raw) if isinstance(raw, dict) else None

                async def rpc(identifier, method, params):
                    process.stdin.write(
                        json.dumps(
                            {"id": identifier, "method": method, "params": params}
                        ).encode()
                        + b"\n"
                    )
                    await process.stdin.drain()
                    for _ in range(16):
                        line = await process.stdout.readline()
                        if not line:
                            break
                        msg = json.loads(line)
                        if msg.get("id") == identifier:
                            return msg.get("result", {})
                    return {}

                await rpc(
                    1,
                    "initialize",
                    {
                        "clientInfo": {"name": "chaathans", "version": __version__},
                        "capabilities": {"experimentalApi": True},
                    },
                )
                process.stdin.write(b'{"method":"initialized"}\n')
                account = (await rpc(2, "account/read", {"refreshToken": False})).get("account")
                if not isinstance(account, dict) or account.get("type") != "chatgpt":
                    return None
                return codex_event(await rpc(3, "account/rateLimits/read", {}))
        except (OSError, ValueError, TypeError, TimeoutError, KeyError):
            return None
        finally:
            if process and (os.name == "posix" or job is not None or process.returncode is None):
                await stop_probe(process, job)
