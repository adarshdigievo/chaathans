import { useContext, useEffect, useId, useMemo, useState } from "react";
import { ChevronRight, Terminal } from "lucide-react";
import { agentActions, appendAgentActions, transcript, type AgentAction } from "./agentObservations";
import { progressTool } from "./progressIcons";
import { activeRun, asText, type Run, type RunEvent } from "./types";
import { runEventPage } from "./useRunEvents";
import { ProjectTerminalLauncher } from "./ProjectShell";
import { CopyMessageButton } from "./ResponseActions";
import "./agent-terminal.css";

const statusNames: Record<string, string> = {
  pending: "Pending", in_progress: "Running", completed: "Completed", failed: "Failed",
  cancelled: "Cancelled", canceled: "Cancelled",
};

function status(item: AgentAction, running: boolean) {
  if (item.signal) return "Signal " + item.signal;
  if (item.exitCode !== undefined) return "Exit " + item.exitCode;
  if (item.exited) return "Exited";
  if (!running && ["in_progress", "pending"].includes(item.status || "")) return "No final status";
  return item.status ? statusNames[item.status] || item.status : "Status unreported";
}

function RecordedAction({ item, running, terminalMode, openShell }: { item: AgentAction; running: boolean; terminalMode: boolean; openShell?:()=>void }) {
  const [expanded, setExpanded] = useState(terminalMode);
  const id = useId();
  const output = item.output ?? item.result;
  const { Icon } = progressTool(item.kind, item.terminal);
  const failed = item.status === "failed" || !!item.signal || (item.exitCode !== undefined && item.exitCode !== 0);
  return <article className="agent-action">
    <button className="agent-action-toggle" aria-expanded={expanded} aria-controls={id}
      onClick={() => setExpanded(!expanded)}>
      <ChevronRight className="disclosure-mark" aria-hidden="true" />
      <Icon className="agent-action-kind" aria-hidden="true" />
      {item.terminal ? <code>{item.command || item.title || "Command"}</code> : <span>{item.title || "Tool call"}</span>}
      <small>{status(item, running)}</small>
    </button>
    {expanded && <div id={id} className="agent-action-body">
      {item.cwd && <p><span>Directory</span> <code>{item.cwd}</code></p>}
      {item.locations?.length ? <p><span>Files</span> <code>{item.locations.join(", ")}</code></p> : null}
      {!item.terminal && item.input && <details><summary>Arguments</summary><pre>{item.input}</pre></details>}
      {item.truncated && <p className="meta">Showing the latest output.</p>}
      {output ? <pre tabIndex={0} aria-label={item.terminal ? "Command output" : "Tool result"}>
        {item.terminal ? transcript(output) : output}</pre> : <p className="meta">
        {running && !item.exited && item.status === "in_progress" ? "Waiting for output."
          : item.output === "" && item.exited ? "Command produced no output." : "No output reported."}
      </p>}
      {failed && item.terminal && item.command && <div className="agent-command-actions" role="group" aria-label="Failed command actions">
        <CopyMessageButton content={item.command} label="Copy command"/>
        {openShell && <button type="button" onClick={openShell}><Terminal aria-hidden="true"/>Open project terminal</button>}
      </div>}
    </div>}
  </article>;
}

/** Render one run. Supplied events must be its ordered, unmerged event stream. */
export function AgentTerminalSurface({ run, events, mode = "terminal" }: {
  run?: Run | null;
  events?: readonly RunEvent[];
  mode?: "terminal" | "activity";
}) {
  const [log, setLog] = useState<{ runId: string; actions: AgentAction[]; error: string; loaded: boolean }>();
  const launcher = useContext(ProjectTerminalLauncher);
  const runId = run?.id;
  const running = Boolean(run && activeRun(run));
  const supplied = events !== undefined;
  useEffect(() => {
    if (!runId || supplied) return;
    const controller = new AbortController();
    let cursor = 0, timer: number | undefined;
    const calls = new Map<string, AgentAction>();
    async function poll() {
      let error = "", changed = false;
      try {
        while (true) {
          const page = await runEventPage(runId!, cursor, "tools", controller.signal);
          if (controller.signal.aborted) return;
          if (page.next <= cursor) break;
          changed ||= Boolean(page.events.length);
          appendAgentActions(calls, page.events);
          cursor = page.next;
          if (!page.has_more) break;
        }
      } catch (err) { error = asText(err); }
      if (controller.signal.aborted) return;
      setLog(previous => previous && previous.runId === runId && previous.error === error && !changed
        ? previous : {runId: runId!, actions: [...calls.values()], error, loaded: !error});
      if (running) timer = window.setTimeout(poll, 1200);
    }
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [runId, running, supplied]);
  const current = log?.runId === runId ? log : undefined;
  const rows = useMemo(() => events ? agentActions(events) : current?.actions ?? [], [events, current?.actions]);
  const terminal = mode === "terminal";
  const shown = terminal ? rows.filter(row => row.terminal) : rows;
  if (!run) return <p className="empty-line">Select a run to see its {terminal ? "commands" : "actions"}.</p>;
  return <section className="agent-observations" aria-label={terminal ? "Agent terminal" : "Agent actions"}>
    {current?.error && !supplied && <p role="alert">{current.error}</p>}
    {shown.length ? shown.map(item => <RecordedAction key={run.id + mode + item.key} item={item} running={running} terminalMode={terminal}
      openShell={launcher && launcher.projectId === run.project_id ? launcher.open : undefined}/>)
      : !current?.error && <p className="empty-line">{!supplied && !current?.loaded ? "Loading recorded actions…"
        : terminal ? <><Terminal size={16} aria-hidden="true" /> No commands reported for this run.</>
        : "No tool actions reported for this run."}</p>}
  </section>;
}
