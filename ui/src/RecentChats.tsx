import { Bot, ChevronRight, CircleAlert, FlaskConical, GitPullRequest, MessageSquare } from "lucide-react";
import { useEffect, useId, useMemo, useState, type ReactNode } from "react";
import type { chatSignals } from "./attention";
import { ChatSignal } from "./ChatSignal";
import { ChatTime } from "./ChatTime";
import { chatSections } from "./ListOrder";
import { ChatPullRequestIcon, type usePullRequests } from "./PullRequestLink";
import { chatActivityAt, type Chat, type Project, type Run } from "./types";

type PullRequestRow = {
  repository?: string; number: number; title: string;
  kind: string; author?: string; problem?: string;
};

export function sidebarPullRequests(chats: Chat[], runs: Run[]) {
  const rows = new Map<string, PullRequestRow>();
  const automatic = new Map(chats.filter(c => c.origin === "watch" && c.title_source !== "manual").map(c => [c.id, c.title]));
  const latest = new Map<string, string>();
  // Runs are newest first. Keep the original GitHub event separate from the latest agent outcome.
  for (const run of runs) {
    const id = run.chat_id;
    const title = automatic.get(id);
    if (!title) continue;
    if (run.provider !== "github-inbox") {
      if (!run.review_of && !latest.has(id)) latest.set(id, run.status);
      continue;
    }
    if (!run.subject_number || (run.github_work !== "feedback_fix" && run.github_work !== "pr_review")) continue;
    const feedback = run.github_work === "feedback_fix";
    if (feedback && !run.reviewer) continue;
    // Late inline evidence can reuse this chat, with or without a PR rename.
    // Keep the oldest matching event and the newest writer outcome.
    if (title !== run.title) continue;
    const status = latest.get(id);
    const problem = status === "failed" ? "Failed" : status === "interrupted" ? "Interrupted" : status === "blocked" ? "Blocked" : undefined;
    const kind = !feedback ? "Revision" : run.review_state === "comment" ? "Comment" : run.review_state === "inline" ? "Inline" : "Review";
    // The subject text is part of the generated title. Grouping uses only the structured fields.
    const marker = "#" + run.subject_number + ": ";
    const start = title.indexOf(marker);
    const subject = start < 0 ? "" : title.slice(start + marker.length).trim();
    rows.set(id, {repository: run.repository, number: run.subject_number,
      title: subject ? "#" + run.subject_number + " " + subject : "Pull request #" + run.subject_number,
      kind, author: feedback ? run.reviewer?.replace(/\[bot\]$/i, "") : undefined, problem});
  }
  return rows;
}

type SignalFor = ReturnType<typeof chatSignals>;
type Signal = ReturnType<SignalFor>;
type LinkedPR = ReturnType<ReturnType<typeof usePullRequests>["forChat"]>;
export type RecentRow = { project?: string; title?: string; nested?: boolean };
type RenderChat = (chat: Chat, row: RecentRow) => ReactNode;

export function RecentChatContent({chat, row, pr, linked, signal}: {
  chat: Chat; row: RecentRow; pr?: PullRequestRow; linked: LinkedPR; signal: Signal;
}) {
  const experiment = chat.watch_kind === "initiative";
  const Icon = experiment ? FlaskConical : pr ? GitPullRequest : chat.origin === "watch" ? Bot : MessageSquare;
  const reviewable = experiment && signal.status === "reviewable";
  return <>
    {row.nested && pr ? <span className="recent-event">
      <span className="ellipsis">{pr.kind}</span>
      <small>{pr.problem && <strong>{pr.problem}{pr.author && " · "}</strong>}{pr.author}</small>
    </span> : <>
      {reviewable ? <ChatSignal signal={signal}/> : linked ? <ChatPullRequestIcon pr={linked}/> : <Icon aria-hidden="true"/>}
      <span className="recent-chat-copy">
        <span className="ellipsis">{pr?.title ?? row.title ?? chat.title}</span>
        <small>
          {pr?.problem && <strong>{pr.problem} · </strong>}
          {row.project}
          {reviewable && <span className="recent-detail"> · Ready to review</span>}
          {pr && <span className="recent-detail"> · {pr.kind}{pr.author && " · " + pr.author}</span>}
        </small>
      </span>
    </>}
    {row.nested && <ChatPullRequestIcon pr={linked}/>}
    {(signal.status === "idle" || reviewable || row.nested) && <ChatTime className="chat-tree-age" stamp={chatActivityAt(chat)} compact/>}
    {!reviewable && <ChatSignal signal={signal}/>}
  </>;
}

