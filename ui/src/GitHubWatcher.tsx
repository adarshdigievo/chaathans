import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import {
  ArrowUpRight, ChevronLeft, ChevronRight, CircleCheck, CircleDot,
  FilePenLine, FolderOpen, GitMerge, GitPullRequest, GitPullRequestClosed, GitPullRequestDraft,
  ListFilter, LoaderCircle, MessageSquare, Plus, RefreshCw, Search, Terminal, X,
} from "lucide-react";
import { Dialog, Field } from "./controls";
import { CommandStep } from "./CommandStep";
import { HostFolderChooser, RepositoryInput } from "./ProjectPicker";
import { api, asText, relative, type Chat, type CommandAction, type Project, type State } from "./types";
import type { Actions } from "./Workspace";
import "./github-watcher.css";

const base = "/builtins/github-watcher";
const sections = [
  {id:"authored", label:"Pull requests you opened", view:"authored", kind:"pr"},
  {id:"assigned", label:"Assigned issues", view:"assigned", kind:"issue"},
  {id:"reviews", label:"Requested reviews", view:"reviews", kind:"pr"},
  {id:"mentioned-pulls", label:"Pull request mentions", view:"mentions", kind:"pr"},
  {id:"mentioned-issues", label:"Issue mentions", view:"mentions", kind:"issue"},
] as const;
type Section = typeof sections[number];
type Setup = {
  status:"ready"|"missing_cli"|"signed_out"|"rate_limited"|"forbidden"|"unavailable";
  account:string|null; message?:string|null; retry_after?:number|null;
  setup_action?:CommandAction|null;
};
type Item = {
  repository:string; number:number; kind:"issue"|"pr"; title:string; url:string; author:string;
  state:"open"|"closed"|"merged"; draft:boolean; updated_at:string|null; comments:number; labels:string[];
};
type Results = Setup & {items:Item[]; total:number|null; page:number; next_page:number|null; incomplete:boolean; limited:boolean};
type Filters = {search:string; owner:string; repository:string; state:string; sort:string; order:string};
const defaults:Filters = {search:"",owner:"",repository:"",state:"open",sort:"updated",order:"desc"};
const ownerName = /^(?=.{1,39}$)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:_[a-z0-9]{3,8})?$/i;
function savedFilters(account:string):Filters {
  try {
    const saved = JSON.parse(localStorage.getItem("chaathans.github-watcher.filters."+account.toLowerCase()) || "null");
    if (saved && typeof saved.search==="string" && saved.search.length<=120 && typeof saved.repository==="string"
      && saved.repository.length<=140 && ["open","closed","all"].includes(saved.state) && ["asc","desc"].includes(saved.order)
      && ["updated","created","comments"].includes(saved.sort)) {
      const owner = typeof saved.owner==="string" && ownerName.test(saved.owner) ? saved.owner : "";
      return {search:saved.search,owner,repository:saved.repository,state:saved.state,sort:saved.sort,order:saved.order};
    }
  } catch { /* Storage can be unavailable in a private browser session. */ }
  return defaults;
}
type Draft = {id:string; repository:string; title:string; body:string; status:string; number?:number; url?:string; chat_id?:string|null};
type Subject = Pick<Item,"repository"|"number"|"kind"|"title"> & Partial<Pick<Item,"author"|"labels"|"comments">>;
type Match = Pick<Project,"id"|"name"|"path">;
type Opened = {status:"opened"; project:Project; chat:Chat} | {status:"choose_project"; matches:Match[]};

function itemUrl(item:Pick<Item,"repository"|"kind"|"number">) {
  return "https://github.com/"+item.repository+"/"+(item.kind === "pr" ? "pull" : "issues")+"/"+item.number;
}

function connectionMessage(setup:Setup) {
  if (setup.status === "missing_cli") return "Install GitHub CLI on the computer running Chaathans.";
  if (setup.status === "signed_out") return "Sign in to github.com on the computer running Chaathans.";
  if (setup.status === "rate_limited") return "GitHub paused requests." + (setup.retry_after ? " Try again in "+Math.max(1,Math.ceil(setup.retry_after/60))+" min." : "");
  return setup.message || (setup.status === "forbidden" ? "Your GitHub account cannot read this view." : "Could not reach GitHub.");
}

