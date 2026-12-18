import { ArrowRight, ArrowUpCircle, ArrowUpRight, ChevronDown, CircleAlert, CircleCheck, LoaderCircle, X } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { DisclosureSummary, IconButton } from "./controls";
import { CommandStep } from "./CommandStep";
import { InteractiveTerminal } from "./ProjectShell";
import { api, asText, providerName, relative, type CommandAction, type Provider } from "./types";
import "./agent-updates.css";

export type AgentUpdateNotice = {id:string; providers:string[]};
type AgentVersion = {provider:string; installed_version:string | null; latest_version:string | null;
  status:"current" | "update_available" | "unknown"; channel:string; url:string; update_action?:CommandAction};
type UpdateReport = {checked_at:string | null; agents:AgentVersion[]};

type UpdateJob = {
  key:number; action:CommandAction; agent:AgentVersion; name:string;
  status:"running" | "checking" | "completed" | "failed" | "stopped" | "available" | "unverified";
  finish:(code?:number | null, stopped?:boolean)=>void;
};

const Updates = createContext<{
  report?:UpdateReport; busy:boolean; error:string; load:(refresh:boolean)=>Promise<UpdateReport | undefined>;
  active:UpdateJob[]; start:(action:CommandAction, agent:AgentVersion, name:string)=>void;
} | null>(null);

function updating(job:UpdateJob) {
  return job.status==="running" || job.status==="checking";
}

function progressMessage({name,status}:UpdateJob) {
  switch (status) {
    case "running": return "Updating "+name+"…";
    case "checking": return "Checking "+name+" version…";
    case "available": return name+" still has an update available";
    case "unverified": return "Couldn’t verify the new "+name+" version";
    default: return name+" update "+status;
  }
}

