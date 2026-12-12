import { Brain, Check, Circle, CircleDot, Wrench } from "lucide-react";
import { DisclosureSummary } from "./controls";
import { AgentTerminalSurface } from "./AgentTerminalSurface";
import type { AgentAction } from "./agentObservations";
import { activeRun, type Run, type RunEvent } from "./types";

type Step = { content: string; status: string };
export function latestPlan(events: RunEvent[]): Step[] {
  const latest = events.filter(event => event.type === "plan" && Array.isArray(event.entries)).at(-1);
  return (Array.isArray(latest?.entries) ? latest.entries : []).flatMap((raw: unknown) => {
    if (typeof raw === "string") return [{content:raw, status:""}];
    if (!raw || typeof raw !== "object") return [];
    const item = raw as Record<string, unknown>;
    const text = item.content ?? item.text;
    return typeof text === "string" && text.trim() ? [{ content:text, status:typeof item.status === "string" ? item.status : "" }] : [];
  });
}

const stateLabels: Record<string, string> = {completed:"Done", in_progress:"In progress", pending:"Pending"};
export function PlanSteps({ steps }: { steps: Step[] }) {
  return <ol className="run-plan-steps" aria-label="Plan steps">{steps.map((step, i) => {
    const Icon = step.status === "completed" ? Check : step.status === "in_progress" ? CircleDot : Circle;
    return <li key={i}><Icon aria-hidden="true" /><span>{step.content}</span>
      {step.status && <small>{stateLabels[step.status] || step.status.replaceAll("_", " ")}</small>}</li>;
  })}</ol>;
}

function EventRecord({event}: {event: RunEvent}) {
  const {type, seq, at, ...body} = event;
  const title = String(type).replaceAll("_", " ");
  const description = body.text ?? body.content ?? body.title;
  if (typeof description === "string") return <div className="run-event-record"><strong>{title}</strong><p>{description}</p></div>;
  return <details><DisclosureSummary>{title}</DisclosureSummary><pre>{JSON.stringify(body, null, 2)}</pre></details>;
}

const turnCounters = [
  ["totalTokens", "Total"], ["inputTokens", "Input"], ["outputTokens", "Output"],
  ["cachedReadTokens", "Cache read"], ["cachedWriteTokens", "Cache write"], ["thoughtTokens", "Reasoning"],
] as const;
const number = new Intl.NumberFormat();
const percentage = new Intl.NumberFormat(undefined, {style:"percent", maximumFractionDigits:1});
const costAmount = new Intl.NumberFormat(undefined, {maximumSignificantDigits:12});

function tokenCount(value: unknown) {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : undefined;
}

export function usageReport(run: Run, events: RunEvent[] = []) {
  // Each notification is a snapshot. The window can shrink after compaction.
  const latest = {...run.usage};
  for (const event of events) if (event.type === "usage") Object.assign(latest, event);
  const used = tokenCount(latest.used);
  const size = tokenCount(latest.size) || undefined;
  const counts = turnCounters.flatMap(([key, label]) => {
    const amount = tokenCount(latest[key]);
    return amount === undefined ? [] : [{label, amount}];
  });
  const cost = latest.cost as {amount?: unknown; currency?: unknown} | null | undefined;
  const price = typeof cost?.amount === "number" && Number.isFinite(cost.amount) && cost.amount >= 0 &&
    typeof cost.currency === "string" && cost.currency.trim() ? costAmount.format(cost.amount) + " " + cost.currency : "";
  return used !== undefined || size !== undefined || counts.length || price ? {used, size, counts, price} : null;
}

export function RunUsage({report}: {report: NonNullable<ReturnType<typeof usageReport>>}) {
  const {used, size, counts, price} = report;
  const ratio = used !== undefined && size ? used / size : undefined;
  const context = used !== undefined
    ? (size ? number.format(used) + " of " + number.format(size) + " tokens" : number.format(used) + " tokens used")
    : size ? number.format(size) + " tokens capacity" : "";
  return <section className="run-usage" aria-label="Usage">
    <h3>Usage</h3>
    {context && <div className="run-usage-window">
      <div><strong>Context window</strong>{ratio !== undefined && <span>{percentage.format(ratio)}</span>}</div>
      {ratio !== undefined && <div role="meter" aria-label="Context window" aria-valuemin={0} aria-valuemax={size}
        aria-valuenow={Math.min(used!, size!)} aria-valuetext={context} className="run-usage-meter">
        <span style={{width:Math.min(ratio,1)*100+"%"}}/>
      </div>}
      <small>{context}</small>
    </div>}
    {counts.length > 0 && <div><h4>Turn tokens</h4><dl>{counts.map(({label, amount}) =>
      <div key={label}><dt>{label}</dt><dd>{number.format(amount)}</dd></div>
    )}</dl></div>}
    {price && <div className="run-usage-cost"><span>Session cost</span><strong>{price}</strong></div>}
  </section>;
}

export function Activity({ run, events, calls, steps }: {run: Run; events: RunEvent[]; calls: AgentAction[]; steps: Step[]}) {
  const running = activeRun(run) ? calls.filter(call => !call.exited && ["in_progress", "running"].includes(call.status || "")).length : 0;
  const usage = usageReport(run, events);
  const thought = events.filter(event => event.type === "reasoning" && typeof event.text === "string").map(event => event.text).join("");
  const other = events.filter(event => !["tool", "plan", "delta", "reasoning"].includes(event.type || "") && !(event.type === "usage" && usage));
  const complete = steps.filter(step => step.status === "completed").length;
  const commands=calls.filter(call=>call.terminal).length;
  const edits=calls.filter(call=>call.kind==="edit").length;
  const otherTools=calls.length-commands-edits;
  const label=[[commands,"command"],[edits,"file edit"],[otherTools,"tool call"]].filter(([count])=>Number(count)>0)
    .map(([count,name])=>count+" "+name+(count===1?"":"s")).join(" · ");
  return <div className="run-activity">
    {usage && <RunUsage report={usage}/>}
    {thought && <details className="work-reasoning"><DisclosureSummary><Brain size={14}/>Thinking</DisclosureSummary><p>{thought}</p></details>}
    {calls.length > 0 && <section aria-label="Tool calls">
      <details className="grouped-tools" open><DisclosureSummary><Wrench size={14}/><strong>{label}</strong><small>{running ? running+" in progress" : "Tool activity"}</small></DisclosureSummary>
        <AgentTerminalSurface run={run} events={events} mode="activity" /></details>
    </section>}
    {!!steps.length && <details className="run-plan" open>
      <DisclosureSummary>Run plan <small>{complete} of {steps.length} done</small></DisclosureSummary>
      <PlanSteps steps={steps} />
    </details>}
    {other.length > 0 && <details className="run-events"><DisclosureSummary>Other events <small>{other.length}</small></DisclosureSummary>
      {other.map(event => <EventRecord key={String(event.seq)} event={event} />)}
    </details>}
    {!calls.length && !steps.length && !other.length && !usage && !thought && <p className="meta">No recorded activity.</p>}
  </div>;
}
