import { useEffect, useState } from "react";
import { activeRun, api, asText, type Run, type RunEvent } from "./types";

type MessageParts = Record<string, {seq: number; offset: number}[]>;
export type RunEventLog = {id: string; events: RunEvent[]; messageParts?: MessageParts; endedWithActivity?: boolean; error: string; loaded: boolean};
const empty: RunEventLog = {id: "", events: [], error: "", loaded: false};

type EventPage = {events: RunEvent[]; next: number; has_more: boolean; message_parts?: MessageParts; ended_with_activity?: boolean};
export async function runEventPage(id: string, after: number, view: "activity" | "tools", signal?: AbortSignal): Promise<EventPage> {
  const page = await api<EventPage | RunEvent[]>("/runs/" + encodeURIComponent(id) + "/events?after=" + after + "&view=" + view,
    "GET", undefined, signal);
  if (!Array.isArray(page)) return page;
  // Older hosts return the unfiltered 500-row page.
  const next = Number(page.at(-1)?.seq) || after;
  return {next, has_more: page.length === 500, events: page.filter(e => view === "tools" ? e.type === "tool" : e.type !== "delta")};
}

/** Fetch only visible run logs. Reply text already streams through the chat. */
export function useRunEvents(run?: Run): RunEventLog {
  const id = run?.id;
  const active = run ? activeRun(run) : false;
  const [log, setLog] = useState(empty);
  useEffect(() => {
    if (!id) return;
    const runId = id;
    const controller = new AbortController();
    const rows: RunEvent[] = [];
    let messageParts: MessageParts | undefined;
    let endedWithActivity = false;
    let cursor = 0;
    let timer: number | undefined;
    async function read() {
      let error = "";
      try {
        let page: EventPage;
        do {
          page = await runEventPage(runId, cursor, "activity", controller.signal);
          if (page.message_parts) messageParts = page.message_parts;
          if (page.ended_with_activity) endedWithActivity = true;
          if (page.next <= cursor) break;
          rows.push(...page.events);
          cursor = page.next;
        } while (page.has_more);
      } catch (cause) {
        error = asText(cause);
      }
      if (controller.signal.aborted) return;
      setLog(current => current.id === runId && current.loaded && current.events.length === rows.length && current.messageParts === messageParts && current.endedWithActivity === endedWithActivity && current.error === error
        ? current : {id: runId, events: [...rows], messageParts, endedWithActivity, error, loaded: true});
      if (active) timer = window.setTimeout(read, 1200);
    }
    void read();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [id, active]);
  return id && log.id === id ? log : empty;
}
