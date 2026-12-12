import { routeHash, type Approval } from "./types";

function cadence(seconds: number) {
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]] as const) {
    if (seconds % size === 0) return seconds === size ? "Every " + unit : "Every " + seconds / size + " " + unit + "s";
  }
  return "Every " + seconds + " seconds";
}

export function FollowupWatchPreview({approval, finding}: {approval: Approval; finding: NonNullable<Approval["followup_watch"]>}) {
  const watch = approval.value;
  if (!watch?.repository || !watch.interval_seconds) return null;
  return <div className="followup-watch-preview">
    <p>{watch.research_focus}</p>
    <dl>
      <dt>Project</dt><dd>{finding.project}</dd>
      <dt>Release source</dt><dd><code>{watch.repository}</code> · {cadence(watch.interval_seconds)}</dd>
      <dt>Project reference</dt><dd><a href={routeHash({view:"files",project:approval.project_id,path:finding.source.path,line:finding.source.line})}><code>{finding.source.path}:{finding.source.line}</code></a></dd>
      <dt>Recorded check</dt><dd><a href={routeHash({view:"chat",id:approval.chat_id,run:approval.run_id,check:finding.phase ? finding.phase + "/" + finding.check : finding.check})}>{finding.check}</a> · {finding.outcome} (exit {finding.exit_code})</dd>
      {watch.path && <><dt>Compatibility inputs</dt><dd><code>{watch.path}</code>{watch.sample_path && <> · <code>{watch.sample_path}</code></>}</dd></>}
    </dl>
    {approval.status === "rejected" && <p>Future suggestions for this repository are muted in this project.</p>}
    {approval.status === "deferred" && approval.defer_until && <p>Eligible for a new suggestion after <time dateTime={approval.defer_until}>{new Date(approval.defer_until).toLocaleDateString()}</time>.</p>}
    {approval.status === "stale" && <p role="status">{approval.description}</p>}
  </div>;
}