function WorkSection({section, filters, refresh, force, account, open, connectionChanged}: {
  section:Section; filters:Filters; refresh:number; force:boolean; account:string;
  open:(item:Item)=>void; connectionChanged:()=>void;
}) {
  const heading = useId();
  const [page,setPage] = useState(1);
  const [result,setResult] = useState<Results|null>(null);
  const [error,setError] = useState("");
  const [loading,setLoading] = useState(true);
  const [retry,setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({...filters,view:section.view,kind:section.kind,page:String(page),refresh:String(force || retry>0)});
    setLoading(true);setError("");
    api<Results>(base+"/items?"+query,"GET",undefined,controller.signal).then(value => {
      if (controller.signal.aborted) return;
      if (value.status === "ready" && value.account !== account || value.status === "signed_out" || value.status === "missing_cli") {
        setResult(null);connectionChanged();return;
      }
      setResult(value);
    }).catch(cause=>{if (!controller.signal.aborted) {setResult(null);setError(asText(cause));}})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return () => controller.abort();
  },[section,filters,page,account,refresh,force,retry,connectionChanged]);
  const rows = result?.status === "ready" ? result.items : [];
  return <section className="gw-column" aria-labelledby={heading} aria-busy={loading}>
    <header><h2 id={heading}>{section.label}</h2>
      {result?.status === "ready" && result.total !== null && <span className="gw-count">{result.total.toLocaleString()}</span>}
    </header>
    {error || (result && result.status !== "ready")
      ? <div className="gw-column-note"><p role="status">{error || connectionMessage(result!)}</p><button onClick={()=>setRetry(n=>n+1)}>Retry</button></div>
      : rows.length > 0 ? <ul className="gw-items">{rows.map(item=>{
        const Icon = item.kind === "issue" ? (item.state === "open" ? CircleDot : CircleCheck) :
          item.state === "merged" ? GitMerge : item.state === "closed" ? GitPullRequestClosed : item.draft ? GitPullRequestDraft : GitPullRequest;
        const state = item.draft && item.state === "open" ? "draft" : item.state;
        return <li key={item.repository+"#"+item.number}>
          <button className="gw-item" type="button" onClick={()=>open(item)} aria-label={item.title+" · "+item.repository+"#"+item.number}>
            <Icon className={"gw-mark gw-mark-"+state} aria-label={state+" "+(item.kind === "pr" ? "pull request" : "issue")} role="img"/>
            <span><strong>{item.title} <span className="gw-number">#{item.number}</span></strong>
              <small>{item.repository}{item.updated_at && <><span aria-hidden="true"> · </span><time dateTime={item.updated_at} title={new Date(item.updated_at).toLocaleString()}>{relative(item.updated_at)}</time></>}</small>
              {item.kind === "pr" && <small>{[item.author && "@"+item.author,
                item.comments+" "+(item.comments===1 ? "comment" : "comments")].filter(Boolean).join(" · ")}</small>}
            </span>
          </button>
        </li>;
      })}</ul> : <p className="gw-column-note" role="status">{loading ? "Loading…" :
        filters.search || filters.owner || filters.repository || filters.state !== "open" ? "No matches for these filters." : "No open items."}</p>}
    {result?.status === "ready" && (result.incomplete || result.limited) && <p className="gw-column-note">{result.message || "GitHub returned a partial list. Narrow your filters to see more."}</p>}
    {(page > 1 || result?.next_page) && <footer>
      <button aria-label={"Previous page of "+section.label} disabled={loading || page===1} onClick={()=>{setResult(null);setPage(page-1);}}><ChevronLeft/></button>
      <span>Page {page}</span><button aria-label={"Next page of "+section.label} disabled={loading || !result?.next_page}
        onClick={()=>{if(result?.next_page){setResult(null);setPage(result.next_page);}}}><ChevronRight/></button>
    </footer>}
  </section>;
}

