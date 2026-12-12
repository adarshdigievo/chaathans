import { approvalStatus, runStatusLabel, type Approval, type Run, type State } from "./types";

export const measuredVerdicts = {
  improved: ["Measured improvement", "A previously failing check passed or a measured score improved."],
  regressed: ["Measured regression", "A previously passing check failed or a measured score got worse."],
  still_fails: ["Candidate still fails", "At least one check failed on both versions."],
  unchanged: ["No measured improvement", "The checks passed on both versions and their recorded measurements stayed the same."],
  passing: ["Checks still pass", "The checks passed on both versions. No change in performance was established."],
  mixed: ["Mixed results", "Some results improved while another check still failed or a measurement got worse."],
  changed: ["Measurements changed", "Review the values below. The preferred direction of at least one measurement is unknown."],
  incomplete: ["Comparison incomplete", "The host could not compare every check and measurement against the same baseline."],
} as const;

function disposition(run: Run, files: Approval[]) {
  if (run.proactive_outdated) return "Outdated";
  if (run.status !== "completed") return runStatusLabel(run.status);
  const pending = files.filter(a => a.status === "pending").length;
  if (pending) return pending + (pending === 1 ? " change to review" : " changes to review");
  if (files.some(a => a.status === "stale")) return "Checkout changed";
  if (files.length) {
    const statuses = new Set(files.map(a => a.status));
    return statuses.size === 1 ? approvalStatus(files[0].status) : "Decisions recorded";
  }
  if (run.experiment_feedback) return run.experiment_feedback.decision === "skip" ? "Skipped" : "Marked useful";
  return run.experiment_result ? "No changes proposed" : "Completed";
}

export function experimentReviews(data: State) {
  const files = new Map<string, Approval[]>();
  const experiments = data.runs.filter(run => run.experiment);
  for (const run of experiments) files.set(run.id, []);
  for (const draft of data.approvals) {
    if (draft.status !== "superseded") files.get(draft.run_id)?.push(draft);
  }
  return new Map(experiments.map(run => [run.id, {run, label: disposition(run, files.get(run.id)!)}]));
}
