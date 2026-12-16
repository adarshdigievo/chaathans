import { Search } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { appshotControls } from "./ComputerBrowserSettings";
import type { UpdateState } from "./types";

export function hasUpdateFeed(state:UpdateState) {
  return state.status !== "local" && state.status !== "managed";
}

// Search labels and synonyms without mounting every settings pane (some poll the host).
const topics: Record<string, [string,string?][]> = {
  Appearance: [["Color mode","light dark system"],["Show top tabs","navigation"],["Next prompt suggestions","composer"],
    ["Fonts","type size chat interface code terminal"],["Custom theme","palette"],["Customize the app source"]],
  Agents: [["Default agent","provider"],["Preferred model"],["Reasoning effort"],["Independent reviewers","automatic review"],
    ["Local coding clients","sign in login codex claude copilot registry"],["Isolated PR workspace","sandbox"],
    ["CLI updates"],["Chat history","import"],["Registered ACP adapters","executable"]],
  Workspace: [["Workspace setup","onboarding"],["Workspace initiative","automation"],["Local experiments","eligibility"],
    ["Background run limits","concurrency daily cap per day unlimited"],["Use allowance before reset","quota usage"],
    ["Suggest follow-up work","suggestions"],["Research provider releases"],["Cross-project suggestions"],
    ["Desktop notifications","alerts banners"],["Notification sounds","chime"],["Availability","quiet hours sleep"],
    ["Keep awake during my tasks"],["Evening reminder"],["Morning digest"],["Project file edits","review native permissions"],
    ["Agent personality","instructions behavior"],["Preferred editor","ide"],["Pin Open in IDE to the toolbar"]],
  Memory: [["Learn from feedback","automatic learning"],["Markdown files","import export backup"],["Saved rules","forget undo"]],
  Extensions: [["Import file or folder"],["Import from another agent"],["GitHub Watcher"],["SerpApi search","api key"],
    ["Skills"],["MCP servers","tools connections"],["Plugins"],["Sidebar views","kanban board"]],
  "Computer & browser": [["Appshot","screenshot capture"],["Show image previews in chat"],["Global shortcut","hotkey"],
    ["Screen Recording","permission"],["Read visible text","ocr"],["Workspace browser"],["Tab sharing extension"],
    ["Import a shared tab"],["Computer use","desktop automation"],["Browser use","playwright"]],
  Devices: [["Pair a device","phone remote pairing"],["Paired devices","revoke access"]],
  Experimental: [["Dynamic chat UI","interactive diagrams visuals"]],
  Updates: [["Check automatically","download version upgrade installer"]],
  About: [["Chaathans","version credits github"],["Open-source licenses","dependencies"]],
};

function revealSetting(section: string, title: string) {
  const pane = document.querySelector<HTMLElement>(".settings-main");
  const heading = pane?.querySelector("h2");
  if (!pane || !heading || heading.textContent !== section) return;
  const labels = Array.from(pane.querySelectorAll<HTMLElement>("strong,h3,h4,legend,label,summary,button,[aria-label]"));
  const name = (el: HTMLElement) => (el.getAttribute("aria-label") || el.textContent || "").trim();
  const label = labels.find(el => name(el) === title) || labels.find(el => name(el).startsWith(title));
  const row = label?.closest<HTMLElement>(".settings-row,details,fieldset,.background-run-limits,header") || label || heading;
  const target = row.matches("button, input, select, textarea") ? row :
    row.querySelector<HTMLElement>("summary, input:enabled, select:enabled, textarea:enabled, button:enabled:not(.setting-info)") || row;
  if (target.tabIndex < 0) target.tabIndex = -1;
  target.focus({preventScroll:true});
  row.scrollIntoView({block:"center"});
}

export function SettingsSearch({select, hostUpdates}: {select:(section:string)=>void; hostUpdates:boolean}) {
  const [query,setQuery] = useState("");
  const [index,setIndex] = useState(0);
  const [open,setOpen] = useState(false);
  const list = useId();
  const terms = query.trim().toLowerCase().split(/\s+/);
  const bridge = window.chaathansDesktop;
  const controls = appshotControls();
  const [desktopUpdates,setDesktopUpdates] = useState(false);
  const visible = open && !!query.trim();
  const needsFeed = visible && terms.every(term => topics.Updates.some(row => ("updates " + row.join(" ").toLowerCase()).includes(term)));
  useEffect(() => {
    if (!needsFeed || !bridge?.getUpdateState) return;
    let active = true;
    void bridge.getUpdateState().then(state => {
      if (active) setDesktopUpdates(hasUpdateFeed(state));
    }).catch(() => { if (active) setDesktopUpdates(false); });
    return () => { active = false; };
  }, [bridge,needsFeed]);
  const matches = Object.entries(topics).flatMap(([section,entries]) =>
    entries.filter(([title,aliases]) => {
      if (!bridge && (title === "Desktop notifications" || title === "Notification sounds")) return false;
      if (title === "Screen Recording" && !controls.screenRecording) return false;
      if (title === "Read visible text" && !controls.visibleText) return false;
      if (title === "Global shortcut" && !controls.shortcut) return false;
      if (title === "Check automatically" && !(bridge ? desktopUpdates : hostUpdates)) return false;
      const text = [section,title,aliases].join(" ").toLowerCase();
      return terms.every(term => text.includes(term));
    }).map(([title])=>({section,title})));
  function choose(i:number) {
    const result = matches[i];
    if (!result) return;
    setOpen(false);
    setQuery("");
    setIndex(0);
    select(result.section);
    requestAnimationFrame(()=>revealSetting(result.section,result.title));
  }
  return <div className="settings-search" onBlur={e=>{
    if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
  }}>
    <Search size={15} aria-hidden="true"/>
    <input type="search" role="combobox" aria-label="Find a setting" placeholder="Find a setting"
      aria-autocomplete="list" aria-expanded={visible} aria-controls={visible ? list : undefined}
      aria-activedescendant={visible && matches[index] ? list+"-"+index : undefined}
      value={query} onFocus={()=>setOpen(true)}
      onChange={e=>{setOpen(true); setQuery(e.target.value); setIndex(0);}}
      onKeyDown={e=>{
        if (e.nativeEvent.isComposing) return;
        if (e.key === "Escape" && query) {
          e.stopPropagation(); e.preventDefault(); setOpen(false); setQuery(""); setIndex(0);
        }
        if (!visible || !matches.length) return;
        if (e.key === "Enter") { e.preventDefault(); choose(index); }
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          const next = (index+(e.key==="ArrowDown" ? 1 : -1)+matches.length)%matches.length;
          setIndex(next);
          document.getElementById(list+"-"+next)?.scrollIntoView({block:"nearest"});
        }
      }}/>
    {visible && <div className="settings-hits" id={list} role="listbox" aria-label="Matching settings">
      {matches.map(({section,title},i) =>
        <button role="option" type="button" tabIndex={-1} aria-selected={index===i} key={section+title}
          id={list+"-"+i} onMouseDown={e=>e.preventDefault()} onClick={()=>choose(i)}>
          {title}<small>{section}</small>
        </button>)}
      {!matches.length && <p role="status" className="meta">No matching settings</p>}
    </div>}
  </div>;
}
