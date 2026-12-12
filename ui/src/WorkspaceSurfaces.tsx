import type { CaptureDestination } from "./Appshot";
import { Activity, Check, ChevronDown, FileDiff, Files, Globe, MessagesSquare, PanelRight, SquareTerminal } from "lucide-react";
import { useCallback, useEffect, useEffectEvent, useId, useImperativeHandle, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode, type Ref } from "react";
import { createPortal } from "react-dom";
import { AgentTerminalSurface } from "./AgentTerminalSurface";
import { BrowserPreview, useInspectorSource } from "./Inspector";
import { InspectorPosition, ProjectDiffSurface, ProjectFilesSurface, type ProjectInspectorPosition } from "./ProjectSurfaces";
import { InteractiveTerminal, ProjectShell, type TerminalPhase } from "./ProjectShell";
import { RunUsage, usageReport } from "./RunActivity";
import type { SideChatRequest } from "./SideChat";
import { ActivityMemory } from "./RunMemory";
import { activeRun, runStatusLabel, type AgentTerminalRequest, type BrowserRequest, type Project, type Run } from "./types";
import "./workspace-surfaces.css";

const surfaces = [
  { name: "Files", icon: Files, key: "F", projectOnly: true },
  { name: "Diff", icon: FileDiff, key: "D", projectOnly: true },
  { name: "Terminal", icon: SquareTerminal, key: "T", projectOnly: false },
  { name: "Activity", icon: Activity, key: "A", projectOnly: false },
  { name: "Browser", icon: Globe, key: "B", projectOnly: false },
  { name: "Side chat", icon: MessagesSquare, key: "S", projectOnly: false },
] as const;
type Surface = (typeof surfaces)[number]["name"];
type TerminalMode = "agent" | "shell" | "system";
type Choose = (surface: Surface, trigger: HTMLButtonElement) => void;

function SurfaceMenu({ project, current, choose, hasSideChat }: {
  project?: Project; current?: Surface; choose: Choose; hasSideChat: boolean;
}) {
  const [open, setOpen] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const id = useId();
  const label = "Open a surface";
  const available = surfaces.filter(s => s.name !== "Side chat" || hasSideChat);
  function items() {
    return Array.from(menu.current?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') || []);
  }
  useLayoutEffect(() => {
    if (open) {
      const enabled = items();
      (enabled.find(el => el.dataset.surface === current) || enabled[0])?.focus();
    }
  }, [open, current]);
  useEffect(() => {
    if (!open) return;
    const outside = (e: PointerEvent) => {
      if (!container.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  function select(name: Surface) {
    setOpen(false);
    if (trigger.current) choose(name, trigger.current);
  }
  function navigate(event: KeyboardEvent) {
    const choices = items();
    const index = choices.indexOf(document.activeElement as HTMLButtonElement);
    const step = { ArrowDown: (index + 1) % choices.length, ArrowUp: (index - 1 + choices.length) % choices.length,
      Home: 0, End: choices.length - 1 }[event.key];
    if (step != null) { event.preventDefault(); choices[step]?.focus(); return; }
    if (event.key === "Escape" || event.key === "Tab") {
      setOpen(false);
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); }
      trigger.current?.focus();
      return;
    }
    if (event.altKey || event.ctrlKey || event.metaKey || event.nativeEvent.isComposing) return;
    const match = available.find(s => s.key === event.key.toUpperCase() && (!s.projectOnly || project));
    if (match) { event.preventDefault(); select(match.name); }
  }
  return <div className="surface-menu-wrap" ref={container} onBlur={e => {
    if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget as Node)) setOpen(false);
  }}>
    <button className="surface-menu-trigger icon" ref={trigger} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined}
      aria-label={label} title={label} onClick={() => setOpen(v => !v)}
      onKeyDown={e => { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); setOpen(true); } }}>
      <ChevronDown aria-hidden="true" />
    </button>
    {open && <div ref={menu} id={id} className="surface-menu" role="menu" aria-label="Workspace surfaces" onKeyDown={navigate}>
      <div className="surface-menu-label" aria-hidden="true">Open a surface</div>
      {available.map(({ name, icon: Icon, key, projectOnly }) => <button key={name} role="menuitem" aria-label={name}
        data-surface={name} tabIndex={-1} disabled={projectOnly && !project}
        title={projectOnly && !project ? "Open a project to use " + name : undefined} onClick={() => select(name)}>
        <Icon aria-hidden="true" />{name}{current === name && <Check className="surface-check" aria-hidden="true" />}<kbd aria-hidden="true">{key}</kbd>
      </button>)}
      {!project && <p className="surface-menu-hint">Open a project to browse files and diffs.</p>}
    </div>}
  </div>;
}

