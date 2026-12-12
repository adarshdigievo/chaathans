import { createContext, Fragment, useContext, useState, type ReactNode } from "react";
import { Image as ImageIcon, X } from "lucide-react";
import { api, asText, type Run } from "./types";
import { DisclosureSummary, IconButton } from "./controls";
import { AttachmentPreview } from "./AttachmentPreview";
import { composeReviewed, editableProse, reviewedBlocks } from "./reviewedAttachments";
export {safeField} from "./reviewedAttachments";

export const EvidenceDraftContext = createContext<((chatId: string, text: string) => void) | null>(null);

export type VisualReminder = { id: string; chat_id: string; title: string; due_at: string };

export function ReviewedDraftDetails({body}:{body:string}) {
  const notes=body.split("\n").slice(1).filter(line=>! /^(?:Source: |Reviewed: |Captured: |Reference: |\[Chaathans (?:image|draft file): )/.test(line)).join("\n").trim();
  return notes ? <details className="attachment-note"><DisclosureSummary>Details</DisclosureSummary><p>{notes}</p></details> : null;
}
export function EvidenceDraftChips({chatId, chatRuns, text, fileKeys, update}: {chatId:string; chatRuns:Run[]; text:string; fileKeys:string[]; update:(v:string)=>void}) {
  const all = reviewedBlocks(text), blocks=all.filter(block=>!block.fileKey || !fileKeys.includes(block.fileKey));
  if (!blocks.length) return null;
  return <ul className="related-chips" aria-label="Reviewed attachments">{blocks.map(block => {
    const title = block.title.slice(0,160);
    const id = /^\[Chaathans image: ([\w-]+)\/([a-f0-9]{64})\]$/m.exec(block.body);
    const ownsImage = id?.[1] === "chat-"+chatId;
    const ownsRun = id && chatRuns.some(run => run.id === id[1] && run.chat_id === chatId);
    const src = id && (ownsImage ? "/api/chats/"+encodeURIComponent(chatId)+"/attachments/"+id[2]
      : ownsRun ? "/api/runs/"+encodeURIComponent(id[1])+"/screenshots/"+id[2] : null);
    return <li key={block.index}>{src ? <AttachmentPreview title={title} src={src}/> : <ImageIcon/>}<span className="ellipsis">{title}</span><ReviewedDraftDetails body={block.body}/>
      {block.fileKey && <span className="meta">Image unavailable</span>}
      <IconButton icon={X} label={'Remove attachment '+title} onClick={()=>{
        const next = composeReviewed(editableProse(text),all.filter(other=>other!==block).map(other=>other.raw));
        update(next);
        if (id && ownsImage && !next.includes(id[0]))
          void api('/chats/'+encodeURIComponent(chatId)+'/attachments/'+id[2], 'DELETE').catch(()=>{});
      }}/></li>;
  })}</ul>;
}

export function VisualReminderNotice({ reminders = [], openChat, changed }: {
  reminders?: VisualReminder[]; openChat:(id:string)=>void; changed:()=>void;
}) {
  const [busy,setBusy]=useState(""), [error,setError]=useState("");
  const reminder=reminders[0];
  if (!reminder) return null;
  return <aside className="visual-reminder" aria-label="Due follow-up"><strong>Follow-up due</strong>
    <span>{reminder.title}</span><button type="button" onClick={()=>openChat(reminder.chat_id)}>Open chat</button>
    <button type="button" disabled={!!busy} onClick={async()=>{
      setBusy(reminder.id);setError("");
      try {await api('/chats/'+encodeURIComponent(reminder.chat_id)+'/reminders/'+encodeURIComponent(reminder.id),'DELETE');changed();}
      catch(e){setError(asText(e));}finally{setBusy("");}
    }}>Dismiss</button>{reminders.length>1 && <small>{reminders.length-1} more</small>}{error && <small role="alert">{error}</small>}</aside>;
}

export function ReviewedMessage({text,chatId,refs,render}:{text:string;chatId:string;refs?:[string,string][];render:(text:string)=>ReactNode}) {
  const compose=useContext(EvidenceDraftContext);
  const parts:ReactNode[]=[];
  let offset=0;
  for(const match of reviewedBlocks(text)){
    const before=text.slice(offset,match.index).trim();
    if(before)parts.push(<Fragment key={'before'+offset}>{render(before)}</Fragment>);
    const [title,...lines]=match.body.split("\n");
    const image=refs?.find(([owner,digest])=>lines.includes(`[Chaathans image: ${owner}/${digest}]`));
    const src=image && (image[0]==="chat-"+chatId ? "/api/chats/"+encodeURIComponent(chatId)+"/attachments/"+image[1] :
      !image[0].startsWith("chat-") ? "/api/runs/"+encodeURIComponent(image[0])+"/screenshots/"+image[1] : null);
    parts.push(<div className="reviewed-message" key={'attachment'+offset}>
      {src && <AttachmentPreview src={src} title={title || "Reviewed attachment"}/>}
      <details><DisclosureSummary>{title || "Reviewed attachment"}</DisclosureSummary>
      <p>{lines.filter(line=>!/^\[Chaathans image: /.test(line)).join("\n")}</p>
      {src && <a download={title} href={src}>Download image</a>}
      {compose && <button type="button" className="secondary" onClick={()=>compose(chatId,match.raw)}>Add to chat draft</button>}
    </details></div>);
    offset=match.index+match.raw.length;
  }
  if(!parts.length)return <>{render(text)}</>;
  const rest=text.slice(offset).trim();
  if(rest)parts.push(<Fragment key="rest">{render(rest)}</Fragment>);
  return <>{parts}</>;
}

export function ScheduledReminders({reminders,changed}:{reminders?:VisualReminder[];changed:()=>void}){
  const [busy,setBusy]=useState(""),[error,setError]=useState("");
  if(!reminders?.length)return null;
  return <details className="scheduled-reminders"><DisclosureSummary>Scheduled follow-ups ({reminders.length})</DisclosureSummary>
    {reminders.map(r=><div key={r.id}><span>{r.title} · <time dateTime={r.due_at}>{new Date(r.due_at).toLocaleString()}</time></span>
      <button type="button" disabled={!!busy} onClick={async()=>{
        setBusy(r.id);setError("");
        try{await api("/chats/"+encodeURIComponent(r.chat_id)+"/reminders/"+r.id,"DELETE");changed();}
        catch(e){setError(asText(e));}finally{setBusy("");}
      }} aria-label={"Cancel follow-up "+r.title}>Cancel</button></div>)}
    {error && <p role="alert">{error}</p>}</details>;
}
