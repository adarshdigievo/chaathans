import { DiffBlock } from "./controls";
import { suggestedPrompt } from "./suggestedPrompt";
import { draftStorage } from "./draftStorage";
import { AttachMenu, ComposerAgentMenu, type ModelDefaults } from "./ComposerMenus";
import { ChatPermissions, RegistryPermissions } from "./ChatPermissions";
import { CommandList, composerCommands, useCommandCatalog, type ComposerCommand, type HostCommand } from "./ComposerCommands";
import { AttachmentPreview, DraftImagePreview } from "./AttachmentPreview";
import { AgentMark } from "./AgentMark";
import { PeerAssignments } from "./PeerAssignments";
import { checkFiles, fileSize, useDraftFiles, type DraftFile, type AgentSelection } from "./chatFiles";
import "./composer.css";
import { EvidenceDraftChips, ReviewedDraftDetails, ReviewedMessage, ScheduledReminders } from "./EvidenceDraft";
import { bindReviewedFile, composeReviewed, editableProse, restoreReviewedFiles, reviewedBlocks } from "./reviewedAttachments";
import { approvalPath } from "./approvalPath";
import { FollowupWatchPreview } from "./FollowupWatchPreview";
import { FollowupQueue, queuedMessages } from "./FollowupQueue";
import { GitPushSummary } from "./GitPushSummary";
import { GitHubCommentPreview } from "./GitHubCommentPreview";
import { ExperimentChecks, ExperimentResult } from "./ExperimentResult";
import { appearancePreview, PalettePreview } from "./AppearanceProposal";
import { sidebarProjectPreview } from "./SidebarProjects";
import { actionableApproval, issueFileGroups, issueFilesTitle } from "./attention";
import { DiffCounts, exactProposal, hasPermissionDetails, IssueFileList, permissionLabel, permissionOnly } from "./IssueFileList";
import { approvalStatus, proposalStatusLabel } from "./types";
import { findDecision, focusDecision, questionKey } from "./decisionFocus";
import { focusTranscriptTarget, holdingTranscriptPosition } from "./transcriptFocus";
import { browserReport, RunBrowserEvidence } from "./RunBrowserEvidence";
import { useProviderOptions } from "./useProviderOptions";
import { Question } from "./RunQuestion";
import { Activity, latestPlan, PlanSteps } from "./RunActivity";
import { FeedbackReceipts, memoryPreview, RunMemory } from "./RunMemory";
import "./run-details.css";
import { useRunEvents, type RunEventLog } from "./useRunEvents";
import { progressSections, RunProgress, WorkingTime } from "./RunProgress";
import { ActivePreviews } from "./ActivePreviews";
import { ProactiveTaskBrief } from "./ProactiveTaskBrief";
import { TurnMeta } from "./TurnMeta";
import { ChatVisual } from "./ChatVisual";
import { ChatActionButton, ResponseActions, ResponseCodeBlock } from "./ResponseActions";
import { ExtensionPreview } from "./ExtensionDocument";
import { ExtensionLaunchers } from "./InterfaceExtensions";
import { AgentTerminalSurface } from "./AgentTerminalSurface";
import { agentActions } from "./agentObservations";
import { InspectorTabs, PatchFiles, PreviewLink, useInspectorSource, type InspectorTab } from "./Inspector";
import { reviewerProfiles } from "./types";
import { ChatTime } from "./ChatTime";
import { HistoryDots } from "./HistoryDots";
import { useImportedHistory } from "./useImportedHistory";
import { interleaveNotices, placeDispatchedMessages } from "./transcriptNotices";
import {
  ArrowDown,
  ArrowDownToLine,
  ArrowUp,
  Check,
  ClipboardList,
  ChevronRight,
  FileDiff,
  Folder,
  PanelRightOpen,
  FileText,
  LoaderCircle,
  MessageSquare,
  Palette,
  Quote,
  Radar,
  SearchCheck,
  ShieldCheck,
  X,
} from "lucide-react";
import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useId, useMemo, useRef, useState, type ReactNode, type Ref } from "react";
import { createPortal } from "react-dom";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ApprovalStatusTag, DisclosureSummary, BrandMark, Dialog, Field, IconButton, StopRunButton } from "./controls";
import {
  MAX_CONTEXT_CHATS,
  activeRun,
  api,
  asText,
  sameRegistryMode,
  providerName,
  chatActivityAt,
  compareChatActivity,
  runModel,
  runModelName,
  runEffort,
  runEffortName,
  assignmentStatusLabel,
  routeHash,
  RequestError,
  type Approval,
  type Chat,
  type ChatDetail,
  type Message,
  type PermissionMode,
  type RegistryMode,
  type Project,
  type Proposal,
  type Provider,
  type Run,
  type State,
  type ThemeColors,
} from "./types";

function prCheckoutSummary(approval: Approval) {
  if (approval.kind !== "file_edit" || !approval.feedback_target) return null;
  const {repository, branch, revision} = approval.feedback_target;
  if (typeof repository !== "string" || typeof branch !== "string" || typeof revision !== "string") return null;
  return <div className="pr-checkout-summary">
    <p>{repository} · <code>{branch}</code> · <code title={revision}>{revision.slice(0,12)}</code></p>
    {(approval.status === "pending" || approval.status === "preparing") &&
      <p>Chaathans will find or prepare a local checkout for this PR revision.</p>}
    {approval.status === "approved" && approval.applied_checkout && <p>Applied in <code>{approval.applied_checkout}</code></p>}
    {approval.status === "stale" && approval.description && <p>{approval.description}</p>}
  </div>;
}

export function ApprovalCard({
  approval: a,
  changed,
  run,
  resolved,
  inInbox = false,
  openChat,
  draftFollowup,
}: {
  draftFollowup?: (text: string) => void;
  openChat?: () => void;
  inInbox?: boolean;
  resolved?: (key: string) => void;
  approval: Approval;
  run?: Run;
  changed: () => void;
}) {
  const [pending, setPending] = useState(false),
    [error, setError] = useState("");
  const [givingFeedback, setGivingFeedback] = useState(false);
  const [instructions, setInstructions] = useState("");
  const inspector = useInspectorSource(a.title);
  const title = approvalPath(a.title, a.path);
  const patch = inInbox && a.kind === "file_edit" && a.diff ? a.diff.trimEnd().split("\n") : [];
  const previewLines = 12;
  const description = approvalPath(a.description || "", a.path);
  const push = a.tool === "draft_git_action" && a.value?.action === "push" ? a.value : null;
  const githubReply = a.tool === "draft_github_reply";
  const prCheckout = prCheckoutSummary(a);
  const preview = githubReply ? <GitHubCommentPreview value={a.value} content={a.content}/> : prCheckout ?? memoryPreview(a) ?? sidebarProjectPreview(a) ?? appearancePreview(a);
  const checkoutChanged = run?.experiment && a.kind === "file_edit" && a.status === "stale";
  const unprovenPatch = run?.experiment && a.kind === "file_edit" && run.experiment_result?.verdict !== "improved";
  const decisionError = checkoutChanged || (prCheckout && a.status !== "pending") ? "" : error;
  const actionLabel =
    a.tool === "propose_project_automation" ? "Apply project settings" :
    a.tool === "propose_rule" ? (a.value?.operation === "forget" ? "Forget memory" : a.value?.operation === "revise" ? "Update memory" : "Save memory") :
    a.followup_watch ? "Watch future releases" : a.tool === "draft_github_reply"
      ? "Approve and post to GitHub"
      : a.tool === "draft_git_action" && a.value?.action === "push"
        ? "Approve and push to origin"
        : a.tool === "customize_interface" && a.value?.kind === "project_sidebar" ? "Apply sidebar changes"
        : prCheckout ? "Apply to PR checkout"
        : a.kind === "file_edit" && (run?.experiment || run?.github_work) ? "Apply to project" : patch.length ? "Apply file edit" : "Approve local action";
  async function decide(verb: string, payload: {comment?: string} = {}) {
    setPending(true);
    setError("");
    try {
      await api("/approvals/" + a.id + "/" + verb, "POST", payload);
      setGivingFeedback(false);
      setInstructions("");
      if (resolved) {
        if (inspector.active) inspector.close();
        resolved("approval:" + a.id);
      }
      changed();
    } catch (e) {
      setError(asText(e));
      if (inInbox && a.followup_watch && e instanceof RequestError && e.status === 409) {
        location.hash = routeHash({view:"chat",id:a.chat_id,run:a.run_id});
      }
      changed();
    } finally {
      setPending(false);
    }
  }
  const decisions = <>
    {a.status === "pending" && <>
      {a.followup_watch ? <button className="secondary" disabled={pending} title="Pause suggestions for this repository for one week" onClick={() => decide("defer")}>Not now · 1 week</button> :
        <button className="secondary" disabled={pending} onClick={() => decide("reject")}>Decline</button>}
      {githubReply && <button className="secondary" disabled={pending} onClick={() => { setError(""); setGivingFeedback(true); }}>Give feedback</button>}
      <button className={unprovenPatch ? "secondary" : "primary approve-action"} disabled={pending} onClick={() => decide("approve")}>{actionLabel}</button>
      {a.followup_watch && <details className="watch-dismiss-options"><summary>More options</summary>
        <button disabled={pending} onClick={() => decide("reject")}>Don’t suggest this repository again</button>
      </details>}
    </>}
    {a.status === "unconfirmed" && push && <button className="secondary" disabled={pending} onClick={() => decide("approve")}>Check remote status</button>}
  </>;
  return (
    <section className={"action-card approval-review" + (push ? " git-push-card" : "")} tabIndex={-1} aria-label={a.title}
      data-decision-key={actionableApproval(a) ? "approval:" + a.id : undefined} data-decision-title={a.title}>
      {push ? <GitPushSummary approval={a}/> : <>
        {!inInbox && <div className="approval-review-title">{a.followup_watch ? <Radar aria-hidden="true"/> : <FileDiff aria-hidden="true"/>}<strong>{title.content}</strong></div>}
        {a.followup_watch ? <FollowupWatchPreview approval={a} finding={a.followup_watch}/> : preview ?? (a.description && <p className="approval-review-description">{description.content}</p>)}
      </>}
      {permissionLabel(a) && <p className="meta">{permissionLabel(a)}</p>}
      {a.path && !title.matched && !description.matched && <code className="approval-path">{a.path}</code>}
      {patch.length > 0 && <div className="inbox-diff">
        <DiffBlock text={patch.slice(0, previewLines).join("\n")}/>
        {patch.length > previewLines && <small className="meta">{patch.length-previewLines} more lines in the full diff</small>}
      </div>}
      {inInbox && run?.experiment_result && <ExperimentChecks result={run.experiment_result}/>}
      {a.status === "unconfirmed" && <p>Chaathans lost confirmation. Check the destination before creating another draft.</p>}
      <div className="approval-review-footer">
        {!inInbox && <ApprovalStatusTag status={a.status} label={proposalStatusLabel(a,run)}/>}
        <div className="approval-review-actions">
          {!inspector.active && <ExtensionPreview approval={a}/>}
          {!inspector.active && decisions}
          {a.tool === "propose_watch" && a.status === "approved" && a.watch_id && <a
            href={routeHash({view:"watches",project:a.project_id || undefined,chat:a.project_id ? undefined : a.chat_id,id:a.watch_id})}>Open watch</a>}
          {a.followup_watch && a.status === "stale" && draftFollowup && <button className="secondary" onClick={() =>
            draftFollowup("Recheck " + a.followup_watch!.source.path + " for the upstream repository " + a.value?.repository +
              ". Verify the current project source and the recorded experiment before proposing a new release watch. Proposed check: " + a.value?.research_focus)
          }>Draft a recheck</button>}
          {checkoutChanged && draftFollowup && <button className="secondary" onClick={() =>
            draftFollowup("Recheck " + JSON.stringify(a.path || a.title) + " against the current checkout. Test the proposed change again and show me the updated diff and results for review.")
          }>Draft a follow-up</button>}
          <button className="approval-review-details" aria-expanded={inspector.active} onClick={e => inspector.toggle(e.currentTarget)}>
            <ChevronRight className="disclosure-mark" aria-hidden="true" />{inspector.active ? "Close details" : patch.length ? "View full diff" : (run?.experiment || run?.github_work) && a.diff ? "View diff" : "Review details"}
          </button>
          {openChat && <button className="approval-review-chat" aria-label="Open chat" title="Open chat" onClick={openChat}><MessageSquare aria-hidden="true"/></button>}
          {a.followup_run_id && <a href={routeHash({view:"chat",id:a.chat_id,run:a.followup_run_id})}>Open follow-up</a>}
        </div>
      </div>
      {a.decided_at && Number.isFinite(Date.parse(a.decided_at)) && <p className="meta">Decision recorded <time dateTime={a.decided_at}>{new Date(a.decided_at).toLocaleString()}</time></p>}
      {givingFeedback && a.status === "pending" && <Dialog title="Give feedback" closeDisabled={pending} onClose={() => setGivingFeedback(false)}>
        <form onSubmit={event => {
          event.preventDefault();
          if (instructions.trim() && !pending) void decide("request-changes", {comment:instructions.trim()});
        }}>
          <p className="meta">Send instructions privately to the agent in this chat. This withdraws the current GitHub draft.</p>
          <Field label="Private instructions"><textarea data-dialog-focus rows={4} value={instructions} maxLength={12000}
            disabled={pending} required onChange={event => setInstructions(event.target.value)}
            placeholder="Check whether this PR allows maintainer edits, then prepare the fix locally."/></Field>
          {decisionError && <p role="alert" className="danger">{decisionError}</p>}
          <div className="dialog-actions">
            <button type="button" disabled={pending} onClick={() => setGivingFeedback(false)}>Cancel</button>
            <button className="primary" disabled={pending || !instructions.trim()}>Send to agent</button>
          </div>
        </form>
      </Dialog>}
      {inspector.panel(<RecordedInspector approval={a} run={run} close={inspector.close}
        footer={a.status === "pending" || a.status === "unconfirmed" || decisionError ? <>
          <div className="actions approval-inspector-actions"><ExtensionPreview approval={a}/>{decisions}</div>{decisionError && !givingFeedback && <p role="alert" className="danger">{decisionError}</p>}
        </> : undefined} />)}
      {decisionError && !givingFeedback && !inspector.active && (
        <p role="alert" className="danger">
          {decisionError}
        </p>
      )}
    </section>
  );
}

