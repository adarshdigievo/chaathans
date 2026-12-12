import { ArrowUp, ChevronRight, Folder, FolderOpen, GitFork, Link2, LockKeyhole, Search } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { api, asText } from "./types";
import "./project-picker.css";

export type ProjectSource = "open" | "url" | "github" | "local-clone";
const sources = [
  {id:"open", name:"Local folder", detail:"Open a folder on this computer", icon:FolderOpen},
  {id:"github", name:"GitHub repository", detail:"Search repositories with your GitHub account", icon:GitFork},
  {id:"url", name:"Git URL", detail:"Clone from an HTTPS URL", icon:Link2},
  {id:"local-clone", name:"Clone a local repository", detail:"Copy a Git checkout into a new folder", icon:Folder},
] as const;
export function ProjectSourcePicker({choose}: {choose:(source:ProjectSource)=>void}) {
  const [query,setQuery]=useState("");
  const [active,setActive]=useState(0);
  const input=useRef<HTMLInputElement>(null);
  const id=useId();
  const matches=sources.filter(s => (s.name+" "+s.detail).toLowerCase().includes(query.trim().toLowerCase()));
  useEffect(()=>{input.current?.focus();},[]);
  return <div className="project-source-picker">
    <label className="project-source-search"><Search aria-hidden="true"/>
      <input ref={input} role="combobox" aria-label="Search project sources" aria-controls={id} aria-expanded="true"
        aria-autocomplete="list" aria-activedescendant={matches[active] ? id+"-"+matches[active].id : undefined}
        autoComplete="off" placeholder="Search project sources…" value={query} onChange={e=>{setQuery(e.target.value); setActive(0);}}
        onKeyDown={event=>{
          if (event.nativeEvent.isComposing || !matches.length) return;
          if (event.key==="Enter") {event.preventDefault(); choose(matches[active].id);}
          if (event.key==="ArrowDown" || event.key==="ArrowUp") {
            event.preventDefault(); setActive(i=>(i+(event.key==="ArrowDown"?1:-1)+matches.length)%matches.length);
          }
        }}/>
    </label>
    <div role="listbox" aria-label="Project sources" id={id}>
      {matches.map(({id:key,name,detail,icon:Icon},i)=><div key={key} role="option" id={id+"-"+key}
        aria-selected={active===i} onMouseMove={()=>setActive(i)} onMouseDown={e=>e.preventDefault()} onClick={()=>choose(key)}>
        <Icon aria-hidden="true"/><div><strong>{name}</strong><small>{detail}</small></div>
      </div>)}
    </div>
    {!matches.length && <p role="status" className="meta">No matching sources.</p>}
    <div className="project-source-hints" aria-hidden="true"><span><kbd>↑</kbd> <kbd>↓</kbd> Navigate</span><span><kbd>Enter</kbd> Select</span><span><kbd>Esc</kbd> Close</span></div>
  </div>;
}

type FolderListing = {
  path: string;
  parent: string | null;
  selectable: boolean;
  entries: { name: string; path: string }[];
  truncated: boolean;
};

export function HostFolderChooser({ initial, choose, cancel }: {
  initial: string; choose: (path: string) => void; cancel: () => void;
}) {
  const [location, setLocation] = useState(initial);
  const [request, setRequest] = useState({ path: initial });
  const [listing, setListing] = useState<FolderListing | null>(null);
  const [error, setError] = useState("");
  const pathId = useId();
  const pathInput = useRef<HTMLInputElement>(null);
  const rows = useRef<HTMLDivElement>(null);

  useEffect(() => { pathInput.current?.focus(); }, []);
  useEffect(() => {
    let current = true;
    api<FolderListing>("/project-picker/folders?path=" + encodeURIComponent(request.path))
      .then(result => {
        if (current) {
          setListing(result);
          setLocation(result.path);
        }
      }).catch(e => { if (current) setError(asText(e)); });
    return () => { current = false; };
  }, [request]);
  function go(path: string) {
    setListing(null);
    setError("");
    setLocation(path);
    setRequest({ path });
    pathInput.current?.focus();
  }
  const loaded = listing && listing.path === location;
  return (
    <div className="project-picker">
      <form onSubmit={e => { e.preventDefault(); go(location); }}>
        <div className="field">
          <label htmlFor={pathId}>Folder on this computer</label>
          <div className="input-line">
            <input id={pathId} ref={pathInput} autoComplete="off" value={location} onChange={e => setLocation(e.target.value)} placeholder="Enter a folder path" />
            <button className="secondary" type="submit">Go</button>
          </div>
        </div>
      </form>
      <div className="picker-navigation">
        <button type="button" className="secondary" disabled={!listing?.parent} onClick={() => listing?.parent && go(listing.parent)}>
          <ArrowUp aria-hidden="true" /> Up
        </button>
        <button type="button" className="secondary" onClick={() => go("")}>Home</button>
      </div>
      {error ? <p className="inline-error" role="alert">{error}</p> : !listing
        ? <p className="meta" role="status">Loading folders…</p>
        : <div className="picker-entries" aria-label="Subfolders" ref={rows} onKeyDown={e => {
          const buttons = Array.from(rows.current?.querySelectorAll("button") || []);
          const index = buttons.indexOf(e.target as HTMLButtonElement);
          if (index >= 0 && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
            e.preventDefault();
            buttons[Math.max(0, Math.min(index + (e.key === "ArrowUp" ? -1 : 1), buttons.length - 1))]?.focus();
          }
        }}>
          {listing.entries.map(entry => <button type="button" className="picker-row" key={entry.path} onClick={() => go(entry.path)}>
            <Folder aria-hidden="true" /><span>{entry.name}</span><ChevronRight aria-hidden="true" />
          </button>)}
          {!listing.entries.length && <p className="meta">No visible subfolders.</p>}
          {listing.truncated && <p className="meta">Showing the first 200 folders. Enter a path to open another.</p>}
        </div>}
      <div className="dialog-actions">
        <button type="button" onClick={cancel}>Cancel</button>
        <button type="button" className="primary" disabled={!loaded || !listing?.selectable} onClick={() => listing && choose(listing.path)}>Select folder</button>
      </div>
    </div>
  );
}