function PullRequestGroup({chats, requests, project, selected, signalFor, renderChat}: {
  chats: Chat[]; requests: Map<string, PullRequestRow>; project: string; selected?: string;
  signalFor: SignalFor; renderChat: RenderChat;
}) {
  const id = useId();
  const [open, setOpen] = useState(!!selected);
  useEffect(() => { if (selected) setOpen(true); }, [selected]);
  const pr = requests.get(chats[0].id)!;
  const problems = new Set(chats.map(chat => requests.get(chat.id)?.problem).filter(Boolean));
  const signals = chats.map(chat => signalFor(chat.id));
  const states = (["waiting", "running", "unread"] as const).flatMap(status => {
    const matches = signals.filter(s => s.status === status);
    if (!matches.length) return [];
    const signal = matches.find(s => s.working) ?? matches[0];
    return matches.length === 1 ? [signal] : [{...signal, label:matches.length + " " + status + " chats"}];
  });
  const description = [...problems, ...states.map(s => s.label)].join(" · ");
  const label = pr.title + " · " + project + " · " + chats.length + " updates";
  return <>
    <button type="button" className="side-row thread recent-pr-group" aria-expanded={open} aria-controls={id}
      aria-label={label} aria-description={description || undefined}
      title={description ? label + " · " + description : label} onClick={() => setOpen(!open)}>
      <ChevronRight aria-hidden="true"/>
      <span className="recent-chat-copy">
        <span className="ellipsis">{pr.title}</span>
        <small className="recent-group-meta">
          <span>{project}</span>
          <span>· {chats.length}<span className="recent-detail"> updates</span></span>
          {problems.size > 0 && <CircleAlert aria-hidden="true"/>}
        </small>
      </span>
      {states.map(signal => <ChatSignal key={signal.status} signal={signal}/>)}
      {!states.length && <ChatTime className="chat-tree-age" stamp={chatActivityAt(chats[0])} compact/>}
    </button>
    <div id={id} className="recent-pr-events" role="group" aria-label={pr.title} hidden={!open}>
      {open && chats.map(chat => renderChat(chat, {project, nested:true}))}
    </div>
  </>;
}

export function RecentSidebarChats({chats, projects, qualifiers, requests, signalFor, current, renderChat, pageSize}: {
  chats: Chat[]; projects: Project[]; qualifiers: Map<string, string>; pageSize: number;
  requests: Map<string, PullRequestRow>; signalFor: SignalFor; current?: string;
  renderChat: RenderChat;
}) {
  const [limit, setLimit] = useState(pageSize);
  const labels = useMemo(() => new Map(projects.map(p =>
    [p.id, {name:p.name, project:[p.name, qualifiers.get(p.id)].filter(Boolean).join(" · ")}])), [projects, qualifiers]);
  const rows = useMemo(() => {
    const visible = chats.filter(chat => !chat.project_id || labels.has(chat.project_id));
    const ordered = chatSections(visible, {group:"none", sort:"recent"})[0]?.items ?? [];
    // Insert each PR at its most recent activity, keeping its individual chats in that same order.
    const groups = new Map<string, Chat[]>();
    for (const chat of ordered) {
      const pr = requests.get(chat.id);
      const key = pr?.repository && chat.project_id ? JSON.stringify([chat.project_id, pr.repository.toLowerCase(), pr.number]) : chat.id;
      const group = groups.get(key);
      if (group) group.push(chat);
      else groups.set(key, [chat]);
    }
    return [...groups];
  }, [chats, labels, requests]);
  return <section className="recent-sidebar-chats" aria-label="Recent chats">
    {rows.slice(0, limit).map(([key, items]) => {
      const first = items[0];
      const row = labels.get(first.project_id ?? "");
      if (items.length === 1 || !row) {
        const experiment = row && first.watch_kind === "initiative" && first.title_source !== "manual" && first.title === "Experiment · " + row.name;
        return renderChat(first, {project:row?.project, title:experiment ? "Experiment" : first.title});
      }
      return <PullRequestGroup key={key} chats={items} requests={requests} project={row.project} signalFor={signalFor}
        selected={items.find(chat => chat.id === current)?.id} renderChat={renderChat}/>;
    })}
    {!rows.length && <p className="sidebar-empty">No recent chats.</p>}
    {rows.length > limit && <button className="side-row thread sidebar-more" onClick={() => setLimit(limit + pageSize)}>
      Show more chats ({rows.length - limit})
    </button>}
  </section>;
}
