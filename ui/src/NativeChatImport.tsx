import { DestinationField, projectChoices } from "./DestinationField";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Dialog } from "./controls";
import { api, asText, providerName, type Project, type Provider } from "./types";
import { ChatTime } from "./ChatTime";
import { progressText, startImport, stopImport, watchImport, type ImportProgress, type ListedChat as Session } from "./nativeImportBatch";
import "./native-chat-import.css";

type Page = { supported:boolean; detail:string; sessions:Session[]; next_cursor:string | null; requires_launch_confirmation?:boolean; account?:string };

function originalProject(session:Session, scope?:Project) {
  if (session.project_path === null && scope) return scope.path;
  return session.project_path === undefined ? session.cwd : session.project_path;
}

function SessionList({ provider, projects, changed, openChat }: {
  provider:Provider; projects:Project[]; changed:()=>void; openChat:(id:string)=>void;
}) {
  const [rows, setRows] = useState<Session[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [refresh, setRefresh] = useState(false);
  const [loading, setLoading] = useState(true);
  const [detail, setDetail] = useState("");
  const [confirmList, setConfirmList] = useState(false);
  const [launchList, setLaunchList] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState("");
  const [targets, setTargets] = useState<Map<string,string>>(new Map());
  const [editingTarget, setEditingTarget] = useState<string | null>(null);
  const editId = useId();
  function finishEditing(id:string) {
    setEditingTarget(null);
    requestAnimationFrame(() => document.getElementById(editId + id)?.focus());
  }
  const [job, setJob] = useState<ImportProgress | null>(null);
  const [projectFolder, setProjectFolder] = useState("");
  const [account, setAccount] = useState<string>();
  const lastAccount = useRef<string | undefined>(undefined);
  const importing = !!job?.running;
  const key = JSON.stringify([provider.id,account || provider.allowance_account]);
  useEffect(() => {
    setJob(null);
    return watchImport(key, progress => {
      setJob(progress);
      if (!progress.running) {
        setRows(old => old.map(row => progress.chatIds.has(row.id) ? {...row, imported_chat_id:progress.chatIds.get(row.id)!} : row));
        setSelected(new Set(progress.choices.filter(s => !progress.chatIds.has(s.chat.id)).map(s => s.chat.id)));
        setTargets(new Map(progress.choices.map(s => [s.chat.id,s.target])));
      }
    });
  }, [key]);
  const endpoint = "/providers/" + encodeURIComponent(provider.id) + "/sessions";
  useEffect(() => {
    let current = true;
    setLoading(true); setError("");
    const pageRequest = launchList
      ? api<Page>(endpoint + "/list", "POST", {confirm_launch:true, cursor})
      : api<Page>(endpoint + (cursor ? "?cursor=" + encodeURIComponent(cursor) : refresh ? "?refresh=true" : ""));
    pageRequest
      .then(page => {
        if (!current) return;
        const switched = lastAccount.current && lastAccount.current !== page.account;
        lastAccount.current = page.account;
        setAccount(page.account);
        if (switched) {
          setRows([]); setSelected(new Set()); setTargets(new Map()); setProjectFolder("");
          if (cursor) { setNext(null); setCursor(null); return; }
        }
        setRows(old => {
          if (!cursor) return page.sessions;
          const known = new Set(old.map(row => row.id));
          return [...old, ...page.sessions.filter(s => !known.has(s.id))];
        });
        setNext(page.next_cursor);
        setConfirmList(!!page.requires_launch_confirmation);
        setDetail(page.supported && !page.requires_launch_confirmation ? "" : page.detail || "This agent does not offer chat history.");
      })
      .catch(e => { if (current) setError(asText(e)); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [endpoint,cursor,attempt,launchList,refresh]);

  const inProgress = useMemo(()=>new Set(job?.choices.map(s=>s.chat.id)),[job?.choices]);
  const listed = useMemo(()=>{
    if (!job?.choices.length) return rows;
    // Reopening the panel starts on page one. Keep later-page selections available to inspect or retry.
    const loaded = new Set(rows.map(s=>s.id));
    return [...rows,...job.choices.filter(s=>!loaded.has(s.chat.id)).map(s=>s.chat)];
  },[rows,job?.choices]);
  const byFolder = useMemo(()=>new Map(projects.map(p=>[p.path,p.id])),[projects]);
  const projectNames = useMemo(()=>new Map(projects.map(p=>[p.id,p.name])),[projects]);
  function destination(s:Session) {
    return provider.project_id ?? targets.get(s.id) ?? "@auto";
  }
  function importSelected() {
    setEditingTarget(null);
    const batch = listed.filter(s => selected.has(s.id) && !s.imported_chat_id && !job?.chatIds.has(s.id))
      .map(chat => ({chat, target:destination(chat)}));
    void startImport(key, endpoint, batch, !!provider.custom, account, changed);
  }
  const scope = projects.find(p => p.id === provider.project_id);
  const folders = useMemo(()=>[...new Set(listed.map(s=>originalProject(s,scope)).filter((path):path is string=>!!path))].sort(),[listed,scope]);
  const hasOneOff = !scope && listed.some(s => s.project_path === null);
  const needle = filter.trim().toLowerCase();
  const visible = listed.filter(s => {
    const matchesFolder = projectFolder === "@standalone" ? !scope && s.project_path === null : !projectFolder || originalProject(s,scope) === projectFolder;
    return matchesFolder && [s.title,s.cwd,s.project_path].some(value => value?.toLowerCase().includes(needle));
  });
  const selectable = visible.filter(s => !s.imported_chat_id && !job?.chatIds.has(s.id));
  const allSelected = selectable.length > 0 && selectable.every(s => selected.has(s.id));
  return <div className="native-import-list">
    {folders.length + Number(hasOneOff) > 1 && <DestinationField label="Original project" className="native-import-folders" value={projectFolder} change={setProjectFolder}
      groups={[{choices:[{id:"",name:"All folders"},...(hasOneOff ? [{id:"@standalone",name:"One-off chats"}] : [])]},
        {label:"Folders",choices:folders.map(path=>({id:path,name:path}))}]}/>}
    {listed.length > 0 && <div className="native-import-filter">
      <input aria-label="Filter loaded chats" placeholder="Filter loaded chats" type="search" value={filter} onChange={e=>setFilter(e.target.value)}/>
      {!!selectable.length && <button disabled={importing} onClick={()=>setSelected(old=>{
        const next = new Set(old);
        for (const s of selectable) { if (allSelected) next.delete(s.id); else next.add(s.id); }
        return next;
      })}>{allSelected ? "Deselect visible" : "Select visible"}</button>}
    </div>}
    {visible.length > 0 && <ul aria-label="Available chats">{visible.map(s => {
      const title = s.title || "Untitled chat";
      const chatId = s.imported_chat_id || job?.chatIds.get(s.id);
      const target = destination(s);
      const folder = originalProject(s,scope);
      const match = s.suggested_project_id ?? (folder ? byFolder.get(folder) : undefined);
      const folderName = folder?.split(/[\\/]/).filter(Boolean).at(-1) || folder;
      const automaticName = (match && projectNames.get(match)) || folderName || (s.project_path === null ? "One-off chat" : "From chat history");
      const projectName = target === "@auto" ? automaticName : target === "@standalone" ? "One-off chat" : projectNames.get(target) ?? "Unavailable project";
      return <li key={s.id}>
        <div className="native-import-row">
          <label><input type="checkbox" checked={!chatId && (selected.has(s.id) || !!job?.running && inProgress.has(s.id))} disabled={importing || !!chatId}
            onChange={e => {const checked = e.target.checked; setSelected(old => {const copy = new Set(old);
              if (checked) copy.add(s.id); else copy.delete(s.id); return copy;});}}/>
            <span>{title}{folder ? <small title={s.cwd || folder}>{folder}</small> :
              s.project_path === null && !selected.has(s.id) && <small title={s.cwd || undefined}>One-off chat</small>}</span></label>
          {chatId ? <button type="button" onClick={() => openChat(chatId)}>Open chat</button> :
            <ChatTime stamp={s.updated_at}/>}
        </div>
        {selected.has(s.id) && !chatId && <div className="native-import-target">
          {editingTarget === s.id && !provider.project_id && !importing
            ? <div className="native-import-picker" onKeyDown={event => {
                if (event.key === "Escape" && !event.defaultPrevented) {
                  event.preventDefault(); event.stopPropagation(); finishEditing(s.id);
                }
              }}>
                <DestinationField label={"Project for " + title} focus value={target} change={value => {
                  setTargets(old=>new Map(old).set(s.id,value)); finishEditing(s.id);
                }}
                  groups={[{choices:[{id:"@auto",name:s.project_path === null ? "One-off chat" : "Use original project" + (automaticName !== "From chat history" ? " · " + automaticName : "")},
                    ...(s.project_path !== null || target === "@standalone" ? [{id:"@standalone",name:"One-off chat"}] : [])]},
                    {label:"Projects",choices:projectChoices(projects)}]}/>
              </div>
            : <><span>{projectName}</span>
                {!provider.project_id && !importing && <button type="button" id={editId + s.id} className="chat-inline-action"
                  aria-label={"Change project for " + title} onClick={()=>setEditingTarget(s.id)}>Change project</button>}
              </>}
        </div>}
        {job?.failures.has(s.id) && <p className="inline-error" role="alert">{job.failures.get(s.id)}</p>}
      </li>;
    })}</ul>}
    {!!listed.length && !visible.length && <p role="status">No matching chats on these pages.</p>}
    {error && <div role="alert" className="inline-error">{error} <button type="button" onClick={()=>setAttempt(x=>x+1)}>Retry</button></div>}
    {loading ? <p role="status">Finding chats…</p> : !error && !rows.length && <p role="status">{detail || "No chats found for this agent."}</p>}
    {confirmList && !loading && !error && <button type="button" className="secondary" onClick={()=>setLaunchList(true)}>Launch adapter to list chats</button>}
    {!!next && !loading && !error && <button className="secondary" disabled={importing} onClick={()=>setCursor(next)}>{provider.custom ? "Launch adapter for next page" : "Load more"}</button>}
    {!!provider.custom && !!selected.size && <p className="meta">Import starts the registered adapter once for each selected chat.</p>}
    <div className="dialog-actions">
      <span role="status">{progressText(job)}</span>
      {!provider.custom && !importing && !loading && !error && <button type="button" onClick={()=>{
        setCursor(null); setRefresh(true); setAttempt(n=>n+1); setSelected(new Set()); setJob(null); setProjectFolder("");
      }}>Refresh list</button>}
      {importing && !job.stopping && job.completed < job.total && <button type="button" onClick={()=>stopImport(key)}>Stop remaining</button>}
      <button className="primary" disabled={!selected.size || importing} onClick={importSelected}>
        {importing ? "Importing…" : selected.size ? "Import " + selected.size + (selected.size === 1 ? " chat" : " chats") : "Import selected"}
      </button>
    </div>
  </div>;
}

type PanelProps = {
  providers:Provider[]; projects:Project[]; changed:()=>void; openChat:(id:string)=>void;
  preferredProvider?: string | null;
};

export function NativeChatImportPanel({providers, projects, changed, openChat, preferredProvider}: PanelProps) {
  const [choice, setChoice] = useState(preferredProvider || "");
  const agentField = useId();
  const available = providers.filter(p => (p.available || p.installed) && (!p.project_id || projects.some(project=>project.id===p.project_id)));
  const provider = available.find(p=>p.id === choice) || available.find(p=>p.available && !p.custom) || available[0];
  if (!provider) return <p>Connect a coding agent in Settings → Agents to import its chats.</p>;
  return <>
    <div className="field"><label htmlFor={agentField}>Agent</label><select id={agentField} data-dialog-focus value={provider.id}
      onChange={e=>setChoice(e.target.value)}>{available.map(p=><option key={p.id} value={p.id}>{providerName(providers,p.id)}{p.project_id && " · " + projects.find(project=>project.id===p.project_id)?.name}</option>)}</select></div>
    <SessionList key={JSON.stringify([provider.id,provider.allowance_account])} provider={provider} projects={projects} changed={changed} openChat={openChat}/>
  </>;
}

export function NativeChatImport({close, ...props}: PanelProps & {close:()=>void}) {
  return <Dialog title="Import chats" onClose={close}><NativeChatImportPanel {...props}/></Dialog>;
}
