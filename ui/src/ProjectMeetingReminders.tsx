import { useEffect, useState } from "react";
import { CalendarDays } from "lucide-react";
import { Dialog, Field } from "./controls";
import { api, asText } from "./types";

type Meeting = { key: string; title: string; start: string };
type Reminder = { id: string; title: string; due_at: string; chat_id: string };
type CalendarFile = { file_name: string; content: string; timezone: string };

export function ProjectMeetingReminders({projectId, deliveredIds, importing, onClose, refresh}: {
  projectId: string;
  deliveredIds: string;
  importing: boolean;
  onClose: () => void;
  refresh: () => void;
}) {
  const endpoint = "/projects/" + projectId + "/calendar";
  const [version, setVersion] = useState(0);
  const [rows, setRows] = useState<Reminder[]>([]);
  const [error, setError] = useState("");
  const [canceling, setCanceling] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<Reminder[]>(endpoint + "/reminders", "GET", undefined, controller.signal)
      .then(events => { if (!controller.signal.aborted) setRows(events); })
      .catch(cause => { if (!controller.signal.aborted) setError(asText(cause)); });
    return () => controller.abort();
  }, [endpoint, deliveredIds, version]);

  async function cancel(reminder: Reminder) {
    setCanceling(reminder.id);
    setError("");
    try {
      await api("/chats/" + reminder.chat_id + "/reminders/" + reminder.id, "DELETE");
      setRows(previous => previous.filter(item => item.id !== reminder.id));
      setVersion(previous => previous + 1);
      refresh();
    } catch (cause) { setError(asText(cause)); }
    finally { setCanceling(null); }
  }
  return <>
    {rows.length > 0 && <section className="watch-group" aria-label="Meeting reminders">
      <h2 className="watch-group-title"><CalendarDays aria-hidden="true"/>Meeting reminders</h2>
      <ul className="watch-list">
        {rows.map(reminder => <li className="watch-row" key={reminder.id}>
          <div className="watch-row-heading">
            <h3>{reminder.title}</h3>
            <button type="button" disabled={canceling !== null} onClick={() => void cancel(reminder)}>Cancel reminder</button>
          </div>
          <time className="meta" dateTime={reminder.due_at}>{new Date(reminder.due_at).toLocaleString()}</time>
        </li>)}
      </ul>
    </section>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    {importing && <ImportMeetingReminders endpoint={endpoint} onClose={onClose} onSaved={() => {
      setError(""); setVersion(previous => previous + 1); onClose(); refresh();
    }}/>}
  </>;
}

function ImportMeetingReminders({endpoint,onClose,onSaved}: {
  endpoint:string; onClose:()=>void; onSaved:()=>void;
}) {
  const [file, setFile] = useState<CalendarFile | null>(null);
  const [events, setEvents] = useState<Meeting[]>([]);
  const [skipped, setSkipped] = useState(0);
  const [selected, setSelected] = useState<string[]>([]);
  const [lead, setLead] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function preview(chosen?: File) {
    setFile(null); setEvents([]); setSkipped(0); setSelected([]); setError("");
    if (!chosen) return;
    setBusy(true);
    try {
      if (chosen.size > 131072) throw new Error("Choose a calendar export under 128 KB.");
      const data = {file_name:chosen.name, content:await chosen.text(),
        timezone:Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"};
      const result = await api<{events:Meeting[];skipped:number}>(endpoint + "/preview", "POST", data);
      setFile(data); setEvents(result.events); setSkipped(result.skipped);
    } catch (cause) { setError(asText(cause)); }
    finally { setBusy(false); }
  }
  async function save() {
    if (!file || !selected.length || busy) return;
    setBusy(true); setError("");
    try {
      await api(endpoint + "/reminders", "POST", {...file, selected, minutes_before:lead});
      onSaved();
    } catch (cause) { setError(asText(cause)); }
    finally { setBusy(false); }
  }
  return <Dialog title="Import meeting reminders" onClose={onClose} closeDisabled={busy}>
    <p className="meta">Choose a local .ics file, then select the meetings you want reminders for.</p>
    <Field label="Calendar export">
      <input type="file" accept=".ics,text/calendar" data-dialog-focus disabled={busy}
        onChange={e => void preview(e.target.files?.[0])}/>
    </Field>
    {file && !events.length && <p>No eligible future meetings.</p>}
    {skipped > 0 && <p className="meta">{skipped} past, cancelled, recurring, all-day or unsupported events skipped.</p>}
    {events.map(meeting => <label className="field" key={meeting.key}><span>
      <input type="checkbox" checked={selected.includes(meeting.key)} disabled={busy}
        onChange={e => setSelected(e.target.checked ? [...selected, meeting.key] : selected.filter(id => id !== meeting.key))}/>
      {" "}{meeting.title} · {new Date(meeting.start).toLocaleString()}
    </span></label>)}
    {events.length > 0 && <Field label="Remind me before the meeting">
      <select value={lead} disabled={busy} onChange={e => setLead(Number(e.target.value))}>
        {[0, 5, 10, 30, 60].map(v => <option key={v} value={v}>{v ? v + " minutes" : "At start time"}</option>)}
      </select>
    </Field>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    <div className="dialog-actions">
      <button type="button" disabled={busy} onClick={onClose}>Cancel</button>
      <button type="button" className="primary" disabled={busy || !selected.length} onClick={() => void save()}>Save selected reminders</button>
    </div>
  </Dialog>;
}
