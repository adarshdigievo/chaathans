import { Brain } from "lucide-react";
import { useEffect, useState } from "react";
import { toolStatus, toolCallKey, updateActionHeader, type ActionHeader } from "./agentObservations";
import { progressTool } from "./progressIcons";
import type { Approval, Message, RunEvent } from "./types";

export function WorkingTime({startedAt, finishedAt}: {startedAt?: string | null; finishedAt?: string | null}) {
  const start = Date.parse(startedAt ?? "");
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!Number.isFinite(start) || finishedAt) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [start, finishedAt]);
  if (!Number.isFinite(start)) return <span>Running</span>;
  const end = finishedAt ? Date.parse(finishedAt) : now;
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  const minutes = Math.floor(seconds / 60);
  let elapsed = seconds + "s";
  if (minutes >= 60) elapsed = Math.floor(minutes / 60) + "h " + minutes % 60 + "m";
  else if (minutes) elapsed = minutes + "m " + seconds % 60 + "s";
  return <span className={finishedAt ? undefined : "working-text"}>{finishedAt ? "Worked" : "Working"} for {elapsed}</span>;
}

type ProgressRow = {key: string; type: "reasoning"; text: string} |
  {key: string; type: "tool"; action: ActionHeader};

type ProgressBlock = {type: "steps"; rows: ProgressRow[]} | {type: "approval"; approval: Approval};
type Position = {seq?: number; time: number};

function comparePosition(a: Position, b: Position) {
  if (a.seq !== undefined && b.seq !== undefined) return a.seq - b.seq;
  return a.time - b.time;
}

/** Keep the first event for each tool and approval as its position in the transcript. */
export function progressSections(events: readonly RunEvent[], messages: readonly Message[], finalId: string | undefined, approvals: readonly Approval[]) {
  const sections = new Map<string | null, ProgressBlock[]>();
  const tools = new Map<string, ActionHeader>();
  let cursor = 0;
  const boundaries = messages.map(m => ({id:m.id, seq:m.first_event_seq, time:Date.parse(m.created_at)}));
  function slotFor(position: Position) {
    while (cursor < boundaries.length) {
      const boundary = boundaries[cursor];
      if (boundary.id === finalId || comparePosition(position, boundary) < 0) break;
      cursor++;
    }
    const slot = boundaries[cursor]?.id ?? null;
    let blocks = sections.get(slot);
    if (!blocks) sections.set(slot, blocks = []);
    return blocks;
  }

  const markers = new Map<string, Position>();
  if (approvals.length) {
    for (const e of events) {
      if (e.type === "approval" && typeof e.approval_id === "string" && !markers.has(e.approval_id)) {
        markers.set(e.approval_id, {seq: typeof e.seq === "number" ? e.seq : undefined, time:Date.parse(String(e.at))});
      }
    }
  }
  // Collapsed runs and older recordings may have only the card creation time.
  const cards = approvals.map(approval => ({approval, position:markers.get(approval.id) ?? {
    time:approval.created_at ? Date.parse(approval.created_at) : Infinity
  }})).sort((a,b)=>comparePosition(a.position,b.position));
  let nextCard = 0;
  function placeCards(before?: Position) {
    while (nextCard < cards.length) {
      const {approval, position} = cards[nextCard];
      if (before && comparePosition(position,before) > 0) break;
      slotFor(position).push({type:"approval", approval});
      nextCard++;
    }
  }

  for (const event of events) {
    if (event.type !== "reasoning" && event.type !== "tool") continue;
    if (event.type === "reasoning" && (typeof event.text !== "string" || !event.text)) continue;
    if (event.type === "tool" && !event.id) continue;
    const call = event.type === "tool" ? toolCallKey(event) : null;
    const existing = call === null ? undefined : tools.get(call);
    if (existing) {
      updateActionHeader(existing, event);
      continue;
    }
    const position = {seq:typeof event.seq === "number" ? event.seq : undefined, time:Date.parse(String(event.at))};
    placeCards(position);
    const blocks = slotFor(position);
    let block = blocks.at(-1);
    if (block?.type !== "steps") {
      block = {type:"steps", rows:[]};
      blocks.push(block);
    }
    const rows = block.rows;
    if (call !== null) {
      const action: ActionHeader = {title: "", terminal: false};
      updateActionHeader(action, event);
      tools.set(call, action);
      rows.push({key:call, type:"tool", action});
    } else if (typeof event.text === "string") {
      const previous = rows.at(-1);
      if (previous?.type === "reasoning") previous.text += event.text;
      else rows.push({key:"thought-" + event.seq, type:"reasoning", text:event.text});
    }
  }
  placeCards();
  return sections;
}

const visibleSteps = 4;

export function RunProgress({rows, showAll}: {rows: ProgressRow[]; showAll?: boolean}) {
  const [expanded, setExpanded] = useState(false);
  if (!rows.length) return null;
  const hidden = showAll ? 0 : Math.max(0, rows.length - visibleSteps);
  return <div className="run-progress">
    {hidden > 0 && <button className="progress-history" aria-expanded={expanded}
      onClick={() => setExpanded(value => !value)}>
      {expanded ? "Hide earlier steps" : "Show " + hidden + " earlier " + (hidden === 1 ? "step" : "steps")}
    </button>}
    <ol aria-label="Run progress">{(expanded || !hidden ? rows : rows.slice(-visibleSteps)).map(row => {
      if (row.type === "reasoning") return <li key={row.key}>
        <Brain aria-hidden="true"/><span><span className="sr-only">Thinking. </span><span>{row.text.trim()}</span></span>
      </li>;
      const {Icon, label} = progressTool(row.action.kind, row.action.terminal);
      const title = row.action.title || label;
      return <li key={row.key}>
        <Icon aria-hidden="true"/><span><span className="sr-only">{title === "Tool call" ? "" : "Tool call. "}</span><span>{title}</span>
          <small className={row.action.status === "failed" || row.action.exitCode || row.action.signal ? "progress-failure" : "progress-state"}>
            {toolStatus(row.action, !showAll)}
          </small></span>
      </li>;
    })}</ol>
  </div>;
}
