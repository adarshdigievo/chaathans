import { ListFilter } from "lucide-react";
import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { api, asText, chatActivityAt, compareChatActivity, type Chat, type Preferences, type Project } from "./types";
import "./list-order.css";

type Scope = "projects" | "chats";
type Group = "none" | "role" | "origin" | "date";
type Sort = "recent" | "oldest" | "name";
type Order = { group: Group; sort: Sort };
type Section<T> = { label: string; items: T[] };

const groups = { projects: ["none", "role"], chats: ["none", "origin", "date"] };
export const groupNames: Record<Group, string> = {
  none: "None", role: "Project role", origin: "Started by", date: "Last active",
};
export const sortNames: Record<Sort, string> = {
  recent: "Recent activity", oldest: "Oldest activity", name: "Name (A–Z)",
};
const alphabet = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
type Options = { scope: Scope; order: Order };
export function listOptions(scope: Scope, preferences: Preferences): Options {
  const group = preferences[scope + "_group"] as Group;
  const sort = preferences[scope + "_sort"] as Sort;
  return { scope, order: {
    group: groups[scope].includes(group) ? group : "none",
    sort: Object.hasOwn(sortNames, sort) ? sort : "recent",
  } };
}

/** The same workspace preferences drive the sidebar and the full project chat list. */
export function ListHeading({ options, refresh, also, sidebar, onOpen, children }: {
  options: Options; also?: Options; refresh: () => void; sidebar?: boolean; onOpen?: () => void; children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState<{key:string;value:string}|null>(null);
  const [error, setError] = useState("");
  const groupId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const lists = also ? [options, also] : [options];
  const [scope,setScope]=useState<Scope>(options.scope);
  const current=lists.find(list=>list.scope===scope) || options;
  const panel=useRef<HTMLDivElement>(null);
  function place() {
    if(!panel.current || !trigger.current) return;
    const box=trigger.current.getBoundingClientRect(), popup=panel.current;
    popup.style.left=Math.max(6,Math.min(innerWidth-popup.offsetWidth-6,box.right-popup.offsetWidth))+"px";
    popup.style.top=Math.max(6,Math.min(innerHeight-popup.offsetHeight-6,box.bottom+4))+"px";
  }
  useLayoutEffect(()=>{
    if(!open) return;
    place();window.addEventListener("resize",place);window.addEventListener("scroll",place,true);
    return ()=>{window.removeEventListener("resize",place);window.removeEventListener("scroll",place,true);};
  },[open,scope]);
  const action = "Group and sort " + lists.map(list => list.scope).join(" and ");
  async function save(key: string, value: string) {
    setPending({key,value}); setError("");
    try {
      await api("/preferences", "PATCH", { [key]: value });
      await refresh();
    } catch (error) {
      setError(asText(error));
    } finally {
      setPending(null);
    }
  }
  return <div className="ordered-list-heading" onKeyDown={event => {
    if (open && event.key === "Escape") {
      event.preventDefault(); event.stopPropagation(); panel.current?.hidePopover(); trigger.current?.focus();
    }
  }}>
    <div className={sidebar ? "side-heading" : "section-head"}>
      {children}
      <button ref={trigger} className="icon order-button" type="button" aria-label={action} title={action}
        aria-expanded={open} aria-controls={groupId} popoverTarget={groupId}>
        <ListFilter aria-hidden="true" />
      </button>
    </div>
    <div ref={panel} id={groupId} popover="auto" role="region" aria-label={action} className="ordering-popover"
      onToggle={e=>{
        const opened = e.currentTarget.matches(":popover-open");
        setOpen(opened);
        if (opened) onOpen?.();
      }}>
      {also && <div className="order-scope" aria-label="Choose list">{lists.map(list=><button type="button" key={list.scope}
        aria-pressed={current.scope===list.scope} onClick={()=>setScope(list.scope)}>{list.scope==="projects"?"Projects":"Chats"}</button>)}</div>}
      <fieldset disabled={!!pending} aria-label={"Group "+current.scope+" by"}><legend>Group by</legend>
        {groups[current.scope].map(value=><label key={value}><input type="radio" name={groupId+"-group"} checked={(pending?.key===current.scope+"_group" ? pending.value : current.order.group)===value}
          onChange={()=>void save(current.scope+"_group",value)}/>{groupNames[value as Group]}</label>)}
      </fieldset>
      <fieldset disabled={!!pending} aria-label={"Sort "+current.scope+" by"}><legend>Sort by</legend>
        {Object.entries(sortNames).map(([value,name])=><label key={value}><input type="radio" name={groupId+"-sort"} checked={(pending?.key===current.scope+"_sort" ? pending.value : current.order.sort)===value}
          onChange={()=>void save(current.scope+"_sort",value)}/>{name}</label>)}
      </fieldset>
      {error && <p className="inline-error" role="alert">{error}</p>}
    </div>
  </div>;
}

function sections<T>(items: T[], labelOf: (item: T) => string): Section<T>[] {
  const map = new Map<string, T[]>();
  for (const item of items) {
    const label = labelOf(item);
    const list = map.get(label);
    if (list) list.push(item);
    else map.set(label, [item]);
  }
  return Array.from(map, ([label, items]) => ({ label, items }));
}

function activityOrder(a: number, b: number, sort: Sort) {
  if (sort === "name") return 0;
  return sort === "oldest" ? a - b : b - a;
}
const timestamp = (value: string | null) => Date.parse(value ?? "") || 0;
const dateGroups = ["Today", "Yesterday", "Past week", "Earlier"];
const unknownDate = "Date unknown";
function dateGroup(stamp: string | null, today: Date) {
  if (!stamp || !Number.isFinite(Date.parse(stamp))) return unknownDate;
  const date = new Date(stamp);
  // Compare calendar dates so daylight-saving transitions cannot shift a group.
  const day = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  const age = (day(today) - day(date)) / 86_400_000;
  if (age <= 0) return "Today";
  if (age === 1) return "Yesterday";
  return age < 7 ? "Past week" : "Earlier";
}

export function chatSections(chats: Chat[], order: Order, limit?: number, selectedId?: string): Section<Chat>[] {
  const ordered = [...chats].sort((a, b) =>
    (order.sort !== "name" && compareChatActivity(a, b, order.sort === "oldest")) ||
    alphabet.compare(a.title, b.title) || a.id.localeCompare(b.id));
  const today = new Date();
  const visible = ordered.slice(0, limit);
  if (limit && selectedId && !visible.some(chat => chat.id === selectedId)) {
    const selected = ordered.find(chat => chat.id === selectedId);
    if (selected) visible[visible.length - 1] = selected;
  }
  const grouped = sections(visible, chat => {
    if (order.group === "date") return dateGroup(chatActivityAt(chat), today);
    if (order.group === "origin") return chat.origin === "watch" ? "Chaathans" : "You";
    return "";
  });
  if (order.group === "date") {
    const direction = order.sort === "oldest" ? -1 : 1;
    return grouped.sort((a, b) => Number(a.label === unknownDate) - Number(b.label === unknownDate) ||
      direction * (dateGroups.indexOf(a.label) - dateGroups.indexOf(b.label)));
  }
  return grouped;
}

export function projectSections(projects: Project[], chats: Chat[], order: Order): Section<Project>[] {
  const activity = new Map(projects.map(p => [p.id, timestamp(p.updated_at)]));
  for (const chat of chats) {
    if (chat.project_id) activity.set(chat.project_id, Math.max(activity.get(chat.project_id) || 0, timestamp(chatActivityAt(chat))));
  }
  const ordered = [...projects].sort((a, b) =>
    activityOrder(activity.get(a.id) || 0, activity.get(b.id) || 0, order.sort) ||
    alphabet.compare(a.name, b.name) || a.id.localeCompare(b.id));
  const grouped = sections(ordered, p => order.group === "role" ? p.role?.trim() || "No role" : "");
  return grouped.sort((a, b) => alphabet.compare(a.label, b.label));
}
