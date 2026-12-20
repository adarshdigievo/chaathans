import { ArrowUp, ExternalLink, MessagesSquare, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Transcript } from "./Chat";
import { useDraftFiles } from "./chatFiles";
import { draftStorage } from "./draftStorage";
import { activeRun, api, pollSnapshot, type Chat, type ChatDetail, type Run, type Snapshot, type State } from "./types";
import "./side-chat.css";

export type SideChatRequest = {parentId:string};
export const openSideChat = (parentId:string, signal?:AbortSignal) =>
  api<Chat>("/chats/" + parentId + "/side-chat", "POST", {}, signal);

type SideChatProps = {parent: Chat; data: State; refresh: () => Promise<void>; openChat: (id: string) => void; request?:SideChatRequest};

export function SideChat({parent, data, refresh, openChat, request}: SideChatProps) {
  const [childId, setChildId] = useState<string>();
  const [detail, setDetail] = useState<ChatDetail>();
  const [error, setError] = useState("");
  const [revision, retry] = useState(0);
  const [openAttempt, retryOpen] = useState(0);
  const snapshot = useRef<Snapshot<ChatDetail> | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    openSideChat(parent.id, controller.signal).then(chat => {
      if (!controller.signal.aborted) { setChildId(chat.id); setError(""); }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [parent.id, openAttempt, request]);

  useEffect(() => {
    if (!childId) return;
    const controller = new AbortController();
    let timer = 0;
    async function read() {
      let delay = 4500;
      try {
        const next = await pollSnapshot<ChatDetail>("/chats/" + childId, snapshot.current, "owner", controller.signal);
        if (controller.signal.aborted) return;
        snapshot.current = next;
        setDetail(next.data);
        setError("");
        if (next.data.runs.some(activeRun)) delay = 850;
      } catch (e) {
        if (!controller.signal.aborted) setError((e as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(read, delay);
      }
    }
    void read();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [childId, revision, request]);

  function changed() { retry(i => i + 1); void refresh(); }
  const active = detail?.runs.filter(r => !r.review_of && !r.helper_of && !r.network_retry_at && activeRun(r)) || [];
  const running = active.find(r => r.status !== "queued") || active[0];
  return <section className="chat-view side-chat" aria-label="Side conversation">
    <header className="side-chat-origin">
      <span title={parent.title}>From <strong>{parent.title}</strong></span>
      {childId && <button type="button" className="icon" aria-label="Open side chat in main view" title="Open side chat in main view"
        onClick={() => openChat(childId)}><ExternalLink aria-hidden="true"/></button>}
    </header>
    {error && <div className="side-chat-error" role="alert">{error} <button type="button" onClick={() => childId ? retry(i => i+1) : retryOpen(i => i+1)}>Retry</button></div>}
    {!detail ? <p className="side-chat-empty meta" role="status">{error ? "" : "Opening side chat…"}</p>
      : detail.messages.length || detail.runs.length ? <Transcript detail={detail} data={data} changed={changed}/>
      : <div className="side-chat-empty"><MessagesSquare aria-hidden="true"/><p>Ask a separate question about this work.</p>
        <span className="meta">Your first question includes recent messages from the main chat.</span></div>}
    {detail && detail.id === childId && !detail.archived && <SideComposer key={detail.id} id={detail.id} openChat={openChat} running={running} changed={changed} focusRequest={request}/>}
    {detail?.archived && <p className="side-chat-error">This side chat has been archived.</p>}
  </section>;
}

function SideComposer({id, running, changed, focusRequest, openChat}: {id: string; openChat:(id:string)=>void; running?: Run; changed: () => void; focusRequest?:SideChatRequest}) {
  const draft = useDraftFiles(id);
  const key = "chaathans.draft." + id;
  const [text, setText] = useState(() => { try { return draftStorage.getItem(key) || ""; } catch { return ""; } });
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const [error, setError] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (focusRequest) field.current?.focus({preventScroll:true});
  }, [focusRequest]);
  function edit(value: string) {
    setText(value);
    try { if (value) draftStorage.setItem(key, value); else draftStorage.removeItem(key); } catch { /* The draft remains in the input. */ }
  }
  const canSend = draft.ready && !draft.restoreFailed && !draft.files.length && !!text.trim() && !pending;
  async function submit() {
    if (busy.current || !canSend) return;
    busy.current = true; setPending(true); setError("");
    try {
      await api("/chats/" + id + "/messages", "POST", {content:text, mode:running ? "queue" : "send"});
      if (!field.current || field.current.value === text) {
        try { if (draftStorage.getItem(key) === text) draftStorage.removeItem(key); } catch { /* Storage can be unavailable. */ }
        setText("");
      }
      changed();
    } catch (e) { setError((e as Error).message); }
    finally { busy.current = false; setPending(false); }
  }
  async function stop() {
    if (!running || busy.current) return;
    busy.current = true; setPending(true); setError("");
    try { await api("/runs/" + running.id + "/cancel", "POST", {}); changed(); }
    catch (e) { setError((e as Error).message); }
    finally { busy.current = false; setPending(false); }
  }
  const sendLabel = running ? "Queue side message" : "Send side message";
  return <form className="side-chat-compose" onSubmit={e => {e.preventDefault(); void submit();}}>
    {error && <p className="side-chat-error" role="alert">{error}</p>}
    {draft.restoreFailed && <p className="side-chat-error" role="alert">
      Could not check for draft attachments.{" "}
      <button type="button" className="text-button" onClick={draft.retryRestore}>Retry loading attachments</button>
    </p>}
    {draft.files.length > 0 && <p className="side-draft-files" role="status">
      {draft.files.length === 1 ? draft.files[0].file.name : draft.files.length + " files"} attached.{" "}
      <button type="button" className="text-button" onClick={() => openChat(id)}>Open in main view to send</button>
    </p>}
    <div className="composer">
      <textarea ref={field} rows={2} value={text} aria-label="Side message" placeholder="Message side chat…" onChange={e => edit(e.target.value)}
        onKeyDown={e => {
          if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
          if (matchMedia("(pointer: coarse)").matches && !e.metaKey && !e.ctrlKey) return;
          e.preventDefault();
          if (!e.repeat) void submit();
        }}/>
      <div className="side-chat-actions">
        {running && <button type="button" className="icon" title="Stop side turn" aria-label="Stop side turn" disabled={pending}
          onClick={() => void stop()}><Square size={14} fill="currentColor" aria-hidden="true"/></button>}
        <button type="submit" className="send" disabled={!canSend} title={sendLabel} aria-label={sendLabel}><ArrowUp size={16} aria-hidden="true"/></button>
      </div>
    </div>
  </form>;
}
