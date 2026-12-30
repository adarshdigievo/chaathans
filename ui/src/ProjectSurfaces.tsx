import { Check, ChevronRight, Copy, FileText, Folder, MessageSquarePlus, RotateCw, Search, X } from "lucide-react";
import { createContext, Fragment, memo, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { DiffBlock, IconButton } from "./controls";
import { PreviewLink } from "./Inspector";
import { evidenceURL, sourceURLs } from "./previewUrls";
import { api, asText, routeHash, type Project } from "./types";
import "./project-surfaces.css";

type SurfaceProps = { project?: Project; initialPath?: string };
type Entry = { name: string; path: string; kind: "file" | "directory"; size?: number };
type Listing = { entries: Entry[]; truncated: boolean };
type Scope = "staged" | "unstaged" | "untracked" | "committed";
type Selection = { scope?: Scope; path: string };
export type ProjectInspectorPosition = {
  files?: { dir:string; file:string; raw:boolean };
  changes?: { selection:Selection; filter:string; baseRef:string };
  hunk?: { path:string; scope:Scope; text:string };
};
export const InspectorPosition = createContext<ProjectInspectorPosition | null>(null);
type Stats = { added?: number | null; deleted?: number | null; binary?: boolean };
type Change = Stats & { path: string; status: string; previous_path?: string };
type Comparison = { head: string | null; base: string; from_oid: string; to_oid: string };
type Changes = {
  is_git: boolean; raw_files?: boolean; truncated: boolean; groups: Partial<Record<Scope, Change[]>>;
  comparison?: Comparison; branches?: { head: string | null; refs: {id: string; name: string}[]; truncated: boolean };
};
type FileResult = Stats & { content: string; size?: number; truncated: boolean; preview_only?: boolean; comparison?: Comparison };
const groups: [Scope, string][] = [["staged", "Staged"], ["unstaged", "Unstaged"], ["untracked", "Untracked"], ["committed", "Committed"]];
const gitStatus: Record<string, string> = { A:"Added", M:"Modified", D:"Deleted", R:"Renamed", T:"Type changed", U:"Unmerged", "?":"Untracked" };

function useRead<T>(project: Project, endpoint: string | null, revision: number) {
  const path = endpoint && "/projects/" + encodeURIComponent(project.id) + endpoint
    + (project.worktree_chat_id ? (endpoint.includes("?") ? "&" : "?") + "chat_id=" + encodeURIComponent(project.worktree_chat_id) : "");
  const [result, setResult] = useState<{ path: string; revision: number; data?: T; error?: string }>();
  useEffect(() => {
    if (!path) return;
    let current = true;
    api<T>(path).then(data => {
      if (current) setResult({ path, revision, data });
    }).catch(reason => {
      if (current) setResult({ path, revision, error: asText(reason) });
    });
    return () => { current = false; };
  }, [path, revision]);
  return result?.path === path && result?.revision === revision ? result : undefined;
}

function displayPath(path: string) {
  return path.replaceAll("\t", "\\t");
}

function bytes(size: number) {
  if (size < 1024) return size + " B";
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KB";
  return (size / 1024 / 1024).toFixed(1) + " MB";
}
function LineStats({ added, deleted, binary }: Stats) {
  if (binary) return <small className="meta">Binary</small>;
  return <span className="project-line-stats">
    {added != null && <span aria-label={added + " added lines"} data-kind="added">+{added}</span>}
    {deleted != null && <span aria-label={deleted + " deleted lines"} data-kind="deleted">−{deleted}</span>}
  </span>;
}
function Loading({ error }: { error?: string }) {
  return error ? <p className="inline-error" role="alert">{error}</p> : <p className="meta" role="status">Loading…</p>;
}
function NoProject() {
  return <p className="empty-line">Open a project to inspect its folder.</p>;
}

export function ProjectFilesSurface({ project, initialPath = "", initialLine }: SurfaceProps & {initialLine?:number}) {
  return project ? <FileBrowser key={JSON.stringify([project.id,project.worktree_chat_id,initialPath,initialLine])} project={project} initialPath={initialPath} initialLine={initialLine}/> : <NoProject />;
}
const sourcePageSize = 1000;

// Index page boundaries without allocating one string or DOM node per line of a large file.
function sourcePage(content:string, line?:number) {
  const offsets = [0];
  let total = 1;
  for (let i = content.indexOf("\n"); i !== -1; i = content.indexOf("\n", i+1)) {
    if (total % sourcePageSize === 0) offsets.push(i+1);
    total++;
  }
  const page = line && line <= total ? Math.floor((line-1)/sourcePageSize) : 0;
  const end = offsets[page+1];
  const lines = content.slice(offsets[page], end === undefined ? undefined : end-1).split("\n");
  return {lines, start:page*sourcePageSize+1, total};
}

// Workspace polling shouldn't rebuild a link for every line of an unchanged preview.
const CitedSource = memo(function CitedSource({content, line, project, path, chat}: {content:string; line?:number; project:string; path:string; chat?:string}) {
  const target = useRef<HTMLElement>(null);
  const {lines, start, total} = useMemo(() => sourcePage(content, line), [content,line]);
  const last = start + lines.length - 1;
  const href = (n:number) => routeHash({view:"files",project,chat,path,line:n});
  const entry = line && line >= start && line <= last ? line : start;
  const [cursor,setCursor] = useState(entry);
  useLayoutEffect(() => {
    setCursor(entry);
    if (!target.current) return;
    target.current.focus({preventScroll:true});
    target.current.scrollIntoView({block:"nearest"});
  }, [entry, line, content]);
  const digits = String(total).length;
  function moveLine(event: React.KeyboardEvent<HTMLPreElement>) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const current = event.target as HTMLElement;
    if (!current.matches(".source-line, mark")) return;
    const n = Number(current.dataset.line || entry);
    const next = event.key === "ArrowUp" ? n-1 : event.key === "ArrowDown" ? n+1
      : event.key === "Home" ? start : event.key === "End" ? last : undefined;
    if (next === undefined) return;
    const link = event.currentTarget.querySelector<HTMLAnchorElement>(`a[data-line="${next}"]`);
    if (!link) return;
    event.preventDefault();
    setCursor(next);
    link.focus();
  }
  return <>
    {line && line > total ? <p role="status">Line {line} is outside this preview.</p> : null}
    {total > sourcePageSize && <nav className="source-pages meta" aria-label="Source pages">
      {start > 1 && <a href={href(start-sourcePageSize)}>Previous lines</a>}
      <span>Lines {start}–{last} of {total}</span>
      {last < total && <a href={href(last+1)}>Next lines</a>}
    </nav>}
    <pre tabIndex={0} aria-label="File contents" className="numbered-source" onKeyDown={moveLine}
      aria-description="Tab to a line link, then use the arrow keys to choose a line and Enter to open it."><code>{lines.map((text,i) => {
      const n = start+i;
      return <Fragment key={n}>
        <a className="source-line" href={href(n)} tabIndex={n === cursor ? 0 : -1}
          data-line={n} style={{width:digits+"ch"}} aria-label={"Link to line "+n} title={"Line "+n+" · Copy link from the context menu"}/>
        {line === n ? <mark ref={target} tabIndex={-1} aria-label={"Line " + n}>{text || " "}</mark> : text}
        {n < total && "\n"}
      </Fragment>;
    })}</code></pre>
  </>;
});
function FileBrowser({ project, initialPath, initialLine }: { project: Project; initialPath: string; initialLine?:number }) {
  const position = useContext(InspectorPosition);
  const [dir, setDir] = useState(position?.files?.dir ?? initialPath.split("/").slice(0, -1).join("/"));
  const [file, setFile] = useState(position?.files?.file ?? (initialPath.endsWith("/") ? "" : initialPath));
  const [raw, setRaw] = useState(position?.files?.raw ?? !!initialLine);
  useLayoutEffect(()=>{ if (position) position.files = {dir,file,raw}; },[position,dir,file,raw]);
  const markdown = /\.(md|markdown)$/i.test(file);
  const [revision, refresh] = useState(0);
  const list = useRead<Listing>(project, "/files?path=" + encodeURIComponent(dir), revision);
  const body = useRead<FileResult>(project, file ? "/file?path=" + encodeURIComponent(file) : null, revision);
  const components = dir.split("/").filter(Boolean);
  function openDir(path: string) { setFile(""); setDir(path); }
  return <section className="project-surface" aria-label="Project files">
    <header className="project-surface-head"><nav className="directory-crumbs" aria-label="Project folders"><button onClick={() => openDir("")} aria-current={!dir ? "location" : undefined}><Folder />{project.name}</button>
      {components.map((part, i) => <span key={i}><ChevronRight /><button className="mono"
        aria-current={i === components.length - 1 ? "location" : undefined}
        onClick={() => openDir(components.slice(0,i+1).join("/"))}>{displayPath(part)}</button></span>)}
    </nav><IconButton label="Refresh files" icon={RotateCw} onClick={() => refresh(n => n + 1)} /></header>
    {list?.data ? <>
      {list.data.entries.length ? <div className="project-entry-list" aria-label="Folder entries">
        {list.data.entries.map(entry => <button key={entry.path} aria-current={file === entry.path ? "true" : undefined}
          onClick={() => { setRaw(false); if (entry.kind === "directory") openDir(entry.path); else setFile(entry.path); }}>
          {entry.kind === "directory" ? <Folder /> : <FileText />}<code>{displayPath(entry.name)}</code>
          {entry.kind === "directory" ? <ChevronRight /> : entry.size != null && <small>{bytes(entry.size)}</small>}
        </button>)}
      </div> : <p className="meta">No viewable files in this folder.</p>}
      {list.data.truncated && <p className="meta">Showing the first {list.data.entries.length} entries.</p>}
    </> : <Loading error={list?.error} />}
    {file && <section className="project-file-body" aria-label="Selected file">
      <header><h4><code>{displayPath(file)}</code></h4>{markdown && body?.data && !body.data.binary ?
        <button className="file-view-source" aria-pressed={raw} onClick={() => setRaw(v => !v)}>Source</button> :
        body?.data?.size != null && <small>{bytes(body.data.size)}</small>}</header>
      {body?.data ? body.data.binary ? <p className="meta">Binary file. A text preview is unavailable.</p> : <>
        {body.data.content && markdown && !raw ? <article className="markdown file-document" aria-label="File contents">
          <Markdown remarkPlugins={[remarkGfm]} components={{
            img:({alt}) => alt ? <span>{alt}</span> : null,
            a:({href,children}) => <PreviewLink href={href} projectId={project.id} worktreeChatId={project.worktree_chat_id}>{children}</PreviewLink>,
          }}>{body.data.content}</Markdown>
        </article> : body.data.content ? <CitedSource content={body.data.content} line={file === initialPath ? initialLine : undefined} project={project.id} chat={project.worktree_chat_id} path={file}/> : <p className="meta">Empty file.</p>}
        {body.data.truncated && <p className="meta">This preview contains only the beginning of the file.</p>}
      </> : <Loading error={body?.error} />}
    </section>}
  </section>;
}