/** The workspace occupies the same right pane as a proposal or a recorded run. */
export function WorkspaceSurfaces({ project, chatId, runs, chats, refresh, onDraft, newDraft, pageSurface, browserProfile, showBesideOverview, launchProjectShell, terminalNotice, sideChat, sideChatRequest }: {
  sideChat?: ReactNode;
  sideChatRequest?: SideChatRequest;
  launchProjectShell?: Ref<()=>void>;
  terminalNotice?: HTMLElement|null;
  project?: Project; browserProfile?: "private" | "saved"; pageSurface?: "Files" | "Diff"; showBesideOverview?: () => void;
  runs: Run[]; onDraft?: (text: string) => void;
} & CaptureDestination) {
  const scope = project?.name || (chatId ? "Chat" : "Workspace");
  const scoped = runs.filter(run => chatId ? run.chat_id === chatId : project ? run.project_id === project.id : true)
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
  const preferred = scoped.length ? "Activity" : pageSurface || (project ? "Files" : "Browser");
  const [chosen, setChosen] = useState<Surface>(preferred);
  const [terminalMode,setMode] = useState<TerminalMode>("agent");
  const [terminalRequest,setTerminalRequest] = useState<AgentTerminalRequest|null>(null);
  const [terminalPhase,setTerminalPhase] = useState<TerminalPhase>("idle");
  const lastTerminal = useRef("");
  // A running process owns this screen even when the inspector is closed.
  const [terminalScreen] = useState(()=>document.createElement("div"));
  const dockTerminal = useCallback((node:HTMLElement|null) => { if (node) node.appendChild(terminalScreen); },[terminalScreen]);
  const activeTerminal = terminalRequest?.chat_id === chatId ? terminalRequest : null;
  const [position] = useState<ProjectInspectorPosition>(()=>({}));
  const scopeKey = chatId || project?.id || "workspace";
  const lastChoice = useRef<{scope:string; surface:Surface} | null>(null);
  const systemLauncher = !!activeTerminal && terminalMode === "system" && lastChoice.current?.surface === "Terminal";
  const opener = useRef<HTMLElement | null>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const source = useInspectorSource(scope, true);
  const show = (name:Surface, trigger:HTMLButtonElement, explicit = true, keepFocus = false) => {
    const fromPanel = trigger.closest(".inspector-frame-body");
    if (!fromPanel || !opener.current?.isConnected) opener.current = fromPanel ? launcher.current : trigger;
    if (name === pageSurface) showBesideOverview?.();
    if (explicit) lastChoice.current = {scope:scopeKey, surface:name};
    setChosen(name);
    source.open(opener.current!, name, scope, !!fromPanel || keepFocus);
  };
  useLayoutEffect(() => {
    if (chosen === pageSurface) source.release();
  }, [chosen, pageSurface]);
  useLayoutEffect(() => {
    if (chosen === "Side chat" && (!sideChat || lastChoice.current?.scope !== scopeKey)) {
      source.release();
      setChosen(preferred);
    }
  }, [scopeKey, !!sideChat, chosen]);
  useImperativeHandle(launchProjectShell,()=>()=>{
    if (!project || !launcher.current) return;
    setMode("shell");
    show("Terminal",launcher.current);
  });
  useLayoutEffect(() => {
    if (sideChatRequest && sideChat && launcher.current) show("Side chat", launcher.current, true, true);
  }, [sideChatRequest, !!sideChat]);
  useEffect(() => {
    function openBrowser() {
      if (launcher.current) show("Browser", launcher.current);
    }
    window.addEventListener("chaathans:open-browser", openBrowser);
    return () => window.removeEventListener("chaathans:open-browser", openBrowser);
  });
  const [browserRequest,setBrowserRequest] = useState<BrowserRequest|null>(null);
  useLayoutEffect(() => {
    const desktop = window.chaathansDesktop;
    void desktop?.setBrowserChat?.(chatId || null).catch(() => {});
    return () => { void desktop?.setBrowserChat?.(null).catch(() => {}); };
  },[chatId]);
  useEffect(() => window.chaathansDesktop?.onBrowserRequest?.(request => {
    if (chatId !== request.chat_id || !launcher.current) return;
    setBrowserRequest(request);
    if (source.active && chosen === "Side chat") return;
    show("Browser", launcher.current, true, true);
  }));
  const receiveTerminal = useEffectEvent((request:AgentTerminalRequest) => {
    if (!launcher.current || request.chat_id !== chatId || request.id === lastTerminal.current) return;
    lastTerminal.current = request.id;
    setTerminalRequest(request);
    setMode("system");
    if (source.active && chosen === "Side chat") return;
    lastChoice.current = {scope:scopeKey, surface:"Terminal"};
    // Small windows show the inspector as a modal. Preserve an in-progress draft.
    if (matchMedia("(max-width: 879px)").matches && !source.active &&
        document.activeElement?.matches("input, textarea, [contenteditable=true]")) return;
    show("Terminal", launcher.current, true, true);
  });
  useLayoutEffect(() => {
    const desktop = window.chaathansDesktop;
    lastTerminal.current = "";
    setTerminalRequest(null);
    if (!desktop?.onTerminalRequest || !desktop.setTerminalChat) return;
    const unsubscribe = desktop.onTerminalRequest(receiveTerminal);
    void desktop.setTerminalChat(chatId || null).catch(() => {});
    return () => { unsubscribe(); void desktop.setTerminalChat?.(null).catch(() => {}); };
  },[chatId]);
  return <>
    {activeTerminal && createPortal(<InteractiveTerminal key={activeTerminal.id} request={activeTerminal} onPhase={setTerminalPhase}/>, terminalScreen)}
    {activeTerminal?.private_input && terminalPhase === "active" && terminalNotice &&
      !(source.active && chosen === "Terminal" && terminalMode === "system") && createPortal(
        <div role="status"><button type="button" className="secondary" onClick={()=>{
          if (launcher.current) {setMode("system"); show("Terminal",launcher.current);}
        }}><SquareTerminal size={15} aria-hidden="true"/>Enter credential in terminal</button></div>, terminalNotice)}
    <div className="surface-launcher" hidden={source.visible}>
      {sideChat && <button className="icon surface-primary surface-sidechat" type="button" aria-label="Open side chat"
        title="Open side chat" onClick={e => show("Side chat", e.currentTarget)}><MessagesSquare aria-hidden="true"/></button>}
      {project && <button className="icon surface-primary" aria-label="Open project diff"
        title={pageSurface === "Diff" ? "Open diff beside Overview" : "Open project diff"} onClick={e => show("Diff", e.currentTarget)}>
        <FileDiff aria-hidden="true" /></button>}
      <button ref={launcher} className="icon surface-primary" aria-label={systemLauncher ? "Open system terminal" : "Workspace inspector"} title={systemLauncher ? activeTerminal.label : "Open inspector"}
        onClick={e => show(lastChoice.current?.scope === scopeKey ? lastChoice.current.surface : preferred, e.currentTarget, false)}>
        {systemLauncher ? <SquareTerminal aria-hidden="true" /> : <PanelRight aria-hidden="true" />}</button>
      <SurfaceMenu project={project} current={source.active ? chosen : undefined} choose={show} hasSideChat={!!sideChat}/>
    </div>
    {source.header(<div className={chosen === "Side chat" && source.active ? "side-chat-switcher" : undefined}>
      <div role="group" aria-label="Workspace tools" className="inspector-surface-buttons">
      {surfaces.filter(s => (project || !s.projectOnly) && (s.name !== "Side chat" || sideChat)).map(({name, icon:Icon}) =>
        <button key={name} type="button" aria-label={name} title={name} aria-pressed={source.active && chosen === name}
          onClick={e => show(name, e.currentTarget)}><Icon aria-hidden="true" /></button>
      )}
      </div>
      {chosen === "Side chat" && source.active && <div className="side-chat-compact-tools">
        <SurfaceMenu project={project} current={chosen} choose={show} hasSideChat={!!sideChat}/>
      </div>}
    </div>)}
    {source.panel(<InspectorPosition.Provider value={position}>
      {chosen === "Side chat" && lastChoice.current?.scope === scopeKey && sideChat}
      <SurfaceContent close={source.close} terminalMode={terminalMode} setMode={setMode} dockTerminal={activeTerminal ? dockTerminal : undefined} showTerminal={button => show("Terminal",button)} browserRequest={browserRequest?.chat_id === chatId ? browserRequest : null} browserProfile={browserProfile} surface={chosen} project={project} chatId={chatId} runs={scoped} destination={{chatId,chats,refresh,newDraft,projectId:project?.id,
      afterAttach:()=>{if (matchMedia("(max-width: 879px)").matches) source.close();}}}
      onDraft={onDraft && (text => {
        // The composer receives focus when it applies the draft.
        if (matchMedia("(max-width: 879px)").matches) source.release();
        onDraft(text);
      })} /></InspectorPosition.Provider>)}
  </>;
}

