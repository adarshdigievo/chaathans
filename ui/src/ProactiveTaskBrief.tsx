import { cadence } from "./scheduleTime";
import { Info } from "lucide-react";
import { useId, useState } from "react";
import { routeHash, type ChatDetail, type Run, type State, type Watch } from "./types";

type Brief = { label: string; task: string; result?: string; verification?: string; why: string; watch?: Watch };

// Only use owner-facing fields. Agent assignments, logs and evidence can contain private tool inputs.
function excerpt(text: string | null | undefined, limit = 180) {
  const line = text?.trim().split(/\r?\n/, 1)[0].replace(/\s+/g, " ") || "";
  return line.length > limit ? line.slice(0, limit - 1).trimEnd() + "…" : line;
}

function experimentFinding(writer: Run | undefined, task: string) {
  if (writer?.status !== "completed" || !writer.summary || writer.answer_source === "recorded_checks") return;
  const firstLine = writer.summary.split(/\r?\n/).map(line => line.trim()).find(line => line && !line.startsWith("#"));
  if (!firstLine || /^(?:```|~~~|[|<{[])/.test(firstLine)) return;
  const plain = firstLine.replace(/^[-*>]\s+/, "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/[`*]/g, "").replace(/^(?:result|finding|summary)\s*:\s*/i, "");
  const sentence = plain.match(/^.+?[.!?](?=\s|$)/)?.[0] || plain;
  const finding = excerpt(sentence);
  if (finding.length < 12 || /^(?:(?:the |this )?(?:experiment|task) (?:is |was )?(?:done|complete[d]?)|chaathans recorded these results)[.!]?$/i.test(finding)) return;
  if (task.toLowerCase().includes(finding.toLowerCase().replace(/[.!?]$/, ""))) return;
  return finding;
}

function experimentBrief(writer: Run | undefined, source: Run | undefined, project: string): Brief {
  const pattern = writer?.experiment_pattern;
  const title = excerpt(source?.title || writer?.title);
  const focus = excerpt(pattern?.target || source?.experiment_focus || title.match(/^Evaluate (.+)$/)?.[1]);
  const files = writer?.experiment_result?.changed_files ?? [];
  const changed = files.slice(0, 2).map(path => excerpt(path, 70)).join(" and ")
    + (files.length > 2 ? " and " + (files.length - 2) + " more" : "");
  let task = "Find a change that improves " + project + " and test it against the current version.";
  if (focus && focus !== "project") task = "Run " + focus + " and compare the result before and after a candidate change.";
  else if (changed) {
    task = "Test whether the proposed edits to " + changed + " improve " + project + ".";
    if ((!source || source.id === writer?.id) && title && !/^Experiment(?:$|\s*·)/i.test(title))
      task = title.replace(/[.!?]?$/, ".") + " Proposed edits: " + changed + ".";
  }
  const reason = pattern?.original_chat_id ? "The inputs to a check you chose to repeat changed."
    : pattern?.sources.length ? "You requested this check in " + pattern.sources.length + " earlier chats."
    : writer?.manual_trigger ? "You requested an experiment from the project watch."
    : "Local experiments are enabled for this project.";
  const access = writer?.experiment_result?.workspace?.command_access
    ?? writer?.evidence?.find(e => e.kind === "workspace" && e.command_access)?.command_access;
  const permissions = access === "isolated" ? "File changes and offline commands run automatically in the private copy."
    : access === "unavailable" ? "This host could not provide an isolated command runner for this experiment."
    : "The agent works in a private copy.";
  const routing = excerpt(writer?.background_provider_reason);
  return {label:"Project experiment", task, result:experimentFinding(writer, task),
    why:[reason, permissions, "You decide which changes reach your checkout.", routing].filter(Boolean).join(" ")};
}

