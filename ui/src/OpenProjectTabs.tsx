import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { MessageSquare, PanelTopClose, Pin, X } from "lucide-react";
import { ItemContextRow, SidebarPinMenu, type PinItem, type PinMenuTarget } from "./SidebarPins";
import { folderQualifiers } from "./projectTree";
import { api, asText, type Chat, type Project, type Route, type State } from "./types";

const storage = "chaathans.openTabs.v2";
const oneOffTab = {kind:"one-off", id:"general", name:"One-off chats", top_pinned:false} as const;
type TabItem = PinItem | typeof oneOffTab;
type Kind = TabItem["kind"];
interface Entry { kind: Kind; id: string; route: Route }
const tabId = (kind:Kind, id:string) => "open-" + kind + "-" + id;
function readTabs(): Entry[] {
  try {
    const previous = JSON.parse(sessionStorage.getItem(storage) ?? sessionStorage.getItem("chaathans.openProjects.v1") ?? "[]");
    if (!Array.isArray(previous)) return [];
    return previous.flatMap(e => e && typeof e.id === "string" && e.route && typeof e.route.view === "string" &&
      (e.kind === "project" || e.kind === "chat" || e.kind === undefined || (e.kind === oneOffTab.kind && e.id === oneOffTab.id))
      ? [{id:e.id, kind:e.kind ?? "project", route:e.route}] : []);
  } catch { return []; }
}
function destination(entry: Entry, data: State, chatTabs: Set<string>): Route {
  if (entry.kind === "chat") return {view:"chat",id:entry.id};
  const route = entry.route;
  const projectId = entry.kind === "one-off" ? null : entry.id;
  if (route.view === "chat" && !chatTabs.has(route.id || "") && data.chats.some(c => c.id === route.id && !c.archived && c.project_id === projectId)) {
    return {view:"chat", id:route.id};
  }
  if (entry.kind === "one-off") return {view:"new"};
  if (["project","new","files","changes","watches","activity","approvals","board","extension"].includes(route.view) &&
      route.project === entry.id && (!route.id || data.extensions.some(x => x.id === route.id && x.enabled))) return route;
  return {view:"project", project:entry.id};
}

