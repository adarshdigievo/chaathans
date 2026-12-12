import { ArrowUpRight, GitMerge, GitPullRequest, GitPullRequestClosed, GitPullRequestDraft } from "lucide-react";
import { useEffect, useState } from "react";
import { api, asText } from "./types";
import "./pull-request-link.css";

const states = {
  open: { label: "Open", icon: GitPullRequest },
  draft: { label: "Draft", icon: GitPullRequestDraft },
  merged: { label: "Merged", icon: GitMerge },
  closed: { label: "Closed", icon: GitPullRequestClosed },
};
type PullRequest = { number: number; title: string; url: string; state: keyof typeof states };
type Lookup = { pull_request: PullRequest | null; chat_linked?: boolean };
type SeenChat = { pr: PullRequest; projectId?: string; checkedAt: number };
type Snapshot = { scope?: string; pr: PullRequest | null; linked: boolean; chats: Map<string, SeenChat> };

function validPullRequest(pr: PullRequest | null) {
  if (!pr || !Object.hasOwn(states, pr.state) || typeof pr.title !== "string" || !Number.isSafeInteger(pr.number)) return false;
  const match = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/([1-9]\d*)$/.exec(pr.url);
  return !!match && Number(match[1]) === pr.number;
}

export function usePullRequests(chatId?: string, projectId?: string) {
  const [snapshot, setSnapshot] = useState<Snapshot>(() => ({ pr: null, linked: false, chats: new Map() }));
  const path = chatId ? "/chats/" + encodeURIComponent(chatId) : projectId ? "/projects/" + encodeURIComponent(projectId) : undefined;
  const scope = JSON.stringify([path, projectId]);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let loading = false;
    async function refresh() {
      if (loading || document.hidden) return;
      loading = true;
      try {
        const result = await api<Lookup>(path + "/pull-request", "GET", undefined, controller.signal);
        if (controller.signal.aborted) return;
        const pr = validPullRequest(result.pull_request) ? result.pull_request : null;
        const linked = !!pr && !!chatId && result.chat_linked === true;
        const checkedAt = Date.now();
        setSnapshot(previous => {
          let chats = previous.chats;
          if (chatId && (linked || chats.has(chatId))) {
            chats = new Map(chats);
            chats.delete(chatId);
            if (pr && linked) chats.set(chatId, { pr, projectId, checkedAt });
            if (chats.size > 128) chats.delete(chats.keys().next().value!);
          }
          return { scope, pr, linked, chats };
        });
      } catch {
        // A temporarily unavailable service will be retried when the window regains focus.
      } finally {
        loading = false;
      }
    }
    void refresh();
    const timer = window.setInterval(refresh, 60_000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [path, scope, chatId, projectId]);
  return {
    current: snapshot.scope === scope ? snapshot.pr : null,
    linked: snapshot.scope === scope && snapshot.linked,
    forChat(id: string, project: string | null) {
      const seen = snapshot.chats.get(id);
      if (seen && seen.projectId === (project ?? undefined) && Date.now() - seen.checkedAt < 10 * 60_000) return seen.pr;
    },
  };
}

export function ChatPullRequestIcon({ pr }: { pr?: PullRequest }) {
  if (!pr) return null;
  const { label, icon: Icon } = states[pr.state];
  const name = label + " pull request #" + pr.number;
  return <span className="chat-pr-mark" data-pr-state={pr.state} role="img" aria-label={name} title={name + " · " + pr.title}>
    <Icon aria-hidden="true" />
  </span>;
}

export function PullRequestLink({ pr, linked, report }: { pr: PullRequest; linked: boolean; report: (message: string) => void }) {
  const { label, icon: Icon } = states[pr.state];
  return <a className="work-pr-link" data-pr-state={pr.state} href={pr.url} target="_blank" rel="noopener noreferrer"
    aria-label={`View PR #${pr.number} on GitHub, ${label}`}
    title={`${pr.title} · ${label}\n${linked ? "Linked to this chat" : "Current project branch"} · View on GitHub`}
    onClick={event => {
      const open = window.chaathansDesktop?.openPullRequest;
      if (!open || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      void open(pr.url).catch(error => report(asText(error)));
    }}>
    <Icon className="pr-icon" aria-hidden="true" />
    <span className="pr-number"><span className="pr-prefix">PR </span>#{pr.number}</span>
    <span className="pr-state">{label}</span>
    <ArrowUpRight className="pr-open" aria-hidden="true" />
  </a>;
}
