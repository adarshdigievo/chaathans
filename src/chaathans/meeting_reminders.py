"""Explicit imports of selected, timed calendar events as local notification-only reminders."""

import hashlib
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from icalendar import Calendar
from pydantic import Field

from .models import Input, Short
from .store import Problem, now


class CalendarFile(Input):
    file_name: Short
    content: str = Field(min_length=1, max_length=131072)
    timezone: Short = "UTC"


class ImportEvents(CalendarFile):
    selected: list[Short] = Field(min_length=1, max_length=24)
    minutes_before: int = Field(default=10, ge=0, le=10080)


def safe_calendar(content):
    # Limit the parser to event metadata. Alarms, attachments, conference
    # URLs, descriptions and custom time-zone rules never enter the host.
    allowed = {"UID", "SUMMARY", "STATUS", "DTSTART", "RRULE", "RDATE", "RECURRENCE-ID"}
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not any(line.upper().strip() == "BEGIN:VCALENDAR" for line in lines):
        raise ValueError("Missing VCALENDAR")
    unfolded = re.sub(r"\n[ \t]", "", "\n".join(lines)).split("\n")
    result = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Chaathans//Meeting import//EN",
    ]
    stack = []
    count = 0
    for line in unfolded:
        key, _, value = line.partition(":")
        prop = key.partition(";")[0].upper()
        if prop == "BEGIN":
            stack.append(value.upper())
            if len(stack) > 8:
                raise ValueError("Calendar nesting limit")
            if stack == ["VCALENDAR", "VEVENT"]:
                count += 1
                if count > 150:
                    raise ValueError("Calendar event limit")
                result.append("BEGIN:VEVENT")
        elif prop == "END":
            if not stack or value.upper() != stack[-1]:
                raise ValueError("Malformed calendar nesting")
            if stack == ["VCALENDAR", "VEVENT"]:
                result.append("END:VEVENT")
            stack.pop()
        elif stack == ["VCALENDAR", "VEVENT"] and prop in allowed:
            # A presence marker suffices to exclude series. Never expand recurrence.
            result.append(
                "RRULE:FREQ=DAILY;COUNT=1"
                if prop in {"RRULE", "RDATE", "RECURRENCE-ID"}
                else line
            )
    if stack:
        raise ValueError("Unclosed calendar component")
    return "\r\n".join([*result, "END:VCALENDAR", ""])


def preview(body):
    try:
        fallback = ZoneInfo(body.timezone)
        calendar = Calendar.from_ical(safe_calendar(body.content.lstrip("\ufeff")))
    except (KeyError, ValueError, TypeError, UnicodeError) as exc:
        raise Problem(
            422,
            "Choose a valid .ics calendar and IANA timezone with at most 150 events.",
        ) from exc
    events = {}
    skipped = 0
    stamp = datetime.now(timezone.utc)
    for event in calendar.walk("VEVENT"):
        uid = str(event.get("UID", ""))
        start = getattr(event.get("DTSTART"), "dt", None)
        if (
            not uid
            or len(uid) > 1024
            or not isinstance(start, datetime)
            or "RRULE" in event
            or str(event.get("STATUS", "")).upper() == "CANCELLED"
        ):
            skipped += 1
            continue
        zone = event["DTSTART"].params.get("TZID")
        if zone or start.tzinfo is None:
            try:
                tz = ZoneInfo(str(zone)) if zone else fallback
            except (ZoneInfoNotFoundError, ValueError):
                skipped += 1
                continue
            raw = start.replace(tzinfo=None)
            start = raw.replace(tzinfo=tz)
            if (
                start.utcoffset() != start.replace(fold=1).utcoffset()
                or start.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
                != raw
            ):
                skipped += 1
                continue
        if start <= stamp:
            skipped += 1
            continue
        key = hashlib.sha256(uid.encode()).hexdigest()
        if key in events:
            raise Problem(
                422,
                "The calendar has multiple active times for the same event. Export the current occurrence.",
            )
        title = " ".join(str(event.get("SUMMARY") or "Meeting").split())[:160]
        events[key] = {
            "key": key,
            "title": title,
            "start": start.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        }
    return {
        "events": sorted(events.values(), key=lambda item: item["start"]),
        "skipped": skipped,
    }


def register(app, db):
    path = "/api/projects/{project_id}/calendar"

    @app.get(path + "/reminders")
    async def reminders(project_id: str):
        db().get("project", project_id)
        return [
            dict(
                id=r["id"],
                title=r["title"],
                due_at=r["due_at"],
                chat_id=r["chat_id"],
                status=r["status"],
            )
            for r in db().items("visual_reminder", project_id=project_id)
            if r.get("calendar_key") and r["status"] == "scheduled"
        ]

    @app.post(path + "/preview")
    async def inspect(project_id: str, body: CalendarFile):
        db().get("project", project_id)
        return preview(body)

    @app.post(path + "/reminders", status_code=201)
    async def schedule(project_id: str, body: ImportEvents):
        store = db()
        store.get("project", project_id)
        rows = {row["key"]: row for row in preview(body)["events"]}
        if len(set(body.selected)) != len(body.selected) or not all(
            key in rows for key in body.selected
        ):
            raise Problem(422, "Select current events from this calendar preview.")
        existing = {
            r["calendar_key"]: r
            for r in store.items("visual_reminder", project_id=project_id)
            if r.get("calendar_key")
        }
        pending = sum(row["status"] == "scheduled" for row in existing.values())
        if pending + sum(k not in existing for k in body.selected) > 64:
            raise Problem(
                422,
                "This project has reached its limit of 64 scheduled calendar reminders.",
            )
        stamp = now()
        chat_id = None
        with store.transaction():
            for key in body.selected:
                event = rows[key]
                due = (
                    datetime.fromisoformat(event["start"])
                    - timedelta(minutes=body.minutes_before)
                ).isoformat(timespec="milliseconds")
                if due <= stamp:
                    raise Problem(
                        422,
                        "A selected reminder time has passed. Choose a shorter lead time.",
                    )
                content = (
                    f"Starts {event['start']}. Source: confirmed local calendar import."
                )
                fields = dict(
                    title=event["title"],
                    status="scheduled",
                    due_at=due,
                    content=content,
                    start=event["start"],
                    file_name=body.file_name,
                    calendar_key=key,
                )
                if key in existing:
                    previous = existing[key]
                    if previous["status"] == "scheduled":
                        store.update("visual_reminder", previous["id"], **fields)
                    chat_id = previous["chat_id"]
                    continue
                if not chat_id:
                    chat_id = next(
                        (
                            c["id"]
                            for c in store.items("chat", project_id=project_id)
                            if c.get("origin") == "calendar" and not c.get("archived")
                        ),
                        None,
                    )
                if not chat_id:
                    chat_id = store.add(
                        "chat",
                        project_id=project_id,
                        title="Meeting reminders",
                        origin="calendar",
                        archived=False,
                    )["id"]
                store.add(
                    "visual_reminder", project_id=project_id, chat_id=chat_id, **fields
                )
        return {"chat_id": chat_id, "count": len(body.selected)}
