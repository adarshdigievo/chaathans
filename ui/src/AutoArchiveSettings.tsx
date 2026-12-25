import { useEffect, useState } from "react";
import { GitMerge, MessagesSquare } from "lucide-react";
import { api, asText, type Preferences } from "./types";
import { useSavedPreference } from "./useSavedPreference";
import { Dialog } from "./controls";
import "./auto-archive.css";

type Rules = NonNullable<Preferences["auto_archive"]>;
type Match = {id:string; title:string; reason:string};
const defaults: Rules = {inactive:false, inactive_days:14, merged:false, merged_days:14};

function Rule({label,description,field,rules,save,busy}: {
  label:string; description:string; field:"inactive" | "merged"; rules:Rules; busy:boolean;
  save:(change:Partial<Rules>)=>Promise<void>;
}) {
  const Icon = field === "inactive" ? MessagesSquare : GitMerge;
  const days = (field+"_days") as "inactive_days" | "merged_days";
  const [enabled,setEnabled] = useSavedPreference(rules[field],value=>save({[field]:value}));
  const [draft,setDraft] = useState(String(rules[days]));
  const valid = Number.isInteger(+draft) && +draft >= 1 && +draft <= 3650;
  useEffect(()=>setDraft(String(rules[days])), [rules[days]]);
  return <fieldset className="archive-rule" disabled={busy}>
    <legend><Icon aria-hidden="true"/>{label}</legend>
    <label className="settings-row"><span>{description}</span>
      <input type="checkbox" role="switch" checked={enabled} aria-label={"Auto-archive "+label.toLowerCase()}
        onChange={e=>setEnabled(e.target.checked)}/>
    </label>
    <div className="archive-period">
      <label>After <input type="number" min={1} max={3650} step={1} value={draft} aria-label={label+" days"}
        onChange={e=>setDraft(e.target.value)} onKeyDown={e=>{
          if (e.key === "Enter" && valid) void save({[days]:+draft});
        }}/> {+draft === 1 ? "day" : "days"}</label>
      {[7,14,30,90].map(n=><button type="button" className="secondary" key={n} aria-pressed={n === rules[days]}
        onClick={()=>{setDraft(String(n)); void save({[days]:n});}}>{n}d</button>)}
      {valid && +draft !== rules[days] && <button type="button" className="primary"
        onClick={()=>void save({[days]:+draft})}>Save days</button>}
    </div>
    {!valid && <p className="inline-error" role="alert">Choose a whole number from 1 to 3,650 days.</p>}
  </fieldset>;
}

export function AutoArchiveSettings({preferences,save,sync,busy,open}: {
  preferences:Preferences; save:(value:object)=>Promise<void>; sync:()=>void; busy:boolean; open:()=>void;
}) {
  const rules = preferences.auto_archive ?? defaults;
  const enabled = rules.inactive || rules.merged;
  const [incomplete,setIncomplete] = useState(false);
  const [revision,setRevision] = useState(0);
  const [matches,setMatches] = useState<Match[]>();
  const [confirm,setConfirm] = useState(false);
  const [running,setRunning] = useState(false);
  const [error,setError] = useState("");
  const [archived,setArchived] = useState<number>();
  useEffect(()=>{
    setMatches(undefined);
    setIncomplete(false);
    setArchived(undefined);
    setConfirm(false);
    setError("");
    if (!enabled) return;
    const controller = new AbortController();
    api<{matches:Match[]; incomplete:boolean}>("/auto-archive?details=true","GET",undefined,controller.signal).then(data=>{
      if (controller.signal.aborted) return;
      setIncomplete(data.incomplete);
      setMatches(data.matches);
    }).catch(e=>{ if (!controller.signal.aborted) setError(asText(e)); });
    return ()=>controller.abort();
  },[rules.inactive,rules.inactive_days,rules.merged,rules.merged_days,revision]);
  const props = {rules,busy:busy || running,save:(change:Partial<Rules>)=>save({auto_archive:change})};
  const count = matches?.length ?? 0;
  async function run() {
    setRunning(true);
    setError("");
    try {
      const result = await api<{archived:number; incomplete:boolean}>("/auto-archive?details=true","POST",matches?.map(m=>m.id));
      setArchived(result.archived);
      setIncomplete(result.incomplete || result.archived < count);
      setMatches([]);
      setConfirm(false);
      sync();
    } catch(e) { setError(asText(e)); setConfirm(false); }
    finally { setRunning(false); }
  }
  return <div className="archive-rules">
    <p>Check daily while Chaathans is running. You can restore conversations from <button type="button" className="chat-inline-action" onClick={open}>Archived chats</button>.</p>
    <Rule {...props} field="inactive" label="Inactive chats" description="Count from the last activity in chats without a linked pull request."/>
    <Rule {...props} field="merged" label="Merged pull requests" description="Count from the merge or the last chat activity, whichever was later. Chats linked to PRs closed without merging stay in place."/>
    <p className="meta">Pinned chats, saved desktop drafts, active work, pending decisions and scheduled tasks stay in place. Archiving leaves GitHub unchanged.</p>
    {(incomplete || (error && !matches)) && <div>
      {incomplete && <p role="alert">{archived === undefined ? "Preview incomplete." : "Some selected chats stayed in place."} Check again to see which chats still match.</p>}
      <button type="button" className="secondary" disabled={running || busy} onClick={()=>setRevision(n=>n+1)}>Check again</button>
    </div>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    <div className="settings-row">
      <strong role="status">{!enabled ? "Auto-archive is off" : archived !== undefined ? "Archived "+archived :
        !matches ? error ? "Preview unavailable" : "Checking chats…" : incomplete && !count ? "No verified matches" : count+" "+(count === 1 ? "chat matches" : "chats match")}</strong>
      {count > 0 && <button type="button" className="secondary" disabled={busy || running} onClick={()=>setConfirm(true)}>Archive now…</button>}
    </div>
    {matches && count > 0 && <details><summary>Matching chats</summary>
      {matches.map(m=><p key={m.id}>{m.title} <small className="meta">· {m.reason}</small></p>)}
    </details>}
    {confirm && <Dialog title="Archive matching chats?" onClose={()=>{if (!running) setConfirm(false);}}>
      <p>Move {count} {count === 1 ? "chat" : "chats"} to Archived chats? Each chat will be checked again first.</p>
      <div className="dialog-actions">
        <button data-dialog-focus className="secondary" disabled={running} onClick={()=>setConfirm(false)}>Cancel</button>
        <button className="primary" disabled={running} onClick={()=>void run()}>Archive {count} {count === 1 ? "chat" : "chats"}</button>
      </div>
    </Dialog>}
  </div>;
}