function watchBrief(watch: Watch | undefined, chat: ChatDetail, source: Run | undefined, writer: Run | undefined, project: string): Brief {
  const kind = source?.watch_kind || chat.watch_kind || watch?.kind;
  if (writer?.experiment || source?.experiment_focus || chat.experiment_run_id || kind === "initiative")
    return {...experimentBrief(writer, source, project), watch};
  const repository = source?.repository || watch?.repository;
  const item = repository && source?.subject_number ? repository + "#" + source.subject_number : "";
  const work = source?.github_work || writer?.github_work;
  if (work) {
    const subject = excerpt((source?.title || writer?.title)?.split(": ").slice(1).join(": "), 110);
    const target = item || (work === "issue_fix" ? "the issue" : "the pull request");
    const task = work === "issue_fix" ? "Validate " + target + " and prepare a fix if the issue is confirmed."
      : work === "feedback_fix" ? "Check " + (source?.reviewer ? source.reviewer + "’s feedback" : "the feedback") + " on " + target + " and fix any confirmed problems."
      : "Review " + target + " for regressions and missing tests.";
    return {label:work === "issue_fix" ? "Issue triage" : work === "feedback_fix" ? "Review feedback" : "Pull request review",
      task:subject ? task + " " + subject : task, why:"The project’s GitHub watch picked up this event. You can review the findings here before anything is published.",
      verification:[writer?.pending_verification ? (writer.status === "completed" ? "Review ready · tests waiting" : "Tests waiting") : "",
        writer?.github_ci_pending ? "GitHub checks running" : ""].filter(Boolean).join(" · ") || undefined, watch};
  }
  if (writer?.tonight_id || source?.tonight_id)
    return {label:"Tonight plan", task:excerpt(writer?.title || source?.title || chat.title), why:"You scheduled this work for a time window. Its results return to this chat."};
  if (kind === "schedule" || source?.watch_name || writer?.schedule_owner_chat_id) {
    const task = excerpt(source?.summary || watch?.prompt || source?.watch_name || watch?.name || chat.title);
    const why = source?.manual_trigger === true || (!source && writer?.manual_trigger) ? "You ran this saved instruction on demand."
      : "A schedule started this task. Its results return to this chat.";
    return {label:"Scheduled task", task, why, watch};
  }
  if (kind === "github_release" || source?.provider === "github-release") {
    const release = source?.title?.match(/^(.+) released (.+)$/);
    const target = release ? excerpt(release[1] + " " + release[2]) : "the latest release of " + (repository || "the upstream repository");
    return {label:"Upstream release", task:excerpt(watch?.research_focus) || "Check how " + target + " affects " + project + ".",
      why:"This watch follows upstream releases and checks their impact on the project.", watch};
  }
  if (kind === "github_notifications" || source?.provider === "github-inbox") {
    const subject = excerpt(source?.title);
    return {label:"GitHub notification", task:subject ? "Assess the GitHub request and draft a response. " + subject
      : "Check GitHub for mentions and review requests" + (repository ? " in " + repository : "") + ".",
      why:"A GitHub watch brings requests into this chat for you to review.", watch};
  }
  if (kind === "local" || source?.provider === "local-check") {
    return {label:"File watch", task:watch?.path ? "Check changes to " + watch.path + (watch.sample_path ? " against " + watch.sample_path : "") + "."
      : excerpt(source?.title || chat.title), why:"This watch checks a project file for changes and records its findings here.", watch};
  }
  return {label:"Background task", task:excerpt(source?.title || watch?.name || chat.title),
    why:"Chaathans opened this chat to report work from a watch.", watch};
}

export function proactiveTaskBrief(chat: ChatDetail, data: Pick<State, "watches" | "projects" | "suggestions">, runId?: string): Brief | null {
  const fromWatch = chat.origin === "watch" || !!chat.experiment_run_id;
  const primary = chat.runs.filter(run => !run.review_of && !run.helper_of);
  const selected = runId ? chat.runs.find(run => run.id === runId) : undefined;
  const selectedPrimary = selected && (primary.find(run => run.id === (selected.review_of || selected.helper_of || selected.id)));
  const recent = fromWatch ? (selectedPrimary?.origin === "watch" ? selectedPrimary : primary.filter(run => run.origin === "watch").at(-1))
    : selectedPrimary || primary.at(-1);
  const writer = recent?.source_run_id || recent?.experiment ? recent : recent && primary.find(run => run.source_run_id === recent.id);
  const source = writer?.source_run_id ? primary.find(run => run.id === writer.source_run_id) : recent;
  const watchId = source?.watch_id || writer?.watch_id || chat.watch_id;
  const watch = watchId ? data.watches.find(w => w.id === watchId) : data.watches.find(w => w.watch_chat_id === chat.id);
  if (fromWatch || (recent?.origin === "watch" && (recent.experiment || recent.github_work || writer?.schedule_owner_chat_id === chat.id || watch?.chat_id === chat.id || recent.tonight_id))) {
    const project = data.projects.find(p => p.id === chat.project_id)?.name || "this project";
    return watchBrief(watch, chat, source, writer, project);
  }
  if (chat.suggestion_id) {
    const suggestion = data.suggestions?.find(s => s.id === chat.suggestion_id);
    return {label:"Suggested task", task:excerpt(suggestion?.prompt || chat.title),
      why:excerpt(suggestion?.reason) || "You opened this chat from a Chaathans suggestion."};
  }
  return null;
}

export function ProactiveTaskBrief({chat, data, run}: {chat:ChatDetail; data:State; run?:string}) {
  const [expanded, setExpanded] = useState(false);
  const helpId = useId();
  const brief = proactiveTaskBrief(chat, data, run);
  if (!brief) return null;
  const watch = brief.watch;
  const schedule = watch?.kind === "schedule" && !watch.role_retired;
  const link = watch && routeHash({view:"watches", id:watch.id, project:watch.project_id || undefined, chat:watch.chat_id || undefined});
  return <section className="proactive-task-brief" aria-label="Task purpose" onKeyDown={event => {
    if (event.key === "Escape" && expanded) {
      event.preventDefault();
      setExpanded(false);
      event.currentTarget.querySelector("button")?.focus();
    }
  }}>
    <div className="task-brief-heading"><strong>{brief.label}</strong>
      <button className="icon" type="button" title="About this task" aria-label="About this task" aria-expanded={expanded}
        aria-controls={helpId} onClick={() => setExpanded(!expanded)}><Info aria-hidden="true" size={15}/></button>
      {schedule && <><span>{[cadence(watch.cron),watch.timezone].filter(Boolean).join(" · ")}</span>
        <a href={link}>Manage schedule</a></>}
    </div>
    <p className={expanded ? "" : "task-brief-collapsed"}>{brief.task}</p>
    {brief.verification && <p className="meta" role="status">{brief.verification}</p>}
    {brief.result && <p className={"task-brief-finding" + (expanded ? "" : " task-brief-collapsed")}><strong>Result</strong> {brief.result}</p>}
    <div id={helpId} className="task-brief-help" hidden={!expanded}>
      <p>{brief.why}</p>
      {watch && !watch.role_retired && !schedule && <a href={link}>Open watch</a>}
    </div>
  </section>;
}
