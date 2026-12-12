"""Timestamps reported by native history providers."""

import json
import os
from datetime import UTC, datetime
from uuid import UUID


def native_timestamp(value, *, milliseconds=False):
    """Return an absolute UTC time, or None if the source did not supply one."""
    try:
        if isinstance(value, str):
            if len(value) > 64:
                return None
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                return None
            stamp = stamp.astimezone(UTC)
        elif type(value) in (int, float):
            # Generic adapters may use either Unix seconds or modern Unix milliseconds.
            seconds = value / 1000 if milliseconds or abs(value) >= 100_000_000_000 else value
            stamp = datetime.fromtimestamp(seconds, UTC)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    return stamp.isoformat().replace("+00:00", "Z")


def history_activity(message_dates, session_updated_at, *, last_message_dated=True):
    """Prefer the conversation itself; use the agent's session date for an undated tail."""
    latest_message = max((stamp for stamp in message_dates if stamp), key=datetime.fromisoformat, default=None)
    if latest_message and last_message_dated:
        return latest_message
    session_date = native_timestamp(session_updated_at)
    return max(filter(None, (latest_message, session_date)), key=datetime.fromisoformat, default=None)


def copilot_last_message(root, session_id, cutoff, *, cwd=None, message=None, previous=None):
    """Find the last dated conversation event in a local Copilot snapshot."""
    tail_size = 1024 * 1024
    try:
        if str(UUID(session_id)) != session_id:
            return None
        cutoff_at = datetime.fromisoformat(cutoff)
        path = root / "session-state" / session_id / "events.jsonl"
        if any(p.is_symlink() for p in (path.parent.parent, path.parent, path)) or not path.is_file():
            return None
        with path.open("rb") as stream:
            if cwd is not None or message is not None:
                header = json.loads(stream.readline(64 * 1024))
                if not isinstance(header, dict) or header.get("type") != "session.start":
                    return None
                data = header.get("data")
                if not isinstance(data, dict) or data.get("sessionId") != session_id:
                    return None
                context = data.get("context")
                if cwd is not None and (not isinstance(context, dict) or context.get("cwd") != cwd):
                    return None
            offset = max(0, stream.seek(0, os.SEEK_END) - tail_size)
            stream.seek(offset)
            lines = stream.read(tail_size).splitlines()
        matched_at = None
        previous_checked = False
        expected = (message["role"] + ".message", message["text"]) if message else None
        preceding = (previous["role"] + ".message", previous["text"]) if previous else None
        for line in reversed(lines[1:] if offset else lines):
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict) or event.get("type") not in ("user.message", "assistant.message"):
                continue
            data = event.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("content"), str) or not data["content"].strip():
                continue
            stamp = native_timestamp(event.get("timestamp"))
            if not stamp or datetime.fromisoformat(stamp) > cutoff_at:
                continue
            if message is None:
                return stamp
            actual = (event["type"], data["content"])
            if matched_at is None:
                if actual != expected:
                    return None
                matched_at = stamp
                continue
            if previous is not None and not previous_checked:
                if actual != preceding:
                    return None
                prior_stamp = native_timestamp(previous.get("timestamp"))
                if prior_stamp:
                    return matched_at if prior_stamp == stamp else None
                previous_checked = True
            if actual == expected and stamp != matched_at:
                return None  # Repeated undated text cannot distinguish these occurrences.
        if previous is None or previous_checked:
            return matched_at
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return None
