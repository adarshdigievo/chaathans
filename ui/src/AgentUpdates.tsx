import { ArrowRight, ArrowUpCircle, ArrowUpRight, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { DisclosureSummary, IconButton } from "./controls";
import { CommandStep } from "./CommandStep";
import { api, asText, providerName, relative, type CommandAction, type Provider } from "./types";
import "./agent-updates.css";

export type AgentUpdateNotice = {id:string; providers:string[]};
type AgentVersion = {provider:string; installed_version:string | null; latest_version:string | null;
  status:"current" | "update_available" | "unknown"; channel:string; url:string; update_action?:CommandAction};
type UpdateReport = {checked_at:string | null; agents:AgentVersion[]};

export function AgentUpdates({providers, initiallyOpen, onCloseLink}: {
  providers:Provider[]; initiallyOpen:boolean; onCloseLink:()=>void;
}) {
  const [report,setReport] = useState<UpdateReport>();
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [open,setOpen] = useState(initiallyOpen);
  const section = useRef<HTMLDetailsElement>(null);
  const request = useRef(0);
  async function load(manual:boolean) {
    const id=++request.current;
    setBusy(true); setError("");
    try {
      const value=await api<UpdateReport>(manual ? "/agents/updates/check" : "/agents/updates",manual ? "POST" : "GET");
      if(id===request.current)setReport(value);
    } catch(err) {
      if(id===request.current)setError(asText(err));
    } finally {
      if(id===request.current)setBusy(false);
    }
  }
  useEffect(()=>{
    if (!open) return;
    void load(false);
    return ()=>{++request.current;};
  },[open]);
  useEffect(()=>{
    if (!initiallyOpen) return;
    section.current?.scrollIntoView({block:"nearest"});
    section.current?.querySelector("summary")?.focus({preventScroll:true});
  },[initiallyOpen]);
  return <details ref={section} className="settings-group" open={open} onToggle={event=>{
    const expanded=event.currentTarget.open;
    setOpen(expanded);
    if (!expanded && initiallyOpen) onCloseLink();
  }}>
    <DisclosureSummary><span className="section-summary"><strong>CLI updates</strong>
      <small>Check for newer versions of your local coding clients.</small></span></DisclosureSummary>
    {open && <>
      {report?.agents.map(agent=><div className="agent-version" key={agent.provider}>
        <div className="settings-row"><div><strong>{providerName(providers,agent.provider)}</strong><p className="agent-version-numbers">{agent.installed_version || "Installed version unavailable"}
          {agent.update_action && agent.status==="update_available" && agent.latest_version && <><ArrowRight aria-label="updates to"/><strong>{agent.latest_version}</strong></>}
          {agent.installed_version && agent.channel && agent.channel!=="latest" && <span>{agent.channel}</span>}</p></div>
        {agent.status==="update_available" && agent.latest_version
          ? <a target="_blank" rel="noreferrer" href={agent.url} className="version-guide">{agent.update_action ? "Update guide" : "Update guide · "+agent.latest_version}<ArrowUpRight aria-hidden="true"/></a>
          : <span className="meta">{agent.status==="current" ? "Up to date" : "Latest version unavailable"}</span>}
        </div>
        {agent.status==="update_available" && <CommandStep action={agent.update_action} title={"Update "+providerName(providers,agent.provider)} onSuccess={()=>void load(true)}/>}
      </div>)}
      {error && <p role="alert" className="inline-error">{error}</p>}
      {report?.checked_at && !report.agents.length && <p className="meta">No supported coding agents found on this host.</p>}
      <div className="settings-row"><p role="status">{busy ? "Checking versions…" : report?.checked_at
        ? "Last checked "+relative(report.checked_at) : "Chaathans checks installed coding agents once a day."}</p>
        <button className="secondary" disabled={busy} onClick={()=>void load(true)}>Check now</button>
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
    <ArrowUpCircle aria-hidden="true"/>
    <span role="status">{names ? "Updates available for "+names : "Coding agent updates available"}</span>
    <button onClick={()=>{setShown(undefined);onOpen();}}>View updates</button>
    <IconButton icon={X} label="Dismiss agent updates" onClick={()=>setShown(undefined)}/>
  </div>;
}
