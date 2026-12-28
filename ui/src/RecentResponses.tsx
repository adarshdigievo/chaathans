import { Bell, X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { asText, pollSnapshot, relative, runStatusLabel, type Route, type Run, type Snapshot, type State } from "./types";
import { hasUnreadResult } from "./attention";
import { experimentReviews } from "./experimentReview";
import "./recent-responses.css";

type Reply = {id:string; chat_id:string; preview:string; at:string; experiment_run_id?:string; result_run_id?:string};

export function RecentResponses({data, go}: {data:State; go:(route:Route)=>void}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [open,setOpen] = useState(false);
  const [onlyUnread,setOnlyUnread] = useState(false);
  const [retry,setRetry] = useState(0);
  const [snapshot,setSnapshot] = useState<Snapshot<Reply[]> | null>(null);
  const [error,setError] = useState("");
  const last = useRef<Snapshot<Reply[]> | null>(null);
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    let timer: number | undefined;
    async function read() {
      try {
        const value = await pollSnapshot("/responses/recent",last.current);
        if (cancelled) return;
        last.current = value;
        setSnapshot(value);
        setError("");
      } catch (cause) {
        if (!cancelled) setError(asText(cause));
      } finally {
        if (!cancelled) timer = window.setTimeout(read,4500);
      }
    }
    void read();
    return () => { cancelled = true; window.clearTimeout(timer); };
  },[open,retry]);
  const chats = useMemo(() => new Map(open ? data.chats.map(chat => [chat.id,chat] as const) : []),[open,data.chats]);
  const projects = useMemo(() => new Map(open ? data.projects.map(project => [project.id,project.name] as const) : []),[open,data.projects]);
  const experiments = useMemo(() => open ? experimentReviews(data) : undefined, [open,data]);
  const scheduledResults = useMemo(() => {
    const results = new Map<string,Run>();
    if (open) for (const run of data.runs) {
      if (!run.schedule_owner_chat_id) continue;
      results.set(run.id,run);
      if (run.final_message_id) results.set(run.final_message_id,run);
    }
    return results;
  },[open,data.runs]);
  const unreadChats = useMemo(() => data.chats.filter(chat => hasUnreadResult(chat)), [data.chats]);
  const unread = unreadChats.length;
  const experimentOnly = unread > 0 && unreadChats.every(chat => chat.latest_result_id === chat.experiment_run_id);
  const unreadLabel = unread ? `${unread} unread ${experimentOnly ? "experiment " : ""}result${unread === 1 ? "" : "s"}` : undefined;
  const replies: Reply[] = useMemo(() => {
    if (!onlyUnread) return (snapshot?.data || []).filter(reply => chats.has(reply.chat_id));
    const runs = new Map(data.runs.map(run => [run.id,run]));
    return unreadChats.map(chat => {
      const id = chat.latest_result_id!;
      const run = runs.get(id);
      const experiment = id === chat.experiment_run_id;
      return {id, chat_id:chat.id, result_run_id:id, experiment_run_id:experiment ? id : undefined,
        preview:run?.summary || run?.title || "Open result", at:run?.finished_at || run?.updated_at || chat.updated_at};
    }).sort((a,b) => b.at.localeCompare(a.at));
  },[onlyUnread,snapshot,chats,data.runs,unreadChats]);
  return <>
    <button className="icon responses-trigger" type="button" ref={trigger} popoverTarget={id}
      aria-label="Recent responses" aria-description={unreadLabel} aria-haspopup="dialog" title={unreadLabel ? "Recent responses · " + unreadLabel : "Recent responses"}>
      <Bell aria-hidden="true"/>{unread > 0 && <span className="responses-count" aria-hidden="true">{unread > 99 ? "99+" : unread}</span>}
    </button>
    <div id={id} popover="auto" role="dialog" aria-labelledby={id+"-title"} className="responses-popover" ref={panel}
      onToggle={event => {
        setOpen(event.newState === "open");
        if (event.newState !== "open") setOnlyUnread(false);
      }}
      onBeforeToggle={event => {
        if (event.newState !== "open" || !trigger.current) return;
        const bounds = trigger.current.getBoundingClientRect();
        event.currentTarget.style.setProperty("--responses-offset",Math.max(8,window.innerWidth-bounds.right)+"px");
        event.currentTarget.style.top = (bounds.bottom+5)+"px";
      }}>
      <header><h2 id={id+"-title"}>Recent responses</h2>
        <button type="button" className="icon" aria-label="Close recent responses" popoverTarget={id} popoverTargetAction="hide">
          <X aria-hidden="true"/>
        </button>
      </header>
      {(unread > 0 || onlyUnread) && <button type="button" className="responses-filter" aria-pressed={onlyUnread}
        onClick={() => setOnlyUnread(value => !value)}>{experimentOnly ? "Unread experiments" : "Unread results"} ({unread})</button>}
      {!onlyUnread && error && <p role="alert" className="responses-empty">
        {error}
        <button type="button" className="chat-inline-action" onClick={() => setRetry(n => n+1)}>Retry</button>
      </p>}
      {!onlyUnread && !snapshot && !error && <p role="status" className="responses-empty">Loading replies…</p>}
      {(snapshot || onlyUnread) && (replies.length === 0 ? <p className="responses-empty">{onlyUnread ? "No unread results." : "New replies from your projects and one-off chats appear here."}</p> :
        <ul>{replies.map(reply => {
          const chat = chats.get(reply.chat_id);
          if (!chat) return null;
          const scope = chat.project_id ? projects.get(chat.project_id) ?? "Project" : "One-off chat";
          const review = reply.experiment_run_id ? experiments?.get(reply.experiment_run_id) : undefined;
          const scheduled = scheduledResults.get(reply.result_run_id || reply.id);
          const failure = scheduled && ["failed","blocked","interrupted"].includes(scheduled.status);
          return <li key={reply.id}><button type="button" onClick={() => {
            panel.current?.hidePopover();
            const run = reply.result_run_id || reply.experiment_run_id;
            go(run ? {view:"chat",id:chat.id,run} : {view:"chat",id:chat.id,message:reply.id});
          }}>
            <span className="response-meta"><span>{scope}{reply.experiment_run_id ? " · Experiment" : scheduled ? " · Scheduled task" : ""}</span><time dateTime={reply.at}>{relative(reply.at)}</time></span>
            <strong>{chat.title}</strong><span className="response-preview">{failure &&
              <b>{runStatusLabel(scheduled.status)} · </b>}{failure && scheduled.summary || reply.preview}</span>
            {review && <small className="response-disposition">{review.label}</small>}
          </button></li>;
        })}</ul>)}
    </div>
  </>;
}
