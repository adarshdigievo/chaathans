import { ArrowRight, Bell, CheckSquare, ChevronRight, FileSearch, Lightbulb, Puzzle, SquarePen } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Empty } from "./controls";
import { api, asText, routeHash, type Chat, type Route, type State, type Suggestion, type SuggestionSource } from "./types";
import "./suggestions.css";

const kinds = {
  task: { label:"Task", Icon:CheckSquare }, watch: { label:"Watch", Icon:Bell },
  research: { label:"Research", Icon:FileSearch }, extension: { label:"Extension", Icon:Puzzle },
};
const sourceNames = {chat:"Chat", run:"Run", watch:"Watch", project:"Project"};
type Go = (route: Route) => void;

function sourceRoute(data: State, source: SuggestionSource): Route | undefined {
  if (source.kind === "project" && data.projects.some(p => p.id === source.id)) return {view:"project",project:source.id};
  if (source.kind === "chat" && data.chats.some(c => c.id === source.id)) return {view:"chat",id:source.id};
  if (source.kind === "run") {
    const run = data.runs.find(r => r.id === source.id);
    if (run && data.chats.some(c => c.id === run.chat_id)) return {view:"chat",id:run.chat_id,run:run.id};
  }
  if (source.kind === "watch") {
    const watch = data.watches.find(w => w.id === source.id);
    if (watch) return {view:"watches",project:watch.project_id || undefined,id:watch.id};
  }
}

export function chatSuggestions(data: State, chatId: string) {
  return (data.suggestions || []).filter(s => s.status === "pending" && (s.chat_id === chatId || s.sources.some(source =>
    (source.kind === "chat" && source.id === chatId) ||
    (source.kind === "run" && data.runs.some(r => r.id === source.id && r.chat_id === chatId)))));
}

export function projectSuggestions(data: State, projectId: string) {
  return (data.suggestions || []).filter(s => s.status === "pending" && (s.project_id === projectId ||
    (!!s.chat_id && data.chats.some(c => c.id === s.chat_id && c.project_id === projectId)) ||
    s.sources.some(source => {
      if (source.kind === "project") return source.id === projectId;
      if (source.kind === "chat") return data.chats.some(c => c.id === source.id && c.project_id === projectId);
      if (source.kind === "watch") return data.watches.some(w => w.id === source.id && w.project_id === projectId);
      const run = data.runs.find(r => r.id === source.id);
      return run && (run.project_id === projectId || data.chats.some(c => c.id === run.chat_id && c.project_id === projectId));
    })));
}

function Source({source,data,go,scope}: {source:SuggestionSource;data:State;go:Go;scope:string|null}) {
  const target = sourceRoute(data, source);
  const chat = source.kind === "chat" ? data.chats.find(c => c.id === source.id) : undefined;
  const otherProject = chat && chat.project_id !== scope ?
    (data.projects.find(p => p.id === chat.project_id)?.name || (chat.project_id ? "Other project" : "One-off chats")) : "";
  const label = [sourceNames[source.kind],source.title,otherProject].filter(Boolean).join(" · ");
  return target ? <a href={routeHash(target)} onClick={e => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault(); go(target);
  }}>{label}</a> : <span>{label}</span>;
}

export function SuggestionSources({sources,data,go,scope}: {sources:SuggestionSource[];data:State;go:Go;scope:string|null}) {
  if (!sources.length) return null;
  return <div className="suggestion-sources"><span>{sources.length === 1 ? "Source" : "Sources"}</span>
    <ul>{sources.map(s => <li key={s.kind + ":" + s.id}><Source source={s} data={data} go={go} scope={scope}/></li>)}</ul></div>;
}

function emptyDiscoveryHint(data: State, route: Route) {
  const inScope = (chat: Chat) => !chat.archived && (!route.id || chat.id === route.id)
    && (!route.project || chat.project_id === route.project);
  const chats = data.chats.filter(inScope);
  const chatIds = new Set(chats.map(chat => chat.id));
  const hasOwnerTurn = data.runs.some(run => chatIds.has(run.chat_id) && run.origin === "user"
    && run.status === "completed" && !run.review_of && !run.source_run_id);
  const hasImport = data.preferences.initiative === "high" && chats.some(chat => chat.project_id && chat.native_import?.last_activity_at);
  return hasOwnerTurn || hasImport
    ? "Chaathans checks recent chat activity when the workspace is idle."
    : "Finish a chat to give Chaathans work to review when the workspace is idle.";
}

