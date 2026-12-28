import { BackgroundRunLimits, MAX_BACKGROUND_RUNS } from "./BackgroundRunLimits";
import { DestinationField, projectChoices } from "./DestinationField";
import { ArrowLeft, ArrowRight, Check, ChevronRight, FolderOpen, History, Layers, Telescope } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { AgentMark } from "./AgentMark";
import { AgentSignIn } from "./AgentSignIn";
import { CommandStep } from "./CommandStep";
import { ChoiceField } from "./Chat";
import { NativeChatImportPanel } from "./NativeChatImport";
import { HostFolderChooser } from "./ProjectPicker";
import { roleWatchDescription, roleWatchReview } from "./RoleWatchHelp";
import { api, asText, type Initiative, type Preferences, type Project, type Provider, type State } from "./types";
import { useProviderOptions } from "./useProviderOptions";
import "./onboarding.css";

const steps = [
  {id:"agents", label:"Agent", icon:Layers},
  {id:"initiative", label:"Background work", icon:Telescope},
  {id:"history", label:"Chat history", icon:History},
] as const;
type Step = typeof steps[number]["id"];
const levels: {value:Initiative; name:string; detail:string}[] = [
  {value:"no", name:"Off", detail:"Start each check yourself."},
  {value:"medium", name:"Medium", detail:"Run your scheduled watches and suggest follow-ups from recent chats."},
  {value:"high", name:"High", detail:"Also suggest follow-ups from imported project chats, check relevant releases and let eligible projects try local experiments. You can opt individual projects in or out."},
];

function SetupModel({agent, pref, busy, save}: {agent:Provider; pref:Preferences; busy:boolean; save:(value:Partial<Preferences>)=>Promise<void>}) {
  const options = useProviderOptions(agent, pref.model || "");
  return <div className="setup-model">
    <label className="field setup-select">Model<ChoiceField label="Model" choices={options.models} value={pref.model || ""}
      placeholder="Agent default" disabled={busy} onCommit={model=>void save({provider:agent.id,model:model || null,effort:null})}/></label>
    {(options.efforts.length > 0 || pref.effort) && <label className="field setup-select">Reasoning effort<ChoiceField label="Reasoning effort"
      choices={options.efforts} value={pref.effort || ""} placeholder="Agent default" disabled={busy}
      onCommit={effort=>void save({provider:agent.id,effort:effort || null})}/></label>}
    {!options.models.length && <small role="status">{options.loading ? "Loading models…" : "This agent manages its model selection."}</small>}
  </div>;
}