export function IssueFileReview({files, run, project, changed, resolved, inInbox, openChat, report}: {
  files: Approval[]; run: Run; project?: string; changed: () => void;
  resolved?: (key: string) => void; inInbox?: boolean; openChat?: () => void; report?: (message: string) => void;
}) {
  const first = files[0];
  const pending = first.status === "pending";
  const title = issueFilesTitle(files, project);
  const heading = project || "Project files";
  const inspector = useInspectorSource(heading);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Only include IDs present when the owner opened the review or selected them.
  const [selection, select] = useState<Set<string>>();
  const selected = files.filter(file => selection?.has(file.id)).map(file => file.id);
  const count = selected.length + (selected.length === 1 ? " file" : " files");
  async function decide(decision: "approve" | "reject") {
    if (busy || !pending || !selected.length) return;
    setBusy(true);
    setError("");
    try {
      await api("/runs/" + run.id + "/issue-files", "POST", {decision, approval_ids: selected});
      inspector.close();
      select(undefined);
      resolved?.("approval:" + selected[0]);
    } catch (cause) {
      setError(asText(cause));
      // A stale file can split the group and unmount this inspector on refresh.
      report?.(asText(cause));
    } finally {
      try { await changed(); } finally { setBusy(false); }
    }
  }
  return <section className="action-card approval-review issue-file-review" tabIndex={-1} aria-label={title}
    data-decision-key={pending ? "approval:" + first.id : undefined} data-decision-title={title}
    data-decision-keys={pending ? files.map(file => "approval:" + file.id).join(" ") : undefined}>
    {!pending && <ApprovalStatusTag status={first.status}/>}
    {!inInbox && <div className="approval-review-title"><FileDiff aria-hidden="true"/><strong>{title}</strong></div>}
    <DiffCounts files={files}/>
    <div className="approval-review-actions">
      <button className={pending && !inspector.active ? "primary approve-action" : "secondary"} aria-expanded={inspector.active} onClick={e => {
        if (inspector.active) return inspector.close();
        if (!selection) select(new Set(files.map(file => file.id)));
        inspector.open(e.currentTarget, heading, "Issue changes");
      }}>{inspector.active ? "Close changes" : "See changes"}<ChevronRight className="disclosure-mark" aria-hidden="true"/></button>
      {openChat && <button className="approval-review-chat" aria-label="Open chat" title="Open chat" onClick={openChat}><MessageSquare aria-hidden="true"/></button>}
    </div>
    {inspector.panel(<RecordedInspector run={run} approval={first} close={inspector.close}
      issueChanges={<IssueFileList files={files} selected={new Set(selected)} select={select} busy={busy}/>}
      footer={pending && <>
        <div className="actions approval-inspector-actions">
          <button className="secondary" disabled={busy || !selected.length} onClick={() => decide("reject")}>Decline {count}</button>
          <button className="primary approve-action" disabled={busy || !selected.length} onClick={() => decide("approve")}>Apply {count} to project</button>
        </div>
        {error && <p role="alert" className="danger">{error}</p>}
      </>}/>)}
  </section>;
}