// Keep each terminal and the release report alive when Settings is closed.
export function AgentUpdateHost({children}:{children:ReactNode}) {
  const [report,setReport] = useState<UpdateReport>();
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [jobs,setJobs] = useState<UpdateJob[]>([]);
  // Recovery instructions outlive the terminal result, until a verified read.
  const [recovery,setRecovery] = useState<AgentVersion[]>([]);
  const [expanded,setExpanded] = useState<number>();
  const sequence = useRef(0);
  const latest = useRef<UpdateReport | undefined>(undefined);
  const pending = useRef<Promise<UpdateReport | undefined> | null>(null);
  const load = useCallback(async (refresh:boolean) => {
    // Reopening Settings joins the current read. If another updater exits
    // during a check, its version must be probed after that check finishes.
    if (pending.current) {
      if (!refresh) return pending.current;
      await pending.current;
      if (pending.current) return pending.current;
    }
    setBusy(true); setError("");
    pending.current = api<UpdateReport>(refresh ? "/agents/updates/check" : "/agents/updates",refresh ? "POST" : "GET")
      .then(value=>{
        latest.current=value;
        setReport(value);
        setRecovery(rows=>rows.filter(row=>!value.agents.some(item=>
          item.provider===row.provider && item.status!=="unknown")));
        return value;
      })
      .catch(err=>{ setError(asText(err)); return undefined; })
      .finally(()=>{ pending.current=null; setBusy(false); });
    return pending.current;
  },[]);
  const active = jobs.filter(updating);
  function start(action:CommandAction, agent:AgentVersion, name:string) {
    const {provider} = agent;
    if (active.some(job=>job.action.id===action.id)) return;
    const key = ++sequence.current;
    function mark(status:UpdateJob["status"]) {
      setJobs(current=>current.map(job=>job.key===key ? {...job,status} : job));
    }
    // The terminal effect depends on this callback. Keep it stable for the
    // entire attempt, including while other updates start and finish.
    async function finish(code?:number | null, stopped?:boolean) {
      if (stopped || code!==0) {
        // A concurrent check can see the executable missing during replacement.
        // Wait for that check and verify again before offering a lost retry.
        if (pending.current) await pending.current;
        const row = latest.current?.agents.find(item=>item.provider===provider);
        if (!row || row.status==="unknown") {
          mark("checking");
          await load(true);
        }
        setRecovery(rows=>[...rows.filter(row=>row.provider!==provider),{
          ...agent,status:"unknown",installed_version:null,latest_version:null,
          update_action:{...action,runnable:false},
        }]);
        return mark(stopped ? "stopped" : "failed");
      }
      mark("checking");
      const checked = await load(true);
      const result = checked?.agents.find(agent=>agent.provider===provider);
      mark(result?.status==="current" ? "completed" : result?.status==="update_available" ? "available" : "unverified");
    }
    setJobs(current=>[...current.filter(job=>job.action.id!==action.id), {action,agent,name,key,status:"running",finish}]);
  }
  // Keep the report stable across workspace polls so Settings only scrolls
  // to the focused summary when the update list actually changes.
  const visible = useMemo(() => {
    if (!report || (!jobs.length && !recovery.length)) return report;
    const agents = [...report.agents];
    // Keep verified local details, even if the release registry was offline.
    for (const fallback of recovery) {
      const index = agents.findIndex(row=>row.provider===fallback.provider);
      if (index<0) agents.push(fallback);
      else if (agents[index].status==="unknown") {
        agents[index]={...agents[index],update_action:fallback.update_action};
      }
    }
    // A concurrent probe may see a missing executable during replacement.
    for (const job of jobs) if (updating(job)) {
      const index = agents.findIndex(row=>row.provider===job.agent.provider);
      if (index<0) agents.push(job.agent);
      else agents[index]=job.agent;
    }
    return {...report,agents};
  },[report,jobs,recovery]);
  return <Updates.Provider value={{report:visible,busy,error,load,active,start}}>
    {jobs.length>0 && <div className="agent-update-jobs">{jobs.map(job=>{
      const running = updating(job);
      const Icon = running ? LoaderCircle : job.status==="completed" ? CircleCheck : CircleAlert;
      const open = expanded===job.key;
      const output = "agent-update-output-"+job.key;
      return <section key={job.key} className="agent-update-progress" aria-label={job.name+" update"} data-status={job.status}>
        <div className="agent-update-bar">
          <Icon aria-hidden="true" className={running ? "spin" : undefined}/>
          <span role="status">{progressMessage(job)}</span>
          <button type="button" aria-expanded={open} aria-controls={output} onClick={()=>setExpanded(open ? undefined : job.key)}>
            <ChevronDown aria-hidden="true"/>{open ? "Hide output" : "Show output"}
          </button>
          {!running && <IconButton icon={X} label="Dismiss update result" onClick={()=>setJobs(current=>current.filter(item=>item.key!==job.key))}/>}
        </div>
        <div id={output} className="agent-update-output" hidden={!open}>
          <InteractiveTerminal action={job.action} autoFocus={false} onFinish={job.finish}/>
        </div>
      </section>;
    })}</div>}
    {children}
  </Updates.Provider>;
}