type Repository = { name: string; private: boolean };
const searchable = (value: string) => value.length <= 160 && (!value ||
  /^[a-z0-9][a-z0-9_.-]*(?:\/[a-z0-9_.-]*)?$/i.test(value));

export function RepositoryInput({ value, change }: { value: string; change: (value: string) => void }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<Repository[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [active, setActive] = useState(-1);
  const term = value.trim().replace(/\s*\/\s*/g, "/");
  const expanded = open && searchable(term);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    setActive(-1);
    setOptions([]);
    setError("");
    if (!expanded) return;
    setLoading(true);
    let current = true;
    const timer = window.setTimeout(() => {
      api<Repository[]>("/project-picker/repositories?q=" + encodeURIComponent(term))
        .then(result => { if (current) setOptions(result); })
        .catch(e => { if (current) setError(asText(e)); })
        .finally(() => { if (current) setLoading(false); });
    }, term ? 240 : 0);
    return () => { current = false; window.clearTimeout(timer); };
  }, [term, expanded, retry]);
  useEffect(() => {
    if (active >= 0) document.getElementById(id + "-option-" + active)?.scrollIntoView({ block: "nearest" });
  }, [id, active]);
  function select(option: Repository) {
    change(option.name);
    setOpen(false);
  }
  function navigate(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Escape" && expanded) {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!searchable(term)) return;
      e.preventDefault();
      setOpen(true);
      if (options.length) setActive(old => e.key === "ArrowDown" ? (old + 1) % options.length
        : (old <= 0 ? options.length - 1 : old - 1));
    } else if (e.key === "Enter" && expanded && active >= 0 && options[active]) {
      e.preventDefault();
      select(options[active]);
    }
  }
  return <div className="field picker-source" onBlur={e => {
    if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false);
  }}>
    <label htmlFor={id}>GitHub repository</label>
    <input id={id} role="combobox" aria-autocomplete="list" aria-expanded={expanded}
      aria-controls={expanded ? id + "-results" : undefined} aria-activedescendant={expanded && active >= 0 ? id + "-option-" + active : undefined}
      value={value} required autoComplete="off" autoCapitalize="none" spellCheck={false}
      onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onKeyDown={navigate}
      onChange={e => { change(e.target.value); setOpen(true); }}
      placeholder="Search by name or owner/repository" />
    {expanded && <div className="picker-results">
      <ul role="listbox" id={id + "-results"} aria-label="GitHub repositories">
        {options.map((option, index) => <li role="option" aria-selected={index === active}
          id={id + "-option-" + index} key={option.name} onMouseDown={e => e.preventDefault()}
          onClick={() => select(option)}>
          <span>{option.name}</span>{option.private && <LockKeyhole aria-label="Private repository" />}
        </li>)}
      </ul>
      {loading ? <p className="meta" role="status">Searching GitHub…</p> : error ?
        <div className="picker-unavailable"><p className="meta" role="status">{error}</p>
          <button type="button" onMouseDown={e => e.preventDefault()} onClick={() => setRetry(x => x + 1)}>Retry</button></div> :
        !options.length && <p className="meta" role="status">No matching repositories.</p>}
    </div>}
  </div>;
}
