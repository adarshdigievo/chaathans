import { Activity, Bell, ClipboardCheck, CornerDownLeft, Folder, FolderOpen, GitPullRequest, Keyboard, Lightbulb, MessageSquare, Newspaper, Search, Settings2, SquarePen, type LucideIcon } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Dialog } from "./controls";
import { folderQualifiers } from "./projectTree";
import { api, asText, compareChatActivity, type Chat, type Project, type Route } from "./types";
import "./command-palette.css";

interface Item {
  key: string;
  title: string;
  scope?: string;
  keywords?: string;
  icon: LucideIcon;
  route?: Route;
}
type Group = { name: string; items: Item[] };
interface MessageHit {
  message_id:string; chat_id:string; role:"user"|"assistant"; chat_title:string;
  project_id:string|null; snippet:string;
}

const commands: Item[] = [
  { key: "new", title: "New chat", keywords: "start conversation", icon: SquarePen, route: { view: "new" } },
  { key: "project", title: "Open project", keywords: "add folder clone repository", icon: FolderOpen },
  { key: "approvals", title: "Needs you", keywords: "pending approvals decisions requests inbox questions answers permissions", icon: ClipboardCheck, route: { view: "approvals" } },
  { key: "suggestions", title: "Suggestions", keywords: "optional follow-up ideas draft", icon: Lightbulb, route: {view:"suggestions"} },
  { key: "digest", title: "Morning digest", keywords: "proactive updates overnight summary while away", icon: Newspaper, route: { view: "digest" } },
  { key: "github-watcher", title: "GitHub Watcher", keywords: "mentions assignments issues pull requests requested reviews", icon: GitPullRequest, route: {view:"github-watcher"} },
  { key: "watches", title: "Watches", keywords: "proactive automation schedules triggers monitor", icon: Bell, route: { view: "watches" } },
  { key: "activity", title: "Activity", keywords: "runs background history", icon: Activity, route: { view: "activity" } },
  { key: "archive", title: "Archived chats", keywords: "restore saved hidden conversations", icon: MessageSquare, route: { view: "archive" } },
  { key: "settings", title: "Settings", keywords: "preferences appearance agents", icon: Settings2 },
];

function fold(text: string) {
  return text.normalize("NFD").replace(/\p{M}/gu, "").trim().toLowerCase().replace(/\s+/g, " ");
}
function rank(item: Item, query: string, terms: string[]) {
  const title = fold(item.title);
  if (title === query) return 5;
  if (title.startsWith(query)) return 4;
  if (title.includes(query)) return 3;
  if (terms.every(term => title.includes(term))) return 2;
  const keywords = fold(item.keywords || item.scope || "");
  // Include project names in qualified chat searches, e.g. “retry Juniper”.
  if ((item.keywords || terms.some(term => title.includes(term))) &&
      terms.every(term => title.includes(term) || keywords.includes(term))) return 1;
  return 0;
}

function results(groups: Group[], query: string, showCommands: boolean): Group[] {
  const needle = fold(query);
  if (!needle) {
    const [commands, ...destinations] = groups;
    const recent = destinations.map(group => ({ ...group, items: group.items.slice(0, 3) }))
      .filter(group => group.items.length);
    return showCommands ? [commands, ...recent] : recent;
  }
  const terms = needle.split(" ");
  return groups.map(group => {
    const matches = group.items.map(item => ({ item, score: rank(item, needle, terms) }))
      .filter(match => match.score).sort((a, b) => b.score - a.score);
    return { name: group.name, score: matches[0]?.score ?? 0, items: matches.map(match => match.item) };
  }).filter(group => group.items.length).sort((a, b) => b.score - a.score);
}

function messagePrefixes(value: string, needle: string) {
  const foldWord = (text:string) => fold(text).replace(/ß/g, "ss");
  const terms = (needle.match(/[\p{L}\p{N}]+/gu) ?? []).map(foldWord).filter(Boolean).sort((a,b) => b.length-a.length);
  const hits: {index: number; 0: string}[] = [];
  const missing = new Set(terms);
  function matchPrefix(word: string, index: number, fallback = false) {
    const folded = foldWord(word);
    const term = terms.find(t => (!fallback || missing.has(t)) && folded.startsWith(t));
    if (!term) return;
    // Decomposition and case conversion can change the number of UTF-16 units.
    let count = 0, end = index;
    for (const point of word) {
      count += foldWord(point).length;
      end += point.length;
      if (count >= term.length) break;
    }
    if (fallback && hits.some(hit => index < hit.index + hit[0].length && end > hit.index)) return;
    hits.push({index, 0: value.slice(index, end)});
    for (const prefix of missing) if (term.startsWith(prefix)) missing.delete(prefix);
  }
  const words = Array.from(value.matchAll(/[\p{L}\p{N}\p{M}]+/gu));
  for (const word of words) matchPrefix(word[0], word.index);
  if (!missing.size) return hits;
  // SQLite unicode61 can split a word after a combining mark. NFC can
  // hide that boundary inside one character, as in decomposed kana.
  // Only use these extra starts for terms that still need a match.
  for (const word of words) {
    let offset = 0;
    for (const point of word[0]) {
      offset += point.length;
      if (/\p{M}$/u.test(point.normalize("NFD"))) {
        matchPrefix(word[0].slice(offset), word.index + offset, true);
      }
    }
  }
  return hits.sort((a,b) => a.index - b.index);
}

