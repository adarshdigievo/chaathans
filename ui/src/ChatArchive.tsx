import { draftStorage } from "./draftStorage";
import { copyDraftFiles } from "./chatFiles";
import { Archive, ArchiveRestore, ChevronRight, Search, Trash2 } from "lucide-react";
import { useRef, useEffect, useState } from "react";
import { Dialog, Empty } from "./controls";
import { api, asText, relative, type Chat, type Project } from "./types";

export function ArchiveAction({chat, blocked, review, complete, label}: {
  chat: Chat; blocked?: string; review?: () => void; complete: () => void; label?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const restore = !!chat.archived;
  return <div className={blocked ? "archive-blocked" : undefined}>
    <button type="button" className="secondary" disabled={busy || Boolean(blocked)}
      aria-label={label} aria-busy={busy || undefined} onClick={async () => {
        if (busy) return;
        setBusy(true);
        setError("");
        try { await api("/chats/"+chat.id, "PATCH", {archived: !restore}); complete(); }
        catch (e) { setError(asText(e)); }
        finally { setBusy(false); }
      }}>
      {restore ? <ArchiveRestore aria-hidden="true"/> : <Archive aria-hidden="true"/>}
      {restore ? "Restore chat" : "Archive chat"}
    </button>
    {blocked && <p className="meta">{blocked}{review && <button type="button" className="chat-inline-action" onClick={review}>Review approval</button>}</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
  </div>;
}

export function ArchivedChats({chats, projects, removedProjects = [], open, restored, deleted}: {
  chats: Chat[]; projects: Project[]; removedProjects?: {id:string;name:string}[]; deleted:()=>Promise<void>; open: (id: string) => void; restored: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [confirm, setConfirm] = useState<Chat|null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  const archived = chats.filter(chat => chat.archived);
  const names = new Map([...projects,...removedProjects].map(p => [p.id,p.name]));
  const scope = (chat:Chat) => names.get(chat.project_id || "") || "One-off chats";
  const visible = archived.filter(c => (c.title+" "+scope(c)).toLowerCase().includes(query.trim().toLowerCase()));
  return <div className="page">
    <h1 ref={heading} tabIndex={-1}>Archived chats</h1>
    {archived.length ? <>
      <label className="list-search archive-search"><Search aria-hidden="true"/><input type="search" aria-label="Filter archived chats" placeholder="Filter by chat or project" value={query} onChange={e=>setQuery(e.target.value)}/></label>
      {visible.map(chat=><div className="settings-row archive-chat-row" key={chat.id}>
        <div><button className="archive-chat-title" onClick={()=>open(chat.id)}><span>{chat.title}</span><ChevronRight aria-hidden="true"/></button><p className="meta">{[scope(chat), chat.archive_reason].filter(Boolean).join(" · ")}
          {chat.archived_at && <> · <time tabIndex={0} dateTime={chat.archived_at} title={new Date(chat.archived_at).toLocaleString()}>
            Archived {relative(chat.archived_at)}<span aria-hidden="true"> · {new Date(chat.archived_at).toLocaleString()}</span>
          </time></>}</p></div>
        <div className="actions">
        <ArchiveAction chat={chat} blocked={removedProjects.some(p=>p.id===chat.project_id) ? "Reopen the project folder to restore this chat." : undefined} label={"Restore " + chat.title + " · " + scope(chat)} complete={()=>restored(chat.id)}/>
        <button className="secondary" type="button" aria-label={"Delete "+chat.title+" · "+scope(chat)} onClick={()=>{
          setConfirm(chat);
        }}><Trash2 aria-hidden="true"/>Delete…</button></div>
      </div>)}
      {!visible.length && <p role="status" className="meta">No archived chats match this search.</p>}
    </> : <Empty icon={Archive} title="No archived chats">Archive a conversation from Chat settings.</Empty>}
    {confirm && <ChatActionDialog chat={confirm} action="delete" close={()=>setConfirm(null)}
      complete={async()=>{ await deleted(); heading.current?.focus(); }}/>}
  </div>;
}

export type ChatAction = "rename" | "archive" | "delete";

export function ChatActionDialog({chat,action,close,complete}: {
  chat: Chat; action: ChatAction; close:()=>void; complete:()=>Promise<void>;
}) {
  const [title,setTitle] = useState(chat.title);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const deleting = action === "delete";
  const rename = action === "rename";
  const label = deleting ? (chat.archived ? "Delete archived chat?" : "Delete chat?") : rename ? "Rename chat" : "Archive chat?";
  async function confirm() {
    if (busy) return;
    setBusy(true);
    setError("");
    const id = chat.id;
    const path = "/chats/"+encodeURIComponent(id);
    try {
      if (deleting) {
        await api(path+"?confirm="+encodeURIComponent(id)+(chat.archived ? "" : "&archive_first=true"), "DELETE");
        try {
          await copyDraftFiles(id,[]);
          for (const prefix of ["chaathans.draft.","chaathans.draft-context.","chaathans.draft-model.","chaathans.draft-file-keys.","chaathans.suggestion-seen."])
            draftStorage.removeItem(prefix+id);
        } catch { /* Browser or desktop draft storage may be unavailable. */ }
      } else await api(path,"PATCH",rename ? {title:title.trim()} : {archived:true});
      close();
      await complete();
    } catch(e) { setError(asText(e)); }
    finally { setBusy(false); }
  }
  return <Dialog title={label} onClose={()=>{if (!busy) close();}}>
    <form onSubmit={e=>{e.preventDefault(); void confirm();}}>
      {rename ? <label className="field">Chat title
        <input data-dialog-focus required value={title} maxLength={240} onChange={e=>setTitle(e.target.value)}
          onFocus={e=>e.target.select()}/>
      </label> : deleting ? <>
        <p>Permanently delete <strong>{chat.title}</strong> and its messages, runs, attachments and chat-only rules from Chaathans?</p>
        <p className="meta">Project files, replay snapshots and existing backups stay on disk. Chats with linked history or approved action receipts must be kept.</p>
      </> : <p>Move <strong>{chat.title}</strong> to Archived chats and pause its schedules? You can restore it there.</p>}
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="dialog-actions">
        <button data-dialog-focus={!rename || undefined} type="button" className="secondary" disabled={busy} onClick={close}>{deleting ? "Keep chat" : "Cancel"}</button>
        <button type="submit" className={deleting ? "danger" : "primary"} disabled={busy || (rename && !title.trim())}>
          {deleting ? chat.archived ? "Delete permanently" : "Archive and delete" : rename ? "Save changes" : "Archive chat"}
        </button>
      </div>
    </form>
  </Dialog>;
}
