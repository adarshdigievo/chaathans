import { sendWithFiles } from "../src/chatFiles";
import type { Meta, StoryObj } from "@storybook/react-vite";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { WorkspaceSurfaces } from "../src/WorkspaceSurfaces";
import { EvidenceDraftContext } from "../src/EvidenceDraft";
import { App } from "../src/App";
import { AgentUpdateHost } from "../src/AgentUpdates";
import { Composer as ChatComposer, RunDetails, Transcript as ChatTranscript } from "../src/Chat";
import { Settings } from "../src/Settings";
import { ProjectDialog } from "../src/Workspace";
import { api, routeHash, type Route, type State } from "../src/types";
import { desktopFixture, fixtureChat, fixtureState } from "./fixtures";

const meta = { title: "Workspace", parameters: { layout: "fullscreen" } } satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;
const projectRoute: Route = { view: "project", project: "juniper" };

function useData() {
  const [data, setData] = useState<State>(fixtureState);
  const sync = () => setData(fixtureState());
  return { data, sync };
}

/** Open a production control once, after its asynchronous data has arrived. */
function useInitialControl(setup: ((root: HTMLElement) => boolean) | undefined) {
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = root.current;
    if (!setup || !node || setup(node)) return;
    const observer = new MutationObserver(() => { if (setup(node)) observer.disconnect(); });
    observer.observe(node.closest(".inspector-layout") ?? node, { subtree: true, childList: true, attributes: true, attributeFilter: ["inert", "aria-expanded", "aria-selected"] });
    return () => observer.disconnect();
  }, [setup]);
  return root;
}

function showDialog(root: HTMLElement, kind: "search" | "project") {
  if (root.querySelector('dialog[open], [role="dialog"]')) return true;
  const button = kind === "search"
    ? [...root.querySelectorAll<HTMLElement>(".side-row")].find(b => b.textContent?.startsWith("Search"))
    : root.querySelector<HTMLElement>('button[aria-label="Add project"]');
  if (!button) return false;
  button.click();
  return true;
}
const openSearch = (root: HTMLElement) => showDialog(root, "search");
const openProjects = (root: HTMLElement) => showDialog(root, "project");
const openDiff = (root: HTMLElement) => {
  const button = root.querySelector<HTMLButtonElement>('button[aria-label="Open project diff"]');
  if (!button) return false;
  button.click();
  return true;
};

function AppCanvas({ route, start }: { route: Route; start?: (root: HTMLElement) => boolean }) {
  const [ready, setReady] = useState(false);
  const root = useInitialControl(start);
  const hash = routeHash(route);
  useLayoutEffect(() => {
    const before = location.hash;
    history.replaceState(history.state, "", location.pathname + location.search + hash);
    setReady(true);
    return () => history.replaceState(history.state, "", location.pathname + location.search + before);
  }, [hash]);
  return <div ref={root} style={{ height: "min(780px, 100dvh)", minHeight: "min(520px, 100dvh)", width: "100%" }}>{ready && <App />}</div>;
}

function shell(route: Route, start?: (root: HTMLElement) => boolean): Story {
  return { render: () => <AppCanvas route={route} start={start} /> };
}

export const ProjectTabs = shell(projectRoute);
export const ProjectWatchStarter = shell({ view: "new", project: "juniper" });

