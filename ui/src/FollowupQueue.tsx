import { useLayoutEffect, useRef, useState } from "react";
import { ListEnd, Pencil, X } from "lucide-react";
import { Dialog } from "./controls";
import { questionKey } from "./decisionFocus";
import { api, asText, type Message, type Run } from "./types";

type QueuedMessage = {run:Run; message:Message};

export function queuedMessages(runs:Run[], messages:Message[]):Map<string, QueuedMessage> {
  const pending = runs.filter(r => r.origin === "user" && r.status === "queued" && !r.started_at && !r.review_of && !r.helper_of);
  const byRun = new Map<string, QueuedMessage>();
  if (!pending.length) return byRun;
  const byId = new Map(pending.map(r => [r.id, r]));
  for (const message of messages) {
    const run = message.run_id && byId.get(message.run_id);
    if (run && message.role === "user" && (run.message_id ? message.id === run.message_id : !byRun.has(run.id))) {
      byRun.set(run.id, {run, message});
    }
  }
  return new Map([...byRun].sort(([,a], [,b]) => a.run.created_at.localeCompare(b.run.created_at)));
}

export function FollowupQueue({pending,blockingRun,changed,reveal}:{pending:Map<string, QueuedMessage>; blockingRun?:Run; changed:()=>void|Promise<void>; reveal:(key:string)=>void}) {
  const [editing,setEditing]=useState<{run:Run; message:Message}|null>(null),[text,setText]=useState(""),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const opener=useRef<{id:string;button:HTMLButtonElement;chat:Element|null}|null>(null);
  const openerQueued=!!opener.current && pending.has(opener.current.id);
  useLayoutEffect(()=>{
    if(editing || busy || !opener.current) return;
    const {button,chat}=opener.current;
    if(!openerQueued) opener.current=null;
    // A concurrent dispatch may remove the edited row before the dialog closes.
    if(document.activeElement===document.body) {
      const target=button.isConnected && !button.disabled ? button : chat?.querySelector<HTMLTextAreaElement>(".composer textarea");
      target?.focus({preventScroll:true});
    }
  },[editing,busy,openerQueued]);
  function closeEditor(){setEditing(null);setError("");}
  async function update(run:Run,method:"PATCH"|"DELETE",payload?:unknown){
    setBusy(true);setError("");
    try{await api("/runs/"+run.id+"/queue",method,payload);await changed();setEditing(null);}
    catch(e){setError(asText(e));changed();}finally{setBusy(false);}
  }
  if(!pending.size && !editing && !error)return null;
  return <aside className="followup-queue" aria-label="Queued follow-ups">
    {pending.size > 0 && <header className="queue-heading"><ListEnd aria-hidden="true"/>{pending.size} queued {pending.size===1 ? "message" : "messages"}</header>}
    {pending.size > 0 && blockingRun && <p className="queue-wait">{blockingRun.question?.kind === "permission"
      ? "The current turn is waiting for permission." : blockingRun.question ? "The current turn is waiting for your answer." : "Waiting for the current turn to finish."}
      {blockingRun.question && <> <button type="button" className="text-button" onClick={() => reveal(questionKey(blockingRun))}>
        {blockingRun.question.kind === "permission" ? "Review permission" : "Review question"}</button></>}</p>}
    {Array.from(pending.values(),({run:r,message:m},index)=>{
      return <div className="queued-item" key={r.id} tabIndex={-1} data-message-id={m.id} data-queued-run={r.id}>{pending.size > 1 && <small aria-hidden="true">{index+1}</small>}<span>{m.content || m.attachments?.map(f=>f.name).join(", ") || r.title}</span>
        <button type="button" disabled={busy} aria-label={"Edit queued message: "+r.title} onClick={e=>{opener.current={id:r.id,button:e.currentTarget,chat:e.currentTarget.closest(".chat-view")};setEditing({run:r,message:m});setText(m.content);setError("");}}><Pencil/></button>
        <button type="button" disabled={busy} aria-label={"Remove queued message: "+r.title} onClick={()=>void update(r,"DELETE")}><X/></button></div>;
    })}
    {error && !editing && <p role="alert">{error}</p>}
    {editing && <Dialog title="Edit queued message" onClose={closeEditor}><form onSubmit={e=>{e.preventDefault();if(pending.has(editing.run.id)) void update(editing.run,"PATCH",{previous:editing.message.content,content:text});}}>
      <label className="field">Follow-up<textarea data-dialog-focus rows={4} value={text} onChange={e=>setText(e.target.value)}/></label>
      {editing.message.attachments?.length ? <p className="meta">Attached: {editing.message.attachments.map(f=>f.name).join(", ")}</p>:null}
      {error && <p role="alert">{error}</p>}
      {!pending.has(editing.run.id) && <p role="status">This message has left the queue. You can still copy your edits.</p>}
      <div className="dialog-actions"><button type="button" disabled={busy} onClick={closeEditor}>Cancel</button><button className="primary" disabled={busy || !pending.has(editing.run.id) || (!text.trim() && !editing.message.attachments?.length)}>Save follow-up</button></div>
    </form></Dialog>}
  </aside>;
}