export function AgentUpdates({providers, initiallyOpen, onCloseLink}: {
  providers:Provider[]; initiallyOpen:boolean; onCloseLink:()=>void;
}) {
  const {report,busy,error,load,active,start} = useContext(Updates)!;
  const [open,setOpen] = useState(initiallyOpen);
  const section = useRef<HTMLDetailsElement>(null);
  useEffect(()=>{
    if (open) void load(false);
  },[open,load]);
  useLayoutEffect(()=>{
    if (!initiallyOpen) return;
    const summary = section.current?.querySelector("summary");
    function reveal() {
      summary?.focus({preventScroll:true});
      summary?.scrollIntoView({block:"start"});
    }
    function revisit() { reveal(); void load(false); }
    reveal();
    window.addEventListener("chaathans:focus-agent-updates",revisit);
    return ()=>window.removeEventListener("chaathans:focus-agent-updates",revisit);
  },[initiallyOpen,load]);
  useLayoutEffect(()=>{
    // The short, empty disclosure can hit the end of the page before the rows arrive.
    const summary = section.current?.querySelector("summary");
    if (report && initiallyOpen && document.activeElement===summary) summary?.scrollIntoView({block:"start"});
  },[initiallyOpen,report]);
  const available = (agent:AgentVersion)=>Number(agent.status==="update_available");
  const agents = report?.agents.slice().sort((a,b)=>available(b)-available(a));
  return <details id="agent-updates" ref={section} className="settings-group" open={open} onToggle={event=>{
    const expanded=event.currentTarget.open;
    setOpen(expanded);
    if (!expanded && initiallyOpen) onCloseLink();
  }}>
    <DisclosureSummary><span className="section-summary"><strong>CLI updates</strong>
      <small>{window.chaathansDesktop?.startActionTerminal
        ? "You can leave Settings and keep chatting while updates run."
        : "Check for newer versions of your local coding clients."}</small></span></DisclosureSummary>
    {open && <>
      {agents?.map(agent=>{
        const name = providerName(providers,agent.provider);
        const running = active.some(job=>job.action.id===agent.update_action?.id);
        return <div className="agent-version" key={agent.provider}>
          <div className="settings-row">
            <div><strong>{name}</strong>
              <p className="agent-version-numbers">{agent.installed_version || "Installed version unavailable"}
                {agent.update_action && agent.status==="update_available" && agent.latest_version && <><ArrowRight aria-label="updates to"/><strong>{agent.latest_version}</strong></>}
                {agent.installed_version && agent.channel && agent.channel!=="latest" && <span>{agent.channel}</span>}
              </p>
            </div>
            {agent.status==="update_available" && agent.latest_version
              ? <a target="_blank" rel="noreferrer" href={agent.url} className="version-guide">{agent.update_action ? "Update guide" : "Update guide · "+agent.latest_version}<ArrowUpRight aria-hidden="true"/></a>
              : <span className="meta">{agent.status==="current" ? "Up to date" : "Latest version unavailable"}</span>}
          </div>
          {agent.status!=="current" && <CommandStep action={agent.update_action} launch={{
            label:running ? "Updating "+name+"…" : "Update "+name,
            disabled:running || (busy && !active.some(job=>job.status==="checking")),
            run:action=>start(action,agent,name),
          }}/>}
        </div>;
      })}
      {error && <p role="alert" className="inline-error">{error}</p>}
      {report?.checked_at && !report.agents.length && <p className="meta">No supported coding agents found on this host.</p>}
      <div className="settings-row"><p role="status">{busy ? "Checking versions…" : report?.checked_at
        ? "Last checked "+relative(report.checked_at) : "Chaathans checks installed coding agents once a day."}</p>
        <button className="secondary" disabled={busy || active.length>0} onClick={()=>void load(true)}>Check now</button>
      </div>
    </>}
  </details>;
}

export function AgentUpdateBanner({notice, sleeping, providers, onOpen}: {
  notice?:AgentUpdateNotice | null; sleeping:boolean; providers:Provider[]; onOpen:()=>void;
}) {
  const [shown,setShown] = useState<AgentUpdateNotice>();
  const mounted=useRef(false);
  const pending=useRef("");
  useEffect(()=>{ mounted.current=true; return ()=>{mounted.current=false;}; },[]);
  useEffect(()=>{
    if (sleeping) setShown(undefined);
    if (!notice || sleeping) {pending.current="";return;}
    let retry:number | undefined;
    let active=true;
    async function claim() {
      if (!notice || document.hidden || pending.current===notice.id) return;
      pending.current=notice.id;
      try {
        const result=await api<{claimed:boolean}>("/agents/updates/notice/seen","POST",{id:notice.id});
        if(result.claimed && mounted.current)setShown(notice);
      } catch {
        pending.current="";
        if(active) retry=window.setTimeout(claim,60000);
      }
    }
    void claim();
    document.addEventListener("visibilitychange",claim);
    return ()=>{active=false;window.clearTimeout(retry);document.removeEventListener("visibilitychange",claim);};
  },[notice?.id,sleeping]);
  if (!shown || sleeping) return null;
  const names=shown.providers.map(id=>providerName(providers,id)).join(", ");
  return <div className="agent-update-banner">
    <button type="button" className="agent-update-link" aria-label="View updates" aria-describedby="agent-update-message"
      onClick={()=>{setShown(undefined);onOpen();}}>
      <ArrowUpCircle aria-hidden="true"/>
      <span id="agent-update-message" role="status">{names ? "Updates available for "+names : "Coding agent updates available"}</span>
      <span>View updates</span>
    </button>
    <IconButton icon={X} label="Dismiss agent updates" onClick={()=>setShown(undefined)}/>
  </div>;
}
