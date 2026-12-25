import { Search } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { appshotControls } from "./ComputerBrowserSettings";
import type { UpdateState } from "./types";

export function hasUpdateFeed(state:UpdateState) {
  return state.status !== "local" && state.status !== "managed";
}

// Search labels and synonyms without mounting every settings pane (some poll the host).
const topics: Record<string, [string,string?][]> = {
  Appearance: [["Color mode","light dark system"],["Color palette","classic slate iris tide"],["Interface density","full compact"],["Show top tabs","navigation"],["Next prompt suggestions","composer"],
    ["Fonts","type size chat interface code terminal"],["Custom theme","palette"],["Customize the app source"]],
  "Auto-archive": [["Inactive chats","retention conversations older days"],["Merged pull requests","github prs"]],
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
  About: [["Chaathans","version credits github"],["Open-source licenses","dependencies"]],
  // A desktop feed can arrive after the user starts navigating the other matches.
  Updates: [["Check automatically","download version upgrade installer"]],
};

export type SettingHit = {title:string; snapshot?:UpdateState};

export function revealSetting(section: string, title: string) {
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

export function SettingsSearch({select, hostUpdates}: {select:(section:string,hit:SettingHit)=>void; hostUpdates:boolean}) {
  const [query,setQuery] = useState("");
  const [index,setIndex] = useState(0);
  const [open,setOpen] = useState(false);
  const list = useId();
  const terms = query.trim().toLowerCase().split(/\s+/);
  const bridge = window.chaathansDesktop;
  const controls = appshotControls();
  const [desktopUpdates,setDesktopUpdates] = useState<UpdateState | null>();
  const chooseWhenReady = useRef(false);
  const visible = open && !!query.trim();
  function matchesQuery(section:string, title:string, aliases?:string) {
    const text = [section,title,aliases].join(" ").toLowerCase();
    return terms.every(term => text.includes(term));
  }
  const needsFeed = visible && !!bridge?.getUpdateState && topics.Updates.some(row => matchesQuery("Updates", ...row));
  useEffect(() => {
    if (!needsFeed || !bridge?.getUpdateState) {
      setDesktopUpdates(undefined);
      return;
    }
    let active = true;
    void bridge.getUpdateState().then(state => {
      if (!active) return;
      const feed = hasUpdateFeed(state) ? state : null;
      setDesktopUpdates(feed);
      if (feed && chooseWhenReady.current) openResult("Updates", "Check automatically", feed);
    }).catch(() => { if (active) setDesktopUpdates(null); });
    return () => { active = false; };
  }, [bridge,needsFeed]);
  const matches = Object.entries(topics).flatMap(([section,entries]) =>
    entries.filter(([title,aliases]) => {
      if (!bridge && (title === "Desktop notifications" || title === "Notification sounds")) return false;
      if (title === "Screen Recording" && !controls.screenRecording) return false;
      if (title === "Read visible text" && !controls.visibleText) return false;
      if (title === "Global shortcut" && !controls.shortcut) return false;
      if (title === "Check automatically" && !(bridge ? desktopUpdates : hostUpdates)) return false;
      return matchesQuery(section,title,aliases);
    }).map(([title])=>({section,title})));
  const checking = needsFeed && desktopUpdates === undefined;
  function openResult(section:string, title:string, snapshot?:UpdateState) {
    chooseWhenReady.current = false;
    setOpen(false);
    setQuery("");
    setIndex(0);
    select(section,{title,snapshot});
  }
  function choose(i:number) {
    const result = matches[i];
    if (result) openResult(result.section,result.title,result.section === "Updates" ? desktopUpdates ?? undefined : undefined);
    else if (checking && !matches.length) chooseWhenReady.current = true;
  }
  return <div className="settings-search" onBlur={e=>{
    if (!e.currentTarget.contains(e.relatedTarget)) { chooseWhenReady.current = false; setIndex(0); setOpen(false); }
  }}>
    <Search size={15} aria-hidden="true"/>
    <input type="search" role="combobox" aria-label="Find a setting" placeholder="Find a setting"
      aria-autocomplete="list" aria-expanded={visible} aria-controls={visible ? list : undefined}
      aria-activedescendant={visible && matches[index] ? list+"-"+index : undefined}
      value={query} onFocus={()=>setOpen(true)}
      onChange={e=>{chooseWhenReady.current = false; setOpen(true); setQuery(e.target.value); setIndex(0);}}
      onKeyDown={e=>{
        if (e.nativeEvent.isComposing) return;
        if (e.key === "Escape" && query) {
          e.stopPropagation(); e.preventDefault(); chooseWhenReady.current = false; setOpen(false); setQuery(""); setIndex(0);
        }
        if (!visible) return;
        if (e.key === "Enter") { e.preventDefault(); choose(index); return; }
        if (!matches.length) return;
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          chooseWhenReady.current = false;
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
      {!matches.length && <p role="status" className="meta">{checking ? "Checking available settings…" : "No matching settings"}</p>}
    </div>}
  </div>;
}
