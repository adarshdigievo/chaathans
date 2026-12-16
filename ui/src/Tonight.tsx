import { DestinationField, projectChoices } from "./DestinationField";
import { ChevronRight, Clock3, Laptop, Moon, PlugZap } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Dialog, Field } from "./controls";
import { localInput, localTimeExists, nextMorning } from "./Availability";
import { type Item } from "./attention";
import { questionKey } from "./decisionFocus";
import { api, asText, type Chat, type Project, type Route } from "./types";

interface TonightPlan {
  id: string; title: string; instruction: string; chat_id: string | null; project_id: string | null;
  starts_at: string; ends_at: string; status: string; run_id?: string | null;
  summary?: string | null; pending_approvals?: number; pending_approval_id?: string | null; delayed?: boolean;
  review_status?: string | null; pending_reviews?: number; total_reviews?: number;
}
interface PlanList { host: string; plans: TonightPlan[] }
const active = new Set(["scheduled", "queued", "running", "starting", "waiting", "waiting_user", "waiting_input", "cancelling"]);
const statusNames: Record<string, string> = {
  scheduled: "Scheduled", queued: "Queued", running: "Running", waiting: "Needs you", completed: "Completed",
  failed: "Failed", interrupted: "Interrupted", cancelled: "Cancelled", expired: "Time limit reached", blocked: "Blocked",
  starting: "Starting", waiting_user: "Needs you", waiting_input: "Needs you", cancelling: "Stopping",
};
function unfinished(plan: TonightPlan) {
  return active.has(plan.status) || (plan.pending_reviews ?? 0) > 0;
}
function formatTime(date: Date) {
  return date.toLocaleString(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
}

export function TonightDialog({projects, project, chat, chatId, initial = "", close, saved}: {
  projects: Project[]; project?: Project; chat?: Chat; chatId?: () => Promise<string>; initial?: string;
  close: () => void; saved: (plan: TonightPlan) => void;
}) {
  const [scope, setScope] = useState(chat ? "chat" : project?.id || "");
  const [instruction, setInstruction] = useState(initial);
  const [digest, setDigest] = useState("");
  const [timing, setTiming] = useState("now");
  const [start, setStart] = useState(() => {
    const nextHour = new Date();
    nextHour.setHours(nextHour.getHours() + 1, 0, 0, 0);
    return localInput(nextHour);
  });
  const [end, setEnd] = useState(() => localInput(nextMorning(new Date())));
  const [quiet, setQuiet] = useState(false);
  const [keepAwake, setKeepAwake] = useState(false);
  const [review, setReview] = useState(false);
  const [host, setHost] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const requestId = useRef(crypto.randomUUID());
  useEffect(() => {
    const controller = new AbortController();
    api<PlanList>("/tonight", "GET", undefined, controller.signal).then(result => setHost(result.host)).catch(() => {});
    return () => controller.abort();
  }, []);
  const scopedProject = projects.find(item => item.id === scope);
  const scopeName = chatId || scope === "chat" ? chat?.title || (project ? "New chat in " + project.name : "New one-off chat")
    : scopedProject ? "New chat in " + scopedProject.name : "New one-off chat";
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const starts = timing === "now" ? new Date() : new Date(start);
  const ends = new Date(end);
  function validate() {
    const now = Date.now();
    if (!instruction.trim()) return "Enter a task for the agent.";
    if (!Number.isFinite(starts.getTime()) || !Number.isFinite(ends.getTime())) return "Choose a start and end time.";
    if (!localTimeExists(end) || (timing !== "now" && !localTimeExists(start))) {
      return "That local time does not exist. Choose another time.";
    }
    if (timing !== "now" && starts.getTime() <= now) return "Choose a future start time.";
    if (starts.getTime() > now + 7 * 86_400_000) return "Choose a start within the next seven days.";
    if (ends <= starts) return "The plan must end after it starts.";
    if (ends.getTime() - starts.getTime() > 86_400_000) return "A Tonight plan can run for up to 24 hours.";
    return "";
  }
  async function submit() {
    if (busy) return;
    const problem = validate();
    setError(problem);
    if (problem) return;
    if (!review) { setReview(true); return; }
    setBusy(true);
    try {
      const target = chatId ? await chatId() : scope === "chat" ? chat?.id : undefined;
      const plan = await api<TonightPlan>("/tonight", "POST", {
        request_id: requestId.current, chat_id: target, project_id: target ? undefined : scopedProject?.id,
        instruction: instruction.trim(), digest_instruction: digest.trim(), quiet, keep_awake: keepAwake,
        starts_at: timing === "now" ? undefined : starts.toISOString(), ends_at: ends.toISOString(),
      });
      saved(plan);
    } catch (cause) { setError(asText(cause)); setBusy(false); }
  }
  return <Dialog title={review ? "Review Tonight plan" : "Plan tonight"} onClose={close} closeDisabled={busy}>
    <form onSubmit={event => { event.preventDefault(); void submit(); }}>
      {review ? <section className="tonight-preview" aria-label="Plan preview">
        <strong className="tonight-task">{instruction}</strong>
        <div><Clock3 aria-hidden="true"/><span>{timing === "now" ? "Start now" : formatTime(starts)} → {formatTime(ends)} · {zone}</span></div>
        <div><Laptop aria-hidden="true"/><span>{host || "This host"} · {scopeName}</span></div>
        {keepAwake && <div><PlugZap aria-hidden="true"/><span>Keep awake on AC power during this plan</span></div>}
        {quiet && <div><Moon aria-hidden="true"/><span>Quiet until the plan ends</span></div>}
        {digest && <p><strong>Report back</strong><br/>{digest}</p>}
        <p className="meta">Work needs an awake host. Approvals wait in Needs you.</p>
      </section> : <>
        <Field label="Task"><textarea data-dialog-focus required rows={3} maxLength={8000} value={instruction}
          placeholder="What should your agent work on?" onChange={event => setInstruction(event.target.value)}/></Field>
        {!chatId && <DestinationField label="Work in" compact value={scope} change={setScope} groups={[
          {choices:[...(chat ? [{id:"chat", name:"This chat", detail:chat.title}] : []), {id:"",name:"New one-off chat"}]},
          {label:"New chat in project",choices:projectChoices(projects)},
        ]}/>}
        <div className="tonight-times">
          <Field label="Start"><select value={timing} onChange={event => setTiming(event.target.value)}>
            <option value="now">Now</option><option value="later">At a specific time</option>
          </select></Field>
          <Field label="End by"><input required type="datetime-local" value={end} onChange={event => setEnd(event.target.value)}/></Field>
        </div>
        <p className="meta">Times in {zone}{Number.isFinite(ends.getTime()) && ends.toDateString() !== starts.toDateString() ? " · Ends " + ends.toLocaleDateString(undefined,{weekday:"short",month:"short",day:"numeric"}) : ""}</p>
        {timing === "later" && <Field label="Start at"><input required type="datetime-local" value={start}
          onChange={event => setStart(event.target.value)}/></Field>}
        <Field label="What should the agent report back?"><textarea rows={2} maxLength={2000} value={digest}
          placeholder="Optional · e.g. List failed tests and link the changes." onChange={event => setDigest(event.target.value)}/></Field>
        <label className="tonight-check"><input type="checkbox" checked={quiet} onChange={event => setQuiet(event.target.checked)}/>
          Keep notifications quiet during this plan</label>
        {window.chaathansDesktop && <label className="tonight-check"><input type="checkbox" checked={keepAwake}
          onChange={event => setKeepAwake(event.target.checked)}/>Keep this computer awake on AC power during this plan</label>}
      </>}
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="dialog-actions">
        <button type="button" disabled={busy} onClick={review ? () => { setReview(false); setError(""); } : close}>{review ? "Edit" : "Cancel"}</button>
        <button type="submit" className="primary" disabled={busy || !instruction.trim()}>{review ? "Confirm plan" : "Review plan"}</button>
      </div>
    </form>
  </Dialog>;
}

export function TonightHistory({go, planTonight, revision, attention}: {
  go: (route: Route) => void; planTonight: () => void; revision: number; attention: Item[];
}) {
  const [plans, setPlans] = useState<TonightPlan[]>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [cancelling, setCancelling] = useState("");
  const [confirm, setConfirm] = useState<TonightPlan>();
  const reviewOnly = confirm && !active.has(confirm.status) && (confirm.pending_reviews ?? 0) > 0;
  const questions = new Map(attention.flatMap(item => item.kind === "question" || item.kind === "permission"
    ? [[item.run.id, questionKey(item.run)] as const] : []));
  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function read() {
      try {
        const value = await api<PlanList>("/tonight", "GET", undefined, controller.signal);
        if (controller.signal.aborted) return;
        setPlans(value.plans); setError("");
        if (value.plans.some(unfinished)) timer = window.setTimeout(read, 5000);
      } catch (cause) { if (!controller.signal.aborted) setError(asText(cause)); }
    }
    void read();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [revision, refresh]);
  return <section className="tonight-history" aria-label="Tonight plans">
    <header><h2>Tonight plans</h2><button type="button" onClick={planTonight}><Moon aria-hidden="true"/>Plan tonight</button></header>
    {error && <p role="alert" className="inline-error">{error} <button onClick={() => setRefresh(n => n + 1)}>Retry</button></p>}
    {plans?.length === 0 && <p className="meta">No plans yet.</p>}
    {plans?.map(plan => <article key={plan.id}>
      <div><strong>{plan.title || plan.instruction}</strong><span className="tag">{plan.review_status && "Writer · "}{statusNames[plan.status] || plan.status}</span></div>
      <small>{formatTime(new Date(plan.starts_at))} → {formatTime(new Date(plan.ends_at))}{plan.delayed && " · Started late"}</small>
      {plan.summary && <p className="tonight-result">{plan.summary}</p>}
      {plan.review_status && <small>Reviews · {statusNames[plan.review_status] || plan.review_status} · {plan.pending_reviews ?? 0} of {plan.total_reviews ?? 0} pending</small>}
      <div className="tonight-history-actions">
        {plan.chat_id && <button onClick={() => {
          const decision = plan.run_id ? questions.get(plan.run_id) : undefined;
          go({view:"chat", id:plan.chat_id!, decision, run:decision ? undefined : plan.run_id || undefined});
        }}>{plan.run_id && questions.has(plan.run_id) ? "Open request in chat" : "Open chat"}<ChevronRight aria-hidden="true"/></button>}
        {plan.pending_approval_id && <button onClick={() => go({view:"approvals", id:"approval-" + plan.pending_approval_id,
          project:plan.project_id || undefined})}>Needs you · {plan.pending_approvals}</button>}
        {unfinished(plan) && <button onClick={() => setConfirm(plan)}>{active.has(plan.status) ? "Cancel plan" : "Stop remaining reviews"}</button>}
      </div>
    </article>)}
    {confirm && <Dialog title={reviewOnly ? "Stop remaining reviews?" : "Cancel this plan?"} closeDisabled={!!cancelling} onClose={() => setConfirm(undefined)}>
      <p>{confirm.title || confirm.instruction}</p>
      {reviewOnly && <p className="meta">The writer’s report stays in this chat.</p>}
      <div className="dialog-actions"><button disabled={!!cancelling} onClick={() => setConfirm(undefined)}>{reviewOnly ? "Continue reviews" : "Keep plan"}</button>
        <button disabled={!!cancelling} className="primary" onClick={async () => {
          setCancelling(confirm.id);
          try { await api("/tonight/" + encodeURIComponent(confirm.id) + "/cancel", "POST", {}); setConfirm(undefined); setRefresh(n => n + 1); }
          catch (cause) { setError(asText(cause)); setConfirm(undefined); }
          finally { setCancelling(""); }
        }}>{reviewOnly ? "Stop reviews" : "Cancel plan"}</button></div>
    </Dialog>}
  </section>;
}
