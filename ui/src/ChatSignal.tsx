import { Activity, Circle, CirclePause, Clock3, FlaskConical, LoaderCircle } from "lucide-react";
import { activeRun, type State } from "./types";
import { chatSignals, decisionRoute, hasUnreadResult, type Item, type Go } from "./attention";

type Signal = ReturnType<ReturnType<typeof chatSignals>>;
const glyphs = { waiting: CirclePause, running: Activity, unread: Circle, reviewable: FlaskConical };

export function ChatSignal({signal, text}: {signal: Signal; text?: boolean}) {
  if (signal.status === "idle") return null;
  const Icon = signal.working ? LoaderCircle : signal.status === "running" ? Clock3 : glyphs[signal.status];
  return <span className="chat-signal" data-state={signal.status} aria-hidden="true" title={signal.label}>
    <Icon className={signal.working ? "live-run-mark" : undefined}/>{text && signal.label}
  </span>;
}

export function foldedProjectSignals(data: State, items: Item[], openedChat?: string) {
  const pending = new Map<string, Item[]>();
  const blockedRuns = new Set<string>();
  for (const item of items) {
    if (!item.projectId) continue;
    const group = pending.get(item.projectId);
    if (group) group.push(item);
    else pending.set(item.projectId, [item]);
    if (item.run) blockedRuns.add(item.run.id);
  }
  const active = new Map<string, Set<string>>();
  for (const run of data.runs) {
    if (!run.project_id || !activeRun(run) || blockedRuns.has(run.id)) continue;
    const group = active.get(run.project_id);
    if (group) group.add(run.chat_id);
    else active.set(run.project_id, new Set([run.chat_id]));
  }
  const unread = new Set(data.chats.filter(c => hasUnreadResult(c, openedChat)).map(c => c.project_id));
  return (id: string) => ({pending: pending.get(id) ?? [], active: active.get(id)?.size ?? 0, unread: unread.has(id)});
}

export function FoldedProjectSignal({data, projectId, name, signal, go}: {
  data: State; projectId: string; name: string; signal: ReturnType<ReturnType<typeof foldedProjectSignals>>; go: Go;
}) {
  const {pending, active, unread} = signal;
  const resultsOnly = pending.length > 0 && pending.every(item => item.kind === "experiment");
  const DecisionIcon = resultsOnly ? FlaskConical : CirclePause;
  if (!pending.length && !active && !unread) return null;
  return <div className="project-signals">
    {pending.length > 0 && <button className="chat-signal" data-state={resultsOnly ? "reviewable" : "waiting"} aria-label={`Review ${pending.length} ${resultsOnly ? (pending.length === 1 ? "experiment" : "experiments") : (pending.length === 1 ? "open request" : "open requests")} in ${name}`}
      onClick={() => go(pending.length === 1 ? decisionRoute(data, pending[0], projectId) : {view:"approvals", project:projectId})}>
      <DecisionIcon/>{pending.length}</button>}
    {active > 0 && <span className="chat-signal" data-state="running" role="img" aria-label={active + (active === 1 ? " active chat" : " active chats")} title={active + " active"}><Activity/>{active}</span>}
    {!active && !pending.length && unread && <span className="chat-signal" data-state="unread" role="img" aria-label="New result in this project" title="New result"><Circle/></span>}
  </div>;
}
