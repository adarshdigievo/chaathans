import { questionKey } from "./decisionFocus";
import { CircleAlert, CircleHelp, FlaskConical, GitPullRequest, LogIn, ShieldQuestion } from "lucide-react";
import { activeRun, optionalExperimentFile, type Approval, type Provider, type Route, type Run, type State } from "./types";

export const kinds = {
  review: { label: "Review stopped", action: "Open review", Icon: CircleAlert },
  signin: { label: "Agent sign-in", action: "Reconnect agent", Icon: LogIn },
  question: { label: "Question", action: "Answer question", Icon: CircleHelp },
  permission: { label: "Permission", action: "Review permission", Icon: ShieldQuestion },
  approval: { label: "Approval", action: "Review approval", Icon: GitPullRequest },
  experiment: { label: "Experiment result", action: "Review changes", Icon: FlaskConical },
};
export type Item = {
  key: string; title: string; chatId: string; projectId: string | null; created: string;
} & ({kind: "approval"; approval: Approval; files?: Approval[]; run?: never} | {kind: "question" | "permission" | "review"; run: Run; approval?: never}
   | {kind:"experiment"; run:Run; files:Approval[]; approval?:never}
   | {kind:"signin"; provider:Provider; approval?:never; run?:never});
export type Go = (r: Route) => void;

export function actionableApproval(approval: Approval) {
  return approval.status === "pending" || (approval.status === "unconfirmed" &&
    approval.tool === "draft_git_action" && approval.value?.action === "push");
}

// Each file keeps its own approval and deep link. Group only siblings with the
// same decision state, so a previous decision never joins a pending selection.
export function issueFileGroups(approvals: Approval[], runs: Map<string, Run>) {
  const groups = new Map<string, Approval[]>();
  for (const file of approvals) {
    if (file.kind !== "file_edit" || file.github_work !== "issue_fix" || file.feedback_target != null ||
        file.applying || !file.path || !["pending", "approved", "rejected"].includes(file.status)) continue;
    const run = runs.get(file.run_id);
    if (run?.github_work !== "issue_fix" || run.status !== "completed" || run.experiment || !run.source_run_id ||
        !file.project_id || file.project_id !== run.project_id || !file.chat_id || file.chat_id !== run.chat_id) continue;
    const key = file.run_id + ":" + file.status;
    const group = groups.get(key);
    if (group) group.push(file); else groups.set(key, [file]);
  }
  const byId = new Map<string, Approval[]>();
  for (const files of groups.values()) {
    if (files.length > 1) for (const file of files) byId.set(file.id, files);
  }
  return byId;
}

export function issueFilesTitle(files: Approval[], project?: string) {
  return files.length + " file changes" + (project ? " in " + project : "");
}

export function attentionItems(data: State): Item[] {
  const items: Item[] = [];
  const chatProjects = new Map(data.chats.map(c => [c.id, c.project_id]));
  const runs = new Map(data.runs.map(run => [run.id, run]));
  const issueFiles = issueFileGroups(data.approvals, runs);
  const experimentFiles = new Map<string, Approval[]>();
  const heldWriters = new Set(data.approvals.filter(a => a.status === "preparing").map(a => a.run_id));
  const reviewAttempts = new Map<string,Run[]>();
  for (const provider of data.providers) {
    if (!provider.auth_recovery) continue;
    const chatId = provider.auth_recovery.chat_id || "";
    items.push({key:"signin-"+provider.id, kind:"signin", provider, title:"Reconnect " + (provider.name || provider.id),
      chatId, projectId:chatProjects.get(chatId) ?? null, created:provider.auth_recovery.since});
  }
  for (const run of data.runs) {
    if (run.review_of && heldWriters.has(run.review_of) && run.reviewer_key && !run.helper_of && !run.review_policy_removed) {
      const key = JSON.stringify([run.review_of,run.reviewer_key]);
      const attempts = reviewAttempts.get(key);
      if (attempts) attempts.push(run); else reviewAttempts.set(key,[run]);
    }
    if (!["waiting", "waiting_input", "waiting_user"].includes(run.status) || !run.question) continue;
    const kind = run.question.kind === "permission" ? "permission" : "question";
    items.push({ key: ["run", run.id, run.question.id].filter(Boolean).join("-"), kind, title: run.question.message.split("\n")[0] || run.title,
      chatId: run.chat_id, projectId: run.project_id === undefined ? chatProjects.get(run.chat_id) ?? null : run.project_id, created: run.updated_at, run });
  }
  for (const attempts of reviewAttempts.values()) {
    if (!attempts.some(r => r.auto_review) || attempts.some(r => activeRun(r) || r.status === "completed")) continue;
    const failed = attempts.filter(r => ["failed","blocked","interrupted","cancelled"].includes(r.status))
      .sort((a,b) => b.created_at.localeCompare(a.created_at))[0];
    if (failed) items.push({key:"review-"+failed.id, kind:"review", title:failed.title, chatId:failed.chat_id,
      projectId:failed.project_id ?? chatProjects.get(failed.chat_id) ?? null, created:failed.updated_at, run:failed});
  }
  for (const approval of data.approvals) {
    if (!actionableApproval(approval)) continue;
    const writer = runs.get(approval.run_id);
    if (writer && optionalExperimentFile(approval, writer)) {
      const group = experimentFiles.get(writer.id);
      if (group) group.push(approval); else experimentFiles.set(writer.id, [approval]);
      continue;
    }
    const files = issueFiles.get(approval.id);
    if (files && files[0] !== approval) continue;
    const issue = files && (writer?.subject_number ?? runs.get(writer?.source_run_id || "")?.subject_number);
    const title = files ? issueFilesTitle(files) + (issue ? " · #" + issue : "") : approval.title;
    items.push({ key: "approval-" + approval.id, kind: "approval", title,
      chatId: approval.chat_id, projectId: approval.project_id ?? chatProjects.get(approval.chat_id) ?? null,
      created: approval.created_at || "", approval, files });
  }
  for (const [id, files] of experimentFiles) {
    const run = runs.get(id)!;
    items.push({key:"experiment-" + id, kind:"experiment", run, files, chatId:run.chat_id,
      projectId:run.project_id ?? chatProjects.get(run.chat_id) ?? null, title:run.title || "Project experiment",
      created:run.finished_at || run.updated_at});
  }
  return items.sort((a, b) => a.created.localeCompare(b.created) || a.key.localeCompare(b.key));
}

