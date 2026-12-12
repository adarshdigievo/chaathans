import { Check, ChevronDown, SquareCode } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { api, asText, editors, type InstalledEditor } from "./types";
import vscode from "./assets/editor-marks/vscode.svg";
import pycharm from "./assets/editor-marks/pycharm.svg";
import cursorLight from "./assets/editor-marks/cursor_light.svg";
import cursorDark from "./assets/editor-marks/cursor_dark.svg";
import zedLight from "./assets/editor-marks/zed-logo.svg";
import zedDark from "./assets/editor-marks/zed-logo_dark.svg";
import "./project-editor.css";

const builtinEditors: InstalledEditor[] = Object.entries(editors).map(([id, name]) => ({id, name, available: null}));
const marks: Record<string, string[]> = {code:[vscode], pycharm:[pycharm], cursor:[cursorLight,cursorDark], zed:[zedLight,zedDark]};

function useInstalledEditors(preferred: string, expanded = false) {
  const [options, setOptions] = useState(builtinEditors);
  useEffect(() => {
    let current = true;
    window.chaathansDesktop?.listEditors?.().then(items => {
      if (current) setOptions(items);
    }).catch(() => {});
    return () => { current = false; };
  }, [expanded]);
  if (options.some(option => option.id === preferred)) return options;
  const name = preferred.replace(/^ide-/, "").replace(/-[0-9a-f]{16}$/, "").replaceAll("-", " ");
  return [...options, {id: preferred, name, available: false}];
}

export function PreferredEditor({value, onChange}: {value: string; onChange: (id: string) => void}) {
  const options = useInstalledEditors(value);
  return <select aria-label="Preferred editor" value={value} onChange={event => onChange(event.target.value)}>
    {options.map(({id, name, available}) =>
      <option key={id} value={id} disabled={available === false}>{name}{available === false ? " (not found)" : ""}</option>)}
  </select>;
}

function EditorMark({editor, icon}: {editor:string; icon?:string}) {
  const [light,dark] = marks[editor] || [icon];
  if (!light) return <span className="editor-mark" aria-hidden="true"><SquareCode/></span>;
  return <span className="editor-mark" aria-hidden="true">
    <img src={light} alt="" className={dark ? "editor-light" : undefined}/>
    {dark && <img src={dark} alt="" className="editor-dark"/>}
  </span>;
}

export function ProjectEditor({projectId, preferred="code", refresh, report}: {
  projectId:string; preferred?: string; refresh:()=>void | Promise<unknown>; report:(message:string)=>void;
}) {
  const id = useId();
  const caret = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const [expanded,setExpanded] = useState(false);
  const [opening,setOpening] = useState(false);
  const options = useInstalledEditors(preferred, expanded);
  const preferredOption = options.find(option => option.id === preferred)!;
  const desktop = window.chaathansDesktop;

  useEffect(() => {
    if (!expanded || !desktop?.listEditors) return;
    const place = () => {
      const panel = menu.current, trigger = caret.current;
      if (!panel || !trigger) return;
      const anchor = trigger.getBoundingClientRect();
      const top = anchor.bottom + 5;
      panel.style.left = Math.max(8, Math.min(innerWidth - panel.offsetWidth - 8, anchor.right - panel.offsetWidth)) + "px";
      panel.style.top = (top + panel.offsetHeight <= innerHeight - 8 ? top : Math.max(8, anchor.top - panel.offsetHeight - 5)) + "px";
    };
    place();
    window.addEventListener("resize",place);
    window.addEventListener("scroll",place,true);
    return () => {
      window.removeEventListener("resize",place);
      window.removeEventListener("scroll",place,true);
    };
  },[desktop,expanded,options.length]);

  async function launch(editor:string) {
    if (opening || !desktop) return;
    if (expanded) {
      menu.current?.hidePopover();
      caret.current?.focus({preventScroll:true});
    }
    setOpening(true);
    try {
      await desktop.openInEditor(projectId,editor);
      if (editor !== preferred) {
        try {
          await api("/preferences","PATCH",{editor});
          await refresh();
        } catch { report(`Opened in ${options.find(option => option.id === editor)?.name || editor}. Could not save the preferred editor.`); }
      }
    } catch (cause) { report(asText(cause)); }
    finally { setOpening(false); }
  }

  function move(event:KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Tab") { menu.current?.hidePopover(); return; }
    if (event.key === "Escape") {
      event.preventDefault();
      menu.current?.hidePopover();
      caret.current?.focus();
      return;
    }
    const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("[role=menuitem]"));
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    const last = buttons.length-1;
    const next = event.key === "ArrowDown" ? (index+1)%buttons.length
      : event.key === "ArrowUp" ? (index-1+buttons.length)%buttons.length
        : event.key === "Home" ? 0 : event.key === "End" ? last : undefined;
    if (next !== undefined) { event.preventDefault(); buttons[next]?.focus(); }
  }

  if (!desktop) return null;
  return <div className="project-editor">
    <button type="button" className="editor-launch icon" disabled={opening} title={`Open in ${preferredOption.name}`}
      aria-label={`Open in ${preferredOption.name}`} onClick={() => void launch(preferred)}><EditorMark editor={preferred} icon={preferredOption.icon}/></button>
    {desktop.listEditors && <>
      <button type="button" className="editor-caret icon" ref={caret} disabled={opening} title="Choose an IDE"
        aria-label="Choose an IDE" aria-haspopup="menu" aria-controls={id} aria-expanded={expanded} popoverTarget={id}
        onKeyDown={event => { if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault(); menu.current?.showPopover();
        }}}><ChevronDown aria-hidden="true"/></button>
      <div id={id} ref={menu} className="editor-menu" popover="auto" role="menu" aria-label="Open project in"
        onKeyDown={move} onBeforeToggle={event => {
          if (event.newState !== "open" || !caret.current) return;
          const anchor = caret.current.getBoundingClientRect();
          event.currentTarget.style.left = Math.max(8, anchor.right - 210) + "px";
          event.currentTarget.style.top = (anchor.bottom + 5) + "px";
        }} onToggle={event => {
          const open = event.newState === "open";
          setExpanded(open);
          if (open && !menu.current?.contains(document.activeElement)) {
            menu.current?.querySelector<HTMLButtonElement>("[data-preferred=true]")?.focus({preventScroll:true});
          }
        }}>
        <div className="editor-menu-heading" aria-hidden="true">Open project in</div>
        {options.map(({id:key, name, available, icon}) => {
          const unavailable = available === false;
          const isPreferred = preferred === key;
          const hint = [isPreferred && "Preferred", unavailable && "Not found"].filter(Boolean).join(" · ");
          return <button key={key} type="button" role="menuitem" tabIndex={-1} data-preferred={isPreferred}
            aria-label={name} aria-description={hint || undefined} aria-disabled={unavailable}
            onClick={() => { if (!unavailable) void launch(key); }}>
            <EditorMark editor={key} icon={icon}/><span>{name}</span>
            {unavailable ? <small>Not found</small> : isPreferred && <Check className="editor-preferred" aria-hidden="true"/>}
          </button>;
        })}
      </div>
    </>}
  </div>;
}
