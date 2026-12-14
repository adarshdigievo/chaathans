import { ChevronRight, FlaskConical, ThumbsUp, X } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import { api, asText, optionalExperimentFile, type Approval, type Run } from "./types";
import { DiffBlock } from "./controls";
import { measuredVerdicts } from "./experimentReview";
import { focusTranscriptTarget, holdingTranscriptPosition } from "./transcriptFocus";
import "./experiment-result.css";

type Result = NonNullable<Run["experiment_result"]>;

function metricDelta(metric: NonNullable<Result["metrics"]>[number]) {
  const difference = Number((metric.candidate - metric.baseline).toPrecision(10));
  const unit = /\(([^()]+)\)$/.exec(metric.name)?.[1];
  return (difference > 0 ? "+" : "") + difference + (unit ? " " + unit : "");
}

function FileDiffLink({path, approvals}: {path:string; approvals:Approval[]}) {
  const patch = approvals.find(a=>a.path===path)?.diff;
  return patch ? <details className="experiment-patch"><summary aria-label={"View diff for "+path}>View diff</summary>
    <DiffBlock text={patch}/></details> : null;
}

export function ExperimentChecks({result,approvals=[]}: {result: Result; approvals?: Approval[]}) {
  const measured = result.checks.filter(check => check.phase === "baseline" || check.phase === "candidate");
  const commands = result.checks.filter(check => check.phase !== "baseline" && check.phase !== "candidate");
  const renderCheck = (check: typeof result.checks[number], index: number) => {
    const command = check.title.split(/\r?\n/, 1)[0];
    return <li key={index}>
      <details data-check-title={check.title} data-check-key={check.phase && check.phase + "/" + check.title}>
        <summary>
          <ChevronRight className="disclosure-mark" aria-hidden="true"/>
          <code>{command}</code>
          <span className="experiment-exit" data-outcome={check.outcome}>
            {typeof check.exit_code === "number"
              ? <>{check.exit_code === 0 ? "Passed" : "Failed"} · <span>Exit {check.exit_code}</span></>
              : "Unverified"}
          </span>
        </summary>
        {command !== check.title && <pre>{check.title}</pre>}
        <pre>{check.detail || "No output recorded."}</pre>
      </details>
    </li>;
  };
  return <div className="experiment-checks">
    {result.verdict && <p className="experiment-verdict" data-verdict={result.verdict}>
      <strong>{measuredVerdicts[result.verdict][0]}</strong> <span className="meta">{measuredVerdicts[result.verdict][1]}</span>
    </p>}
    {result.workspace && <p className="meta" title={result.workspace.detail}>{result.workspace.title}</p>}
    {!!result.restrictions?.length && <div><h4>Skipped operations</h4><ul>{result.restrictions.map(text => <li key={text}>{text}</li>)}</ul></div>}
    {Boolean(measured.length) && <><h4>Checks run by Chaathans</h4><ul aria-label="Checks run by Chaathans">{measured.map(renderCheck)}</ul></>}
    {!!result.metrics?.length && <table className="experiment-metrics" aria-label="Measured evaluation results">
      <thead><tr><th scope="col">Metric</th><th scope="col">Baseline</th><th scope="col">Candidate</th><th scope="col">Change</th></tr></thead>
      <tbody>{result.metrics.map(metric => <tr key={metric.suite + "/" + metric.name}>
        <th scope="row">{metric.name}<small>{metric.suite}</small></th>
        <td>{metric.baseline}</td><td>{metric.candidate}</td><td>{metricDelta(metric)}</td>
      </tr>)}</tbody>
    </table>}
    {commands.length > 0 && <details className="experiment-commands">
      <summary><ChevronRight className="disclosure-mark" aria-hidden="true"/>Agent commands ({commands.length})</summary>
      <ul aria-label="Agent commands">{commands.map(renderCheck)}</ul>
    </details>}
    {!result.checks.length && <p className="meta">No command results recorded.</p>}
    {result.changed_files.length > 0 && <details className="experiment-files" open={result.changed_files.length <= 3 && approvals.length > 0}>
      <summary><ChevronRight className="disclosure-mark" aria-hidden="true"/>{result.changed_files.length} {result.changed_files.length === 1 ? "file" : "files"} changed in the experiment</summary>
      <ul>{result.file_changes?.length ? result.file_changes.map(change =>
        <li key={change.path}><span className="meta">{{added:"Added", modified:"Modified", deleted:"Deleted", renamed:"Renamed"}[change.operation]} </span>
          {change.from_path && <><code>{change.from_path}</code> → </>}<code>{change.path}</code><FileDiffLink path={change.path} approvals={approvals}/></li>)
        : result.changed_files.map(path => <li key={path}><code>{path}</code><FileDiffLink path={path} approvals={approvals}/></li>)}</ul>
    </details>}
  </div>;
}

