import type { RunEvent } from "./types";

export interface AgentAction {
  key: string;
  title: string;
  kind?: string;
  status?: string;
  command?: string;
  cwd?: string;
  terminalId?: string;
  terminal: boolean;
  mcp?: boolean;
  exited: boolean;
  exitCode?: number;
  durationMs?: number;
  startedMs?: number;
  signal?: string;
  input?: string;
  result?: string;
  output?: string;
  truncated: boolean;
  locations?: string[];
}

const limit = 32_000;
function outputTail(text: string) {
  if (text.length <= limit) return text;
  // The host limits Python strings by Unicode code point. JS slice counts UTF-16 units.
  if (/[\uD800-\uDBFF]/.test(text)) return Array.from(text).slice(-limit).join("");
  return text.slice(-limit);
}

const record = (value: unknown): Record<string, unknown> | undefined =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;

export type ActionHeader = Pick<AgentAction, "title" | "kind" | "status" | "terminal" | "mcp" | "exitCode" | "signal" | "durationMs" | "startedMs"> & {exited?:boolean};

export function toolCallKey(event: RunEvent) {
  return JSON.stringify([event.session_id ?? null, event.id]);
}

export function updateActionHeader(item: ActionHeader, event: RunEvent) {
  if (typeof event.title === "string" && event.title.trim()) item.title = event.title;
  if (typeof event.kind === "string") item.kind = event.kind;
  if (typeof event.status === "string") item.status = event.status;
  const terminal = record(event.terminal);
  if (typeof terminal?.exit_code === "number") item.exitCode = terminal.exit_code;
  if (typeof terminal?.signal === "string") item.signal = terminal.signal;
  item.exited ||= terminal?.exited === true || item.exitCode !== undefined;
  const stamp = Date.parse(event.at || event.created_at || "");
  if (item.startedMs === undefined && Number.isFinite(stamp) && ["running","in_progress"].includes(event.status as string)) {
    item.startedMs = stamp;
  }
  if (typeof event.duration_ms === "number" && Number.isFinite(event.duration_ms) && event.duration_ms >= 0) {
    item.durationMs = event.duration_ms;
  } else if (item.durationMs === undefined && item.startedMs !== undefined && stamp >= item.startedMs &&
             (item.exited || ["completed","failed","cancelled"].includes(item.status || ""))) {
    item.durationMs = stamp - item.startedMs;
  }
  // Older hosts marked every execute call as a terminal, including Codex MCP tools.
  if (!item.mcp && (event.mcp === true || item.kind === "execute")) {
    const args = record(decode(event.input));
    if (event.mcp === true || (!args?.command && /^mcp(?:\.[^.]+\.|__[^\s]+__)/.test(item.title))
        || (typeof args?.server === "string" && typeof args.tool === "string")) {
      item.mcp = true;
      item.terminal = false;
    }
  }
  item.terminal ||= item.mcp ? Boolean(terminal?.id || terminal?.command)
    : terminal?.display === true || item.kind === "execute";
}

function decode(value: unknown) {
  if (typeof value !== "string") return value;
  try { return JSON.parse(value); } catch { return value; }
}
function display(value: unknown): string | undefined {
  if (value == null) return undefined;
  if (typeof value === "string") return value;
  if (Array.isArray(value)) {
    const parts = value.map(display).filter(Boolean);
    return parts.length ? parts.join("\n") : undefined;
  }
  const item = record(value);
  if (item?.type === "content") return display(item.content);
  if (item?.type === "text") return display(item.text);
  if (item?.type === "terminal") return undefined;
  return JSON.stringify(value, null, 2);
}

/** ACP reports partial updates. A repeated call ID is unique only within its session and run. */
export function appendAgentActions(calls: Map<string, AgentAction>, events: readonly RunEvent[]) {
  const seen = new Set<number>();
  for (const event of events) {
    if (event.type !== "tool" || !event.id) continue;
    if (typeof event.seq === "number") {
      if (seen.has(event.seq)) continue;
      seen.add(event.seq);
    }
    const key = toolCallKey(event);
    const item: AgentAction = calls.get(key) || {
      key, title: "", terminal: false, exited: false, truncated: false,
    };
    updateActionHeader(item, event);
    if (event.input != null) {
      const value = decode(event.input);
      item.input = display(value);
      const args = record(value);
      if (!item.mcp) {
        if (typeof args?.command === "string") item.command = args.command;
        if (Array.isArray(args?.command)) item.command = JSON.stringify(args.command);
        if (typeof args?.cwd === "string") item.cwd = args.cwd;
      }
    }
    if (Array.isArray(event.locations)) item.locations = event.locations.filter((p): p is string => typeof p === "string");
    if (event.result != null) {
      const result = display(decode(event.result));
      if (result !== undefined) item.result = result;
    }
    const fields = record(event.terminal);
    if (typeof fields?.id === "string") item.terminalId = fields.id;
    if (typeof fields?.command === "string") item.command = fields.command;
    if (typeof fields?.cwd === "string") item.cwd = fields.cwd;
    item.terminal ||= Boolean(item.command);
    if (typeof fields?.output === "string" || typeof fields?.output_delta === "string") {
      const base = typeof fields.output === "string" ? fields.output : item.output ?? "";
      const combined = base + (typeof fields.output_delta === "string" ? fields.output_delta : "");
      item.output = outputTail(combined);
      item.truncated ||= item.output.length < combined.length;
    }
    item.truncated ||= fields?.truncated === true;
    calls.set(key, item);
  }
}

export function agentActions(events: readonly RunEvent[]): AgentAction[] {
  const calls = new Map<string, AgentAction>();
  appendAgentActions(calls, events);
  return [...calls.values()];
}


/** Display terminal text without honoring escape sequences or OSC clipboard and link controls. */
export const transcript = (value: string) => value
  .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)/g, "")
  .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")
  .replace(/\r\n?/g, "\n");

const statusNames: Record<string, string> = {
  running: "Running", pending: "Pending", in_progress: "Running", completed: "Completed", failed: "Failed",
  cancelled: "Cancelled", canceled: "Cancelled", unresolved: "No final status",
};

function status(item: ActionHeader, running: boolean) {
  if (item.signal) return "Signal " + item.signal;
  if (item.exitCode !== undefined) return "Exit " + item.exitCode;
  if (item.exited) return "Exited";
  if (!running && ["in_progress", "running", "pending"].includes(item.status || "")) return "No final status";
  return item.status ? statusNames[item.status] || item.status : "Status unreported";
}


export function toolStatus(item: ActionHeader, running: boolean) {
  const ms = item.durationMs;
  const timing = ms == null ? "" : " · " + (ms < 1000 ? Math.round(ms) + " ms" : (ms/1000).toFixed(1) + " s");
  return status(item, running) + timing;
}