function highlight(value: string, query: string, message = false): React.ReactNode {
  const needle = query.trim().normalize("NFC");
  value = value.normalize("NFC");
  if (!needle) return value;
  // Match against the original string. Lowercasing can change UTF-16 offsets.
  const literal = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  // Message search matches word prefixes. Other destinations allow substrings.
  const boundary = message ? "(?<![\\p{L}\\p{N}\\p{M}])" : "";
  const literalHits = Array.from(value.matchAll(new RegExp(boundary + literal, "giu")));
  const hits = message && !literalHits.length ? messagePrefixes(value,needle) : literalHits;
  const first = message && hits[0]?.index ? hits.shift() : undefined;
  const parts = [];
  let offset = first ? first.index + first[0].length : 0;
  for (const match of hits) {
    const i = match.index;
    parts.push(value.slice(offset, i));
    parts.push(<mark key={i}>{match[0]}</mark>);
    offset = i + match[0].length;
  }
  parts.push(value.slice(offset));
  if (!first) return parts;
  // Let either side shrink only when needed. Keep the first hit in view.
  const prefix = value.slice(0, first.index);
  const context = prefix.trimEnd();
  return <span className="message-match">
    <span className="match-context"><bdi>{context}</bdi></span>
    <span className="match-hit">{prefix.slice(context.length)}<mark>{first[0]}</mark></span>
    <span className="match-tail">{parts}</span>
  </span>;
}