function FailedCheck({result}: {result: Result}) {
  const failure = result.checks.find(c => c.phase === "candidate" && (c.outcome === "failed" || !!c.exit_code));
  if (!failure && result.verdict !== "regressed" && result.verdict !== "still_fails") return null;
  return <p className="experiment-warning">
    <strong>{failure ? "Failed · "+failure.title : measuredVerdicts[result.verdict!][0]}</strong>
    {failure && <button type="button" className="text-button" onClick={event=>{
      const panel = event.currentTarget.closest(".experiment-result, .attention-form");
      const match = Array.from(panel?.querySelectorAll<HTMLDetailsElement>("details[data-check-key]") ?? [])
        .find(d=>d.dataset.checkKey === "candidate/"+failure.title);
      if (match) { match.open=true; match.querySelector("summary")?.focus(); match.scrollIntoView({block:"nearest"}); }
    }}>Review failed check</button>}
  </p>;
}

export function ExperimentFileActions({run, approvals, changed}: {run: Run; approvals: Approval[]; changed: () => void}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [receipt, setReceipt] = useState("");
  const files = approvals.filter(a => optionalExperimentFile(a, run));
  if (run.github_work || !run.experiment || run.status !== "completed") return null;
  const warning = files.length && run.experiment_result ? <FailedCheck result={run.experiment_result}/> : null;
  if (files.length < 2 && !error) return <>{warning}{receipt && <p className="meta" role="status">{receipt}</p>}</>;
  async function decide(decision: "approve" | "reject") {
    if (busy) return;
    setBusy(true);
    setError("");
    setReceipt("");
    try {
      await api("/runs/" + run.id + "/experiment-files", "POST", {decision, approval_ids:files.map(a => a.id)});
      setReceipt(decision === "approve" ? `Applied ${files.length} files to your project.` : "Closed the file proposals and left your project unchanged.");
    } catch (cause) {
      setError(asText(cause));
    } finally {
      try { await changed(); } finally { setBusy(false); }
    }
  }
  return <div className="experiment-actions" role="group" aria-label="Decide on the experiment files">
    {warning}
    {files.length > 1 && <div className="experiment-feedback">
      <button type="button" className={run.experiment_result?.verdict === "improved" ? "primary" : "secondary"}
        disabled={busy} onClick={() => decide("approve")}>Apply {files.length} files to project</button>
      <button type="button" className="text-button" disabled={busy} onClick={() => decide("reject")}>Decline {files.length} files</button>
    </div>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </div>;
}

export function ExperimentResult({run, approvals, changed, showSummary, targeted, targetCheck}: {
  run: Run; approvals: Approval[]; changed: () => void; showSummary: boolean; targeted: boolean; targetCheck?: string;
}) {
  const [saving,setSaving] = useState(false);
  const [error,setError] = useState("");
  const result = run.experiment_result;
  const section = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (targeted && result && section.current) {
      const checks = targetCheck ? Array.from(section.current.querySelectorAll<HTMLDetailsElement>("details[data-check-key]")) : [];
      // Older receipts recorded just the title. The host selected the candidate when both phases ran.
      const details = checks.find(d => d.dataset.checkKey === targetCheck) ||
        checks.find(d => d.dataset.checkKey === "candidate/" + targetCheck) ||
        checks.find(d => d.dataset.checkTitle === targetCheck);
      if (details) details.open = true;
      const target = details?.querySelector("summary") || section.current;
      const controls = !details && section.current.querySelector<HTMLElement>(".experiment-actions .experiment-feedback");
      const viewport = target.closest<HTMLElement>(".transcript-scroll");
      focusTranscriptTarget(target, "start", controls || undefined);
      if (controls && viewport) {
        // Leave a manually scrolled result alone when the shortcut row appears.
        const resize = new ResizeObserver(() => {
          if (holdingTranscriptPosition(viewport)) focusTranscriptTarget(target, "start", controls);
          else resize.disconnect();
        });
        resize.observe(viewport);
        return () => resize.disconnect();
      }
    }
  }, [targeted, targetCheck, !!result]);
  if (!result) return null;
  const pendingFiles = approvals.some(a => optionalExperimentFile(a, run));
  const offerFeedback = !run.proactive_outdated && run.status === "completed" && approvals.every(a => ["approved","rejected","stale","superseded","deferred"].includes(a.status));
  const pattern = run.experiment_pattern;
  const stopped = ["failed", "blocked", "interrupted", "cancelled"].includes(run.status);
  async function submit(action: string, decision?: string) {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      await api("/runs/" + run.id + "/" + action, "POST", decision ? {decision} : {});
      await changed();
    } catch (err) {
      setError(asText(err));
    } finally {
      setSaving(false);
    }
  }
  const setRoutine = (decision: "always" | "once" | "mute" | "undo") => submit("experiment-routine", decision);
  const choose = (decision: "useful" | "skip") => submit("experiment-feedback", decision);
  return <section className="experiment-result" aria-label="Experiment result" ref={section} tabIndex={-1}>
    <h3><FlaskConical aria-hidden="true"/>Experiment result</h3>
    {run.proactive_outdated && <p>Outdated · {run.proactive_outdated}</p>}
    {showSummary && run.summary && <p>{run.summary}</p>}
    <ExperimentChecks result={result} approvals={approvals}/>
    {pendingFiles && <p className="experiment-decision-label">Changes stay in the private copy until you apply them.</p>}
    {result.changed_files.length > 1 && result.checks.some(check => check.phase === "candidate") &&
      <p className="experiment-decision-label">Candidate checks ran with all {result.changed_files.length} files together.</p>}
    <ExperimentFileActions run={run} approvals={approvals} changed={changed}/>
    {pattern && <div className="experiment-pattern">
      <h4>Why this ran</h4>
      {pattern.original_chat_id ? <p>Inputs to <code>{pattern.target}</code> changed.
        {" "}<a href={`#/chat?id=${encodeURIComponent(pattern.original_chat_id)}`}>View routine</a></p> :
        <>
          <p>You requested this check in {pattern.sources.length} project chats.</p>
          <ul>{pattern.sources.map(source => <li key={source.chat_id}>
            <a href={`#/chat?id=${encodeURIComponent(source.chat_id)}`} title={source.title}>{source.request.length > 125 ? source.request.slice(0, 124) + "…" : source.request}</a>
          </li>)}</ul>
          {stopped && !run.proactive_outdated && !run.retry_run_id && <div className="experiment-feedback">
            {pattern.decision === "mute" ? <>
              <span>Suggestions for this check are muted.</span>
              <button type="button" className="text-button" disabled={saving} onClick={() => setRoutine("undo")}>Undo</button>
            </> : <>
              <span>This trial stopped. A retry starts a fresh copy.</span>
              <button type="button" className="secondary" disabled={saving} onClick={() => submit("retry")}>Retry experiment</button>
              <button type="button" className="text-button" disabled={saving} onClick={() => setRoutine("mute")}>Don’t suggest this again</button>
            </>}
          </div>}
          {!run.proactive_outdated && run.status === "completed" && ((!pattern.decision || pattern.decision === "pending") ?
            <><p>Run <code>{pattern.target}</code> again when its inputs change?</p>
              <div className="experiment-feedback" role="group" aria-label="Choose whether to repeat this check">
                <button type="button" className="secondary" disabled={saving} onClick={() => setRoutine("always")}>Always</button>
                <button type="button" className="secondary" disabled={saving} onClick={() => setRoutine("once")}>Just this time</button>
                <button type="button" className="text-button" disabled={saving} onClick={() => setRoutine("mute")}>Don’t suggest this again</button>
              </div></> :
            <div className="experiment-feedback"><span>{pattern.decision === "always" ? "Routine enabled for this project." :
              pattern.decision === "mute" ? "Suggestions for this check are muted." : "Kept as a one-time check."}</span>
              <button type="button" className="text-button" disabled={saving} onClick={() => setRoutine("undo")}>Undo</button>
            </div>)}
        </>}
    </div>}
    {offerFeedback && !pattern && <div className="experiment-feedback" role="group" aria-label="Feedback for future experiments">
      <span>Worth following up?</span>
      <button type="button" className="secondary" disabled={saving} aria-pressed={run.experiment_feedback?.decision === "useful"} onClick={() => choose("useful")}><ThumbsUp aria-hidden="true"/>Useful</button>
      <button type="button" className="secondary" disabled={saving} aria-pressed={run.experiment_feedback?.decision === "skip"} onClick={() => choose("skip")}><X aria-hidden="true"/>Skip this idea</button>
    </div>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </section>;
}