export function Onboarding({data, refresh, leave, openChat}: {
  data: State; refresh: () => Promise<void>; leave: () => void; openChat: (id: string) => void;
}) {
  const pref = data.preferences;
  const [step, setStep] = useState<Step>(() => steps.find(item => item.id === pref.onboarding_step)?.id || "agents");
  const [appearance, setAppearance] = useState(pref.onboarding_step === "appearance");
  const [modelOpen, setModelOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [importing, setImporting] = useState(false);
  const [pendingInitiative, setPendingInitiative] = useState<Initiative | null>(null);
  const [newFolder, setNewFolder] = useState(false);
  const [path, setPath] = useState("");
  const [newRole, setNewRole] = useState<string | null>(null);
  const [browsing, setBrowsing] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const folderButton = useRef<HTMLButtonElement>(null);
  const mounted = useRef(false);
  const inFlight = useRef(false);
  const agents = data.providers.filter(p => !p.project_id);
  const ready = agents.find(p => !p.custom && (p.subscription_available ?? p.available));
  const chosen = agents.find(p => p.id === pref.provider) || (!pref.provider ? ready : undefined);
  const project = data.projects.find(row => row.id === pref.onboarding_project_id);
  const displayedRole = newFolder ? (newRole ?? "Contributor") : project?.role;
  const index = steps.findIndex(item => item.id === step);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useLayoutEffect(() => {
    heading.current?.focus({preventScroll:true});
    heading.current?.closest(".page-scroll")?.scrollTo(0, 0);
  }, [step]);

  async function perform(action: () => Promise<void>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    try { await action(); } catch (cause) {
      if (mounted.current) setError(asText(cause));
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  const save = (values: Partial<Preferences>) => perform(async () => {
    await api("/preferences", "PATCH", values);
    await refresh();
  });
  function chooseInitiative(level: Initiative) {
    setPendingInitiative(level);
    void perform(async () => {
      try {
        await api("/preferences", "PATCH", {initiative:level});
        await refresh();
      } finally {
        if (mounted.current) setPendingInitiative(null);
      }
    });
  }
  const goStep = (next: Step) => perform(async () => {
    await api("/preferences", "PATCH", {onboarding_step:next});
    await refresh();
    if (mounted.current) setStep(next);
  });
  const finish = (complete: boolean) => perform(async () => {
    await api("/preferences", "PATCH", {onboarding_dismissed:true, ...(complete ? {onboarding_step:"done"} : {})});
    if (mounted.current) leave();
    await refresh();
  });
  function returnFolder(selected?: string) {
    setBrowsing(false);
    if (selected) {setPath(selected);setError("");}
    requestAnimationFrame(() => folderButton.current?.focus());
  }
  function browseFolder() {
    const picker = window.chaathansDesktop?.pickFolder;
    if (picker) void picker().then(selected => returnFolder(selected || undefined)).catch(cause => setError(asText(cause)));
    else setBrowsing(true);
  }
  function chooseProject(id: string) {
    if (id === "new-folder") { setNewRole(null); setNewFolder(true); return; }
    setNewFolder(false);
    void save({onboarding_project_id:id || null});
  }
  function openAndContinue() {
    void perform(async () => {
      // Opening a folder is idempotent if the request is retried after a disconnect.
      const result = await api<{projects: Project[]; errors: {detail:string}[]}>("/projects/open-folders", "POST", {paths:[path.trim()],...(newRole && {role:newRole})});
      const opened = result.projects[0];
      if (!opened) throw Error(result.errors[0]?.detail || "Choose an existing project folder.");
      if (newRole && opened.role !== newRole) await api("/projects/" + encodeURIComponent(opened.id), "PATCH", {role:newRole});
      await api("/preferences", "PATCH", {onboarding_project_id:opened.id, onboarding_step:"history"});
      await refresh();
      if (mounted.current) { setNewFolder(false); setPath(""); setStep("history"); }
    });
  }

  return <section className="page setup-page" aria-label="Workspace setup">
    <header className="setup-head"><h1>Set up Chaathans</h1>
      <button type="button" className="setup-later" disabled={busy} onClick={() => void finish(false)}>Finish later</button>
    </header>
    <nav className="setup-steps" aria-label="Setup steps">{steps.map(({id,label,icon:Icon}) =>
      <button key={id} type="button" aria-current={step === id ? "step" : undefined} disabled={busy}
        onClick={() => { if (step !== id) void goStep(id); }}><Icon aria-hidden="true"/>{label}</button>)}</nav>
    <h2 className="setup-step-heading" ref={heading} tabIndex={-1}>
      {step === "agents" ? "Choose your coding agent" : step === "initiative" ? "How much should the agent do on its own?" : "Bring in previous chats"}
    </h2>
    {step === "agents" && <>
      <p className="setup-intro">Use an agent you already sign in to on this computer. You can switch agents in any chat.</p>
      <label className="field setup-select">Default agent<select value={pref.provider || ""} disabled={busy}
        onChange={e => void save({provider:e.target.value || null, model:null, effort:null})}>
        <option value="">Automatic · first available agent</option>
        {pref.provider && !agents.some(agent => agent.id === pref.provider) && <option value={pref.provider}>{pref.provider} · unavailable</option>}
        {agents.map(agent => <option key={agent.id} value={agent.id}>{agent.name || agent.id}{agent.available ? "" : " · setup needed"}</option>)}
      </select></label>
      {data.providers_pending && !chosen ? <p className="setup-provider-ready" role="status">Checking installed agents…</p> : chosen?.auth_recovery || (chosen?.status === "signed_out" && chosen.signin_action) ? <AgentSignIn provider={chosen} refresh={refresh}/> : chosen?.available ? <div className="setup-provider-ready"><AgentMark id={chosen.id} name={chosen.name || chosen.id}/>
        <span>{chosen.name || chosen.id} is available on this host.</span></div> :
        chosen?.setup_action ? <CommandStep title={"Set up "+(chosen.name || chosen.id)} action={chosen.setup_action} onSuccess={refresh}>
          <button type="button" disabled={busy} onClick={() => void perform(refresh)}>Check again</button>
        </CommandStep> : <div className="setup-provider-ready"><span>{chosen ? (chosen.detail || chosen.reason || "Set up this agent in Settings → Agents.") as string
          : "Set up Claude Code, Codex, or Copilot on this host. You can also continue setup now."}</span>
          <button type="button" disabled={busy} onClick={() => void perform(refresh)}>Check again</button></div>}
      {chosen?.available && !chosen.auth_recovery && <details className="setup-options" open={modelOpen} onToggle={e=>setModelOpen(e.currentTarget.open)}>
        <summary><ChevronRight className="disclosure-mark"/>Model and reasoning</summary>
        {modelOpen && <SetupModel agent={chosen} pref={pref} busy={busy} save={save}/>}
      </details>}
      <details className="setup-appearance" open={appearance} onToggle={e=>setAppearance(e.currentTarget.open)}>
        <summary><ChevronRight className="disclosure-mark"/>Color mode</summary>
        <select aria-label="Color mode" value={pref.theme} disabled={busy} onChange={e=>void save({theme:e.target.value as Preferences["theme"]})}>
          <option value="system">Match system</option><option value="light">Light</option><option value="dark">Dark</option>
          {pref.custom_theme && <option value="custom">{pref.custom_theme.name}</option>}
        </select>
      </details>
    </>}
    {step === "initiative" && <>
      <fieldset className="setup-levels" disabled={busy}><legend>Workspace initiative</legend>
        {levels.map(level => <label key={level.value}><input type="radio" name="initiative" value={level.value}
          checked={(pendingInitiative ?? pref.initiative) === level.value} onChange={() => chooseInitiative(level.value)}/>
          <span><strong>{level.name}</strong><small>{level.detail}</small></span></label>)}
      </fieldset>
      {(pendingInitiative ?? pref.initiative) === "high" &&
        <details className="setup-limits">
          <summary><ChevronRight className="disclosure-mark" aria-hidden="true"/>
            <span>{pref.background_concurrency ?? MAX_BACKGROUND_RUNS} at once · {pref.background_daily_limit ? pref.background_daily_limit + " per day" : "No daily limit"}{pref.unlimited_concurrent_experiments && " · Unlimited concurrent experiments"}</span>
            <span className="setup-limit-link">Change limits</span>
          </summary>
          <BackgroundRunLimits concurrency={pref.background_concurrency ?? MAX_BACKGROUND_RUNS} daily={pref.background_daily_limit ?? 0}
            unlimitedExperiments={pref.unlimited_concurrent_experiments}
            busy={busy} save={(values, saved) => perform(async () => {
              await api("/preferences","PATCH",values);
              await refresh();
              saved?.();
            })}/>
        </details>}
      <DestinationField label="Project" className="setup-select" disabled={busy} value={newFolder ? "new-folder" : project?.id || ""}
        change={chooseProject} groups={[{choices:[{id:"",name:"Choose later"},{id:"new-folder",name:"Open a local folder…"}]},
          {label:"Projects",choices:projectChoices(data.projects)}]}/>
      {newFolder && <div className="setup-folder">
        <label className="field">Folder path<input value={path} onChange={e=>{setPath(e.target.value);setError("");}} placeholder="/path/to/project"/></label>
        <button type="button" className="secondary" ref={folderButton} onClick={browseFolder}><FolderOpen/>Browse folders</button>
      </div>}
      {browsing && <HostFolderChooser initial={path} choose={returnFolder} cancel={()=>returnFolder()}/>}
      {!newFolder && !project && <p className="setup-role-description">On GitHub projects, Contributor watches for reviews on your own pull requests. Maintainer also watches for new issues and incoming pull requests. Each starts a project chat.</p>}
      {(newFolder || project) && <>
        <label className="field setup-select">Project role<select aria-label="Project role" value={displayedRole} disabled={busy}
          onChange={e => {
            const role = e.target.value;
            if (newFolder) setNewRole(role);
            else if (project) void perform(async () => { await api("/projects/"+encodeURIComponent(project.id), "PATCH", {role}); await refresh(); });
          }}>
          <option>Contributor</option><option>Maintainer</option>
          {!newFolder && project && !["Contributor","Maintainer"].includes(project.role) && <option>{project.role}</option>}
        </select></label>
        <p className="setup-role-description">{roleWatchDescription(displayedRole)}</p>
      </>}
      <p className="setup-role-description">GitHub watches use your signed-in GitHub CLI account. {roleWatchReview}</p>
    </>}
    {step === "history" && <>
      <p className="setup-intro">Choose chats to import from your coding agents, or finish setup now. Chats with a folder go under that project. The rest go under One-off chats.</p>
      {importing ? <NativeChatImportPanel providers={data.providers} projects={data.projects} preferredProvider={pref.provider} changed={refresh} openChat={openChat}/>
        : <button type="button" className="secondary" onClick={()=>setImporting(true)}><History/>Browse local chats</button>}
    </>}
    {error && <p role="alert" className="inline-error">{error}</p>}
    <footer className="setup-footer">
      {index > 0 && <button className="secondary" type="button" disabled={busy} onClick={() => void goStep(steps[index-1].id)}>
        <ArrowLeft aria-hidden="true"/>Back</button>}
      {step === "history" ? <button className="primary" type="button" disabled={busy} onClick={() => void finish(true)}>Finish setup<Check/></button>
        : step === "initiative" && newFolder ? <button className="primary" type="button" disabled={busy || !path.trim()} onClick={openAndContinue}>Open project and continue<ArrowRight/></button>
        : <button className="primary" type="button" disabled={busy} onClick={()=>void goStep(steps[index+1].id)}>Continue<ArrowRight/></button>}
    </footer>
  </section>;
}