export function CommandPalette({ projects, chats, go, narrow, optionHeld, digestEnabled, githubWatcherEnabled, openProject, openSettings, close }: {
  narrow: boolean; optionHeld: boolean;
  githubWatcherEnabled: boolean; digestEnabled: boolean; projects: Project[]; chats: Chat[]; go: (route: Route) => void;
  openProject: () => void; openSettings: () => void; close: () => void;
}) {
  const [query, setQuery] = useState("");
  const [selection, setSelection] = useState("");
  const [previewSelection, setPreviewSelection] = useState("");
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const showShortcuts = shortcutsOpen || optionHeld;
  const input = useRef<HTMLInputElement>(null);
  const composing = useRef(false);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();
  const lookup = query.trim();
  const commandsOpen = !lookup && shortcutsOpen;
  const previewing = !lookup && optionHeld && !shortcutsOpen;
  const showCommands = commandsOpen || previewing;
  // Hovering a temporary command must not change what Enter opens after Alt is released.
  const selected = previewing ? previewSelection : selection;
  const setSelected = previewing ? setPreviewSelection : setSelection;
  function revealSelection() {
    list.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({block:"nearest"});
  }
  useLayoutEffect(() => {
    if (!list.current) return;
    // Hints can shrink the list without changing the search or selection.
    // Reobserve at the phone breakpoint, where rows can grow without resizing the list.
    const observer = new ResizeObserver(revealSelection);
    observer.observe(list.current);
    return () => observer.disconnect();
  }, [narrow]);
  useLayoutEffect(() => {
    setSelection("");
    list.current?.scrollTo(0, 0);
  }, [query, commandsOpen]);
  useLayoutEffect(() => {
    if (previewing) {
      setPreviewSelection("");
      list.current?.scrollTo(0, 0);
    } else if (!lookup && !shortcutsOpen) {
      // Only returning to recents restores the old selection. Pinning commands
      // or typing a query resets to the first item in the other layout effect.
      revealSelection();
    }
  }, [previewing]);
  const searchMessages = lookup.length >= 2;
  const [found,setFound] = useState<{query:string; hits:MessageHit[]; error?:string} | null>(null);
  useEffect(() => {
    if (!searchMessages) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const hits = await api<MessageHit[]>("/search/messages?q=" + encodeURIComponent(lookup), "GET", undefined, controller.signal);
        if (!controller.signal.aborted) setFound({query:lookup,hits});
      } catch (err) {
        if (!controller.signal.aborted) setFound({query:lookup,hits:[],error:asText(err)});
      }
    }, 180);
    return () => { window.clearTimeout(timer); controller.abort(); };
  },[lookup,searchMessages]);
  const messageResults = searchMessages && found?.query === lookup ? found : null;
  const groups = useMemo(() => {
    const names = new Map(projects.map(p => [p.id, p.name]));
    const qualifiers = folderQualifiers(projects);
    const recentFirst = (a: { updated_at: string }, b: { updated_at: string }) => b.updated_at.localeCompare(a.updated_at);
    const groups = results([
      { name: "Commands", items: commands.filter(item => (item.key !== "digest" || digestEnabled) && (item.key !== "github-watcher" || githubWatcherEnabled)) },
      { name: "Projects", items: [...projects].sort(recentFirst).map(p => ({
        key: "project-" + p.id, title: p.name, scope: qualifiers.get(p.id), keywords: p.path,
        icon: Folder, route: { view: "project", project: p.id },
      })) },
      { name: "Chats", items: [...chats].sort((a, b) => compareChatActivity(a, b)).map(c => ({
        key: "chat-" + c.id, title: c.title, scope: c.project_id ? names.get(c.project_id) || "Project chat" : "One-off chat",
        icon: MessageSquare, route: { view: "chat", id: c.id },
      })) },
    ], query, showCommands);
    if (messageResults?.hits.length) groups.push({name:"Messages",items:messageResults.hits.map(hit => ({
      key:"message-"+hit.message_id, title:hit.snippet,
      scope:[hit.role === "user" ? "You" : "Agent",hit.chat_title,hit.project_id ? names.get(hit.project_id) : "Standalone"].filter(Boolean).join(" · "),
      icon:MessageSquare, route:{view:"chat",id:hit.chat_id,message:hit.message_id}
    }))});
    return groups;
  }, [projects, chats, query, messageResults, digestEnabled, githubWatcherEnabled, showCommands]);
  const items = groups.flatMap(group => group.items);
  const active = items.find(item => item.key === selected) || items[0];
  const id = (item: Item) => listId + "-" + item.key;
  function choose(item: Item) {
    if (item.route) go(item.route);
    else if (item.key === "project") openProject();
    else if (item.key === "settings") openSettings();
  }
  function navigate(event: KeyboardEvent<HTMLInputElement>) {
    if (composing.current || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229 ||
        event.metaKey || event.ctrlKey || event.altKey || event.shiftKey || !active) return;
    if (event.key === "Enter") {
      event.preventDefault();
      if (!event.repeat) choose(active);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const direction = event.key === "ArrowDown" ? 1 : -1;
    const next = items[(items.indexOf(active) + direction + items.length) % items.length];
    setSelected(next.key);
    document.getElementById(id(next))?.scrollIntoView({ block: "nearest" });
  }
  return <Dialog title="Search workspace" onClose={close}>
    <div className="command-palette">
      <div className="palette-input">
        <label>
          <Search aria-hidden="true"/>
          <input ref={input} role="combobox" aria-label="Search projects, chats, and messages" aria-autocomplete="list" aria-expanded="true"
            aria-controls={listId} aria-activedescendant={active ? id(active) : undefined} data-dialog-focus
            autoComplete="off" spellCheck={false} maxLength={160} value={query}
            placeholder={narrow ? "Search…" : "Chats, messages, projects, and commands…"}
            onChange={e => setQuery(e.target.value)}
            onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }}
            onKeyDown={navigate}/>
        </label>
        <button type="button" className="icon" aria-label="Commands and shortcuts" aria-pressed={showShortcuts}
          aria-controls={listId} title="Commands and shortcuts (hold Option or Alt)"
          onClick={() => { setShortcutsOpen(!shortcutsOpen); input.current?.focus(); }}>
          <Keyboard aria-hidden="true"/>
        </button>
      </div>
      <div ref={list} role="listbox" id={listId} aria-label="Workspace results" className="palette-results">
        {groups.map(group => <div role="group" aria-label={group.name} key={group.name}>
          <div className="palette-heading" aria-hidden="true">{group.name}</div>
          {group.items.map(item => <button key={item.key} id={id(item)} role="option" type="button" tabIndex={-1}
            title={item.scope ? item.title + " · " + item.scope : item.title} aria-selected={item.key === active?.key} onMouseDown={e => e.preventDefault()}
            onPointerMove={e => { if (e.pointerType === "mouse") setSelected(item.key); }} onClick={() => choose(item)}>
            <item.icon aria-hidden="true"/><span>{highlight(item.title,query,!!item.route && item.route.view === "chat" && !!item.route.message)}</span>
            {item.scope && <small>{highlight(item.scope,query)}</small>}
          </button>)}
        </div>)}
      </div>
      {searchMessages && !messageResults && <p role="status" className="palette-empty">Searching messages…</p>}
      {messageResults?.error && <p role="status" className="palette-empty">Message search unavailable. {messageResults.error}</p>}
      {!items.length && (!searchMessages || messageResults && !messageResults.error) && <p role="status" className="palette-empty">
        {lookup ? <>No matches for <strong>“{lookup}”</strong>.</> : "No recent projects or chats."}
      </p>}
      {showShortcuts && <div className="palette-keys" aria-hidden="true"><span><kbd>↑</kbd><kbd>↓</kbd> Move</span><span><kbd><CornerDownLeft/></kbd> Open</span><span><kbd>Esc</kbd> Close</span></div>}
    </div>
  </Dialog>;
}