export function origin(data: State, item: Item) {
  const chat = data.chats.find(c => c.id === item.chatId);
  if (item.kind === "signin" && !chat) return {projectName:"Workspace", chatName:"Coding client", chat};
  const project = data.projects.find(p => p.id === item.projectId);
  const unknownProject = !chat && (item.approval || item.run)?.project_id === undefined;
  const projectName = project?.name || (item.projectId || unknownProject ? "Unavailable project" : "One-off chats");
  const chatName = chat ? chat.title + (chat.archived ? " (archived)" : "") : "Chat unavailable";
  return { projectName, chatName, chat };
}

export const inboxRoute = (item: Item, project?: string): Route => ({ view: "approvals", id: item.key, project });

export function decisionRoute(data: State, item: Item, project?: string): Route {
  if (item.kind === "signin") return inboxRoute(item, project);
  if (!data.chats.some(c => c.id === item.chatId && !c.archived)) return inboxRoute(item, project);
  return chatRoute(item.chatId, item);
}

export function chatRoute(id: string, item?: Item): Route {
  if (!item || item.kind === "signin") return {view:"chat", id};
  if (item.kind === "review" || item.kind === "experiment") return {view:"chat", id, run:item.run.id};
  const decision = item.approval ? "approval:" + item.approval.id : questionKey(item.run);
  return {view:"chat", id, decision};
}

export function hasUnreadResult(chat: State["chats"][number], openedChat?: string) {
  return !chat.archived && chat.id !== openedChat && !!chat.latest_result_id && chat.latest_result_id !== chat.seen_result_id;
}

export function chatSignals(data: State, items: Item[], openedChat?: string) {
  const attention = new Map<string, Item[]>();
  for (const item of items) {
    const existing = attention.get(item.chatId);
    if (existing) existing.push(item);
    else attention.set(item.chatId, [item]);
  }
  const active = new Map<string, string>();
  const writers = new Set<string>();
  for (const run of data.runs.filter(activeRun)) {
    if (run.status === "running" && !run.review_of && run.origin !== "review") writers.add(run.chat_id);
    const current = active.get(run.chat_id);
    if (!current || current === "queued" || run.status === "running") active.set(run.chat_id, run.status);
  }
  const unread = new Set(data.chats.filter(chat => hasUnreadResult(chat, openedChat)).map(chat => chat.id));
  return (chatId: string) => {
    const pending = attention.get(chatId) || [];
    const waiting = pending.filter(item => item.kind !== "experiment").length;
    const status: "waiting" | "running" | "reviewable" | "unread" | "idle" = waiting ? "waiting" : active.has(chatId) ? "running" : pending.length ? "reviewable" : unread.has(chatId) ? "unread" : "idle";
    const state = active.get(chatId);
    const reviewing = state === "running" && !writers.has(chatId);
    const label = waiting ? "Waiting · " + waiting + (waiting === 1 ? " request" : " requests") :
      state === "queued" ? "Queued" : state === "cancelling" ? "Stopping" : reviewing ? "Reviewing" : state === "running" ? "In progress" :
      state ? "Waiting" : pending.length ? "Experiment ready to review" : unread.has(chatId) ? "New result" : "Idle";
    return { pending, status, label, working: state === "running" && !waiting };
  };
}