function OpenProjectsCanvas() {
  const [ready,setReady]=useState(false);
  useLayoutEffect(()=>{
    const key="chaathans.openProjects.v1";
    const previous=sessionStorage.getItem(key);
    sessionStorage.setItem(key,JSON.stringify(["juniper","field-notes"].map(id=>({id,route:{view:"project",project:id}}))));
    setReady(true);
    return () => { if(previous===null) sessionStorage.removeItem(key); else sessionStorage.setItem(key,previous); };
  },[]);
  return ready ? <AppCanvas route={projectRoute}/> : null;
}
export const OpenProjectTabs: Story = { render: () => <OpenProjectsCanvas /> };
function openUsage(root: HTMLElement) {
  const nav = root.querySelector<HTMLElement>('aside[aria-label="Workspace navigation"]');
  if (!nav) return false;
  if (nav.inert) {
    const opener = root.querySelector<HTMLButtonElement>('button[aria-label="Show navigation"]');
    if (opener?.getAttribute("aria-expanded") === "false") opener.click();
    return false;
  }
  const trigger = nav.querySelector<HTMLButtonElement>('button[aria-label="Usage limits"]');
  if (!trigger) return false;
  if (trigger.getAttribute("aria-expanded") !== "true") trigger.click();
  return true;
}
export const Sidebar = shell({ view: "chat", id: "guide" }, openUsage);
export const Search = shell(projectRoute, openSearch);
export const Projects = shell(projectRoute, openProjects);
export const FilesAndDiff = shell({ view: "chat", id: "retry" }, openDiff);
export const Browser = shell({view:"chat", id:"retry"}, root => {
  if (root.querySelector('[role="toolbar"][aria-label="Browser navigation"]')) return true;
  const item = root.querySelector<HTMLButtonElement>('button[role="menuitem"][aria-label="Browser"]');
  if (item) { item.click(); return true; }
  const trigger = root.querySelector<HTMLButtonElement>('button[aria-label="Open a surface"]');
  if (trigger?.getAttribute("aria-expanded") === "false") trigger.click();
  return false;
});
export const Watches = shell({ view: "watches", allWatches: true });
export const Kanban = shell({ view: "board" });
export const Suggestions = shell({view:"suggestions"});
export const NeedsYou = shell({ view: "approvals" });
export const MorningDigest = shell({ view: "digest" });

function ComposeCanvas({ inFlight = false }: { inFlight?: boolean }) {
  const { data, sync } = useData();
  const [provider, setProvider] = useState("codex");
  const id = inFlight ? "coverage" : "ideas";
  const detail = fixtureChat(id);
  const running = data.runs.find(r => r.chat_id === id && ["running","waiting"].includes(r.status));
  const latest = detail.messages.at(-1);
  const [seed,setSeed] = useState<{key:number;text:string;appendTo:string} | null>(null);
  const append = (text:string) => setSeed(previous=>({key:(previous?.key || 0)+1,text,appendTo:id}));
  const root = useInitialControl(inFlight ? expandRun : undefined);
  const openingFocus = useRef<Element | null>(null);
  return (
    <EvidenceDraftContext.Provider value={(chatId,text)=>{ if(chatId===id) append(text); }}>
    <div ref={root} style={{ width: "100%", maxWidth: 850, margin: "0 auto", padding: "12px 0 32px" }}>
      <div style={{display:"flex",justifyContent:"end",padding:"0 12px"}}>
        <WorkspaceSurfaces project={data.projects.find(p=>p.id===detail.project_id)} chatId={id} chats={data.chats}
          runs={detail.runs} onDraft={append} refresh={async()=>sync()}/>
      </div>
      {inFlight && <div className="transcript" style={{ paddingBottom: 4 }}>
        {data.runs.filter(r => r.chat_id === id).map(r => <RunDetails key={r.id} run={r} data={data} changed={sync} />)}
      </div>}
      <ChatComposer openingFocus={openingFocus} scope={id} providers={data.providers} provider={provider} onProvider={setProvider}
        running={running} seed={seed} busy={false} projects={data.projects} projectId={detail.project_id} related={data.chats.filter(c => c.id !== id)}
        send={async (content, mode, context, files, selection) => {
          await sendWithFiles(id, files, content, (attachment_ids,body)=>api("/chats/" + id + "/messages", "POST", { content:body, mode, provider, ...selection, attachment_ids, context_chat_ids: context })); sync();
        }}
        cancel={async runId => { await api("/runs/" + runId + "/cancel", "POST", {}); sync(); }} />
      {latest && latest.id.includes("-local-") && <p role="status" className="meta" style={{ padding: "4px 24px" }}>{latest.content}</p>}
    </div>
    </EvidenceDraftContext.Provider>
  );
}
export const Composer: Story = { render: () => <ComposeCanvas /> };
export const QueueAndSteer: Story = { render: () => <ComposeCanvas inFlight /> };

