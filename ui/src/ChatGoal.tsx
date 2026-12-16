import { Check, ChevronRight, Flag, ListChecks, Pause, Play, Square } from "lucide-react";
import { useState } from "react";
import { Dialog, Field } from "./controls";
import { api, asText } from "./types";
import "./chat-goal.css";

export interface ChatGoal {
  id: string;
  chat_id: string;
  objective: string;
  criteria: string;
  status: "active" | "paused" | "cancelled" | "completed";
  interval_seconds: number;
  max_turns: number;
  turns: number;
  created_at: string;
  next_run_at?: string | null;
  last_run_id?: string | null;
  summary?: string;
}

const statusLabels = { active: "Active", paused: "Paused", cancelled: "Stopped", completed: "Complete" };

export function GoalDialog({ chatId, close, changed }: {chatId: string | (() => Promise<string>); close: () => void; changed: () => Promise<void>}) {
  const [objective, setObjective] = useState("");
  const [criteria, setCriteria] = useState("");
  const [minutes, setMinutes] = useState(10);
  const [limit, setLimit] = useState(24);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return <Dialog title="Start a goal" onClose={close} closeDisabled={busy}>
    <form className="goal-form" onSubmit={async event => {
      event.preventDefault();
      if (busy || !objective.trim()) return;
      setBusy(true);
      setError("");
      try {
        const id = typeof chatId === "string" ? chatId : await chatId();
        await api("/chats/" + id + "/goals", "POST", {objective: objective.trim(), criteria: criteria.trim(), interval_seconds: minutes * 60, max_turns: limit});
        await changed();
        close();
      } catch (e) { setError(asText(e)); }
      finally { setBusy(false); }
    }}>
      <Field label="Objective"><textarea autoFocus required maxLength={8000} value={objective} onChange={e => setObjective(e.target.value)} /></Field>
      <Field label="Done when (optional)"><textarea maxLength={4000} value={criteria} onChange={e => setCriteria(e.target.value)} /></Field>
      <details className="goal-limits"><summary>Timing and limits <span className="meta">Every {minutes} min · Up to {limit} {limit === 1 ? "turn" : "turns"}</span></summary>
        <Field label="Minutes between turns"><input type="number" required min={1} max={1440} value={minutes} onChange={e => setMinutes(e.target.valueAsNumber || 0)} /></Field>
        <Field label="Maximum turns"><input type="number" required min={1} max={200} value={limit} onChange={e => setLimit(e.target.valueAsNumber || 0)} /></Field>
      </details>
      <p className="meta">Work continues in this chat while Chaathans is running. You can pause it at any time.</p>
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="dialog-actions"><button type="button" disabled={busy} onClick={close}>Cancel</button>
        <button type="submit" className="primary" disabled={busy || !objective.trim()}>Start goal</button></div>
    </form>
  </Dialog>;
}

export function GoalStatus({goal, changed}: {goal: ChatGoal; changed: () => Promise<void>}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const open = goal.status === "active" || goal.status === "paused";
  async function act(action: "pause" | "resume" | "cancel" | "complete") {
    if (busy) return;
    setBusy(true);
    setError("");
    try { await api("/goals/" + goal.id + "/" + action, "POST", {}); await changed(); }
    catch (e) { setError(asText(e)); }
    finally { setBusy(false); }
  }
  return <details className="chat-goal" aria-label="Chat goal">
    <summary><Flag size={15} aria-hidden="true"/><strong>Goal</strong><span className="goal-title">{goal.objective}</span>
      <span className="goal-state">{statusLabels[goal.status]}</span><ChevronRight size={15} className="disclosure-mark" aria-hidden="true"/></summary>
    <div className="goal-details">
      <div className="goal-actions">
        {open && <>{goal.status === "active"
          ? <button type="button" disabled={busy} onClick={() => act("pause")}><Pause/>Pause goal</button>
          : <button type="button" disabled={busy} onClick={() => act("resume")}><Play/>{goal.turns >= goal.max_turns ? "Resume for one turn" : "Resume goal"}</button>}
        <button type="button" disabled={busy} onClick={() => act("complete")}><Check/>Mark complete</button>
        <button type="button" disabled={busy} onClick={() => act("cancel")}><Square/>Stop goal</button></>}
        {goal.last_run_id && <a href={`#/chat?id=${encodeURIComponent(goal.chat_id)}&run=${encodeURIComponent(goal.last_run_id)}`}><ListChecks/>Latest checkpoint</a>}
      </div>
      <p className="goal-objective">{goal.objective}</p>
      {goal.criteria && <p><strong>Done when</strong> {goal.criteria}</p>}
      <p className="meta">{goal.turns} of {goal.max_turns} turns used.{open && ` Checks every ${Math.round(goal.interval_seconds / 60)} min.`}</p>
      {goal.summary && (!goal.last_run_id || goal.status === "paused") && <p>{goal.summary}</p>}
      {error && <p className="inline-error" role="alert">{error}</p>}
    </div>
  </details>;
}
