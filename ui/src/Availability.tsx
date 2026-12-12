import { ChevronDown, Moon, Sun, Sunrise } from "lucide-react";
import { useState } from "react";
import { Dialog, Field } from "./controls";
import { api, asText, type Preferences } from "./types";
import "./tonight.css";

export function localInput(date: Date) {
  const two = (n: number) => String(n).padStart(2, "0");
  return date.getFullYear() + "-" + two(date.getMonth() + 1) + "-" + two(date.getDate()) +
    "T" + two(date.getHours()) + ":" + two(date.getMinutes());
}

export function localTimeExists(input: string) {
  const date = new Date(input);
  return Number.isFinite(date.getTime()) && localInput(date) === input;
}

export function nextMorning(from: Date) {
  const end = new Date(from);
  end.setHours(7, 0, 0, 0);
  if (end <= from) end.setDate(end.getDate() + 1);
  return end;
}

function quietLabel(pref: Preferences) {
  if (pref.availability === "available") return "Available";
  if (!pref.availability_until) return "Quiet";
  const end = new Date(pref.availability_until);
  const sameDay = new Date().toDateString() === end.toDateString();
  return "Quiet until " + end.toLocaleString(undefined, {
    weekday: sameDay ? undefined : "short", hour: "numeric", minute: "2-digit",
  });
}

export function AvailabilityButton({preferences, open, compact = false}: {
  preferences: Preferences; open: () => void; compact?: boolean;
}) {
  const Icon = preferences.availability === "sleeping" ? Moon : Sun;
  const label = quietLabel(preferences);
  return <button type="button" className={compact ? "availability-button icon" : "availability-button"} onClick={open} aria-haspopup="dialog"
    title={"Availability · " + label} aria-label={"Availability · " + label}>
    <Icon aria-hidden="true"/>{!compact && <><span>{label}</span><ChevronDown className="availability-caret" aria-hidden="true"/></>}
  </button>;
}

export function AvailabilityDialog({preferences, close, changed, tonight, digest}: {
  preferences: Preferences; close: () => void; changed: () => Promise<void>; tonight: () => void; digest: () => void;
}) {
  const [duration, setDuration] = useState("morning");
  const [custom, setCustom] = useState(() => localInput(nextMorning(new Date())));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const sleeping = preferences.availability === "sleeping";
  const Icon = sleeping ? Moon : Sun;
  async function save(quiet: boolean) {
    if (busy) return;
    const now = new Date();
    const end = duration === "custom" ? new Date(custom) : duration === "morning"
      ? nextMorning(now) : new Date(now.getTime() + Number(duration) * 3_600_000);
    if (quiet && duration === "custom" && !localTimeExists(custom)) {
      setError("That local time does not exist. Choose another time."); return;
    }
    if (quiet && !(end > now)) { setError("Choose an end time in the future."); return; }
    setError(""); setBusy(true);
    try {
      await api("/preferences", "PATCH", quiet
        ? {availability: "sleeping", availability_until: end.toISOString()}
        : {availability: "available"});
      await changed();
      close();
    } catch (cause) { setError(asText(cause)); setBusy(false); }
  }
  return <Dialog title="Availability" onClose={close} closeDisabled={busy}>
    <p className="availability-current" role="status"><Icon aria-hidden="true"/><strong>{quietLabel(preferences)}</strong></p>
    <p className="meta">Quiet mode holds notifications. Your watches and enabled background work continue while the host is awake.</p>
    <form onSubmit={event => { event.preventDefault(); void save(true); }}>
      <Field label="Keep quiet"><select data-dialog-focus value={duration} onChange={event => setDuration(event.target.value)}>
        <option value="1">For 1 hour</option><option value="4">For 4 hours</option>
        <option value="morning">Until 7:00 AM</option><option value="custom">Until a specific time</option>
      </select></Field>
      {duration === "custom" && <Field label="Return to Available"><input type="datetime-local" value={custom} required
        min={localInput(new Date())} onChange={event => setCustom(event.target.value)}/></Field>}
      <div className="availability-status">
        {sleeping && <button type="button" disabled={busy} onClick={() => void save(false)}>Resume notifications</button>}
        <button className="secondary" disabled={busy} type="submit">{sleeping ? "Change quiet period" : "Turn on quiet mode"}</button>
      </div>
    </form>
    {error && <p role="alert" className="inline-error">{error}</p>}
    <div className="availability-links">
      <button type="button" disabled={busy} onClick={tonight}><Moon aria-hidden="true"/>Plan tonight</button>
      <button type="button" disabled={busy} onClick={digest}><Sunrise aria-hidden="true"/>Morning digest &amp; plans</button>
    </div>
  </Dialog>;
}

export function EveningReminder({preferences, save, busy}: {
  preferences: Preferences; save: (value: object) => Promise<void>; busy: boolean;
}) {
  const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const enabled = preferences.evening_reminder_enabled === true;
  const zone = enabled ? preferences.evening_reminder_timezone || localZone : localZone;
  const stored = preferences.evening_reminder_time || "20:00";
  const [editTime, setEditTime] = useState(stored);
  return <>
    <div className="settings-row">
      <div><strong>Evening reminder</strong><p>When suggestions are waiting, send a desktop reminder to plan tonight.</p>
        {enabled && !preferences.desktop_notifications && <p>Turn on Desktop notifications to receive reminders.</p>}</div>
      <input type="checkbox" role="switch" aria-label="Evening reminder" checked={enabled} disabled={busy}
        onChange={event => void save({evening_reminder_enabled: event.target.checked,
          evening_reminder_time: stored, evening_reminder_timezone: zone})}/>
    </div>
    {enabled && <form className="settings-row" onSubmit={event => {
      event.preventDefault();
      if (editTime) void save({evening_reminder_time: editTime, evening_reminder_timezone: zone});
    }}>
      <div><strong>Remind me at</strong><p>{zone}</p></div>
      <div className="tonight-inline"><input aria-label="Evening reminder time" type="time" required
        value={editTime} onChange={event => setEditTime(event.target.value)}/>
        <button type="submit" disabled={busy || !editTime || editTime === stored}>Save time</button></div>
    </form>}
  </>;
}
