import type { Message, Run, TranscriptNotice } from "./types";

type Part = Message & {sourceId?: string};

/** A queued prompt joins the conversation when its own turn starts. */
export function placeDispatchedMessages(messages: Message[], runs: ReadonlyMap<string, Run>): Message[] {
  const dispatched: Message[] = [];
  for (const message of messages) {
    if (message.role !== "user" || message.mode !== "queue" || !message.run_id) continue;
    const run = runs.get(message.run_id);
    if (run?.started_at && (!run.message_id || run.message_id === message.id)) {
      dispatched.push({...message, created_at:run.started_at});
    }
  }
  if (!dispatched.length) return messages;
  dispatched.sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
  const ids = new Set(dispatched.map(m => m.id));
  const result: Message[] = [];
  let next = 0;
  for (const m of messages) {
    if (ids.has(m.id)) continue;
    while (!m.imported && next < dispatched.length &&
      (dispatched[next].run_id === m.run_id || Date.parse(dispatched[next].created_at) < Date.parse(m.created_at))) {
      result.push(dispatched[next++]);
    }
    result.push(m);
  }
  return result.concat(dispatched.slice(next));
}

/** Place display-only events between messages without sending them back to the agent. */
export function interleaveNotices(messages: Part[], notices?: TranscriptNotice[]): Part[] {
  if (!notices?.length) return messages;
  const positions = new Map(messages.map((m, i) => [m.id, i]));
  const slots = new Map<number, TranscriptNotice[]>();
  let cursor = 0;
  const ordered = [...notices].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
  for (const notice of ordered) {
    let slot: number;
    if ("after_message_id" in notice) {
      slot = notice.after_message_id ? (positions.get(notice.after_message_id) ?? messages.length - 1) + 1 : 0;
    } else if (notice.before_message_id) {
      slot = positions.get(notice.before_message_id) ?? messages.length;
    } else {
      while (cursor < messages.length) {
        const m = messages[cursor];
        const sameRun = m.run_id && m.run_id === notice.run_id;
        const later = sameRun && m.first_event_seq != null && notice.first_event_seq != null
          ? m.first_event_seq > notice.first_event_seq : Date.parse(m.created_at) > Date.parse(notice.created_at);
        if (!m.imported && later) break;
        cursor++;
      }
      slot = cursor;
    }
    const group = slots.get(slot);
    if (group) group.push(notice);
    else slots.set(slot, [notice]);
  }
  const result: Part[] = [];
  for (let i = 0; i <= messages.length; i++) {
    for (const entry of slots.get(i) ?? []) result.push({...entry, role:"system", content:entry.content ?? ""});
    if (i < messages.length) result.push(messages[i]);
  }
  return result;
}