function ProposalCard({
  proposal: p,
  chatId,
  messageId,
  resolved,
  state,
  project,
  changed,
}: {
  proposal: Proposal;
  chatId: string;
  messageId: string;
  resolved: (key: string) => void;
  state: State;
  project?: string | null;
  changed: () => void;
}) {
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const palette = p.kind === "theme" ? (p.value as ThemeColors) : null;
  const extensionScope =
    typeof p.value === "object" &&
    p.value !== null &&
    "scope" in p.value &&
    p.value.scope === "project"
      ? project || null
      : null;
  const approval = p.approval_id ? state.approvals.find(a => a.id === p.approval_id) : undefined;
  const legacy = p.kind !== "extension" && !p.approval_id;
  const applied = approval?.status === "approved" || (p.kind === "extension" && state.extensions.some(
    e => e.kind === "kanban" && e.enabled && (e.project_id ?? null) === extensionScope,
  ));
  const waiting = approval?.status === "pending";
  async function apply(reject = false) {
    setBusy(true);
    setError("");
    try {
      if (p.kind === "extension")
        await api("/extensions", "POST", {
          kind: "kanban",
          name: "Kanban",
          scope: extensionScope ? "project" : "global",
          project_id: extensionScope,
        });
      else if (legacy)
        await api("/chats/" + chatId + "/messages/" + messageId + "/workspace-preview", "POST", {});
      else if (p.approval_id) {
        await api("/approvals/" + p.approval_id + (reject ? "/reject" : "/approve"), "POST", {});
        resolved("approval:" + p.approval_id);
      }
      changed();
    } catch (e) {
      setError(asText(e));
      changed();
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="action-card" tabIndex={-1} data-decision-key={waiting ? "approval:" + p.approval_id : undefined} data-decision-title={p.title}>
      <div className="card-top">
        {palette ? <Palette /> : <ClipboardList />}
        <strong>{p.title}</strong>
      </div>
      {palette && !approval && <PalettePreview palette={palette}/>}
      {approval ? appearancePreview(approval) : <p>{p.description}</p>}
      {legacy && <p className="meta">Refresh this older preview to compare it with your current settings.</p>}
      {waiting && <button className="secondary" disabled={busy} onClick={() => apply(true)}>Decline</button>}
      <button
        className={applied ? "secondary" : "primary approve-action"}
        disabled={busy || applied || (!!p.approval_id && !waiting)}
        onClick={() => apply()}
      >
        {applied ? (
          <>
            <Check />
            Applied
          </>
        ) : (
          legacy ? "Refresh preview" : approval?.status === "rejected" ? "Declined" : "Apply to workspace"
        )}
      </button>
      {error && (
        <p className="danger" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

function RecordedInspector({ approval, run: summary, log, footer, close, issueChanges }: {
  approval?: Approval; run?: Run; log?: RunEventLog; footer?: ReactNode; close?:()=>void; issueChanges?: ReactNode;
}) {
  const [evidence, setEvidence] = useState<{id: string; items: Run["evidence"]}>();
  const [evidenceError, setEvidenceError] = useState("");
  const [retry, setRetry] = useState(0);
  const needsEvidence = !!summary?.evidence_count && !summary.evidence.length;
  useEffect(() => {
    setEvidenceError("");
    if (!summary || !needsEvidence) return;
    const id = summary.id;
    const controller = new AbortController();
    api<Run["evidence"]>("/runs/" + id + "/evidence", "GET", undefined, controller.signal)
      .then(items => { if (!controller.signal.aborted) setEvidence({id, items}); })
      .catch(cause => { if (!controller.signal.aborted) setEvidenceError(asText(cause)); });
    return () => controller.abort();
  }, [summary?.id, summary?.updated_at, needsEvidence, retry]);
  const run = summary && needsEvidence && evidence?.id === summary.id ? {...summary, evidence: evidence.items} : summary;
  const fetched = useRunEvents(log ? undefined : run);
  const {events, error} = log ?? fetched;

  const tabs: InspectorTab[] = [];
  const artifacts = run?.evidence || [];
  const push = approval?.tool === "draft_git_action" && approval.value?.action === "push" ? approval.value : null;
  const patch = approval?.value?.diff || approval?.diff;
  if (issueChanges) {
    tabs.push({label: "Changes", content: issueChanges});
  } else if (approval) {
    const githubReply = approval.tool === "draft_github_reply";
    const preview = memoryPreview(approval) ?? sidebarProjectPreview(approval) ?? appearancePreview(approval);
    tabs.push({ label: patch ? "Changes" : "Proposal", content: <>
      <ApprovalStatusTag status={approval.status} label={proposalStatusLabel(approval,run)}/>
      {prCheckoutSummary(approval)}
      {permissionLabel(approval) && <p className="meta">{permissionLabel(approval)}</p>}
      {push && <div className="push-details"><dl className="push-target">
        {[
          ["Local branch", push.branch], ["Destination", push.destination], ["Target ref", push.target_ref], ["Revision", push.revision],
        ].map(([label, value]) => value && <div key={label}><dt>{label}</dt><dd><code>{value}</code></dd></div>)}
      </dl>
      {push.commits && <><strong>Commits</strong><pre>{push.commits}</pre></>}
      </div>}
      {permissionOnly(approval) ? <p className="meta">Permission change only</p>
        : githubReply ? <GitHubCommentPreview value={approval.value} content={approval.content}/> : patch ? <PatchFiles text={patch} path={approval.path} /> : preview ?? <>
        {approval.path && <p className="inspector-filename">{approval.path}</p>}
        <pre>{approval.content || approval.path || approval.description}</pre>
      </>}
      {!githubReply && (patch || preview || hasPermissionDetails(approval)) && <details><DisclosureSummary>Exact proposal</DisclosureSummary>
        <pre>{exactProposal(approval)}</pre>
      </details>}
    </> });
  }
  const changes = artifacts.filter(e => e.kind === "diff" || /^(?:diff --git |--- [^\n]+\n\+\+\+ )/m.test(e.content));
  const checks = artifacts.filter(e => e.kind === "check" || e.kind === "test");
  const other = artifacts.filter(e => !checks.includes(e) && !changes.includes(e));
  const calls = useMemo(() => agentActions(events), [events]);
  const hasCommands = calls.some(action => action.terminal);
  const steps = useMemo(() => latestPlan(events), [events]);
  if (changes.length) tabs.push({ label: approval ? "Run changes" : "Changes", content: changes.map((e,i) =>
    <section key={i}><h3>{e.title}</h3><PatchFiles text={e.content} path={e.path} /></section>) });
  if (steps.length) tabs.push({label: "Plan", content: <PlanSteps steps={steps} />});
  if (checks.length || hasCommands) tabs.push({ label: "Output", content: <>
    {checks.map((e,i) => <section key={i}><h3>{e.title}</h3><pre>{e.content}</pre></section>)}
    {hasCommands && <AgentTerminalSurface run={run} events={events} />}
  </> });
  if (other.length) tabs.push({ label: "Evidence", content: <div className="run-evidence-results">{other.map((e,i)=>
    <details key={i} open={other.length===1}><DisclosureSummary><FileText size={15}/><strong>{e.title}</strong>{e.status && <small>{e.status}</small>}</DisclosureSummary>
      {e.path && <code>{e.path}</code>}<pre>{e.content}</pre></details>)}</div> });
  if (run) {
    tabs.push({ label: "Activity", content: <>
      <Activity run={run} events={events} calls={calls} steps={steps} />
      {error && <p className="inline-error">{error}</p>}
    </> });
    tabs.push({ label: "Memory", content: <RunMemory key={run.id} run={run} close={close}/> });
  }
  const report = browserReport(run, events);
  const hasPreviews = report.images.length > 0 || report.pages.length > 0;
  if (hasPreviews) tabs.push({ label: "Previews", content: <RunBrowserEvidence report={report} run={run}
    chatId={approval?.chat_id || run?.chat_id} projectId={approval?.project_id || run?.project_id || undefined} close={close} /> });
  const evidenceFailure = evidenceError && <div><p role="alert">{evidenceError}</p><button className="secondary" onClick={() => setRetry(n => n + 1)}>Retry evidence</button></div>;
  if (needsEvidence && evidence?.id !== summary?.id && !approval) {
    return <div className="inspector-content">{evidenceFailure || <p role="status">Loading run evidence…</p>}</div>;
  }
  let initial: InspectorTab["label"] | undefined;
  if (approval) initial = tabs[0].label;
  else if (run && activeRun(run) && calls.some(call => call.terminal && !call.exited && call.status === "in_progress")) initial = "Output";
  else if (run && activeRun(run) && steps.some(step => step.status === "in_progress")) initial = "Plan";
  else if (hasPreviews) initial = "Previews";
  else if (checks.length || hasCommands) initial = "Output";
  return <InspectorTabs tabs={tabs} initial={initial} footer={evidenceFailure ? <>{evidenceFailure}{footer}</> : footer} />;
}

type AuthorRun = Pick<Run, "provider" | "model" | "effort" | "options" | "review_of" | "helper_of" | "review_requester">;

function reviewRole(run: Pick<Run, "helper_of" | "review_requester">) {
  if (run.helper_of) return "Helper";
  switch (run.review_requester) {
    case "configuration": return "Automatic review";
    case "writer": return "Writer-requested review";
    case "user": return "Requested review";
    default: return "Reviewer";
  }
}

function runAgent(run: AuthorRun, providers: Provider[]) {
  if (!run.provider || run.provider === "workspace") return null;
  return {
    id: run.provider,
    name: providerName(providers, run.provider),
    model: runModelName(run),
    effort: runEffortName(run),
  };
}

export function MessageAuthor({message, run, providers = [], userName}: {
  message: Pick<Message, "role" | "provider" | "model" | "effort">; run?: AuthorRun; providers?: Provider[]; userName?: string | null;
}) {
  const {role} = message;
  const agent = role === "assistant" && runAgent(run?.provider ? run : message, providers);
  const messageModel = agent && (!message.provider || message.provider === agent.id) ? message.model : null;
  if (agent) return <>
    <AgentMark id={agent.id} name={agent.name} />
    <strong className="agent-label">{agent.model || messageModel || agent.name}</strong>
    {agent.effort && <span title="Reasoning effort" className="agent-effort">{agent.effort}</span>}
    {run?.review_of && <span>{reviewRole(run)}</span>}
  </>;
  return <>
    {role !== "user" && <BrandMark />}
    <strong>{role === "user" ? userName || "You" : role === "system" ? "Workspace" : "Chaathans"}</strong>
  </>;
}

/** A model or effort ID: listed choices when the agent reported them, else typed. */
export function ChoiceField({
  label,
  value,
  choices,
  placeholder,
  onCommit,
  disabled = false,
}: {
  /** Accessible name. Omit inside a labelled field. */
  label?: string;
  value: string;
  choices: { value: string; name: string }[];
  placeholder: string;
  onCommit: (value: string) => void;
  disabled?: boolean;
}) {
  return (
    <select aria-label={label} value={value} disabled={disabled || (!choices.length && !value)}
      onChange={e => onCommit(e.target.value)}>
      <option value="">{placeholder}</option>
      {value && !choices.some(c => c.value === value) &&
        <option disabled value={value}>{value} (saved, unlisted)</option>}
      {choices.map(c => <option key={c.value} value={c.value}>{c.name}</option>)}
    </select>
  );
}

export function ReviewDialog({
  run,
  data,
  onClose,
  requested,
  targetPicker,
}: {
  run: Run;
  data: State;
  onClose: () => void;
  requested: (review: Run) => void;
  targetPicker?: (disabled:boolean) => ReactNode;
}) {
  const project = data.projects.find((p) => p.id === run.project_id),
    prefs = data.preferences;
  const ready = data.providers.filter((p) => p.available && p.review !== false);
  const profiles = reviewerProfiles(prefs, project).filter((p) =>
    ready.some((r) => r.id === p.provider),
  );
  const [profile, setProfile] = useState(profiles[0]?.name || "");
  const usual = project?.reviewer_provider || prefs.reviewer_provider || "";
  const defaults = (id: string) =>
    id && id === usual
      ? {
          model: project?.reviewer_model || (usual === prefs.reviewer_provider ? prefs.reviewer_model : "") || "",
          effort: project?.reviewer_effort || (usual === prefs.reviewer_provider &&
            (!project?.reviewer_model || project.reviewer_model === prefs.reviewer_model) ? prefs.reviewer_effort : "") || "",
        }
      : { model: "", effort: "" };
  const [provider, setProvider] = useState(
      () =>
        (
          ready.find((p) => p.id === usual) ||
          ready.find((p) => p.id !== run.provider) ||
          ready[0]
        )?.id || "",
    ),
    [model, setModel] = useState(() => defaults(provider).model),
    [effort, setEffort] = useState(() => defaults(provider).effort),
    [posting, setPosting] = useState(false),
    [error, setError] = useState("");
  const catalog = useProviderOptions(data.providers.find(p => p.id === provider && !profile), model, true);
  // The modal focuses its Close button as it opens; start on the first choice.
  const first = useRef<HTMLSelectElement>(null);
  useEffect(() => first.current?.focus(), []);
  return (
    <Dialog title="Request independent review" onClose={onClose} closeDisabled={posting}>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          if (posting || !provider) return;
          setPosting(true);
          setError("");
          try {
            requested(
              await api<Run>("/runs/" + run.id + "/review", "POST", {
                ...(profile
                  ? { profile }
                  : {
                      provider,
                      ...(model.trim() ? { model: model.trim() } : {}),
                      ...(effort.trim() ? { effort: effort.trim() } : {}),
                    }),
              }),
            );
          } catch (e) {
            setError(asText(e));
            setPosting(false);
          }
        }}
      >
        {targetPicker?.(posting)}
        <p className="meta">
          A separate session checks this turn against its request and recorded
          evidence.
        </p>
        {profiles.length > 0 && (
          <Field label="Reviewer profile">
            <select
              aria-label="Reviewer profile"
              value={profile}
              onChange={(e) => setProfile(e.target.value)}
            >
              {profiles.map((p) => (
                <option key={p.name}>{p.name}</option>
              ))}
              <option value="">Custom reviewer</option>
            </select>
          </Field>
        )}
        {profile ? (
          <p className="meta">
            {profiles
              .filter((p) => p.name === profile)
              .map((p) =>
                [providerName(data.providers, p.provider), p.model, p.effort]
                  .filter(Boolean)
                  .join(" · "),
              )}
          </p>
        ) : (
          <>
            <Field label="Reviewer">
              <select
                ref={first}
                aria-label="Reviewer"
                required
                value={provider}
                onChange={(e) => {
                  setProvider(e.target.value);
                  setModel(defaults(e.target.value).model);
                  setEffort(defaults(e.target.value).effort);
                }}
              >
                {ready.map((p) => (
                  <option key={p.id} value={p.id}>
                    {(p.name || p.id) +
                      (p.id === run.provider ? " · wrote this turn" : "")}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Model (optional)">
              <ChoiceField
                label="Model (optional)"
                value={model}
                choices={catalog.models}
                placeholder="Agent default"
                onCommit={value => { setModel(value); setEffort(""); }}
              />
            </Field>
            <Field label="Reasoning effort (optional)">
              <ChoiceField
                label="Reasoning effort (optional)"
                value={effort}
                choices={catalog.efforts}
                placeholder="Agent default"
                onCommit={setEffort}
              />
            </Field>
            {catalog.detail && <p className="meta" role="status">{catalog.detail}</p>}
          </>
        )}
        {error && (
          <p className="inline-error" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" disabled={posting} onClick={onClose}>
            Cancel
          </button>
          <button className="primary" disabled={posting || !provider}>
            Request review
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function currentReview(writer: Run, peer: Run) {
  if (peer.proactive_outdated) return false;
  return !writer.owner_retried || (!!writer.review_digest && peer.review_digest === writer.review_digest);
}

export function canRequestReview(run: Run, data: State) {
  return !run.review_of && run.origin !== "review" && run.status === "completed" && !!run.session_id &&
    data.providers.some(p => p.available && p.review !== false);
}
function ReviewAction({run, data, changed, labeled}: {run: Run; data: State; changed?: () => void; labeled?: boolean}) {
  const [asking, setAsking] = useState(false);
  const [requestedId, setRequestedId] = useState("");
  if (!canRequestReview(run, data)) return null;
  const queuing = !!requestedId && !data.runs.some(r => r.id === requestedId);
  return <>
    {labeled ? <button className="secondary run-review-action" disabled={queuing} onClick={() => setAsking(true)}>
      <SearchCheck aria-hidden="true"/>{queuing ? "Queuing review" : "Request independent review"}</button> :
      <ChatActionButton icon={queuing ? LoaderCircle : SearchCheck} label={queuing ? "Queuing review" : "Request independent review"}
        disabled={queuing} onClick={() => setAsking(true)}/>}
    {asking && <ReviewDialog run={run} data={data} onClose={() => setAsking(false)} requested={review => {
      setRequestedId(review?.id || "");
      setAsking(false);
      changed?.();
    }}/>}
  </>;
}

export function DraftRestoreProblem({draft, text, update}: {
  draft: ReturnType<typeof useDraftFiles>; text: string; update: (value:string) => void;
}) {
  if (!draft.restoreFailed) return null;
  function discard() {
    const blocks = reviewedBlocks(text);
    if (blocks.some(block => block.fileKey)) {
      update(composeReviewed(editableProse(text),blocks.filter(block => !block.fileKey).map(block => block.raw)));
    }
    draft.discardAttachments();
  }
  return <p role="alert" className="meta">
    Could not load all draft attachments.{" "}
    <button type="button" className="text-button" onClick={draft.retryRestore}>Retry loading attachments</button>{" "}
    <button type="button" className="text-button" onClick={discard}>Discard draft attachments</button>
  </p>;
}

export function RunDetails({
  run: r,
  data,
  changed,
  resolved,
  reveal,
  targeted,
  summaryInReply,
  inTranscript = false,
  detailsFooter,
  inspectorSlot,
  messageAnchor,
  reportProgress,
}: {
  reportProgress?: (id:string, log:RunEventLog | undefined) => void;
  inspectorSlot?: string;
  messageAnchor?: string;
  targeted?: boolean;
  summaryInReply?: boolean;
  inTranscript?: boolean;
  detailsFooter?: ReactNode;
  resolved?: (key: string) => void;
  reveal?: (key: string) => void;
  run: Run;
  /** Workspace state. Supplies agent names and enables review requests. */
  data?: State;
  changed?: () => void;
}) {
  const inspector = useInspectorSource(r.title || "Agent run");
  // Move the trigger when the answer arrives without closing an open inspector.
  const [replyToolbar, setReplyToolbar] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => {
    setReplyToolbar(inspectorSlot ? document.getElementById(inspectorSlot) : null);
  }, [inspectorSlot]);
  const [expanded, setExpanded] = useState(Boolean(targeted));
  const toggle = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (!targeted || !toggle.current) return;
    setExpanded(true);
    focusTranscriptTarget(toggle.current, "center");
  }, [targeted]);
  const bodyId = useId();
  const timestamp = r.started_at || r.created_at;
  const [feedback, setFeedback] = useState("");
  const [submittingCommand, setSubmittingCommand] = useState(false);
  const commandInFlight = useRef(false);
  const retry = r.retry_run_id && data?.runs.find(item => item.id === r.retry_run_id);
  const retryActive = !!retry && activeRun(retry);
  async function command(verb: string) {
    if (commandInFlight.current) return;
    commandInFlight.current = true;
    setSubmittingCommand(true);
    try {
      const answer = await api<{ outcome?: string }>(
        "/runs/" + r.id + "/" + verb,
        "POST",
        verb === "cancel" ? {network_retry_at:r.network_retry_at} : {},
      );
      await changed?.();
      if (verb === "cancel") setFeedback("");
      else setFeedback(
        verb === "replay"
          ? "Replay: " + (answer.outcome || "complete")
          : "Queued for retry.",
      );
    } catch (e) {
      setFeedback(asText(e));
    } finally {
      commandInFlight.current = false;
      setSubmittingCommand(false);
    }
  }
  const waiting = ["waiting", "waiting_user", "waiting_input"].includes(r.status);
  const working = inTranscript && r.status === "running";
  const worked = inTranscript && r.status === "completed" && Number.isFinite(Date.parse(r.started_at ?? "")) &&
    Number.isFinite(Date.parse(r.finished_at ?? ""));
  const schedule = r.origin === "watch" && r.watch_id
    ? data?.watches.find(w => w.id === r.watch_id && w.kind === "schedule") : undefined;
  const triggered = worked && schedule && !r.provider && !r.source_run_id;
  const missingReport = inTranscript && r.watch_kind === "schedule" && r.status === "completed" && !inspectorSlot && !r.summary?.trim();
  const name = schedule && r.title?.startsWith(schedule.name + " · ") ? schedule.name : r.title;
  const issueTitle = inTranscript && r.origin === "watch" && (r.github_work || r.provider === "github-inbox")
    ? name?.match(/^(.+? · [\w.-]+\/[\w.-]+#\d+): (.+)$/s) : undefined;
  const heading = issueTitle?.[1].replace(/^Assess New issue · /, "Assess issue · ") || name || "Agent run";
  const received = worked && r.provider === "github-inbox" && !r.source_run_id;
  const startTime = Number.isFinite(Date.parse(timestamp)) && <span className="run-start-time">{r.started_at ? "Started" : "Created"} <time dateTime={timestamp}>
    {new Date(timestamp).toLocaleString(undefined, {dateStyle:"medium", timeStyle:"short"})}</time></span>;
  const showActivity = inTranscript && (working || waiting || expanded);
  const liveLog = useRunEvents(showActivity ? r : undefined);
  const displayedLog = showActivity && liveLog.loaded ? liveLog : undefined;
  const previousLog = useRef<RunEventLog | undefined>(undefined);
  useLayoutEffect(() => {
    if (previousLog.current === displayedLog) return;
    previousLog.current = displayedLog;
    reportProgress?.(r.id, displayedLog);
  }, [r.id, displayedLog, reportProgress]);
  const pendingApprovals = data?.approvals.filter(a => a.run_id === r.id && actionableApproval(a)) || [];
  const issueFiles = issueFileGroups(pendingApprovals, new Map([[r.id, r]]));
  const inspectorReview = inTranscript && !inspectorSlot && !r.summary?.trim() && data && canRequestReview(r, data);
  const inspectorDecisions = reveal && (pendingApprovals.length > 0 || waiting && r.question);
  const isReview = !!r.review_of || r.origin === "review";
  const originalReport = r.revision_of ? data?.runs.find(run => run.id === r.revision_of) : undefined;
  const currentRevision = originalReport?.status === "completed" && originalReport.final_message_id &&
    originalReport.revision_run_id === r.id && originalReport.chat_id === r.chat_id &&
    originalReport.watch_id === r.watch_id && originalReport.source_run_id === r.source_run_id;
  const initiative = data?.projects.find(project => project.id === r.project_id)?.initiative ?? data?.preferences.initiative;
  const reportChat = schedule && data?.chats.find(chat => chat.id === r.chat_id);
  const reportChatId = schedule && (schedule.chat_id ?? schedule.watch_chat_id ?? schedule.schedule_chat_id ??
    data?.runs.find(source => source.id === schedule.last_run_id && source.watch_id === schedule.id &&
      (source.project_id ?? null) === (schedule.project_id ?? null))?.chat_id);
  const canRetrySchedule = r.watch_kind === "schedule" && r.source_run_id && schedule &&
    schedule.retryable_report_ids?.includes(r.id) &&
    schedule.last_run_id === r.source_run_id && (schedule.project_id ?? null) === (r.project_id ?? null) &&
    (schedule.chat_id ?? null) === (r.schedule_owner_chat_id ?? null) &&
    reportChat && !reportChat.archived && reportChat.id === reportChatId &&
    (reportChat.project_id ?? null) === (r.project_id ?? null) && (schedule.chat_id || reportChat.origin === "watch") &&
    (r.requested_schedule || schedule.enabled && initiative !== "no") &&
    !r.tonight_id && (!r.revision_of || currentRevision) && !r.review_of && !r.retry_run_id;
  const canRetryReview = isReview && (!r.helper_of || !r.retry_run_id || retryActive);
  const retryInReport = inTranscript && r.experiment_result && r.experiment_pattern && !r.experiment_pattern.original_chat_id;
  const retryExperiment = r.experiment && !retryInReport && !r.retry_run_id &&
    data?.chats.find(chat => chat.id === r.chat_id)?.experiment_run_id === r.id;
  const agent = data && runAgent(r, data.providers);
  const reviewed = isReview
    ? data?.runs.find((x) => x.id === r.review_of)
    : undefined;
  const reviewedBy =
    reviewed && data ? runAgent(reviewed, data.providers) : null;
  const inspectButton = <ChatActionButton icon={PanelRightOpen} label="Inspect run" aria-expanded={inspector.active}
    onClick={e => inspector.toggle(e.currentTarget)}/>;

  return (
    <div className="run" data-run-state={r.status} data-message-id={messageAnchor} tabIndex={messageAnchor ? -1 : undefined}>
      <div className="run-heading">
        <button
          ref={toggle}
          className={"run-toggle" + (working || worked ? " run-working" : "")}
          aria-expanded={expanded} aria-controls={expanded ? bodyId : undefined}
          onClick={() => setExpanded(value => !value)}
        >
          <ChevronRight className="disclosure-mark" aria-hidden="true" />
          <span className="run-caption">
            <strong className={"run-name" + ((working || (worked && r.origin === "user")) && !isReview ? " sr-only" : "")} title={r.title || undefined}>{heading}</strong>
            <span className="run-metadata">
              {triggered ? <span>Schedule triggered</span> : received ? <span>Received</span> :
                (working || worked) && <WorkingTime startedAt={r.started_at} finishedAt={worked ? r.finished_at : null}/>}
              {missingReport && <span className="run-missing-report">No report returned</span>}
              {(agent?.model || isReview) && (
                <span className="tag run-agent">
                  {isReview && <span>{reviewRole(r)}</span>}
                  {agent?.model && <><AgentMark id={agent.id} name={agent.name} /><span>{agent.model}</span></>}
                  {agent?.effort && <span title="Reasoning effort" className="agent-effort">{agent.effort}</span>}
                </span>
              )}
              {!working && (!worked || isReview) && <span className="tag run-status">{assignmentStatusLabel(r)}</span>}
              {expanded && (working || worked) && startTime}
            </span>
          </span>
        </button>
        {replyToolbar ? createPortal(inspectButton, replyToolbar) : inspectButton}
        {!inTranscript && data && <ReviewAction run={r} data={data} changed={changed}/>}
      </div>
      {inspector.panel(<RecordedInspector run={r} log={showActivity ? liveLog : undefined} close={inspector.close} footer={inspectorReview || inspectorDecisions ? <>
        {inspectorReview && <ReviewAction run={r} data={data!} changed={changed} labeled/>}
        {inspectorDecisions && <div className="actions run-decision-links">
        {pendingApprovals.map(a => {
          const files = issueFiles.get(a.id);
          if (files && files[0] !== a) return null;
          return <button key={a.id} onClick={() => { inspector.close(); requestAnimationFrame(() => reveal("approval:" + a.id)); }}>
            Review approval · {files ? issueFilesTitle(files) : a.title}
          </button>;
        })}
        {waiting && r.question && <button onClick={() => { inspector.close(); requestAnimationFrame(() => reveal(questionKey(r))); }}>Go to question</button>}
      </div>}</> : undefined} />)}
      {r.handoff && !(inTranscript && r.model_change_id && r.handoff.reason === "new_session") && <p className="meta">{r.handoff.reason === "native_reload_failed" ? "Native history could not be restored. " : ""}
        {r.handoff.reason === "catch_up" ? "Caught this session up with" : "Started this session with"} excerpts from {r.handoff.turn_ids.length} earlier {r.handoff.turn_ids.length === 1 ? "turn" : "turns"} in this chat.</p>}
      {expanded && (
        <div className="run-body" id={bodyId}>
          {issueTitle && <p className="run-subject">{issueTitle[2].split(/(?<!`)(`[^`\n]+`)(?!`)/g).map((part, i) =>
            i % 2 ? <code key={i}>{part.slice(1, -1)}</code> : part)}</p>}
          {!working && !worked && startTime && <p>{startTime}</p>}
          {isReview && (
            <p className="meta">
              {r.helper_of ? "Helper assignment" : "Independent review"}
              {reviewed
                ? " of “" +
                  reviewed.title +
                  "”" +
                  (reviewedBy ? ", written by " + (reviewedBy.model || reviewedBy.name) : "")
                : ""}
              .
            </p>
          )}
          {Boolean(r.snapshots) && r.origin === "watch" && (
            <button className="secondary" disabled={submittingCommand} onClick={() => command("replay")}>
              Replay recorded check
            </button>
          )}
          {r.summary && !summaryInReply && !(issueTitle && r.summary === r.title) && <p>{r.summary}</p>}
          {detailsFooter}
        </div>
      )}
      {messageAnchor && r.status === "failed" && <p className="run-failure" role="status">{r.summary}</p>}
      {waiting && r.question && !(inTranscript && r.question.kind === "permission") && (
        <Question
          key={r.question.id || r.question.message}
          run={r}
          question={r.question}
          agent={r.provider ? providerName(data?.providers || [], r.provider) : undefined}
          refresh={() => changed?.()} resolved={resolved}
        />
      )}
      {r.status === "completed" && (r.feedback_retryable || (r.origin === "watch" && r.github_work === "feedback_fix")) &&
        r.source_run_id && !r.review_of && !r.retry_run_id && (
          <button className="secondary" disabled={submittingCommand} onClick={() => command("retry")}>
            Reassess PR feedback
          </button>
        )}
      {!r.review_parent_id && ["blocked", "failed", "interrupted", "cancelled"].includes(r.status) &&
        (r.origin === "user" || canRetryReview || canRetrySchedule || retryExperiment || (r.github_work && r.source_run_id && !r.retry_run_id)) && (
          <button className="secondary run-retry" disabled={submittingCommand || retryActive} onClick={() => command("retry")}>
            {retryActive ? "Retry in progress" : r.helper_of ? "Retry assignment" : isReview ? "Retry review" : retryExperiment ? "Retry experiment" : "Retry turn"}
          </button>
        )}
      {r.status === "queued" && r.network_retry_at && (
        <button type="button" className="secondary run-retry" disabled={submittingCommand}
          onClick={() => command("cancel")}>Cancel retry</button>
      )}
      {feedback && (
        <p role="status" className="meta">
          {feedback}
        </p>
      )}
    </div>
  );
}

/** External content loads only after the user chooses to preview it. */
function ResolveReviews({writer, changed}: {writer: Run; changed: () => void}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function resolve() {
    setPending(true);
    setError("");
    try {
      await api("/runs/" + writer.id + "/resolve-reviews", "POST", {});
      await changed();
    } catch (err) {
      setError(asText(err));
    } finally {
      setPending(false);
    }
  }
  return <><button className="secondary" disabled={pending} onClick={resolve}>Resolve review feedback</button>
    {error && <p role="alert">{error}</p>}</>;
}

function ReviewReport({peer, messages, final, targeted, details, chat, providerLabel}: {
  peer: Run; messages: Message[]; final: Message; targeted: boolean; details: ReactNode; chat: ChatDetail; providerLabel: string;
}) {
  const name = peer.reviewer_name || peer.model || peer.provider || "Reviewer";
  const inspector = useInspectorSource(name);
  const [expanded, setExpanded] = useState(targeted);
  const anchor = useRef<HTMLDivElement>(null);
  const panelId = useId();
  useLayoutEffect(() => {
    if (targeted) {
      setExpanded(true);
      if (anchor.current) focusTranscriptTarget(anchor.current, "center");
    }
  }, [targeted]);
  const firstParagraph = final.content.trim().split(/\n\s*\n/).find(p => !/^#{1,6} [^\n]+$/.test(p)) || peer.summary;
  const preview = peer.review_summary || firstParagraph?.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/\*\*|__|`/g, "").replace(/^#+\s*|^verdict:\s*/gi, "").trim();
  const body = <Prose run={peer} chatId={chat.id} projectId={chat.project_id || undefined}
    messageId={final.id} copyCode>{final.content}</Prose>;
  return <div className="review-report" ref={anchor} data-message-id={final.id} tabIndex={-1}>
    <div className="review-report-heading">
      <span><AgentMark id={peer.provider || ""} name={providerLabel}/><strong>{name}</strong>
        {peer.status !== "completed" && <small>{assignmentStatusLabel(peer)}</small>}</span>
      <div className="review-report-actions">
        <button type="button" aria-expanded={expanded} aria-controls={expanded ? panelId : undefined}
          onClick={() => setExpanded(!expanded)}>{expanded ? "Hide" : "View"}</button>
        <button type="button" onClick={e => inspector.toggle(e.currentTarget)} aria-expanded={inspector.active}>
          <PanelRightOpen aria-hidden="true"/>{inspector.active ? "Close sidebar" : "View in sidebar"}</button>
      </div>
    </div>
    {!expanded && <p className="review-preview">{preview}</p>}
    {expanded && <div id={panelId} className="review-report-body">{body}{details}
      {messages.some(m => m.role === "assistant" && m.id !== final.id) && <details>
        <summary>Earlier reviewer messages</summary>{messages.filter(m => m.role === "assistant" && m.id !== final.id)
          .map(m => <Prose key={m.id} run={peer} chatId={chat.id} messageId={m.id}>{m.content}</Prose>)}</details>}
    </div>}
    {inspector.panel(<div className="inspector-content review-report-body">{body}</div>)}
  </div>;
}

export const Prose = memo(function Prose({ children, run, chatId, projectId, messageId, worktreeChatId, copyCode }: {
  children:string; run?:Run; chatId?:string; projectId?:string; messageId?:string; worktreeChatId?:string; copyCode?:boolean;
}) {
  return (
    <div className="markdown">
      <Markdown
        remarkPlugins={[remarkGfm]}
        components={{
          ...(copyCode && {pre: ResponseCodeBlock}),
          img: ({ alt, src }) => typeof src === "string" && (chatId || projectId)
            ? <PreviewLink image href={src} run={run} chatId={chatId} projectId={projectId} worktreeChatId={worktreeChatId} messageId={messageId}>{alt || "Reported image"}</PreviewLink>
            : <em>{alt || "Image attachment"}</em>,
          a: ({ href, children, node }) => {
            // Keep each image's own preview and download outside the link.
            const images: string[] = [];
            function visit(child: NonNullable<typeof node>["children"][number]) {
              if (child.type !== "element") return;
              if (child.tagName === "img") images.push(String(child.properties.src ?? ""));
              else child.children.forEach(visit);
            }
            node?.children.forEach(visit);
            const destination = {href,run,chatId,projectId,messageId,worktreeChatId};
            if (!images.length || (!chatId && !projectId)) return <PreviewLink {...destination}>{children}</PreviewLink>;
            return <>{children}{href && !images.includes(href) &&
              <PreviewLink {...destination} actionOnly>Open link</PreviewLink>}</>;
          },
        }}
      >
        {children}
      </Markdown>
    </div>
  );
}, (a, b) => a.children === b.children && a.chatId === b.chatId && a.projectId === b.projectId &&
  a.worktreeChatId === b.worktreeChatId && a.messageId === b.messageId && a.copyCode === b.copyCode && a.run?.id === b.run?.id && a.run?.updated_at === b.run?.updated_at);

export function Transcript({
  detail,
  decision,
  message,
  run,
  check,
  data,
  changed,
  report,
  emptySetup,
  onQuote,
}: {
  detail: ChatDetail;
  decision?: string;
  message?: string;
  run?: string;
  check?: string;
  data: State;
  changed: () => void;
  report?: (message: string) => void;
  emptySetup?: ReactNode;
  onQuote?: (text: string) => void;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const follow = useRef(!run);
  const pinnedTop = useRef(0);
  const pendingLatest = useRef(false);
  useLayoutEffect(() => { if (run) follow.current = false; }, [run]);
  const [away, setAway] = useState(false);
  const transcriptId = useId();
  const [hiddenDecision, setHiddenDecision] = useState<{key: string; title: string} | null>(null);
  const [resolvedKey, setResolvedKey] = useState("");
  const lastRequest = useRef("");
  function measureDecisions() {
    const node = viewport.current;
    if (!node) return;
    const bounds = node.getBoundingClientRect();
    const cards = Array.from(node.querySelectorAll<HTMLElement>("[data-decision-key]"));
    const visible = cards.some(card => {
      const rect = card.getBoundingClientRect();
      return rect.top <= bounds.bottom - 24 && rect.bottom >= bounds.top + 24;
    });
    const target = visible ? undefined : cards.find(card => card.closest(".pending-approvals")) ?? cards[0];
    const key = target?.dataset.decisionKey, title = target?.dataset.decisionTitle || "Pending decision";
    setHiddenDecision(old => key ? old?.key === key && old.title === title ? old : {key,title} : null);
  }
  function reveal(key: string) {
    if (!frame.current) return false;
    follow.current = false;
    return focusDecision(frame.current, key);
  }
  const focusMessage = useCallback((id: string) => {
    const target = frame.current?.querySelector<HTMLElement>('[data-message-id="' + CSS.escape(id) + '"]');
    if (!target) return false;
    follow.current = false;
    focusTranscriptTarget(target, "start");
    return true;
  }, []);
  const history = useImportedHistory(detail, focusMessage);
  const queued = useMemo(() => queuedMessages(detail.runs, detail.messages), [detail.runs, detail.messages]);
  const queuedTarget = !!run && queued.has(run) && !message && !decision;
  useLayoutEffect(() => {
    if (!queuedTarget || !run) return;
    const row = frame.current?.querySelector<HTMLElement>('[data-queued-run="' + CSS.escape(run) + '"]');
    if (row) focusTranscriptTarget(row, "center");
  }, [run, queuedTarget]);
  useLayoutEffect(() => {
    if (message) history.reveal(message);
  }, [detail.id, message]);
  useEffect(() => {
    const onRequest = (event:Event) => {
      const request = (event as CustomEvent).detail;
      if (request?.chatId === detail.id && typeof request.message === "string") history.reveal(request.message);
    };
    window.addEventListener("chaathans:focus-message",onRequest);
    return () => window.removeEventListener("chaathans:focus-message",onRequest);
  },[detail.id, history.reveal]);
  const decisions = [...data.approvals.filter(a => a.chat_id === detail.id && actionableApproval(a)).map(a => a.id),
    ...detail.runs.filter(r => r.question && activeRun(r)).map(questionKey)].join("|");
  useLayoutEffect(() => {
    measureDecisions();
    const request = detail.id + "/" + (decision || "");
    if (decision && lastRequest.current !== request) {
      if (reveal(decision)) lastRequest.current = request;
    }
    if (!decision) lastRequest.current = "";
    const root = frame.current;
    if (!resolvedKey || !root || findDecision(root, resolvedKey)) return;
    const nextControl = root.querySelector<HTMLElement>("[data-decision-key]");
    const next = nextControl?.dataset.decisionKey;
    if (next) reveal(next);
    else root.closest(".chat-view")?.querySelector<HTMLTextAreaElement>(".composer textarea")?.focus({preventScroll:true});
    setResolvedKey("");
  }, [detail.id, decision, decisions, resolvedKey]);
  useEffect(() => {
    const focus = (event: Event) => {
      const request = (event as CustomEvent).detail;
      if (request?.chatId === detail.id && typeof request.decision === "string") reveal(request.decision);
    };
    window.addEventListener("chaathans:focus-decision", focus);
    return () => window.removeEventListener("chaathans:focus-decision", focus);
  }, [detail.id]);

  function pinToBottom(node: HTMLElement) {
    node.scrollTop = node.scrollHeight;
    pinnedTop.current = node.scrollTop;
  }
  function trackPosition(node: HTMLElement, resized: boolean) {
    const atBottom = node.scrollHeight - node.clientHeight - node.scrollTop <= 8;
    if (holdingTranscriptPosition(node)) {
      follow.current = atBottom;
      if (atBottom) pinnedTop.current = node.scrollTop;
    } else if (resized && follow.current) {
      pinToBottom(node);
    } else if (atBottom) {
      pinnedTop.current = node.scrollTop;
      follow.current = true;
    } else if (node.scrollTop < pinnedTop.current - 1) {
      // A queued scroll event may arrive after streamed content grows.
      // Only moving back from the pinned position indicates a scroll up.
      follow.current = false;
    }
    setAway(!follow.current);
    measureDecisions();
  }
  function jumpToLatest() {
    const node = viewport.current;
    if (!node) return;
    if (history.end < history.count) {
      // Replacing an older page can reset scrollTop before the resize observer runs.
      pendingLatest.current = true;
      history.latest();
      return;
    }
    pendingLatest.current = false;
    follow.current = true;
    pinToBottom(node);
    setAway(false);
  }
  useLayoutEffect(() => {
    if (pendingLatest.current && history.end === history.count) jumpToLatest();
  }, [history.end, history.count]);
  useLayoutEffect(() => {
    const node = viewport.current;
    const body = content.current;
    if (!node || !body) return;
    if (!decision && !message && !run) jumpToLatest();
    // Streamed text, tool details and changes to the composer can resize either box.
    const observer = new ResizeObserver(() => trackPosition(node, true));
    observer.observe(node);
    observer.observe(body);
    return () => observer.disconnect();
  }, [detail.id]);
  const runsById = useMemo(() => new Map(detail.runs.map(run => [run.id, run])), [detail.runs]);
  const commandProposals = useMemo(() => new Map(detail.messages.flatMap(m =>
    m.proposal?.approval_id ? [[m.proposal.approval_id, m] as const] : [])), [detail.messages]);
  const chatApprovals = useMemo(() => data.approvals.filter(a => a.chat_id === detail.id), [data.approvals, detail.id]);
  const issueFiles = useMemo(() => issueFileGroups(chatApprovals, runsById), [chatApprovals, runsById]);
  const pendingPermissions = detail.runs.filter(r => r.question?.kind === "permission" &&
    ["waiting", "waiting_user", "waiting_input"].includes(r.status));
  const pendingApprovals = useMemo(() => chatApprovals.filter(a => {
    const writer = runsById.get(a.run_id);
    return actionableApproval(a) && (!writer?.experiment || writer.status === "completed");
  }), [chatApprovals, runsById]);
  const pinnedIds = useMemo(() => new Set(pendingApprovals.map(a => a.id)), [pendingApprovals]);
  const approvals = useMemo(() => chatApprovals.filter(a => !commandProposals.has(a.id)), [chatApprovals, commandProposals]);
  const empty = !detail.messages.length && !detail.runs.length && !chatApprovals.length && !detail.scheduled_reminders?.length;
  const project = empty && data.projects.find(p => p.id === detail.project_id);
  const replyDecisions = useMemo(() => {
    const byId = new Map<string, Approval>();
    const byRun = new Map<string, Approval[]>();
    for (const a of data.approvals) {
      if (a.chat_id !== detail.id) continue;
      byId.set(a.id, a);
      const group = byRun.get(a.run_id);
      if (group) group.push(a);
      else byRun.set(a.run_id, [a]);
    }
    return {byId, byRun};
  }, [data.approvals, detail.id]);
  const [visibleLogs, setVisibleLogs] = useState<ReadonlyMap<string, RunEventLog>>(() => new Map());
  const [boundaries, setBoundaries] = useState<ReadonlyMap<string, Pick<RunEventLog, "messageParts" | "endedWithActivity">>>(() => new Map());
  const reportProgress = useCallback((id: string, log: RunEventLog | undefined) => {
    // Retain only text boundaries after collapse. Transcripts with new messages
    // already have sequence numbers and never need this legacy data.
    const parts = log?.messageParts;
    if (parts || log?.endedWithActivity) setBoundaries(previous => {
      const saved = previous.get(id);
      const endedWithActivity = !!log?.endedWithActivity;
      return saved?.messageParts === parts && saved?.endedWithActivity === endedWithActivity
        ? previous : new Map(previous).set(id, {messageParts:parts, endedWithActivity});
    });
    setVisibleLogs(previous => {
      if (previous.get(id) === log) return previous;
      const next = new Map(previous);
      if (log) next.set(id, log);
      else next.delete(id);
      return next;
    });
  }, []);
  // Keep the original ID on the last block for deep links and response actions.
  // Visible tool updates do not rebuild messages or their indexes.
  const messages = useMemo((): (Message & {sourceId?: string})[] => {
    const delivered = placeDispatchedMessages(detail.messages, runsById);
    const parts = !boundaries.size ? delivered : delivered.flatMap(message => {
      const parts = message.run_id ? boundaries.get(message.run_id)?.messageParts?.[message.id] : undefined;
      if (!parts?.length || message.role !== "assistant") return [message];
      return parts.map((part, i) => {
        const last = i === parts.length - 1;
        return {...message, id:last ? message.id : message.id + "-part-" + i, sourceId:last ? undefined : message.id,
          first_event_seq:part.seq, content:message.content.slice(part.offset, parts[i+1]?.offset)};
      });
    });
    return interleaveNotices(parts, detail.timeline);
  }, [detail.messages, detail.timeline, boundaries, runsById]);
  const prompts = useMemo(() => messages.filter(m => m.role === "user" && m.mode !== "model_change" &&
    m.mode !== "permission" && !(m.run_id && queued.get(m.run_id)?.message.id === m.id)), [messages,queued]);
  const {messagesByRun, lastReplyByRun, summariesInReplies, finalByRun} = useMemo(() => {
    const messagesByRun = new Map<string, Message[]>();
    const lastReplyByRun = new Map<string, string>();
    const summariesInReplies = new Set<string>();
    const finalByRun = new Map<string, string>();
    for (const msg of messages) {
      if (!msg.run_id) continue;
      const group = messagesByRun.get(msg.run_id);
      if (group) group.push(msg);
      else messagesByRun.set(msg.run_id, [msg]);
      if (msg.role !== "assistant" || !msg.content.trim()) continue;
      const turn = runsById.get(msg.run_id);
      if (turn?.summary && msg.content.startsWith(turn.summary)) summariesInReplies.add(msg.run_id);
      const lastWasActivity = turn?.ended_with_activity || boundaries.get(msg.run_id)?.endedWithActivity;
      if (!lastWasActivity && (turn?.final_message_id === msg.id || (turn?.status === "completed" && !turn.final_message_id))) {
        finalByRun.set(msg.run_id, msg.id);
      }
      lastReplyByRun.set(msg.run_id, finalByRun.get(msg.run_id) ?? msg.id);
    }
    return {messagesByRun, lastReplyByRun, summariesInReplies, finalByRun};
  }, [messages, runsById, boundaries]);
  const groupedReviews = useMemo(() => {
    const byResult = new Map<string, Run[]>();
    const peers = new Set<string>();
    for (const peer of detail.runs) {
      if (!peer.review_of || peer.helper_of || activeRun(peer)) continue;
      const writer = runsById.get(peer.review_of);
      if (!writer || !currentReview(writer, peer)) continue;
      const revision = writer?.revision_run_id && runsById.get(writer.revision_run_id);
      const result = revision && revision.status === "completed" && !revision.proactive_outdated &&
        lastReplyByRun.has(revision.id) ? revision : writer;
      const replies = messagesByRun.get(peer.id);
      if (!result || !lastReplyByRun.has(result.id) || !lastReplyByRun.has(peer.id) ||
          replies?.some(m => m.role !== "assistant" || m.proposal || m.attachments?.length || m.memory_undo)) continue;
      const siblings = byResult.get(result.id) || [];
      siblings.push(peer);
      byResult.set(result.id, siblings);
      peers.add(peer.id);
    }
    return {byResult, peers};
  }, [detail.runs, runsById, messagesByRun, lastReplyByRun]);
  const renderApproval = (a: Approval) => {
    const files = issueFiles.get(a.id);
    if (files) return files[0] === a && <IssueFileReview key={a.run_id + ":" + a.status} files={files} run={runsById.get(a.run_id)!}
      project={data.projects.find(p => p.id === a.project_id)?.name} changed={changed} resolved={setResolvedKey} report={report}/>;
    return <ApprovalCard key={a.id} approval={a} changed={changed} resolved={setResolvedKey} draftFollowup={onQuote}
      run={runsById.get(a.run_id)} />;
  };
  const renderProposal = (m: Message) => <ProposalCard key={m.id} proposal={m.proposal!} chatId={detail.id}
    messageId={m.id} resolved={setResolvedKey} state={data} project={detail.project_id} changed={changed}/>;
  const responseActions = (text: string, writer?: Run, message?: string) => <ResponseActions content={text}>
    {onQuote && <ChatActionButton icon={Quote} label="Quote in reply"
      onClick={() => onQuote(text.trimEnd().split(/\r?\n/).map(line => line ? "> " + line : ">").join("\n") + "\n\n")}/>}
    {writer && message && <span className="response-inspect-slot" id={transcriptId + "-inspect-" + message}/>}
    {writer && <ReviewAction run={writer} data={data} changed={changed}/>}
    {message && <ExtensionLaunchers extensions={data.extensions} projects={data.projects} placement="response" project={detail.project_id} message={message} chat={detail.id}/>}
  </ResponseActions>;
  const isExperiment = (r: Run) => !!r.experiment || detail.experiment_run_id === r.id;
  const experimentResult = (r: Run) => {
    const proposals = approvals.filter(a => a.run_id === r.id && a.status !== "superseded" && a.status !== "preparing" && (a.status !== "pending" || r.status === "completed"));
    return <Fragment key={"experiment-result-" + r.id}>
      <ExperimentResult run={r} targetCheck={r.id === run ? check : undefined} approvals={proposals} changed={changed} targeted={r.id === run && !decision && !message} showSummary={!lastReplyByRun.has(r.id)}/>
      {proposals.filter(a => !pinnedIds.has(a.id)).map(renderApproval)}
    </Fragment>;
  };
  // A live turn ends in its working indicator. A completed turn ends in its final
  // reply, with the disclosure immediately before it. Keep a stable key as it moves.
  const sections = useMemo(() => {
    const cardsByRun = new Map<string, Approval[]>();
    for (const approval of approvals) {
      const r = runsById.get(approval.run_id);
      if (pinnedIds.has(approval.id) || !r || r.experiment || detail.experiment_run_id === r.id) continue;
      const cards = cardsByRun.get(r.id);
      if (cards) cards.push(approval);
      else cardsByRun.set(r.id, [approval]);
    }
    const groups = new Map<string, ReturnType<typeof progressSections>>();
    for (const id of new Set([...cardsByRun.keys(), ...visibleLogs.keys()])) {
      groups.set(id, progressSections(visibleLogs.get(id)?.events ?? [], messagesByRun.get(id) ?? [],
        finalByRun.get(id), cardsByRun.get(id) ?? []));
    }
    return groups;
  }, [approvals, pinnedIds, runsById, detail.experiment_run_id, visibleLogs, messagesByRun, finalByRun]);
  const progress = (r: Run, nextMessage: string | null) => sections.get(r.id)?.get(nextMessage)?.map(block =>
    block.type === "approval" ? renderApproval(block.approval) :
      <RunProgress key={"progress-" + block.rows[0].key} rows={block.rows} showAll={!activeRun(r)}/>);
  const helpersByWriter = useMemo(() => {
    const groups = new Map<string, Run[]>();
    for (const helper of detail.runs) {
      if (!helper.helper_of) continue;
      const siblings = groups.get(helper.helper_of);
      if (siblings) siblings.push(helper);
      else groups.set(helper.helper_of, [helper]);
    }
    return groups;
  }, [detail.runs]);
  const renderRun = (r: Run, messageAnchor?: string) => <Fragment key={"run-" + r.id}>
    {isExperiment(r) && !lastReplyByRun.has(r.id) && experimentResult(r)}
    <RunDetails run={r} inTranscript messageAnchor={messageAnchor} reportProgress={reportProgress} data={data} changed={changed} resolved={setResolvedKey} reveal={reveal}
      inspectorSlot={!messageAnchor && !activeRun(r) && lastReplyByRun.has(r.id) ? transcriptId + "-inspect-" + lastReplyByRun.get(r.id) : undefined}
      detailsFooter={!lastReplyByRun.has(r.id) && r.status === "completed" && !!r.summary?.trim() && responseActions(r.summary, r)}
      targeted={r.id === run && !decision && !message && !(isExperiment(r) && r.experiment_result)} summaryInReply={summariesInReplies.has(r.id)} />
    {helpersByWriter.has(r.id) && <PeerAssignments runs={helpersByWriter.get(r.id)!} providers={data.providers}
      answer={child => {
        const group = messagesByRun.get(child.id) || [];
        const result = group.find(m => m.id === child.final_message_id) || [...group].reverse().find(m => m.role === "assistant");
        const endedEarly = ["blocked", "failed", "interrupted", "cancelled"].includes(child.status);
        const text = endedEarly && !child.review_outcome ? child.summary || result?.content : result?.content || child.summary;
        return text ? <Prose run={child} chatId={detail.id} projectId={detail.project_id || undefined}
          messageId={result?.id}>{text}</Prose> : null;
      }}/>}
  </Fragment>;
  // Imported data can lack a run or message link. Place those entries by timestamp.
  const detached = [
    ...detail.runs.filter(r => !messagesByRun.has(r.id)).map(r => ({at: r.created_at, node: <Fragment key={r.id}>{progress(r,null)}{renderRun(r)}</Fragment>})),
    ...approvals.filter(a => !pinnedIds.has(a.id) && !runsById.has(a.run_id)).map(a => ({at: a.created_at, node: renderApproval(a)})),
  ].sort((a,b) => (Date.parse(a.at || "") || Infinity) - (Date.parse(b.at || "") || Infinity));
  const before = new Map<number, ReactNode[]>();
  for (const item of detached) {
    const pos = messages.findIndex(m => !m.native_time_unknown && Date.parse(m.created_at) > Date.parse(item.at || ""));
    before.set(pos, [...(before.get(pos) || []), item.node]);
  }
  const decisionRun = decision?.startsWith("approval:")
    ? data.approvals.find(a => "approval:" + a.id === decision && a.chat_id === detail.id)?.run_id
    : decision && detail.runs.find(r => questionKey(r) === decision)?.id;
  const taskRun = run || (message && detail.messages.find(m => m.id === message)?.run_id) || decisionRun;
  return (
    <div className="transcript-frame" ref={frame}>
    <ProactiveTaskBrief chat={detail} data={data} run={taskRun}/>
    {!empty && <button type="button" className="chat-skip-to-message" onClick={() =>
      viewport.current?.closest(".chat-view")?.querySelector<HTMLTextAreaElement>(".composer textarea")?.focus()
    }>Skip to message field</button>}
    <div className="transcript-body">
    <div ref={viewport} id={transcriptId} role="region" aria-label="Chat transcript" tabIndex={0}
      className="transcript-scroll"
      onClickCapture={e => {
        // Keep the expanded disclosure under the pointer or keyboard focus.
        if (e.target instanceof Element && e.target.closest("summary,[aria-expanded]")) follow.current = false;
      }}
      onScroll={e => trackPosition(e.currentTarget, false)}
    >
      <div className="history-anchor">
        <HistoryDots viewport={viewport} prompts={prompts} transcriptId={transcriptId}
          start={history.start} end={history.end} reveal={history.reveal}/>
      </div>
      <div className={"transcript" + (empty ? " empty-chat-transcript" : "")} ref={content}>
        {empty && <div className="empty-chat-intro">
          <span className="empty-chat-scope">{project ? <Folder aria-hidden="true" /> : <MessageSquare aria-hidden="true" />}
            {project ? project.name : "One-off chat"}
          </span>
          <h1>{detail.title}</h1>
          {emptySetup}
        </div>}
        <ActivePreviews chat={detail} changed={changed}/>
        <ScheduledReminders reminders={detail.scheduled_reminders} changed={changed}/>
        {messages.flatMap((m, index) => {
          if (index < history.start || (index >= history.end && index < history.count)) return before.get(index) ?? [];
          const r = m.run_id ? runsById.get(m.run_id) : undefined;
          if (r && groupedReviews.peers.has(r.id)) return before.get(index) ?? [];
          if (r && queued.get(r.id)?.message.id === m.id) return before.get(index) ?? [];
          const hasAgentText = m.role === "assistant" && !!m.content.trim();
          const progressNote = hasAgentText && r && lastReplyByRun.get(r.id) !== m.id &&
            !m.proposal && !m.memory_undo && !m.learned_memories?.length;
          const finishedReply = hasAgentText && !progressNote && !m.sourceId && (!r || !activeRun(r));
          const group = r && messagesByRun.get(r.id);
          const lastInRun = !!group && group.at(-1) === m;
          const final = r && finalByRun.get(r.id);
          const emptyScheduledReply = lastInRun && !final && r?.watch_kind === "schedule" && r.status === "completed" &&
            r.final_message_id === m.id && m.role === "assistant" && !m.content.trim() && !m.sourceId && !m.mode &&
            !m.proposal && !m.image_refs?.length && !m.attachments?.length && !m.memory_undo && !m.learned_memories?.length;
          const failureNotice = lastInRun && r?.status === "failed" && m.mode === "run_failure" &&
            m.content === r.summary && (!final || final === m.id);
          const runAnchor = emptyScheduledReply || failureNotice ? m.id : undefined;
          const directApproval = m.proposal?.approval_id && replyDecisions.byId.get(m.proposal.approval_id);
          const replyApprovals = !finishedReply ? [] : directApproval ? [directApproval]
            : r && lastReplyByRun.get(r.id) === m.id ? replyDecisions.byRun.get(r.id) ?? [] : [];
          const updatedDecision = replyApprovals.some(a => a.decided_at &&
            Date.parse(a.decided_at) >= Date.parse(m.created_at));
          const decisions = updatedDecision ? replyApprovals.flatMap(a => {
            const files = !directApproval && issueFiles.get(a.id);
            if (files && files[0] !== a) return [];
            const title = files ? issueFilesTitle(files) : a.title;
            return [(proposalStatusLabel(a, r) || approvalStatus(a.status)) + " · " + title];
          }) : [];
          const agentText = m.role === "assistant" && <Prose run={r} chatId={detail.id} projectId={detail.project_id || undefined}
            messageId={m.sourceId ?? m.id} copyCode={finishedReply}>{m.content}</Prose>;
          const userBody = <><ReviewedMessage text={m.content} chatId={detail.id} refs={m.image_refs} render={value=><Prose projectId={detail.project_id || undefined}
            worktreeChatId={detail.worktree ? detail.id : undefined} messageId={m.id}>{value}</Prose>}/>
                 {!!m.attachments?.length && <ul className="message-files" aria-label="Attached files">{m.attachments.map(file=>{
                   const href="/api/chats/"+encodeURIComponent(detail.id)+"/files/"+encodeURIComponent(file.id);
                   return <li key={file.id}>{file.kind==="image" && <AttachmentPreview src={href} title={file.name}/>}
                     <a download={file.name} href={href}>{file.kind!=="image" && <FileText/>}<span>{file.name}</span><small>{fileSize(file.size)}</small></a></li>;
                 })}</ul>}</>;
          const resultPeers = r && lastReplyByRun.get(r.id) === m.id && groupedReviews.byResult.get(r.id);
          const reviewWatch = resultPeers && r?.watch_id && data.watches.find(w => w.id === r.watch_id);
          const canResolve = reviewWatch && reviewWatch.enabled && !reviewWatch.notebook_target &&
            (!reviewWatch.last_run_id || reviewWatch.last_run_id === r!.source_run_id) && !r!.revision_of && !r!.revision_run_id &&
            (!r!.owner_retried || r!.watch_kind !== "schedule" || reviewWatch.current_recovered_report_ids?.includes(r!.id)) &&
            !r!.experiment && !r!.github_work && !r!.tonight_id && resultPeers &&
            resultPeers.some(peer => peer.auto_review && peer.review_outcome === "assessed" && peer.review_changes_requested !== false) &&
            !detail.runs.some(peer => peer.review_of === r!.id && peer.auto_review && activeRun(peer) && currentReview(r!, peer));
          const revised = r?.revision_run_id && groupedReviews.byResult.has(r.revision_run_id) && lastReplyByRun.get(r.id) === m.id;
          const identity = <><MessageAuthor message={m} run={r} providers={data.providers}/>
            {m.mode === "queue" && r?.status === "cancelled" && !r.started_at && <span>Cancelled before sending</span>}</>;
          return [
              ...(before.get(index) ?? []),
              index === history.start && history.start > 0 && <button key="history-earlier" className="history-page" onClick={history.showEarlier}>
                <ArrowUp aria-hidden="true"/>Show earlier messages
              </button>,
              r && progress(r,m.id),
              r && final === m.id && renderRun(r, runAnchor),
              runAnchor ? null : m.mode === "run_failure" ? <p key={m.id} className="transcript-notice" role="note" data-message-id={m.id} tabIndex={-1}>
                {m.content}
              </p> : m.mode === "model_change" ? <p key={m.id} className="transcript-notice" data-message-id={m.id}>
                <AgentMark id={m.provider || ""} />
                <span>Model changed to <strong>{m.model_name || m.model || providerName(data.providers, m.provider || "") || "Agent default"}</strong>
                  {m.effort && <> · {m.effort_name || m.effort}</>}</span>
              </p> : m.mode === "permission" ? <div key={m.id} className="transcript-notice user-decision" data-message-id={m.id}>
                <ShieldCheck aria-hidden="true"/><div><span>You chose <strong>{m.content}</strong></span>
                  {m.question && <details><summary>Permission details</summary><p>{m.question}</p></details>}</div>
              </div> : <article key={"message-" + m.id} data-message-id={m.id} tabIndex={-1}
              role={progressNote ? "note" : undefined}
              aria-label={progressNote ? "Agent progress" : undefined}
              className={progressNote ? "transcript-notice" : "message " + (m.role === "user" ? "user" : "assistant")}
            >
              {resultPeers && r?.origin === "watch" && <h3 className="watch-result-title">{r.revision_of ? "Revised result" : "Watch result"}</h3>}
              {r?.watch_kind === "schedule" && r.revision_of && r.proactive_outdated && r.final_message_id === m.id &&
                <h3 className="watch-result-title">Outdated revision</h3>}
              {progressNote ? <MessageSquare aria-hidden="true"/> : updatedDecision ? <>
                <div className="reply-decision" role="status" aria-label="Decision update">
                  {decisions.map((text, i) => <p key={i}>{text}</p>)}
                </div>
                <details className="reply-before-decision"><summary>Original reply</summary>
                  <TurnMeta message={m}>{identity}</TurnMeta>{agentText}
                </details>
              </> : <TurnMeta message={m}>{identity}</TurnMeta>}
              {m.mode === "answer" && m.question && <blockquote className="answered-question">{m.question}</blockquote>}
              {m.role === "assistant" ? !updatedDecision && (revised ? <details className="earlier-watch-result">
                <summary>Original result</summary>{agentText}</details> : agentText) : userBody}
              {data.preferences.dynamic_chat_ui && finishedReply && m.visual_title && !updatedDecision &&
                r?.status === "completed" && r.final_message_id === m.id &&
                <ChatVisual messageId={m.id} title={m.visual_title}/>}
              {!m.sourceId && (m.memory_undo || m.learned_memories?.length) ?
                <FeedbackReceipts message={m} memories={data.memories} changed={changed}/> : null}
              {!m.sourceId && m.proposal && !pinnedIds.has(m.proposal.approval_id || "") && renderProposal(m)}
              {finishedReply && responseActions(updatedDecision ? decisions.join("\n") : m.content, r && lastReplyByRun.get(r.id) === m.id ? r : undefined, m.id)}
            </article>,
              resultPeers && <section key={"reviews-" + r!.id} className="result-reviews" aria-label="Independent reviews">
                <h3>Independent reviews</h3>
                {resultPeers.map(peer => {
                  const replies = detail.messages.filter(m => m.run_id === peer.id);
                  const final = replies.find(m => m.id === peer.final_message_id) ||
                    replies.find(m => m.id === lastReplyByRun.get(peer.id))!;
                  return <ReviewReport key={peer.id} peer={peer} messages={replies} final={final} chat={detail} providerLabel={providerName(data.providers, peer.provider || "")}
                    targeted={run === peer.id || replies.some(m => m.id === message)}
                    details={<RunDetails run={peer} data={data} changed={changed} summaryInReply/>}/>;
                })}
                {canResolve && <ResolveReviews writer={r!} changed={changed}/>}
              </section>,
              r && lastInRun && progress(r,null),
              r && lastInRun && !final && renderRun(r, runAnchor),
              r && isExperiment(r) && lastReplyByRun.get(r.id) === m.id && experimentResult(r),
              index === history.end - 1 && history.end < history.count &&
                <button key="history-newer" className="history-page" onClick={history.showNewer}><ArrowDown aria-hidden="true"/>Show newer messages</button>,
          ];
        })}
        {before.get(-1)}
        {(pendingPermissions.length > 0 || pendingApprovals.length > 0) && <div className="pending-approvals" role="group" aria-label="Pending approvals">
          {pendingPermissions.map(r => <Question key={questionKey(r)} run={r} question={r.question!}
            agent={r.provider ? providerName(data.providers,r.provider) : undefined} refresh={changed} resolved={setResolvedKey}/>)}
          {pendingApprovals.map(a => {
            const command = commandProposals.get(a.id);
            return command ? renderProposal(command) : renderApproval(a);
          })}
        </div>}
        <FollowupQueue pending={queued} changed={changed} reveal={reveal} blockingRun={queued.size ? detail.runs.find(r =>
          !r.review_of && !r.helper_of && r.status !== "queued" && activeRun(r)) : undefined}/>
      </div>
    </div>
    {hiddenDecision ? <button className="jump-latest secondary" aria-controls={transcriptId} title={hiddenDecision.title} onClick={() => reveal(hiddenDecision.key)}><ClipboardList aria-hidden="true" /><span>Needs you · {hiddenDecision.title}</span></button> : (away || history.end < history.count) && <button className="jump-latest secondary" aria-controls={transcriptId} onClick={() => {
      jumpToLatest();
      viewport.current?.focus({preventScroll: true});
    }}><ArrowDown aria-hidden="true" />Jump to latest</button>}
    </div>
    </div>
  );
}
const sameText = (text: string, query: string) =>
  text.toLowerCase().includes(query.trim().toLowerCase());

function RelatedChats({
  chats,
  projects,
  projectId,
  selected,
  toggle,
  onClose,
}: {
  chats: Chat[];
  projects: Project[];
  projectId: string | null;
  selected: string[];
  toggle: (id: string) => void;
  onClose: () => void;
}) {
  const [q, setQ] = useState("");
  // The modal focuses its Close button as it opens; start in the search box.
  const search = useRef<HTMLInputElement>(null);
  useEffect(() => search.current?.focus(), []);
  const full = selected.length >= MAX_CONTEXT_CHATS;
  const matches = chats.filter((c) => sameText(c.title, q)).sort((a, b) => compareChatActivity(a, b));
  const shown = matches.slice(0, 80);
  const named = new Set(projects.map((p) => p.id));
  // The current scope leads, then each other project, then one-off chats.
  const groups = [
    ...projects.map((p) => ({
      key: p.id,
      name: p.id === projectId ? p.name + " · this project" : p.name,
      chats: shown.filter((c) => c.project_id === p.id),
    })),
    {
      key: "",
      name: "One-off chats",
      chats: shown.filter((c) => !c.project_id || !named.has(c.project_id)),
    },
  ]
    .filter((g) => g.chats.length)
    .sort(
      (a, b) =>
        Number(b.key === (projectId || "")) -
        Number(a.key === (projectId || "")),
    );
  return (
    <Dialog title="Add related chats" onClose={onClose}>
      <p className="meta context-limit">Each selected chat shares excerpts from its last 4 messages, up to 1,200 characters per message.</p>
      <input
        className="search-input"
        aria-label="Find a chat"
        ref={search}
        placeholder="Find a chat…"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      <div className="related-results">
        {groups.map((g) => (
          <section key={g.key} aria-label={g.name}>
            <h3>{g.name}</h3>
            {g.chats.map((c) => {
              const on = selected.includes(c.id);
              return (
                <button
                  type="button"
                  key={c.id}
                  aria-pressed={on}
                  disabled={!on && full}
                  onClick={() => toggle(c.id)}
                >
                  {on ? <Check /> : <MessageSquare />}
                  <span className="ellipsis">{c.title}</span>
                  <ChatTime className="meta" stamp={chatActivityAt(c)}/>
                </button>
              );
            })}
          </section>
        ))}
        {!matches.length && <p className="empty-line">No chats match.</p>}
        {matches.length > shown.length && (
          <p className="meta">Search to narrow {matches.length} chats.</p>
        )}
      </div>
      <div className="dialog-actions">
        <span className="meta grow" role="status">
          {selected.length} of {MAX_CONTEXT_CHATS} selected
        </span>
        <button type="button" className="primary" onClick={onClose}>
          Done
        </button>
      </div>
    </Dialog>
  );
}

// Only take focus from the original opener, never from a new keyboard
// selection or a field the user may be typing in while the transcript loads.
export function canFocusComposer(opener: Element | null) {
  const active = document.activeElement;
  if (active && active !== document.body && active !== opener) return false;
  return !active?.closest('[role="dialog"], [role="menu"], textarea, input, select') &&
    !(active instanceof HTMLElement && active.isContentEditable);
}

export function Composer({
  openingFocus,
  footerRef,
  signInNotice,
  openAgentSetup,
  goToQuestion,
  startsImportedSession,
  defaults,
  savedPermission,
  savedRegistryMode,
  permissionProvider,
  providersPending = false,
  savePermission,
  persistSelection,
  selection = {},
  agentChoices,
  reviewEdits = false,
  scope,
  providers,
  provider,
  rememberWriter,
  running,
  send,
  cancel,
  seed,
  initialDraft,
  initialContext,
  busy,
  related,
  projects,
  projectId,
  promptHistory,
  chatRuns = [],
  openCommand,
  mainChat = true,
  reviewable = false,
}: {
  openingFocus: React.RefObject<Element | null>;
  footerRef?: Ref<HTMLDivElement>;
  signInNotice?: React.ReactNode;
  openAgentSetup?: () => void;
  goToQuestion?: () => void;
  startsImportedSession?: boolean;
  defaults?: ModelDefaults;
  savedPermission?: PermissionMode;
  savedRegistryMode?: RegistryMode | null;
  permissionProvider?: string | null;
  providersPending?: boolean;
  savePermission?: (mode: PermissionMode, provider: string, registryMode?: RegistryMode | null) => Promise<void>;
  persistSelection?: (provider: string, selection: AgentSelection, names: AgentSelection) => Promise<void>;
  selection?: AgentSelection;
  agentChoices: Record<string, AgentSelection>;
  reviewEdits?: boolean;
  scope: string;
  providers: State["providers"];
  provider: string;
  rememberWriter: (provider: string, value: AgentSelection) => void;
  running: Run | undefined;
  send: (
    text: string,
    mode: "send" | "steer" | "queue",
    context: string[],
    files: DraftFile[],
    selection: AgentSelection,
    permission: PermissionMode,
    nativeCommand?: string,
    registryMode?: RegistryMode | null,
  ) => Promise<void>;
  cancel: (id: string) => Promise<void>;
  initialDraft?: string | null;
  initialContext?: string[];
  seed: { key: number; text: string; context?: string[]; appendTo?: string; onlyIfEmpty?: boolean } | null;
  busy: boolean;
  /** Other chats the user may attach as context for the next turn. */
  related: Chat[];
  projects: Project[];
  /** Project of the chat being composed, or null for a one-off chat. */
  projectId: string | null;
  promptHistory?: Message[];
  chatRuns?: Run[];
  reviewable?: boolean;
  mainChat?: boolean;
  openCommand?: (command: HostCommand, args: string, selection: AgentSelection, permission: PermissionMode, completed: () => void, registryMode?: RegistryMode | null) => void | Promise<void>;
}) {
  const id = "chaathans.draft." + scope,
    input = useRef<HTMLTextAreaElement>(null);
  const contextKey = "chaathans.draft-context." + scope;
  const hintId = useId();
  const commandListId = useId();
  const nativeKey = id + ".native-command";
  const openingCommand = useRef(false);
  const [selectedNative, setSelectedNative] = useState<{provider:string; invocation:string} | null>(() => {
    try { return JSON.parse(draftStorage.getItem(nativeKey) || "null"); } catch { return null; }
  });
  const [highlight, setHighlight] = useState(0), [commandsClosed, setCommandsClosed] = useState(false);
  function selectNative(value: typeof selectedNative) {
    setSelectedNative(value);
    try {
      if (value) draftStorage.setItem(nativeKey, JSON.stringify(value));
      else draftStorage.removeItem(nativeKey);
    } catch { /* The selection remains in this tab. */ }
  }
  const fileInput = useRef<HTMLInputElement>(null);
  const draft = useDraftFiles(scope);
  // Attachment errors block sending and commands, but the text is already available.
  const restoring = !draft.ready && !draft.restoreFailed;
  async function saveSelection(chosen: string, value: AgentSelection, names: AgentSelection) {
    if (persistSelection) await persistSelection(chosen, value, names);
    else if (chosen !== provider && requested === "full") await changePermission("auto");
    if (chosen !== provider) setDraftRegistryMode(null);
    rememberWriter(chosen,value);
  }
  const [draftPermission, setDraftPermission] = useState<{mode: PermissionMode; provider: string}>();
  const [draftRegistryMode, setDraftRegistryMode] = useState<RegistryMode | null>(null);
  const selectedAgent = providers.find(p => p.id === provider);
  const advertised = selectedAgent?.permission_modes ?? ["auto" as const];
  const supported = advertised.filter(mode => mode !== "full" || !reviewEdits);
  const requested = draftPermission?.mode ?? savedPermission ?? "auto";
  const binding = draftPermission?.provider ?? permissionProvider;
  const checkingPermissions = providersPending && !selectedAgent && (requested !== "auto" || !!savedRegistryMode);
  const permission = checkingPermissions || (supported.includes(requested) && (requested !== "full" || binding === provider))
    ? requested : "auto";
  const registryMode = selectedAgent?.registry_id
    ? scope.startsWith("new-") ? draftRegistryMode : permissionProvider === provider ? savedRegistryMode ?? null : null
    : null;
  async function changePermission(mode: PermissionMode) {
    await savePermission?.(mode, provider);
    if (scope.startsWith("new-")) setDraftPermission({mode, provider});
  }
  const [coarse, setCoarse] = useState(() => matchMedia("(pointer: coarse)").matches);
  useEffect(() => {
    const media = matchMedia("(pointer: coarse)");
    const changed = () => setCoarse(media.matches);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, []);
  const [text, setText] = useState(() => {
      try {
        return draftStorage.getItem(id) || "";
      } catch {
        return "";
      }
    }),
    [error, setError] = useState(""),
    [posting, setPosting] = useState(false),
    [context, setContext] = useState<string[]>(() => {
      try {
        const saved: unknown = JSON.parse(draftStorage.getItem(contextKey) || "[]");
        return Array.isArray(saved) ? saved.filter((value): value is string => typeof value === "string").slice(0, MAX_CONTEXT_CHATS) : [];
      } catch { return []; }
    }),
    [picking, setPicking] = useState(false);
  const currentContext = useRef(context);
  const contextEdited = useRef(false);
  function updateContext(next: string[]) {
    contextEdited.current = true;
    const currentContextWasSet = currentContext.current.length > 0;
    currentContext.current = next;
    setContext(next);
    try {
      if (next.length || initialContext || currentContextWasSet) draftStorage.setItem(contextKey, JSON.stringify(next));
      else draftStorage.removeItem(contextKey);
    } catch { /* Keep references available for this session. */ }
  }
  useEffect(() => {
    const fine = matchMedia("(hover: hover) and (pointer: fine)").matches;
    const target = new URLSearchParams(location.hash.split("?")[1]);
    if (fine && !target.has("run") && !target.has("decision") && !target.has("message") &&
        canFocusComposer(openingFocus.current))
      input.current?.focus({preventScroll:true});
  }, [scope, openingFocus]);
  const lastSeed = useRef(0);
  const editVersion = useRef(0);
  const latestText = useRef(text);
  const update = (v: string) => {
    editVersion.current++;
    latestText.current = v;
    setText(v);
    try {
      v ? draftStorage.setItem(id, v) : draftStorage.removeItem(id);
    } catch {
      /* Draft remains visible when storage is full. */
    }
  };
  useEffect(() => {
    if (!initialContext || contextEdited.current) return;
    try {
      if (draftStorage.getItem(contextKey) !== null) return;
    } catch { /* The composer can still hold source selections in this tab. */ }
    updateContext(initialContext.slice(0, MAX_CONTEXT_CHATS));
  }, [initialContext, contextKey]);
  const suggestionSeen = useRef(false);
  useEffect(() => {
    if (!initialDraft || suggestionSeen.current) return;
    suggestionSeen.current = true;
    // Remember delivery separately from the editable text, including a later clear.
    const seen = "chaathans.suggestion-seen." + scope;
    try {
      if (draftStorage.getItem(seen)) return;
      draftStorage.setItem(seen, "1");
      if (draftStorage.getItem(id) !== null) return;
    } catch { /* Keep the draft usable when browser storage is unavailable. */ }
    if (!editVersion.current) update(initialDraft);
  }, [initialDraft, id, scope]);
  useEffect(() => {
    if (seed && seed.key !== lastSeed.current && (!seed.appendTo || seed.appendTo === scope)) {
      lastSeed.current = seed.key;
      const separator = text.endsWith("\n\n") ? "" : text.endsWith("\n") ? "\n" : "\n\n";
      if (!seed.onlyIfEmpty || !text) update(seed.appendTo && text ? text + separator + seed.text : seed.text);
      if (seed.context) updateContext(seed.context.slice(0, MAX_CONTEXT_CHATS));
      // A source chat can deliver its suggested draft long after navigation.
      if (!seed.onlyIfEmpty || canFocusComposer(openingFocus.current)) input.current?.focus();
    }
  }, [seed?.key]);
  // A chat archived or removed elsewhere drops out of the references.
  const attached = context
    .map((ref) => related.find((c) => c.id === ref))
    .filter((c): c is Chat => !!c);
  const scopeName = (c: Chat) =>
    (c.project_id && projects.find((p) => p.id === c.project_id)?.name) ||
    "Standalone";
  const draftText = draft.ready && scope.startsWith("new-") ? restoreReviewedFiles(text,draft.files) : text;
  const [dismissedPrompt, dismissPrompt] = useState<string>();
  const replyId = promptHistory?.at(-1)?.id;
  const followup = useMemo(() => suggestedPrompt(promptHistory, chatRuns), [promptHistory, chatRuns]);
  const ghost = replyId && replyId !== dismissedPrompt && !busy && !posting && !running
    && draft.ready && !draftText && !attached.length && !draft.files.length ? followup : undefined;
  function acceptPrompt() {
    if (!ghost || latestText.current) return;
    update(ghost);
    dismissPrompt(replyId);
    input.current?.focus({preventScroll:true});
  }
  const blocks = reviewedBlocks(draftText);
  const prose = editableProse(draftText);
  const commandMatch = /^([/$][\w.:-]*)(?:\s+([\s\S]*))?$/.exec(prose);
  const invocation = draft.ready ? commandMatch?.[1] : undefined;
  const explicitNative = selectedNative?.invocation === invocation ? selectedNative : null;
  const configuredModel = defaults?.provider === provider ? defaults.model : undefined;
  const configuredEffort = defaults?.provider === provider ? defaults.effort : undefined;
  const commandEffort = selection.effort || ((!selection.model || selection.model === configuredModel) ? configuredEffort : undefined);
  const catalog = useCommandCatalog(selectedAgent,scope,projectId,permission,selection.model || configuredModel,commandEffort,!!invocation);
  const commands = composerCommands(catalog.native,providerName(providers,provider),reviewable,mainChat);
  const hostCommand = commands.find(row => row.host && (row.invocation === invocation || (invocation && row.aliases?.includes(invocation))));
  const agentCommand = commands.find(row => !row.host && row.invocation === invocation);
  const changedAgent = Boolean(running && ((running.provider && running.provider !== provider) ||
    (selection.model && selection.model !== running.model && selection.model !== runModel(running)) ||
    (selection.effort && selection.effort !== running.requested_effort && selection.effort !== runEffort(running))));
  const changedPermission = !!running && (permission !== (running.permission_mode ?? "auto") || !sameRegistryMode(registryMode, running.registry_mode));
  const queueOnly = !!running && (changedAgent || changedPermission || explicitNative || (!hostCommand && agentCommand) || running.steering !== true ||
    ["queued", "starting", "cancelling"].includes(running.status));
  const [delivery, setDelivery] = useState<{runId:string; mode:"steer"|"queue"; rejectedAt?:number}>();
  const queueSelected = queueOnly || (!!running && delivery?.runId === running.id && delivery.mode === "queue");
  const steeringRun = running && !queueSelected && running.provider === provider ? running : undefined;
  const steeringModel = steeringRun ? runModel(steeringRun) || undefined : undefined;
  const selectedEffort = steeringRun ? runEffortName(steeringRun) || null : selection.effort ||
    ((!selection.model || selection.model === configuredModel) ? configuredEffort : undefined);
  const canPost = draft.ready && (!!text.trim() || draft.files.length > 0) && !busy && !posting && !checkingPermissions;
  const options = invocation ? commands.filter(row => [row.invocation, ...(row.aliases ?? [])].some(
    name => name.slice(1).toLowerCase().includes(invocation.slice(1).toLowerCase()))) : [];
  // Losing focus hides suggestions without treating an unknown command as literal text.
  const [messageFocused, setMessageFocused] = useState(false);
  useLayoutEffect(() => {
    // Native events also fire when a closing dialog restores focus during React's commit.
    const message = input.current;
    if (!message) return;
    const focus = () => setMessageFocused(true);
    const blur = () => setMessageFocused(false);
    setMessageFocused(message === document.activeElement);
    message.addEventListener("focus", focus);
    message.addEventListener("blur", blur);
    return () => {
      message.removeEventListener("focus", focus);
      message.removeEventListener("blur", blur);
    };
  }, []);
  const showCommands = messageFocused && !!openCommand && !!invocation && !commandsClosed && !/\s/.test(prose) && invocation.startsWith("/");
  const position = Math.min(highlight,Math.max(0, options.length-1));
  async function openHost(command: HostCommand, args: string) {
    if (openingCommand.current || !draft.ready) return;
    if (command === "peer-review" && args) {setError("Use /peer-review on its own, then choose a run."); return;}
    if (draft.files.length || blocks.length || attached.length) {
      setError("Remove attachments and related chats before using a command."); return;
    }
    const version = editVersion.current;
    setError("");
    setCommandsClosed(true);
    openingCommand.current = true;
    try {
      await openCommand?.(command,args,selection,permission,() => {if (editVersion.current === version) update("");},registryMode);
    } catch (e) { setError(asText(e)); }
    finally { openingCommand.current = false; }
  }
  function chooseCommand(row: ComposerCommand) {
    if (row.disabled) {setError(row.disabled); return;}
    if (row.host) { selectNative(null); openHost(row.host,""); return; }
    selectNative({provider,invocation:row.invocation});
    setCommandsClosed(true);
    setError("");
    update(row.invocation + " ");
    input.current?.focus();
  }
  async function addFiles(files: File[]) {
    if(!files.length || busy || posting || !draft.ready)return;
    const error=checkFiles([...draft.files.map(d=>d.file), ...files]);
    if(error){setError(error);return;}
    setError("");
    await draft.replace([...draft.files,...files.map(file=>({key:crypto.randomUUID(),file}))]);
  }
  useEffect(()=>{
    if (!scope.startsWith("new-")) return;
    function capture(event: Event) {
      const captured=(event as CustomEvent<{scope?:string;file?:File;text?:string;respond?:(error?:string)=>void}>).detail;
      if(!captured || (captured.scope && captured.scope!==scope))return;
      if(busy || posting || !draft.ready){captured.respond?.("The draft is still busy. Try adding the capture again.");return;}
      let content=captured.text;
      if(captured.file){
        const error=checkFiles([...draft.files.map(d=>d.file),captured.file]);
        if(error){captured.respond?.(error);return;}
        const key=crypto.randomUUID();
        void draft.replace([...draft.files,{key,file:captured.file}]);
        if(content) content=bindReviewedFile(content,key);
      }
      if (content) update(composeReviewed(text,[content]));
      input.current?.focus();
      captured.respond?.();
    }
    window.addEventListener("chaathans:captured-draft",capture);
    return ()=>window.removeEventListener("chaathans:captured-draft",capture);
  },[scope,draft.files,draft.ready,text,busy,posting]);
  async function submit(queue = queueSelected) {
    if (!canPost) return;
    if (queueOnly) queue = true;
    let nativeCommand: string | undefined;
    if (invocation && openCommand) {
      const host = hostCommand;
      if (!explicitNative && host && (host.host !== "goal" || !commandMatch?.[2]?.trim())) {
        if (host.disabled) {setError(host.disabled); return;}
        openHost(host.host!,commandMatch?.[2]?.trim() || "");
        return;
      }
      if (explicitNative || !host) {
        const entry = agentCommand;
        if (explicitNative && explicitNative.provider !== provider) {setError("Choose this command again for the selected agent."); return;}
        if (entry?.disabled) {setError(entry.disabled); return;}
        if (entry) nativeCommand = entry.invocation;
        else if (explicitNative || (invocation.startsWith("/") && (!commandsClosed || catalog.pending))) {
          setError(catalog.pending ? "Checking the agent’s commands. Try again when the list loads."
            : explicitNative ? "This agent no longer offers the selected command."
            : "Unknown command. Press Escape to send this as text.");
          return;
        }
      }
      if ((nativeCommand || host) && (draft.files.length || blocks.length || attached.length)) {
        setError("Remove attachments and related chats before using a command."); return;
      }
      if (nativeCommand && running) queue = true;
    }
    const version = editVersion.current;
    setPosting(true);
    setError("");
    try {
      await send(
        draftText.trim(),
        queue ? "queue" : running ? "steer" : "send",
        attached.map((c) => c.id),
        draft.files, selection, permission, nativeCommand, registryMode,
      );
      if (delivery?.rejectedAt !== undefined) {
        setDelivery(current => current === delivery ? {runId:current.runId, mode:current.mode} : current);
      }
      if (version === editVersion.current) {update(""); selectNative(null);}
      else if (blocks.length) {
        const sentBlocks = new Set(blocks.map(block => block.raw));
        const next = latestText.current;
        update(composeReviewed(editableProse(next), reviewedBlocks(next)
          .filter(block => !sentBlocks.has(block.raw)).map(block => block.raw)));
      }
      if (draft.files.length) await draft.replace([]);
      if (currentContext.current === context) updateContext([]);
    } catch (e) {
      if (running && !queue && e instanceof RequestError && e.status === 409 && e.code === "steering_unavailable") {
        // Explain the change even if the draft was edited while the request was pending.
        setDelivery({runId:running.id, mode:"queue", rejectedAt:editVersion.current});
      } else setError(asText(e));
    } finally {
      setPosting(false);
    }
  }
  const agentProps={providers,provider,selection,openAgentSetup,defaults,savedSelections:agentChoices,fullAccess:requested === "full",
    steeringModel,displayEffort:selectedEffort,steering:!!steeringRun,onSelection:saveSelection};
  const attachment=<AttachMenu busy={busy || posting || !draft.ready} chooseFiles={()=>fileInput.current?.click()}
    chooseChat={()=>setPicking(true)} hasChats={related.length>0}/>;
  const sendLabel=running ? queueSelected ? "Queue follow-up" : "Steer run" : "Send message";
  return (
    <div className="compose-wrap">
      {signInNotice}
      {goToQuestion && queueSelected && <p className="compose-session-notice setup-hint">
        <span>This follow-up will wait for your answer.</span>
        <button className="chat-inline-action" type="button" onClick={goToQuestion}>Go to question</button>
      </p>}
      {startsImportedSession && <p id={hintId + "-session"} className="compose-session-notice">
        Your next message starts a new session using this chat as context.
      </p>}
      <div className="composer" onPaste={e=>{if(e.clipboardData.files.length){e.preventDefault();void addFiles(Array.from(e.clipboardData.files));}}} onDragOver={e=>{if(e.dataTransfer.types.includes("Files"))e.preventDefault();}}
        onDrop={e=>{if(e.dataTransfer.files.length){e.preventDefault();void addFiles(Array.from(e.dataTransfer.files));}}}>
        <input hidden ref={fileInput} type="file" multiple aria-label="Choose files to attach" onChange={e=>{const files=Array.from(e.currentTarget.files||[]);e.currentTarget.value="";void addFiles(files);}}/>
        <div className="composer-context">
          {draft.files.length>0 && <ul className="compose-files" aria-label="Files to send">{draft.files.map(({key,file})=>
            <li key={key}>{["image/png","image/jpeg","image/webp"].includes(file.type)?<DraftImagePreview file={file}/>:<FileText/>}
              <span title={file.name}>{file.name}</span><small>{fileSize(file.size)}</small>
              {blocks.filter(block=>block.fileKey===key).map(block=><ReviewedDraftDetails key={block.index} body={block.body}/>)}
              <button type="button" aria-label={"Remove "+file.name} disabled={posting || busy} onClick={()=>{
                if(blocks.some(block=>block.fileKey===key)) update(composeReviewed(prose,blocks.filter(block=>block.fileKey!==key).map(block=>block.raw)));
                void draft.replace(draft.files.filter(f=>f.key!==key));setError("");
              }}><X/></button>
            </li>)}</ul>}
          {draft.ready && <EvidenceDraftChips chatId={scope} chatRuns={chatRuns} text={draftText} fileKeys={draft.files.map(f=>f.key)} update={update}/>}
          {attached.length > 0 && (
            <ul className="related-chips" aria-label="Related chats">
              {attached.map((c) => (
                <li key={c.id}>
                  <MessageSquare />
                  <span className="ellipsis">{c.title}</span>
                  <span className="meta">{scopeName(c)}</span>
                  <IconButton
                    icon={X}
                    label={"Remove related chat " + c.title}
                    onClick={() =>
                      updateContext(context.filter((ref) => ref !== c.id))
                    }
                  />
                </li>
              ))}
            </ul>
          )}
        </div>
        {showCommands && <CommandList id={commandListId} rows={options} active={position} pick={chooseCommand} pending={catalog.pending} detail={catalog.detail}/>}
        <div className="composer-input">
        <textarea
          ref={input}
          aria-label="Message"
          readOnly={restoring}
          aria-busy={restoring || undefined}
          aria-autocomplete={showCommands ? "list" : ghost ? "inline" : undefined}
          aria-controls={showCommands ? commandListId : undefined}
          aria-activedescendant={showCommands && options.length ? commandListId + "-" + position : undefined}
          aria-describedby={[hintId, startsImportedSession && hintId + "-session", ghost && hintId + "-suggestion"].filter(Boolean).join(" ")}
          enterKeyHint={coarse ? "enter" : "send"}
          rows={2}
          maxLength={64000}
          placeholder={
            restoring ? "Opening draft…" : queueSelected ? "Write a follow-up for the next turn…" : running ? "Guide the current run…" : ghost || "Message your agent or type / for commands…"
          }
          value={prose}
          onChange={(e) => {
            const value = e.target.value;
            if (selectedNative && value.split(/\s+/,1)[0] !== selectedNative.invocation) selectNative(null);
            setCommandsClosed(false); setHighlight(0);
            update(composeReviewed(value,blocks.map(block=>block.raw)));
          }}
          onKeyDown={(e) => {
            if (ghost && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229 && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
              if (e.key === "Tab") { e.preventDefault(); acceptPrompt(); return; }
              if (e.key === "Escape") { e.preventDefault(); dismissPrompt(replyId); return; }
            }
            if (e.key === "Escape" && invocation?.startsWith("/") && !e.nativeEvent.isComposing) {
              e.preventDefault();setCommandsClosed(true);setError("");return;
            }
            if (showCommands && !e.nativeEvent.isComposing && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
              if (options.length && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
                e.preventDefault();setHighlight((position + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length);return;
              }
              if (options[position] && (e.key === "Tab" || (e.key === "Enter" && (position > 0 || options[position].invocation !== invocation)))) {
                e.preventDefault();chooseCommand(options[position]);return;
              }
            }
            if (
              e.key === "Enter" &&
              !e.shiftKey &&
              !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229 &&
              (!coarse || e.metaKey || e.ctrlKey)
            ) {
              e.preventDefault();
              if (!e.repeat) void submit(queueSelected || e.metaKey || e.ctrlKey);
            }
          }}
        />
        {ghost && <>
          <button type="button" className="accept-prompt" aria-label="Use suggested prompt" title="Use suggested prompt"
            onClick={acceptPrompt}>{coarse ? "Use" : "Tab"}</button>
          <span className="sr-only" id={hintId + "-suggestion"}>{coarse
            ? "Tap Use to edit this suggestion." : "Press Tab to edit this suggestion or Escape to dismiss it."}</span>
        </>}
        </div>
        <div className={"tools" + (running ? " active-composer-tools" : "")}>
          {attachment}
          {selectedAgent?.registry_id ? <RegistryPermissions key={JSON.stringify([provider, selection.model || configuredModel])}
            agent={selectedAgent} model={selection.model || configuredModel || ""} disabled={busy || posting}
            mode={registryMode} running={!!running && running.provider === provider} activeMode={running?.registry_mode}
            apply={async value => {
              if (scope.startsWith("new-")) setDraftRegistryMode(value);
              else await savePermission?.("auto", provider, value);
            }}/>
          : <ChatPermissions mode={permission} savedMode={requested} supported={supported} agentName={selectedAgent ? providerName(providers, provider) : "Agent"}
            fixedDefault={provider === "antigravity" && advertised.length === 1 && advertised[0] === "auto"}
            autoDescription={provider === "copilot" ? "Copilot reviews tool requests when its CLI supports assisted approvals. Requests that still need your decision appear in the chat."
              : provider === "claude" ? "Claude Code reviews tool calls when native Auto is available for the selected model and account. Otherwise Claude uses its default permissions and can ask you."
              : provider === "codex" ? "Codex reviews requests for additional access. Routine work can proceed within the chat’s workspace permissions." : undefined}
            activeDescription={provider === "claude" && running?.provider === provider && running.permission_mode !== "ask" &&
              (running.native_manual ?? running.native_permission === "default")
              ? "Claude Code’s default permissions" : undefined}
            disabled={!selectedAgent || busy || posting} reviewEdits={reviewEdits && advertised.includes("full")}
            activeMode={running ? running.permission_mode ?? "auto" : undefined} apply={changePermission}/>}
          <div className="right compose-delivery">
            <ComposerAgentMenu {...agentProps}/>
            {running && <>
              {queueOnly ? <span className="compose-delivery-fixed" title={running.steering === false
                ? "This agent session accepts follow-ups after its current turn finishes." : "This follow-up will start a new turn."}>Queue next</span> : <label className="compose-delivery-mode">
                <select aria-label="Follow-up action" value={queueSelected ? "queue" : "steer"}
                  onChange={e => setDelivery({runId:running.id,mode:e.target.value==="queue" ? "queue" : "steer"})}>
                  <option value="steer">Steer now</option><option value="queue">Queue next</option>
                </select>
              </label>}
              <StopRunButton onClick={() => cancel(running.id).catch((e) => setError(asText(e)))}/>
            </>}
            {(!running || text.trim() || draft.files.length > 0) && <button className="send primary" disabled={!canPost}
              aria-label={sendLabel} title={sendLabel} onClick={() => submit()}>
              {running && queueSelected ? <ArrowDownToLine aria-hidden="true"/> : <ArrowUp aria-hidden="true"/>}
            </button>}
          </div>
        </div>
      </div>
      <DraftRestoreProblem draft={draft} text={draftText} update={update}/>
      {draft.storageError && <p role="status" className="meta">{draft.storageError}</p>}
      {delivery?.rejectedAt === editVersion.current && !error && (
        <p role="status" className="meta">The agent couldn’t accept a correction. Your draft is unsent.
          {delivery.runId === running?.id && queueSelected && " Send again to queue it."}
        </p>
      )}
      {error && (
        <p role="alert" className="inline-error">
          {error}
        </p>
      )}
      <div className="compose-hint">
        {explicitNative && <span className="command-source">{providerName(providers,explicitNative.provider)} · {explicitNative.invocation}</span>}
        <span id={hintId} className="sr-only">{coarse
          ? "Return adds a new line. " + (queueOnly ? "Use Queue for the next turn." : running ? "Use Steer for this run or Queue for the next turn." : "Use Send message when ready.")
          : queueSelected ? "Enter queues the next turn. Shift and Enter add a new line."
          : running ? "Enter steers this run. Command or Control and Enter queues a follow-up. Shift and Enter add a new line."
          : "Enter sends. Shift and Enter add a new line."}</span>
        {footerRef && <div className="compose-quota-slot" ref={footerRef} />}
        {running && queueOnly && (changedAgent || changedPermission) && <span className="composer-key-hint">
          {changedAgent ? "Agent changes apply to the next turn" : "Permission changes apply to the next turn"}</span>}
      </div>
      {picking && (
        <RelatedChats
          chats={related}
          projects={projects}
          projectId={projectId}
          selected={attached.map((c) => c.id)}
          toggle={(ref) => {
              const live = currentContext.current.filter((x) => related.some((c) => c.id === x));
              updateContext(live.includes(ref)
                ? live.filter((x) => x !== ref)
                : live.length < MAX_CONTEXT_CHATS
                  ? [...live, ref]
                  : live);
          }}
          onClose={() => setPicking(false)}
        />
      )}
    </div>
  );
}
