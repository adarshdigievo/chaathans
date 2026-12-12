import { Folder, Search } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { Dialog, DisclosureSummary } from "./controls";
import { folderQualifiers } from "./projectTree";
import { api, asText, type Approval, type Chat, type Project, type SidebarProjectEntry } from "./types";
import { chatSections } from "./ListOrder";
import "./sidebar-projects.css";

export function RecentSidebarChats({chats, projects, qualifiers, renderChat, pageSize}: {
  chats: Chat[]; projects: Project[]; qualifiers: Map<string, string>; pageSize: number;
  renderChat: (chat: Chat, projectLabel?: string) => ReactNode;
}) {
  const [limit, setLimit] = useState(pageSize);
  const labels = useMemo(() => new Map(projects.map(p =>
    [p.id, [p.name, qualifiers.get(p.id)].filter(Boolean).join(" · ")])), [projects, qualifiers]);
  const ordered = useMemo(() => {
    const visible = chats.filter(chat => !chat.project_id || labels.has(chat.project_id));
    return chatSections(visible, {group: "none", sort: "recent"})[0]?.items ?? [];
  }, [chats, labels]);
  return <section className="recent-sidebar-chats" aria-label="Recent chats">
    {ordered.slice(0, limit).map(chat => renderChat(chat, chat.project_id ? labels.get(chat.project_id) : undefined))}
    {!ordered.length && <p className="sidebar-empty">No recent chats.</p>}
    {ordered.length > limit && <button className="side-row thread sidebar-more" onClick={() => setLimit(limit + pageSize)}>
      Show more chats ({ordered.length - limit})
    </button>}
  </section>;
}

export function sidebarProjectPreview(approval: Approval) {
  const value = approval.value;
  if (approval.tool !== "customize_interface" || value?.kind !== "project_sidebar" ||
      !Array.isArray(value.visible) || !Array.isArray(value.hidden)) return null;

  function group(label: string, entries: SidebarProjectEntry[], expand: boolean) {
    if (!entries.length) return <p className="meta">{label} (0)</p>;
    return <details open={expand}>
      <DisclosureSummary>{label} ({entries.length})</DisclosureSummary>
      <ul>{entries.map(project => <li key={project.id}>
        <span>{project.name}</span><small>{project.folder}</small>
      </li>)}</ul>
    </details>;
  }
  return <div className="sidebar-project-preview">
    {group("Show in sidebar", value.visible, value.visible.length <= 12)}
    {group("Hide from sidebar", value.hidden, value.hidden.length <= 5)}
    <p className="meta">Hidden projects stay available in Search. Their chats and watches keep working.</p>
  </div>;
}

export function HiddenProjectsDialog({projects, close, changed}: {
  projects: Project[]; close: () => void; changed: () => Promise<void>;
}) {
  const [query, setQuery] = useState("");
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const term = query.trim().toLowerCase();
  const qualifiers = folderQualifiers(projects);
  const matches = projects.filter(p => [p.name, p.path].some(text => text.toLowerCase().includes(term)))
    .sort((a,b) => a.name.localeCompare(b.name) || a.path.localeCompare(b.path));
  async function show(id: string) {
    setPending(id);
    setError("");
    try {
      await api("/projects/" + encodeURIComponent(id), "PATCH", {sidebar_hidden: false});
      await changed();
    } catch (err) {
      setError(asText(err));
    } finally {
      setPending("");
    }
  }
  return <Dialog title="Hidden projects" onClose={close}>
    <p className="meta">Choose a project to show in the sidebar again.</p>
    {(projects.length > 5 || query) && <label className="list-search"><Search aria-hidden="true"/>
      <input type="search" aria-label="Search hidden projects" placeholder="Search by name or folder" value={query}
        onChange={event => setQuery(event.target.value)}/>
    </label>}
    <ul className="hidden-projects-list">{matches.map(p => <li key={p.id}>
      <Folder aria-hidden="true"/><div><strong>{p.name}</strong><small>{p.path}</small></div>
      <button type="button" className="secondary" disabled={!!pending}
        aria-label={"Show " + [p.name, qualifiers.get(p.id)].filter(Boolean).join(" · ") + " in sidebar"}
        onClick={() => void show(p.id)}>{pending === p.id ? "Showing…" : "Show"}</button>
    </li>)}</ul>
    {!matches.length && <p role="status" className="meta">{projects.length ? "No matching projects." : "All projects are visible in the sidebar."}</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
  </Dialog>;
}