type Discuss = (text: string) => void;

function ChangePreview({ result, path, scope, comparison, onDraft }: {
  result: FileResult; path: string; scope: Scope; comparison?: Comparison; onDraft?: Discuss;
}) {
  const hunks = useMemo(() => {
    if (result.preview_only || result.binary) return [];
    const markers = [...result.content.matchAll(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@[^\n]*/gm)];
    return markers.map((marker, i) => ({ line: marker[1], text: result.content.slice(marker.index, markers[i + 1]?.index) }));
  }, [result]);
  const position = useContext(InspectorPosition);
  const [chosen, setChosen] = useState(()=>{
    const saved = position?.hunk;
    return saved?.path === path && saved.scope === scope ? hunks.findIndex(h=>h.text === saved.text) : -1;
  });
  const [copyNotice,setCopyNotice] = useState("");
  const hunk = hunks[chosen];
  useEffect(() => { setCopyNotice(""); }, [chosen,result]);
  const text = hunk?.text ?? result.content;
  const links = useMemo(() => [...new Set(sourceURLs(text).map(url => evidenceURL(url)?.href).filter((url): url is string => !!url))], [text]);
  function discuss() {
    const limit = 6000;
    const details = scope + (comparison ? ", " + comparison.from_oid.slice(0, 10) + "…" + comparison.to_oid.slice(0, 10) : "");
    const heading = "Review " + path + " (" + details + (hunk ? ", hunk at line " + hunk.line : "") + ").";
    const excerpt = text.slice(0, limit).trimEnd().split("\n").map(line => "> " + line).join("\n");
    const note = text.length > limit || result.truncated ? "\n[Partial preview]" : "";
    onDraft?.(heading + (result.binary ? "\nBinary change." : text ? "\n\n" + excerpt + note : ""));
  }
  return <>
    <div className="change-discuss">
      {hunks.length > 1 && <label>Show<select aria-label="Diff hunk" value={chosen} onChange={e => {
        const index=Number(e.target.value);
        if (position) position.hunk = hunks[index] && {path,scope,text:hunks[index].text};
        setChosen(index);
      }}>
        <option value={-1}>All {hunks.length} hunks</option>
        {hunks.map((h, i) => <option key={i} value={i}>Hunk {i + 1} · line {h.line}</option>)}
      </select></label>}
      {text && !result.binary && <button className="secondary" aria-label={hunk ? "Copy hunk" : "Copy visible change"}
        title={hunk ? "Copy hunk" : "Copy visible change"} onClick={async () => {
          try { await navigator.clipboard.writeText(text); setCopyNotice("Copied"); }
          catch { setCopyNotice("Select the text to copy this change."); }
        }}><Copy aria-hidden="true"/></button>}
      {copyNotice && <span className="meta" role="status">{copyNotice}</span>}
      {onDraft && <button className="secondary" onClick={discuss} title="Add the visible change to your chat draft"><MessageSquarePlus aria-hidden="true"/>{hunk ? "Discuss hunk" : "Discuss change"}</button>}
    </div>
    {result.binary ? <p className="meta">Binary change. A text diff is unavailable.</p> : result.preview_only
      ? <pre tabIndex={0} aria-label="File excerpt"><code>{text}</code></pre>
      : text ? <DiffBlock text={text} /> : <p className="meta">{scope === "untracked" ? "Empty file." : "No text changes in this scope."}</p>}
    {result.truncated && <p className="meta">{result.preview_only ? "Showing the first 160 KB of the new file." : "Showing the first part of the patch."}</p>}
    {links.length > 0 && <details className="change-links"><summary>Links in this change ({links.length})</summary>
      {links.map(url => <div key={url}><PreviewLink href={url}>{url}</PreviewLink></div>)}</details>}
  </>;
}

