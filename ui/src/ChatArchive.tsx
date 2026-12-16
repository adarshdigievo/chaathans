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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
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
          setError(""); setConfirm(chat);
        }}><Trash2 aria-hidden="true"/>Delete…</button></div>
      </div>)}
      {!visible.length && <p role="status" className="meta">No archived chats match this search.</p>}
    </> : <Empty icon={Archive} title="No archived chats">Archive a conversation from Chat settings.</Empty>}
    {confirm && <Dialog title="Delete archived chat?" onClose={()=>{if(!busy)setConfirm(null);}}>
      <p>Permanently delete <strong>{confirm.title}</strong> and its messages, runs, attachments and chat-only rules from Chaathans?</p>
      <p className="meta">Project files, replay snapshots and existing backups stay on disk. Chats with linked history or approved action receipts must be kept.</p>
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="actions">
        <button data-dialog-focus type="button" className="secondary" disabled={busy} onClick={()=>setConfirm(null)}>Keep chat</button>
        <button type="button" className="danger" disabled={busy} onClick={async ()=>{
          const id=confirm.id;
          setBusy(true); setError("");
          try {
            await api("/chats/"+id+"?confirm="+encodeURIComponent(id), "DELETE");
            await copyDraftFiles(id,[]);
            try { for(const prefix of ["chaathans.draft.","chaathans.draft-context.","chaathans.draft-model.","chaathans.draft-file-keys.","chaathans.suggestion-seen."])draftStorage.removeItem(prefix+id); } catch {}
            setConfirm(null); await deleted(); heading.current?.focus();
          } catch(e) { setError(asText(e)); }
          finally { setBusy(false); }
        }}>Delete permanently</button>
      </div>
    </Dialog>}
  </div>;
}
