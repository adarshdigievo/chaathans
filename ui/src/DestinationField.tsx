import { Check, ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { Project } from "./types";
import "./destination-field.css";

type Choice = {id:string; name:string; detail?:string};
type Group = {label?:string; choices:Choice[]};

export const projectChoices = (projects:Project[]) => projects.map(p => ({id:p.id, name:p.name, detail:p.path}));

export function DestinationField({label, groups, value, change, compact = false, disabled, required, dialogFocus, focus, className = ""}: {
  label:string; groups:Group[]; value:string; change:(id:string)=>void; compact?:boolean;
  disabled?:boolean; required?:boolean; dialogFocus?:boolean; focus?:boolean; className?:string;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const [open,setOpen] = useState(false);
  const [query,setQuery] = useState("");
  const [active,setActive] = useState(0);
  const choices = groups.flatMap(group => group.choices);
  const selected = choices.find(item => item.id === value);
  const counts = new Map<string,number>();
  for (const item of choices) counts.set(item.name,(counts.get(item.name) || 0) + 1);
  const needsDetail = (item:Choice) => !!item.detail && counts.get(item.name)! > 1;
  const term = query.trim().toLowerCase();
  const matches = choices.filter(item => (item.name + " " + (item.detail || "")).toLowerCase().includes(term));
  const current = matches[active];
  const indexById = new Map(matches.map((item,index) => [item.id,index]));
  useEffect(() => {
    if (open && current) document.getElementById(id + "-option-" + active)?.scrollIntoView({block:"nearest"});
  },[open,current?.id,active,id]);

  function show() {
    setQuery("");
    setActive(Math.max(0,choices.findIndex(item => item.id === value)));
    setOpen(true);
  }
  function close() { setOpen(false); trigger.current?.focus(); }
  function choose(key:string) { change(key); close(); }

  const searchable = compact || choices.length > 12;
  return <div className={"field destination-field " + className} onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }}>
    <label htmlFor={id} id={id + "-label"}>{label}</label>
    {searchable ? <button type="button" id={id} ref={trigger} autoFocus={focus} className="secondary" disabled={disabled}
      data-dialog-focus={dialogFocus || undefined} aria-labelledby={id + "-label " + id + "-value"}
      aria-expanded={open} aria-controls={open ? id + "-panel" : undefined}
      onClick={() => open ? close() : show()} onKeyDown={event => {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); show(); }
      }}>
      <span id={id + "-value"} title={selected?.detail || selected?.name}>{selected ? selected.name + (needsDetail(selected) ? " · " + selected.detail : "") : "Choose a destination"}</span><ChevronDown aria-hidden="true"/>
    </button> : <select id={id} autoFocus={focus} value={value} disabled={disabled} required={required} data-dialog-focus={dialogFocus || undefined}
      onChange={event => change(event.target.value)}>
      {groups.map(group => {
        const options = group.choices.map(item => <option value={item.id} key={item.id} title={item.detail}>{item.name}{needsDetail(item) && " · " + item.detail}</option>);
        return group.label && options.length ? <optgroup label={group.label} key={group.choices[0].id}>{options}</optgroup> : options;
      })}
    </select>}
    {searchable && open && <div id={id + "-panel"} className={"destination-menu" + (compact ? " floating" : "")}>
      <input autoFocus role="combobox" aria-label="Search destinations" aria-expanded="true" aria-autocomplete="list"
        aria-controls={id + "-list"} aria-activedescendant={current ? id + "-option-" + active : undefined}
        placeholder="Search destinations…" autoComplete="off" spellCheck={false} value={query}
        onChange={event => { setQuery(event.target.value); setActive(0); }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); }
          if (event.key === "Enter") { event.preventDefault(); if (current) choose(current.id); }
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            setActive(Math.max(0,Math.min(matches.length-1,active + (event.key === "ArrowDown" ? 1 : -1))));
          }
        }}/>
      <div className="destination-list" id={id + "-list"} role="listbox" aria-label="Destinations">
        {groups.map((group,i) => {
          const visible = group.choices.filter(item => indexById.has(item.id));
          if (!visible.length) return null;
          return <div key={group.choices[0]?.id ?? i} role={group.label ? "group" : "presentation"} aria-label={group.label}>
            {group.label && <div className="meta" aria-hidden="true">{group.label}</div>}
            {visible.map(item => <div key={item.id} id={id + "-option-" + indexById.get(item.id)} role="option"
              aria-selected={item.id === value} className={item === current ? "active" : undefined} title={item.detail || item.name}
              onMouseDown={e => e.preventDefault()} onClick={() => choose(item.id)}>
              <span>{item.name}{needsDetail(item) && <small>{item.detail}</small>}</span>{item.id === value && <Check aria-hidden="true"/>}
            </div>)}
          </div>;
        })}
      </div>
      {!matches.length && <p className="meta" role="status">No matching destinations.</p>}
    </div>}
  </div>;
}