export function OpenProjectTabs({data, project, chat, route, go, refresh, notify, hideTabs, onSelect}: {
  data: State; project?: Project; chat?: Chat; route: Route; go: (route: Route) => void; refresh:()=>Promise<void>; notify:(message:string)=>void;
  hideTabs:()=>void; onSelect:(id:string | undefined)=>void;
}) {
  const [saved, setSaved] = useState<Entry[]>(readTabs);
  const [menu, setMenu] = useState<PinMenuTarget<TabItem> | null>(null);
  const tablist = useRef<HTMLDivElement>(null);
  const qualifiers = useMemo(() => folderQualifiers(data.projects), [data.projects]);
  const items = useMemo(() => {
    const map = new Map<string, TabItem>([[tabId(oneOffTab.kind,oneOffTab.id),oneOffTab]]);
    for (const p of data.projects) {
      const suffix = qualifiers.get(p.id);
      const name = suffix ? p.name + " · " + suffix : p.name;
      map.set(tabId("project",p.id),{kind:"project",id:p.id,name,top_pinned:p.top_pinned,sidebar_pinned:p.sidebar_pinned});
    }
    for (const c of data.chats) if (!c.archived) map.set(tabId("chat",c.id),{kind:"chat",id:c.id,name:c.title,top_pinned:c.top_pinned,sidebar_pinned:c.sidebar_pinned});
    return map;
  },[data.projects,data.chats,qualifiers]);
  const separateChat = chat && !chat.archived && (chat.top_pinned || saved.some(e=>e.kind==="chat" && e.id===chat.id));
  const oneOffView = (route.view === "new" && !route.project) || (chat && !chat.project_id && !chat.archived);
  const stripInUse = saved.some(e=>items.has(tabId(e.kind,e.id))) || [...items.values()].some(item=>item.top_pinned);
  const current = separateChat ? items.get(tabId("chat",chat.id)) : project ? items.get(tabId("project",project.id))
    : oneOffView && stripInUse ? oneOffTab : undefined;
  const selectedId = current && tabId(current.kind,current.id);
  useLayoutEffect(()=>onSelect(selectedId),[selectedId,onSelect]);

  useLayoutEffect(() => {
    setSaved(previous => {
      const next = new Map<string, Entry>();
      for (const entry of previous) {
        const key = tabId(entry.kind,entry.id);
        if (items.has(key)) next.set(key,entry);
      }
      for (const [key,item] of items) if (item.top_pinned && !next.has(key)) {
        const route:Route = item.kind === "project" ? {view:"project",project:item.id} : {view:"chat",id:item.id};
        next.set(key,{id:item.id,kind:item.kind,route});
      }
      if (current && selectedId) next.set(selectedId,{id:current.id,kind:current.kind,route});
      const entries = [...next.values()];
      return JSON.stringify(previous) === JSON.stringify(entries) ? previous : entries;
    });
  },[items,selectedId,route]);
  useLayoutEffect(() => {
    try { sessionStorage.setItem(storage, JSON.stringify(saved)); } catch {}
    tablist.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({block:"nearest",inline:"nearest"});
  },[saved,selectedId]);

  const tabs = saved.flatMap(entry => {
    const key = tabId(entry.kind,entry.id);
    const item = items.get(key);
    return item ? [{entry,key,item}] : [];
  }).sort((a,b)=>Number(!!b.item.top_pinned)-Number(!!a.item.top_pinned));
  const chatTabs = new Set(tabs.filter(t=>t.entry.kind==="chat").map(t=>t.entry.id));
  const menuTab = menu && tabs.find(t=>t.key===tabId(menu.item.kind,menu.item.id));
  const pinnableItem = menuTab && menuTab.item.kind !== "one-off" ? menuTab.item : undefined;
  const menuIndex = menuTab ? tabs.indexOf(menuTab) : -1;
  function focus(key?:string) {
    requestAnimationFrame(() => {
      // A second keyboard or pointer action can open another menu in this frame.
      if (document.activeElement?.closest('[role="menu"]')) return;
      if (key) document.getElementById(key)?.focus({preventScroll:true});
      else document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message"]')?.focus();
    });
  }
  function closeTabs(candidates: typeof tabs, anchor?: typeof tabs[number]) {
    const closing = new Set(candidates.filter(t=>!t.item.top_pinned).map(t=>t.key));
    setMenu(null);
    if (!closing.size) return;
    const index = tabs.findIndex(t=>t.key===selectedId);
    const next = anchor || tabs.slice(index+1).find(t=>!closing.has(t.key)) || tabs.slice(0,index).reverse().find(t=>!closing.has(t.key));
    setSaved(previous=>previous.filter(e=>!closing.has(tabId(e.kind,e.id))));
    if (selectedId && closing.has(selectedId)) go(next ? destination(next.entry,data,chatTabs) : {view:"new"});
    focus(anchor?.key || (selectedId && !closing.has(selectedId) ? selectedId : next?.key));
  }
  async function pin(item:PinItem,field:"sidebar_pinned"|"top_pinned") {
    setMenu(null);
    document.getElementById(tabId(item.kind,item.id))?.focus({preventScroll:true});
    try {
      await api("/"+(item.kind==="project" ? "projects" : "chats")+"/"+encodeURIComponent(item.id),"PATCH",{[field]:!item[field]});
      await refresh();
    } catch (e) { notify(asText(e)); }
  }
  if (!tabs.length) return null;
  const left = tabs.slice(0,menuIndex);
  const right = tabs.slice(menuIndex+1);
  const others = tabs.filter(t=>t!==menuTab);
  const canClose = (items:typeof tabs)=>items.some(t=>!t.item.top_pinned);
  return <>
    <div className="open-projects" ref={tablist} style={{gridTemplateColumns:"repeat(" + tabs.length + ",max-content)"}}>
      <div className="open-project-tablist" role="tablist" aria-label="Open tabs" aria-orientation="horizontal">
      {tabs.map((tab,index) => {
        const {key,item,entry} = tab;
        const selected = key === selectedId;
        const tabbable = selected || (!selectedId && index===0) ? 0 : -1;
        return <ItemContextRow role="presentation" className="open-project" key={key} data-selected={selected} data-pinned={item.top_pinned || undefined}
          item={item} open={target=>setMenu({...target,trigger:document.getElementById(key) || target.trigger})}>
          <button id={key} role="tab" aria-selected={selected} aria-label={item.name} aria-keyshortcuts="Shift+F10"
            aria-controls={selected ? "project-workspace-content" : undefined} tabIndex={tabbable}
            title={item.name} onClick={() => { if (!selected) go(destination(entry,data,chatTabs)); }}
            onKeyDown={e=>{
              if (e.altKey || e.metaKey || e.ctrlKey || e.nativeEvent.isComposing) return;
              if (e.key==="Delete") { e.preventDefault(); closeTabs([tab]); return; }
              const target = {ArrowLeft:(index+tabs.length-1)%tabs.length, ArrowRight:(index+1)%tabs.length, Home:0, End:tabs.length-1}[e.key];
              if (target===undefined) return;
              e.preventDefault(); go(destination(tabs[target].entry,data,chatTabs)); focus(tabs[target].key);
            }}>
            {item.top_pinned ? <Pin aria-hidden="true"/> : item.kind!=="project" && <MessageSquare aria-hidden="true"/>}<span>{item.name}</span>
          </button>
        </ItemContextRow>;
      })}
      </div>
      {tabs.map((tab,index) => !tab.item.top_pinned && <button type="button" key={tab.key} className="close-project-tab"
        style={{gridColumn:index + 1}} aria-label={"Close tab for "+tab.item.name} title="Close tab"
        tabIndex={tab.key === selectedId || (!selectedId && index === 0) ? 0 : -1}
        onClick={()=>closeTabs([tab])}><X aria-hidden="true"/></button>)}
    </div>
    {menu && menuTab && <SidebarPinMenu target={menu} close={()=>setMenu(null)} choose={pinnableItem ? field=>void pin(pinnableItem,field) : undefined}>
      {pinnableItem && <hr/>}
      <button role="menuitem" disabled={!!menuTab.item.top_pinned} onClick={()=>closeTabs([menuTab])}>Close tab</button>
      <button role="menuitem" disabled={!canClose(others)} onClick={()=>closeTabs(others,menuTab)}>Close other tabs</button>
      <button role="menuitem" disabled={!canClose(left)} onClick={()=>closeTabs(left,menuTab)}>Close tabs to the left</button>
      <button role="menuitem" disabled={!canClose(right)} onClick={()=>closeTabs(right,menuTab)}>Close tabs to the right</button>
      <hr/>
      <button role="menuitem" onClick={()=>{setMenu(null);hideTabs();}}><PanelTopClose aria-hidden="true"/>Hide tab bar</button>
    </SidebarPinMenu>}
  </>;
}