export function Suggestions({data,route,go,refresh,openSettings}: {data:State;route:Route;go:Go;refresh:()=>Promise<void>;openSettings:()=>void}) {
  const items = route.id ? chatSuggestions(data, route.id) : route.project ? projectSuggestions(data, route.project) :
    (data.suggestions || []).filter(s => s.status === "pending");
  const scope = route.id ? data.chats.find(c => c.id === route.id)?.title || "This chat" :
    route.project ? data.projects.find(p => p.id === route.project)?.name || "This project" : null;
  const paused = data.preferences.auto_suggestions === false ? "Automatic suggestions are off."
    : data.preferences.initiative === "no" ? "Workspace initiative is off. Automatic suggestions are paused." : null;
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [dismissed, setDismissed] = useState("");
  const [givingFeedback, setGivingFeedback] = useState(false);
  const [feedback, setFeedback] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const buttons = useRef(new Map<string, HTMLButtonElement>());
  const nextFocus = useRef<string | null>(null);
  useEffect(() => {
    if (nextFocus.current !== null && !busy) {
      (buttons.current.get(nextFocus.current) || heading.current)?.focus();
      nextFocus.current = null;
    }
  }, [busy, items]);
  async function act(item: Suggestion, action: "start" | "dismiss") {
    if (busy) return;
    setBusy(item.id); setError(""); setNotice("");
    setDismissed(""); setGivingFeedback(false); setFeedback("");
    try {
      const path = "/suggestions/" + encodeURIComponent(item.id) + "/" + action;
      if (action === "start") {
        const {chat} = await api<{chat:Chat}>(path, "POST", {});
        go({view:"chat",id:chat.id});
      } else {
        await api(path, "POST", {});
        const index = items.findIndex(s => s.id === item.id);
        nextFocus.current = (items[index + 1] || items[index - 1])?.id || "";
        setDismissed(item.id);
        setNotice("Dismissed “" + item.title + "”.");
      }
      await refresh();
    } catch (e) { setError(asText(e)); await refresh(); }
    finally { setBusy(""); }
  }
  async function saveFeedback() {
    if (!dismissed || !feedback.trim() || busy) return;
    setBusy(dismissed); setError("");
    try {
      await api("/suggestions/" + encodeURIComponent(dismissed) + "/dismiss", "POST", {feedback: feedback.trim()});
      setNotice("Feedback saved for future suggestions."); setDismissed(""); setGivingFeedback(false); setFeedback("");
    } catch (e) { setError(asText(e)); }
    finally { setBusy(""); }
  }
  return <div className="page suggestion-page">
    <div className="page-head"><h1 ref={heading} tabIndex={-1}>Suggestions</h1>
      {(route.id || route.project) && <button className="suggestion-scope-link" onClick={() => go({view:"suggestions"})}>View all<ArrowRight aria-hidden="true"/></button>}</div>
    {scope && <p className="suggestion-scope">{scope}</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
    <p className="suggestion-notice" role="status">{notice}</p>
    {dismissed && (givingFeedback ? <form className="suggestion-feedback" onSubmit={e => {e.preventDefault(); void saveFeedback();}}>
      <label>What should Chaathans take into account next time?
        <textarea autoFocus rows={2} maxLength={1200} value={feedback} onChange={e => setFeedback(e.target.value)}/>
      </label>
      <div className="actions"><button type="submit" className="secondary" disabled={!!busy || !feedback.trim()}>Save feedback</button>
        <button type="button" disabled={!!busy} onClick={() => setGivingFeedback(false)}>Cancel</button></div>
    </form> : <button className="text-button" onClick={() => setGivingFeedback(true)}>Give feedback</button>)}
    {paused && items.length > 0 && <p className="suggestion-scope">{paused} <button className="text-button" onClick={openSettings}>Workspace settings</button></p>}
    {items.length ? <ul className="suggestion-list">{items.map(item => {
      const {Icon,label} = kinds[item.kind];
      const project = data.projects.find(p => p.id === item.project_id);
      const showDestination = !route.project || item.project_id !== route.project;
      return <li key={item.id}>
        <div className="suggestion-meta"><span><Icon aria-hidden="true"/>{label}</span>{showDestination && <small>Draft in {project?.name || "One-off chats"}</small>}</div>
        <h2>{item.title}</h2>
        <p className="suggestion-reason">{item.reason}</p>
        {item.release && <p className="suggestion-release"><a href={item.release.url} target="_blank" rel="noopener noreferrer">{item.release.title}</a> <time dateTime={item.release.date}>{item.release.date}</time></p>}
        {item.sources.length ? <SuggestionSources sources={item.sources} data={data} go={go} scope={item.project_id}/> :
          <div className="suggestion-sources"><span>Source</span><span>{project?.name || "Workspace activity"}</span></div>}
        <details className="suggestion-prompt"><summary><ChevronRight aria-hidden="true"/>Draft prompt</summary><p>{item.prompt}</p></details>
        <div className="suggestion-actions">
          <button className="secondary" disabled={!!busy} ref={el => { if (el) buttons.current.set(item.id, el); else buttons.current.delete(item.id); }}
            onClick={() => void act(item,"start")}><SquarePen aria-hidden="true"/>Open draft</button>
          <button disabled={!!busy} onClick={() => void act(item,"dismiss")}>Dismiss</button>
          <small className="meta">Review the prompt before sending.</small>
        </div>
      </li>;
    })}</ul> : paused ?
      <Empty icon={Lightbulb} title="No suggestions here" action="Workspace settings" act={openSettings}>{paused}</Empty> :
      <Empty icon={Lightbulb} title="No suggestions here">{emptyDiscoveryHint(data, route)}</Empty>}
  </div>;
}