function RouteItem({item,done,close}: {item:Subject; done:(chat:Chat)=>void; close:()=>void}) {
  const [matches,setMatches] = useState<Match[]>([]);
  const [choice,setChoice] = useState("");
  const [path,setPath] = useState("");
  const [browse,setBrowse] = useState(false);
  const [busy,setBusy] = useState(false);
  const [loading,setLoading] = useState(true);
  const [error,setError] = useState("");
  const [attempt,setAttempt] = useState(0);
  useEffect(()=>{
    const controller = new AbortController();
    setLoading(true);setError("");
    api<{matches:Match[]}>(base+"/projects?repository="+encodeURIComponent(item.repository),"GET",undefined,controller.signal)
      .then(data=>{if(!controller.signal.aborted){setMatches(data.matches);setChoice(data.matches[0]?.id || "open");}})
      .catch(cause=>{if(!controller.signal.aborted)setError(asText(cause));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[item.repository,attempt]);
  const local = choice==="open" || choice==="clone";
  async function start(e:FormEvent) {
    e.preventDefault();if(busy || !choice || (local && !path.trim()))return;
    setBusy(true);setError("");
    try {
      const result = await api<Opened>(base+"/open","POST",{
        repository:item.repository,kind:item.kind,number:item.number,...(local ? {mode:choice,path:path.trim()} : {project_id:choice}),
      });
      if(result.status === "opened") done(result.chat);
      else {setMatches(result.matches);setChoice(result.matches[0]?.id || "open");setError("Choose a checkout for this repository.");}
    } catch(cause){setError(asText(cause));} finally {setBusy(false);}
  }
  return <Dialog title={item.title} onClose={close} closeDisabled={busy}>
    <a className="gw-link" href={itemUrl(item)} target="_blank" rel="noreferrer">{item.repository}#{item.number}<ArrowUpRight/></a>
    {(item.author || item.comments || item.labels?.length) ? <p className="meta">{[item.author && "@"+item.author,
      item.comments ? item.comments+" "+(item.comments===1 ? "comment" : "comments") : "",...(item.labels || [])].filter(Boolean).join(" · ")}</p> : null}
    {loading ? <p className="meta">Looking for matching projects…</p> : <form className="gw-form" onSubmit={start}>
      <Field label="Project"><select aria-label="Project" value={choice} onChange={e=>{setChoice(e.target.value);setPath("");setError("");}} disabled={busy}>
        {!choice && <option value="">Choose a project</option>}
        {matches.map(project=><option key={project.id} value={project.id}>{project.name} · {project.path}</option>)}
        <option value="open">Open a local checkout…</option><option value="clone">Clone as a new project…</option>
      </select></Field>
      {local && <Field label={choice==="clone" ? "New checkout path" : "Checkout folder"}><input required value={path} disabled={busy} onChange={e=>setPath(e.target.value)} placeholder={choice==="clone" ? "/path/to/new-folder" : "/path/to/checkout"}/></Field>}
      {choice==="open" && <button type="button" className="secondary" disabled={busy} onClick={()=>setBrowse(true)}><FolderOpen/>Browse folders</button>}
      {browse && <HostFolderChooser initial={path} choose={folder=>{setPath(folder);setBrowse(false);}} cancel={()=>setBrowse(false)}/>}
      {error && <p role="alert" className="inline-error">{error}</p>}
      {!choice && <button type="button" onClick={()=>setAttempt(i=>i+1)}>Check projects again</button>}
      <div className="dialog-actions"><button type="button" disabled={busy} onClick={close}>Cancel</button>
        <button type="submit" className="primary" disabled={busy || !choice || (local && !path.trim())}>{busy ? "Opening…" : "Open project chat"}</button></div>
    </form>}
  </Dialog>;
}

function IssueDrafts({mode,repo,close,open,created}: {
  mode:"new"|"list"; repo:string; close:()=>void; open:(item:Subject)=>void; created:()=>void;
}) {
  const [stage,setStage] = useState<"form"|"list"|"review">(mode==="new" ? "form" : "list");
  const [repository,setRepository] = useState(repo);
  const [title,setTitle] = useState("");
  const [body,setBody] = useState("");
  const [draft,setDraft] = useState<Draft|null>(null);
  const [rows,setRows] = useState<Draft[]>([]);
  const [loading,setLoading] = useState(false);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [attempt,setAttempt] = useState(0);
  const [checkReceipt,setCheckReceipt] = useState(false);
  const requestId = useRef(crypto.randomUUID());
  const saving = useRef(false);
  useEffect(()=>{
    if(stage!=="list") return;
    const controller = new AbortController();
    setLoading(true);setError("");
    api<{drafts:Draft[]}>(base+"/issues/drafts","GET",undefined,controller.signal)
      .then(result=>{if(!controller.signal.aborted)setRows(result.drafts);})
      .catch(cause=>{if(!controller.signal.aborted)setError(asText(cause));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[stage,attempt]);
  async function act(task:()=>Promise<void>) {
    if(saving.current)return;
    saving.current=true;setBusy(true);setError("");
    try{await task();}catch(cause){setError(asText(cause));}finally{saving.current=false;setBusy(false);}
  }
  const select = (row:Draft)=>{setDraft(row);setStage("review");setCheckReceipt(false);setError("");};
  function save(e:FormEvent) {
    e.preventDefault();
    void act(async()=>select(await api<Draft>(base+"/issues/drafts","POST",{repository:repository.trim(),title:title.trim(),body,request_id:requestId.current})));
  }
  async function decision(choice:"confirm"|"discard") {
    if(!draft)return;
    await act(async()=>{
      let updated:Draft;
      try {updated = await api<Draft>(base+"/issues/drafts/"+encodeURIComponent(draft.id)+"/"+choice,"POST",{});}
      catch(cause) {if(choice==="confirm")setCheckReceipt(true);throw cause;}
      if(choice==="discard"){setStage("list");return;}
      select(updated);if(updated.status==="created")created();
    });
  }
  return <Dialog title={stage==="form" ? "New GitHub issue" : stage==="list" ? "Issue drafts" : draft?.status==="created" ? "Issue created" : "Review issue draft"} closeDisabled={busy} onClose={close}>
    {stage==="form" && <form className="gw-form" onSubmit={save}>
      <RepositoryInput value={repository} change={setRepository}/>
      <Field label="Issue title"><input value={title} required maxLength={256} onChange={e=>setTitle(e.target.value)} /></Field>
      <Field label="Description"><textarea rows={6} maxLength={65536} value={body} onChange={e=>setBody(e.target.value)}/></Field>
      <div className="dialog-actions"><button type="button" disabled={busy} onClick={close}>Cancel</button>
        <button type="submit" className="primary" disabled={busy || !repository.trim() || !title.trim()}>Save draft</button></div>
    </form>}
    {stage==="list" && <>{loading ? <p className="meta">Loading drafts…</p> : rows.length ?
      <ul className="gw-drafts">{rows.map(row=><li key={row.id}><button onClick={()=>select(row)}>
        <FilePenLine/><span><strong>{row.title}</strong><small>{row.repository} · {row.status==="pending" ? "Draft" : row.status}</small></span><ChevronRight/></button></li>)}</ul>
      : !error && <p className="meta">No saved issue drafts.</p>}
      <div className="dialog-actions"><button className="secondary" onClick={()=>{requestId.current=crypto.randomUUID();setError("");setTitle("");setBody("");setStage("form");}}><Plus/>New draft</button></div></>}
    {stage==="review" && draft && <div className="gw-form">
      <small className="meta">{draft.repository}{draft.number && " #"+draft.number}</small>
      <strong>{draft.title}</strong>{draft.body && <div className="gw-issue-body">{draft.body}</div>}
      {draft.status==="unconfirmed" && <p role="status">GitHub may have received this issue. <a href={"https://github.com/"+draft.repository+"/issues"} target="_blank" rel="noreferrer">Check the repository’s issues</a> before creating another draft.</p>}
      {draft.status==="submitting" && <p role="status">Publishing is in progress. Open the drafts list again to check the result.</p>}
      {draft.status==="created" && draft.number && <a className="gw-link" href={itemUrl({...draft,number:draft.number,kind:"issue"})} target="_blank" rel="noreferrer">Open issue on GitHub<ArrowUpRight/></a>}
      {checkReceipt && <p role="status">Check the saved draft before trying to publish again.</p>}
      <div className="dialog-actions">
        {checkReceipt ? <button className="secondary" disabled={busy} onClick={()=>void act(async()=>{
          const {drafts} = await api<{drafts:Draft[]}>(base+"/issues/drafts");
          const receipt = drafts.find(row=>row.id===draft.id);
          if(!receipt)throw Error("This account cannot find the draft.");
          select(receipt);if(receipt.status==="created")created();
        })}>Check publication status</button> : draft.status==="pending" ? <><button disabled={busy} onClick={()=>void decision("discard")}>Discard draft</button>
          <button className="primary" disabled={busy} onClick={()=>void decision("confirm")}>{busy?"Working…":"Publish issue to GitHub"}</button></>
          : draft.status==="created" && draft.number ? <button className="primary" onClick={()=>open({...draft,number:draft.number!,kind:"issue"})}><MessageSquare/>Open project chat</button>
          : <button className="secondary" onClick={()=>setStage("list")}>Back to drafts</button>}
      </div></div>}
    {error && <p role="alert" className="inline-error">{error}{stage==="list" && <> <button onClick={()=>setAttempt(n=>n+1)}>Retry</button></>}</p>}
  </Dialog>;
}

export function GitHubWatcher({actions}: {data:State; actions:Actions}) {
  const [setup,setSetup] = useState<Setup|null>(null);
  const [refresh,setRefresh] = useState({tick:0,force:false});
  const [setupVersion,setSetupVersion] = useState(0);
  const [checking,setChecking] = useState(true);
  const [filters,setFilters] = useState<Filters>(defaults);
  const [search,setSearch] = useState("");
  const [owner,setOwner] = useState("");
  const [repo,setRepo] = useState("");
  const [showFilters,setShowFilters] = useState(false);
  const [formError,setFormError] = useState("");
  const [selected,setSelected] = useState<Subject|null>(null);
  const [drafts,setDrafts] = useState<"new"|"list"|null>(null);
  const account = useRef<string|null>(null);
  const lastCheck = useRef(0);
  const forced = useRef(false);
  const filterId = useId();
  const changed = useCallback(()=>setSetupVersion(n=>n+1),[]);
  useEffect(()=>{
    const controller = new AbortController();
    setChecking(true);
    api<Setup>(base+"/setup","GET",undefined,controller.signal).then(value=>{
      if(controller.signal.aborted)return;
      if(account.current!==value.account || value.status!=="ready"){
        setSelected(null);setDrafts(null);
        const restored = value.status==="ready" && value.account ? savedFilters(value.account) : defaults;
        setFilters(restored);setSearch(restored.search);setOwner(restored.owner);setRepo(restored.repository);setShowFilters(false);setFormError("");
      }
      account.current = value.account;setSetup(value);
      if(value.status==="ready")setRefresh(old=>({tick:old.tick+1,force:forced.current}));
      forced.current=false;
    }).catch(cause=>{
      if(!controller.signal.aborted){setSetup({status:"unavailable",account:null,message:asText(cause)});setSelected(null);setDrafts(null);}
    }).finally(()=>{if(!controller.signal.aborted){lastCheck.current=Date.now();setChecking(false);}});
    return ()=>controller.abort();
  },[setupVersion]);
  useEffect(()=>{
    if(!setup?.account || setup.status!=="ready")return;
    try {localStorage.setItem("chaathans.github-watcher.filters."+setup.account.toLowerCase(),JSON.stringify(filters));}
    catch { /* Filtering still works when the browser disables local storage. */ }
  },[filters,setup]);
  useEffect(()=>{
    const interval = 5*60_000;
    function visibleRefresh(){
      if(document.visibilityState==="visible" && Date.now()-lastCheck.current>=interval){lastCheck.current=Date.now();changed();}
    }
    const timer=window.setInterval(visibleRefresh,interval);
    document.addEventListener("visibilitychange",visibleRefresh);
    return ()=>{window.clearInterval(timer);document.removeEventListener("visibilitychange",visibleRefresh);};
  },[changed]);
  function reload(){forced.current=true;changed();}
  function apply(e:FormEvent) {
    e.preventDefault();
    const value = repo.trim();
    const normalizedOwner = owner.trim().replace(/\/$/, "").toLowerCase();
    if (owner.trim() && !ownerName.test(normalizedOwner)){setFormError("Enter a GitHub organization or username.");return;}
    if(value && !/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(value)){setFormError("Enter a repository as owner/name.");return;}
    if(normalizedOwner && value && value.split("/")[0].toLowerCase()!==normalizedOwner){setFormError("Choose a repository that belongs to the selected owner.");return;}
    setFormError("");setOwner(normalizedOwner);setFilters(old=>({...old,search:search.trim(),owner:normalizedOwner,repository:value}));
  }
  function clear(){setFilters(defaults);setSearch("");setOwner("");setRepo("");setFormError("");}
  const filtered = JSON.stringify(filters)!==JSON.stringify(defaults);
  const checkConnection = <button className="secondary" disabled={checking} onClick={reload}>Check again</button>;
  return <div className="page github-watcher">
    <div className="gw-head"><div><h1>GitHub Watcher</h1>{setup?.status==="ready" && setup.account && <small className="meta">@{setup.account}</small>}</div>
      <div className="gw-actions">
        <button className="icon" aria-label="Refresh GitHub Watcher" title="Refresh GitHub Watcher" disabled={checking} onClick={reload}><RefreshCw className={checking?"spin":""}/></button>
        {setup?.status==="ready" && <><button className="secondary" onClick={()=>setDrafts("list")}><FilePenLine/>Issue drafts</button>
          <button className="primary" onClick={()=>setDrafts("new")}><Plus/>New issue</button></>}
      </div></div>
    {!setup ? <p className="gw-setup-note" role="status"><LoaderCircle className="spin"/>Checking GitHub CLI…</p>
      : setup.status!=="ready" ? <section className="gw-setup" aria-label="GitHub connection"><Terminal/><div>
        <h2>{setup.status==="missing_cli"?"GitHub CLI is missing":setup.status==="signed_out"?"Connect your GitHub account":"GitHub is unavailable"}</h2>
        <p>{connectionMessage(setup)}</p>
        {setup.status==="missing_cli" && <a className="gw-link" href="https://cli.github.com/" target="_blank" rel="noreferrer">Install GitHub CLI<ArrowUpRight/></a>}
        {setup.setup_action ? <CommandStep action={setup.setup_action} title={setup.status==="missing_cli"?"Install GitHub CLI":"Sign in to GitHub"} onSuccess={reload}>{checkConnection}</CommandStep>
          : <>{setup.status==="signed_out" && <code>gh auth login --hostname github.com</code>}{checkConnection}</>}</div></section>
      : <>
        <form className="gw-tools" onSubmit={apply}>
          <div className="gw-tool-row">
            <label className="list-search gw-search"><Search aria-hidden="true"/><input type="search" aria-label="Search titles" maxLength={120} value={search}
              placeholder="Search titles…" onChange={e=>{setSearch(e.target.value);if(!e.target.value)setFilters(old=>({...old,search:""}));}}/></label>
            <button type="submit" className="secondary">Search</button>
            <button type="button" className="secondary" aria-expanded={showFilters} aria-controls={filterId} onClick={()=>setShowFilters(!showFilters)}><ListFilter/>Filters{filters.owner && <span className="gw-owner-summary">{filters.owner}/</span>}</button>
            {filtered && <button type="button" className="gw-clear" onClick={clear}><X/>Clear filters</button>}
          </div>
          {showFilters && <div className="gw-filters" id={filterId}>
            <Field label="Organization or user"><input value={owner} maxLength={40} placeholder="Any owner" autoCapitalize="none" spellCheck={false} onChange={e=>{setOwner(e.target.value);setFormError("");}}/></Field>
            <Field label="Repository"><input value={repo} maxLength={140} placeholder="owner/repository" onChange={e=>{setRepo(e.target.value);setFormError("");}}/></Field>
            <Field label="State"><select value={filters.state} onChange={e=>setFilters(old=>({...old,state:e.target.value}))}><option value="open">Open</option><option value="closed">Closed</option><option value="all">All states</option></select></Field>
            <Field label="Sort by"><select value={filters.sort} onChange={e=>setFilters(old=>({...old,sort:e.target.value}))}><option value="updated">Updated</option><option value="created">Created</option><option value="comments">Comments</option></select></Field>
            <Field label="Order"><select value={filters.order} onChange={e=>setFilters(old=>({...old,order:e.target.value}))}><option value="desc">Descending</option><option value="asc">Ascending</option></select></Field>
            <button type="submit" className="secondary">Apply filters</button>
          </div>}
          {formError && <p role="alert" className="inline-error">{formError}</p>}
        </form>
        <div className="gw-grid">{sections.map(s=><WorkSection key={setup.account+":"+s.id+":"+JSON.stringify(filters)}
          section={s} account={setup.account || ""} filters={filters} refresh={refresh.tick} force={refresh.force}
          open={setSelected} connectionChanged={changed}/>)}</div>
      </>}
    {selected && <RouteItem key={selected.repository+"#"+selected.number} item={selected}
      close={()=>setSelected(null)} done={chat=>{setSelected(null);void actions.sync();actions.go({view:"chat",id:chat.id});}}/>}
    {drafts && <IssueDrafts mode={drafts} repo={filters.repository} close={()=>setDrafts(null)} created={reload}
      open={item=>{setDrafts(null);setSelected(item);}}/>}
  </div>;
}