function SurfaceContent({ surface, project, chatId, runs, destination, onDraft, browserProfile, browserRequest, showTerminal, terminalMode, setMode, dockTerminal, close }: { close:()=>void; terminalMode:TerminalMode;setMode:(mode:TerminalMode)=>void; dockTerminal?:(node:HTMLElement|null)=>void; showTerminal:(button:HTMLButtonElement)=>void; browserRequest?:BrowserRequest|null; browserProfile?: "private" | "saved"; surface: Surface; project?: Project; chatId?: string; runs: Run[]; destination:CaptureDestination; onDraft?: (text: string) => void }) {
  const [visited, setVisited] = useState<Set<Surface>>(() => new Set([surface]));
  useEffect(() => {
    setVisited(previous => previous.has(surface) ? previous : new Set([...previous, surface]));
  }, [surface]);
  const [openedShell, setOpenedShell] = useState(terminalMode==="shell");
  useEffect(()=>{if (terminalMode==="shell") setOpenedShell(true);},[terminalMode]);
  const [pickedRun, setRun] = useState("");
  const follow = runs.find(activeRun) || runs[0];
  const pinned = runs.find(r => r.id === pickedRun);
  const run = pinned || follow;
  const usage = surface === "Activity" && run ? usageReport(run) : null;
  const shell = surface === "Terminal" && terminalMode === "shell" && !!project;
  const system = surface === "Terminal" && terminalMode === "system" && !!dockTerminal;
  const history = surface === "Activity" || (surface === "Terminal" && !shell && !system);
  const sections = { Files: <ProjectFilesSurface project={project} />, Diff: <ProjectDiffSurface project={project} onDraft={onDraft} />,
    Browser: <BrowserPreview openProjectTerminal={project ? button => {
      setMode("shell"); showTerminal(button);
    } : undefined} key={chatId || project?.id} request={browserRequest} defaultProfile={browserProfile} destination={destination} /> };
  return <div className="surface-body" hidden={surface === "Side chat"}>
    {surface === "Terminal" && (project || dockTerminal) && <div className="surface-modes" role="group" aria-label="Terminal source">
      <button aria-pressed={history} onClick={() => setMode("agent")}>Agent commands</button>
      {dockTerminal && <button aria-pressed={system} onClick={() => setMode("system")}>System terminal</button>}
      {project && <button aria-pressed={shell} onClick={() => setMode("shell")}>Project shell</button>}
    </div>}
    {dockTerminal && <div className="inspector-content surface-shell" hidden={!system} ref={dockTerminal}/>}
    {history && <section className="inspector-content surface-history" aria-label={surface === "Activity" ? "Agent activity" : "Agent commands"}>
      {runs.length > 1 && <label className="field surface-run-picker">Run<select value={pinned?.id || ""} onChange={e => setRun(e.target.value)}>
        <option value="">Follow {follow && activeRun(follow) ? "active" : "latest"} run</option>
        {runs.map(r => <option key={r.id} value={r.id}>{r.title || r.id} · {runStatusLabel(r.status)}</option>)}
      </select></label>}
      {run ? <>
        <div className="surface-run-title">{run.title || "Agent run"} <small>{runStatusLabel(run.status)}</small></div>
        {usage && <RunUsage report={usage}/>}
        {surface === "Activity" && run.summary && <p className="surface-run-summary">{run.summary}</p>}
        {surface === "Activity" && <ActivityMemory key={"memory-"+run.id} run={run} close={close}/>}
        <AgentTerminalSurface key={run.id} run={run} mode={surface === "Activity" ? "activity" : "terminal"} />
      </> : <p className="empty-line">{chatId ? "This chat has no runs yet." : project ? "This project has no runs yet." : "This workspace has no runs yet."}</p>}
    </section>}
    {openedShell && project && <section className="inspector-content surface-shell" aria-label="Project shell" hidden={!shell}>
      <ProjectShell project={project} />
    </section>}
    {Object.entries(sections).map(([name, content]) => (surface === name || visited.has(name as Surface) || (name === "Browser" && browserRequest)) &&
      <section key={name} aria-label={name} className="inspector-content" hidden={surface !== name}>{content}</section>)}
  </div>;
}