function expandRun(root: HTMLElement) {
  const toggle = root.querySelector<HTMLButtonElement>(".run-toggle");
  if (!toggle) return false;
  if (toggle.getAttribute("aria-expanded") === "false") toggle.click();
  return true;
}
function exposeRunInspector(root: HTMLElement) {
  if (!expandRun(root)) return false;
  const inspect = root.querySelector<HTMLButtonElement>('button[aria-label="Inspect run"]');
  if (!inspect) return false;
  if (inspect.getAttribute("aria-expanded") === "false") inspect.click();
  return true;
}
function RunCanvas({ id }: { id: "verified" | "parallel" | "question" }) {
  const { data, sync } = useData();
  const ref = useInitialControl(id === "question" ? undefined : exposeRunInspector);
  const r = data.runs.find(run => run.id === id)!;
  return <div ref={ref} className="transcript"><RunDetails run={r} data={data} changed={sync} /></div>;
}
export const UserQuestion: Story = { render: () => <RunCanvas id="question" /> };
export const ParallelTools: Story = { render: () => <RunCanvas id="parallel" /> };
function openRecordedScreenshot(root: HTMLElement) {
  if (!exposeRunInspector(root)) return false;
  const frame = root.closest(".inspector-layout") ?? root;
  const browser = Array.from(frame.querySelectorAll<HTMLButtonElement>('[role="tab"]')).find(el => el.textContent === "Browser");
  if (!browser) return false;
  if (browser.getAttribute("aria-selected") !== "true") browser.click();
  return true;
}
export const Evidence = shell({view:"chat",id:"retry"}, openRecordedScreenshot);

function TranscriptCanvas() {
  const { data, sync } = useData();
  return <div className="chat-view" style={{ height: "min(740px, 100dvh)" }}>
    <ChatTranscript detail={fixtureChat("retry")} data={data} changed={sync} />
  </div>;
}
export const Transcript: Story = { render: () => <TranscriptCanvas /> };

function SettingsCanvas({ tab }: { tab: string }) {
  const { data, sync } = useData();
  const [destination, go] = useState<Route>();
  const [sourceChat, setSourceChat] = useState(false);
  const [mounted, setMounted] = useState(false);
  useLayoutEffect(() => {
    if (tab !== "Updates") { setMounted(true); return; }
    const original = window.chaathansDesktop;
    window.chaathansDesktop = desktopFixture();
    setMounted(true);
    return () => {
      if (original) window.chaathansDesktop = original;
      else delete window.chaathansDesktop;
    };
  }, [tab]);
  if (destination) return <AppCanvas route={destination} />;
  if (!mounted) return null;
  return <div className="page-scroll" style={{ maxHeight: "min(780px, 100dvh)", width: "100%" }}>
    <AgentUpdateHost>
      <Settings initial={tab} data={data} actions={{ go, sync, toast: sync }} onThemeChat={() => go({ view: "new" })} onSourceChat={()=>setSourceChat(true)} />
    </AgentUpdateHost>
    {sourceChat && <ProjectDialog sourceChat close={()=>setSourceChat(false)} done={(p, _projects, chat)=>go(chat ? {view:"chat",id:chat.id} : {view:"project",project:p.id})}/>}
  </div>;
}
function settings(tab: string): Story {
  return { render: () => <SettingsCanvas tab={tab} /> };
}
export const Memory = settings("Memory");
export const Extensions = settings("Extensions");
export const AgentSettings = settings("Agents");
export const Devices = settings("Devices");
export const Updates = settings("Updates");