export function ProjectDiffSurface({ project, initialPath = "", onDraft }: SurfaceProps & {onDraft?: Discuss}) {
  return project ? <GitDiff key={JSON.stringify([project.id,project.worktree_chat_id,initialPath])} project={project} initialPath={initialPath} onDraft={onDraft}/> : <NoProject />;
}
function GitDiff({ project, initialPath, onDraft }: { project: Project; initialPath: string; onDraft?: Discuss }) {
  const position = useContext(InspectorPosition);
  const [selection, select] = useState<Selection>(position?.changes?.selection ?? {path: initialPath});
  const [filter, setFilter] = useState(position?.changes?.filter ?? "");
  const [revision, refresh] = useState(0);
  const [viewed,setViewed] = useState<Record<string,string>>({});
  const [fingerprint,setFingerprint] = useState<{file:FileResult; value:string}>();
  const diffId = useId();
  const [baseRef, setBaseRef] = useState(position?.changes?.baseRef ?? "");
  useLayoutEffect(()=>{ if (position) position.changes = {selection,filter,baseRef}; },[position,selection,filter,baseRef]);
  const working = useRead<Changes>(project, "/changes", revision);
  const compared = useRead<Changes>(project, baseRef ? "/changes?base=" + encodeURIComponent(baseRef) : null, revision);
  const listing = baseRef ? compared : working;
  const changes = listing?.data;
  const entries = groups.flatMap(([scope]) => (changes?.groups[scope] || []).map(item => ({ ...item, scope })));
  const query = filter.trim().normalize("NFC").toLowerCase();
  const visible = query ? entries.filter(item => [item.path, item.previous_path].some(path => path && displayPath(path).normalize("NFC").toLowerCase().includes(query))) : entries;
  const active = entries.find(item => item.path === selection.path && (!selection.scope || item.scope === selection.scope));
  const file = useRead<FileResult>(project, active ? "/diff?path=" + encodeURIComponent(active.path) + "&scope=" + active.scope
    + (baseRef ? "&base=" + encodeURIComponent(baseRef) : "") : null, revision);
  const comparison = changes?.comparison;
  const outdated = comparison && file?.data?.comparison && (comparison.from_oid !== file.data.comparison.from_oid || comparison.to_oid !== file.data.comparison.to_oid);
  const result=file?.data;
  const activeKey=active && JSON.stringify([active.scope, active.path]);
  useEffect(() => {
    if (!result || !activeKey || result.truncated || result.preview_only || result.binary || !crypto.subtle) return;
    let current=true;
    void crypto.subtle.digest("SHA-256",new TextEncoder().encode(result.content)).then(digest=>{
      if (!current) return;
      const value=Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,"0")).join("");
      setFingerprint({file:result,value});
      setViewed(old=>{
        if (!old[activeKey] || old[activeKey]===value) return old;
        const next={...old}; delete next[activeKey]; return next;
      });
    });
    return ()=>{current=false;};
  },[result,activeKey]);
  const patchId=fingerprint?.file===result ? fingerprint?.value : undefined;
  const reviewed=entries.filter(item=>viewed[JSON.stringify([item.scope,item.path])]).length;
  return <section className="project-surface" aria-label="Project changes">
    <header className="project-surface-head">
      {working?.data?.is_git ? <label className="project-comparison">Compare
        <select value={baseRef} onChange={e => {setBaseRef(e.target.value); setViewed({}); select({path: ""});}}>
          <option value="">Working tree</option>
          {working.data.branches?.refs.map(ref => <option key={ref.id} value={ref.id}>Changes vs {ref.name}</option>)}
        </select>
      </label> : <span />}
      <div className="change-review-count">{entries.length>0 && <small>{reviewed} of {entries.length} viewed</small>}
        <IconButton label="Refresh changes" icon={RotateCw} onClick={() => {setViewed({}); refresh(n => n + 1);}}/>
      </div>
    </header>
    {project.worktree_chat_id && !comparison && working?.data?.branches?.head &&
      <p className="meta">Chat branch <code>{working.data.branches.head}</code></p>}
    {comparison && <p className="meta">Committed changes on <code>{comparison.head || comparison.to_oid.slice(0, 10)}</code> since its common ancestor with <code>{comparison.base}</code> (<code>{comparison.from_oid.slice(0, 10)}</code>).</p>}
    {working?.data?.branches?.truncated && <p className="meta">Showing the first available branch references.</p>}
    {!changes ? <Loading error={listing?.error} /> : !changes.is_git ? <p className="meta">This project does not use Git.</p>
      : !entries.length ? <p className="meta">{comparison ? "No committed changes from this common ancestor." : "No changes to viewable project files."}</p> : <>
      <div className="change-filter"><Search aria-hidden="true"/><input type="text" aria-label="Filter changed files" placeholder="Filter changed files…" value={filter} onChange={e => setFilter(e.target.value)} />
        {filter && <button aria-label="Clear file filter" onClick={() => setFilter("")}><X aria-hidden="true"/></button>}
      </div>
      {query && <p className="meta" role="status">{visible.length ? visible.length + (visible.length === 1 ? " matching change" : " matching changes") : "No changed files match this filter."}</p>}
      {groups.map(([scope, name]) => {
        const items = visible.filter(item => item.scope === scope);
        return items.length > 0 && <section key={scope} className="project-change-group" aria-label={name}>
        <h4>{name}<small>{items.length}</small></h4>
        <div className="project-entry-list">{items.map(item => {
          const open = active?.scope === scope && active.path === item.path;
          return <Fragment key={item.path}><button aria-expanded={open} aria-controls={open ? diffId : undefined}
            onClick={() => select(open ? {path:""} : {scope, path:item.path})}>
            <ChevronRight className="disclosure-mark" aria-hidden="true" />
            <code className="project-git-status" title={gitStatus[item.status] || item.status} aria-label={gitStatus[item.status] || item.status}><span>{item.status}</span><span>{gitStatus[item.status] || item.status}</span></code>
            <code>{item.previous_path && <>{displayPath(item.previous_path)} → </>}{displayPath(item.path)}</code>{viewed[JSON.stringify([scope,item.path])] && <Check aria-label="Viewed" />}<LineStats {...(open && file?.data ? file.data : item)} />
          </button>
          {open && <section className="project-file-body project-inline-diff" id={diffId} aria-label={name + " diff for " + displayPath(item.path)}>
            {outdated ? <p role="status">The branch changed. Refresh to compare the new revisions.</p> : !file?.data ? <Loading error={file?.error} /> :
              <>{activeKey && patchId && <label className="change-viewed" title="Mark the complete file change as viewed"><input aria-label={"Viewed " + displayPath(item.path)} type="checkbox" checked={viewed[activeKey]===patchId}
                onChange={event=>{
                  const checked=event.target.checked;
                  setViewed(old=>{const next={...old}; if (checked) next[activeKey]=patchId; else delete next[activeKey]; return next;});
                }}/> Viewed</label>}
                <ChangePreview key={revision} result={file.data} path={item.path} scope={scope} comparison={comparison} onDraft={onDraft}/>
              </>}
          </section>}
          </Fragment>;
        })}</div>
      </section>; })}
      {changes.truncated && <p className="meta">Showing a partial list of changes.</p>}
      {changes.raw_files && <p className="meta">Repository clean filters are disabled for this view.</p>}
      {selection.path && !active && <p className="meta">The selected change is no longer in this list.</p>}
    </>}
  </section>;
}
