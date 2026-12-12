import { ChevronRight, UsersRound } from "lucide-react";
import { useState, type ReactNode } from "react";
import { AgentMark } from "./AgentMark";
import { assignmentStatusLabel, providerName, runModelName, type Provider, type Run } from "./types";
import "./peer-assignments.css";

export function PeerAssignments({runs, providers, answer}: {
  runs: Run[]; providers: Provider[]; answer: (run: Run) => ReactNode;
}) {
  return <section className="peer-assignments" aria-label="Delegated reviews">
    <h4><UsersRound size={14} aria-hidden="true"/>Delegated reviews</h4>
    {runs.map(run => <PeerAssignment key={run.id} run={run} providers={providers} answer={answer}/>)}
  </section>;
}

function PeerAssignment({run, providers, answer}: {
  run: Run; providers: Provider[]; answer: (run: Run) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const model = runModelName(run) || run.reviewer_name;
  const connector = run.provider ? providerName(providers, run.provider) : "";
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <ChevronRight className="disclosure-mark" size={13} aria-hidden="true"/>
      <AgentMark id={run.provider || ""}/>
      <span className="peer-model">{model || connector}</span>
      {model && connector && <span className="peer-connector">{connector}</span>}
      <span className="peer-status" data-state={run.status}>{assignmentStatusLabel(run)}</span>
    </summary>
    {open && <div className="peer-assignment-body">
      {run.reviewer_name && run.reviewer_name !== model && <strong>{run.reviewer_name}</strong>}
      <p>{run.helper_question || run.title}</p>
      {!!run.helper_paths?.length && <ul aria-label="Requested sources">
        {run.helper_paths.map(path => <li key={path}><code>{path}</code></li>)}
      </ul>}
      {answer(run)}
    </div>}
  </details>;
}
