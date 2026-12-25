import { WorkspaceBrowser } from "./WorkspaceBrowser";
import { AttachmentPreview, ShowImagePreviews } from "./AttachmentPreview";
import type { CaptureDestination } from "./Appshot";
import { assetPath, browserReport, projectImageUrl, RunBrowserEvidence } from "./RunBrowserEvidence";
import type { Run } from "./types";
import { evidenceURL } from "./previewUrls";
import { Activity, BookOpen, ClipboardList, ExternalLink, FileDiff, FilePenLine, Files, Images, ListChecks, SquareTerminal, X } from "lucide-react";
import {
  createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState,
  type CSSProperties, type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { DiffBlock, IconButton } from "./controls";
import { clampWidth, PaneDivider, usePaneWidth, type SavePaneWidth } from "./PaneDivider";
import "./inspector.css";

type Source = { id: string; title: string; opener: HTMLElement | null; workspace?: boolean; preserveFocus?: boolean; scope?: string };
type InspectorContext = {
  source: Source | null;
  workspace: Source | null;
  target: HTMLDivElement | null;
  workspaceTarget: HTMLDivElement | null;
  headerTarget: HTMLDivElement | null;
  show: (source: Source) => void;
  close: (expected?: Source | null) => void;
  release: (id: string) => void;
};
const Inspector = createContext<InspectorContext | null>(null);

const SidebarHandle = createContext<ReactNode>(null);
export function NavigationDivider() {
  return useContext(SidebarHandle);
}
type LayoutProps = {
  children: ReactNode;
  navigationVisible?: boolean;
  sidebarWidth?: number | null;
  inspectorWidth?: number | null;
  saveWidth?: SavePaneWidth;
};
export function InspectorLayout(props: LayoutProps) {
  const parent = useContext(Inspector);
  return parent ? props.children : <WorkbenchFrame {...props} />;
}
function WorkbenchFrame({ children, navigationVisible, sidebarWidth, inspectorWidth, saveWidth }: LayoutProps) {
  const [workspace, setWorkspace] = useState<Source | null>(null);
  const [detail, setDetail] = useState<Source | null>(null);
  const source = detail || workspace;
  const [target, setTarget] = useState<HTMLDivElement | null>(null);
  const [workspaceTarget, setWorkspaceTarget] = useState<HTMLDivElement | null>(null);
  const [headerTarget, setHeaderTarget] = useState<HTMLDivElement | null>(null);
  const [small, setSmall] = useState(() => matchMedia("(max-width: 879px)").matches);
  const frame = useRef<HTMLDivElement>(null);
  const panelId = useId();
  const [availableWidth, setAvailableWidth] = useState(window.innerWidth);
  const [resizing, setResizing] = useState<"sidebar" | "inspector" | null>(null);
  const nav = usePaneWidth("sidebar_width", sidebarWidth, availableWidth <= 900 ? 222 : 256, saveWidth);
  const inspector = usePaneWidth("inspector_width", inspectorWidth, 420, saveWidth);
  const docked = Boolean(source) && !small;
  const minNav = 192, minInspector = 320, divider = 8;
  // Reserve space for the chat. A smaller window only changes the displayed widths.
  const paneBudget = availableWidth - 360 - (docked ? divider : 0);
  const navLimit = Math.max(minNav, Math.min(480, paneBudget - (docked ? minInspector : 0)));
  const navWidth = clampWidth(nav.width, minNav, navLimit);
  const maxInspector = Math.max(minInspector, Math.min(840, paneBudget - (navigationVisible ? navWidth : 0)));
  const width = clampWidth(inspector.width, minInspector, maxInspector);
  const maxNav = Math.max(minNav, Math.min(navLimit, paneBudget - (docked ? width : 0)));
  useLayoutEffect(() => {
    const el = frame.current;
    if (!el) return;
    const update = () => setAvailableWidth(el.clientWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const dialog = useRef<HTMLDialogElement>(null);
  const header = useRef<HTMLHeadingElement>(null);
  // Keep live surfaces mounted when a resize moves the pane into its modal sheet.
  const [panelBody] = useState(() => {
    const body = document.createElement("div");
    body.className = "inspector-frame-body";
    return body;
  });
  const dock = useCallback((node: HTMLElement | null) => {
    if (node) node.appendChild(panelBody);
  }, [panelBody]);
  const dockSheet = useCallback((node: HTMLDialogElement | null) => {
    dialog.current = node;
    dock(node);
  }, [dock]);
  const sourceRef = useRef(source);
  const restoreFocus = useRef<HTMLElement | null>(null);
  sourceRef.current = source;
  const show = useCallback((next: Source) => {
    restoreFocus.current = null;
    if (next.workspace) { setWorkspace(next); setDetail(null); }
    else setDetail(next);
  }, []);
  const release = useCallback((id: string) => {
    setDetail(old => old?.id === id ? null : old);
    setWorkspace(old => old?.id === id ? null : old);
  }, []);
  const close = useCallback((expected?: Source | null) => {
    const current = sourceRef.current;
    if (!current || (expected !== undefined && current !== expected)) return;
    restoreFocus.current = current.opener;
    if (current.workspace || !workspace) dialog.current?.close();
    release(current.id);
  }, [release, workspace]);
  useEffect(() => {
    const media = matchMedia("(max-width: 879px)");
    const changed = () => setSmall(media.matches);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, []);
  useLayoutEffect(() => {
    if (!source) return;
    const modal = dialog.current;
    if (modal && !modal.open) modal.showModal();
    return () => { if (modal?.open) modal.close(); };
  }, [source?.id, small]);
  useLayoutEffect(() => {
    if (source?.id && (!source.preserveFocus || (small && !panelBody.contains(document.activeElement)))) {
      header.current?.focus({ preventScroll: true });
    }
  }, [source?.id, source?.title, small, panelBody]);
  useLayoutEffect(() => {
    // The launcher is hidden until React closes the panel. Restore it in the
    // same paint so a subsequent keystroke keeps its intended focus target.
    const opener = restoreFocus.current;
    restoreFocus.current = null;
    if (opener?.isConnected && !opener.closest("[hidden], [inert]")) opener.focus({preventScroll:true});
  }, [source]);
  useEffect(() => {
    if (!source || small) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("dialog[open]")) return;
      if (event.target instanceof Element && event.target.closest(".xterm")) return;
      event.preventDefault(); close();
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [source, small, close]);
  const contents = source && <>
    <div className="inspector-header">
      <div className="inspector-heading"><span className="eyebrow">{source.scope || "Inspector"}</span><h2 ref={header} tabIndex={-1} title={source.title}>{source.title}</h2></div>
      <div className="inspector-tools" ref={setHeaderTarget} />
      <IconButton label="Close inspector" icon={X} onClick={() => close()} />
    </div>
    <div className="inspector-target" hidden={!source.workspace} inert={!source.workspace} ref={setWorkspaceTarget} />
    <div className="inspector-target" hidden={!!source.workspace} ref={setTarget} />
  </>;
  const context = useMemo(() => ({ source, workspace, target, workspaceTarget, headerTarget, show, close, release }),
    [source, workspace, target, workspaceTarget, headerTarget, show, close, release]);
  const sidebarHandle = navigationVisible && <PaneDivider side="sidebar" controls="workspace-navigation"
    width={navWidth} min={minNav} max={maxNav} preview={nav.setPreview} commit={nav.commit}
    onDrag={active => setResizing(active ? "sidebar" : null)} />;
  return <Inspector.Provider value={context}>
    <div ref={frame} className={"inspector-layout" + (docked ? " with-inspector" : "")}
      data-resizing={resizing ?? undefined}
      style={{ "--sidebar-width": navWidth + "px", "--inspector-width": width + "px" } as CSSProperties}>
      <div className="inspector-main"><SidebarHandle.Provider value={sidebarHandle}>{children}</SidebarHandle.Provider></div>
      {source && (small
        ? <dialog className="inspector-sheet" aria-label="Inspector" ref={dockSheet} onCancel={e => {
          e.preventDefault();
          if (!document.activeElement?.closest(".xterm")) close();
        }} />
        : <>
          <PaneDivider side="inspector" controls={panelId} width={width} min={minInspector} max={maxInspector}
            preview={inspector.setPreview} commit={inspector.commit} onDrag={active => setResizing(active ? "inspector" : null)} />
          <aside id={panelId} className="inspector-side" aria-label="Inspector" ref={dock} />
        </>)}
      {source && createPortal(contents, panelBody)}
    </div>
  </Inspector.Provider>;
}

export function useInspectorSource(title: string, workspace = false) {
  const context = useContext(Inspector);
  const owner = useId();
  const release = context?.release;
  useEffect(() => () => release?.(owner), [owner, release]);
  const active = context?.source?.id === owner;
  return {
    active,
    visible: !!context?.source,
    release: () => context?.release(owner),
    close: () => { if (active) context.close(context.source); },
    open: (opener: HTMLElement, heading = title, scope?: string, preserveFocus = false) => context?.show({ id: owner, title: heading, opener, workspace, scope, preserveFocus }),
    toggle: (opener: HTMLElement) => active ? context.close(context.source) : context?.show({ id: owner, title, opener }),
    header: (children: ReactNode) => (active || workspace) && context?.headerTarget ? createPortal(children, context.headerTarget) : null,
    panel: (children: ReactNode) => {
      if (workspace && context?.workspace?.id === owner && context.workspaceTarget)
        return createPortal(children, context.workspaceTarget);
      return active && context?.target ? createPortal(children, context.target) : null;
    },
  };
}

const sectionIcons = {
  Changes: FileDiff, "Run changes": Files, Proposal: FilePenLine, Plan: ListChecks,
  Output: SquareTerminal, Evidence: ClipboardList, Activity, Memory: BookOpen, Previews: Images,
};
export type InspectorTab = { label: keyof typeof sectionIcons; content: ReactNode };
export function InspectorTabs({ tabs, initial, footer }: {
  tabs: InspectorTab[]; initial?: InspectorTab["label"]; footer?: ReactNode;
}) {
  const id = useId();
  const [chosen, setChosen] = useState<InspectorTab["label"]>();
  const current = tabs.find(tab => tab.label === chosen) || tabs.find(tab => tab.label === initial) || tabs[0];
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  return <>
      <div role="tablist" id={id + "-tabs"}
        aria-label="Inspector sections" aria-orientation="horizontal" className="inspector-tabs">
      {tabs.map(({ label }, i) => {
        const Icon = sectionIcons[label];
        return <button type="button" key={label} id={id + "-tab-" + i} role="tab" aria-label={label} title={label} aria-selected={current.label === label}
        aria-controls={id + "-panel-" + i} tabIndex={current.label === label ? 0 : -1}
        ref={el => { buttons.current[i] = el; }} onClick={() => setChosen(label)}
        onKeyDown={e => {
          const next = { ArrowLeft: (i + tabs.length - 1) % tabs.length, ArrowRight: (i + 1) % tabs.length, Home: 0, End: tabs.length - 1 }[e.key];
          if (next == null) return;
          e.preventDefault();
          setChosen(tabs[next].label);
          const button = buttons.current[next];
          button?.focus({preventScroll:true});
          button?.scrollIntoView({block:"nearest", inline:"nearest"});
        }}><Icon aria-hidden="true" /></button>;
      })}
      </div>
    {tabs.map((tab, i) => <section key={tab.label} className="inspector-content" id={id + "-panel-" + i} role="tabpanel"
      aria-labelledby={id + "-tab-" + i} hidden={current.label !== tab.label} tabIndex={0}>
      {current.label === tab.label && tab.content}
    </section>)}
    {footer && <div className="inspector-footer">{footer}</div>}
  </>;
}

export function BrowserPreview({destination, defaultProfile, request, openProjectTerminal}: {openProjectTerminal?:(button:HTMLButtonElement)=>void; request?:import("./types").BrowserRequest|null; destination:CaptureDestination; defaultProfile?:"private"|"saved"}) {
  return <WorkspaceBrowser openProjectTerminal={openProjectTerminal} request={request} destination={destination} defaultProfile={defaultProfile}/>;
}

function patchFileName(patch: string) {
  const header = patch.split(/^(?:@@ |GIT binary patch\r?$)/m, 1)[0];
  const unquote = (name: string) => name.replace(/^"(.*)"$/, "$1");
  const moved = header.match(/^(?:rename|copy) to ([^\r\n]+)/m)?.[1];
  if (moved) return unquote(moved);
  const after = header.match(/^\+\+\+ ([^\t\r\n]+)/m)?.[1];
  const before = header.match(/^--- ([^\t\r\n]+)/m)?.[1];
  const file = after && after !== "/dev/null" ? after : before;
  if (file) return unquote(file).replace(/^[ab]\//, "");

  // Binary and mode-only changes omit the unified headers. For these Git repeats
  // the same path twice, so the midpoint also works for names containing " b/".
  const pair = header.match(/^diff --git ([^\r\n]+)/m)?.[1];
  if (pair) {
    const middle = Math.floor(pair.length / 2);
    const from = unquote(pair.slice(0, middle));
    const to = unquote(pair.slice(middle + 1));
    if (pair[middle] === " " && from.startsWith("a/") && to === "b/" + from.slice(2)) return to.slice(2);
  }
}

export function PatchFiles({ text, path }: { text: string; path?: string }) {
  // Keep each original slice, including its line endings, in the copyable patch.
  const headers = [...text.matchAll(/^diff --git /gm)];
  const starts = headers.length ? headers.map(h => h.index!) : [...text.matchAll(/^--- [^\n]+\n\+\+\+ /gm)].map(h => h.index!);
  if (!starts.length) starts.push(0);
  const patches = starts.map((offset,i) => {
    const patch = text.slice(i ? offset : 0, starts[i + 1]);
    const name = patchFileName(patch) || (starts.length === 1 ? path || "Proposed changes" : "Patch " + (i+1));
    return { name, patch };
  });
  const [selected, choose] = useState(-1);
  const index = selected < patches.length ? selected : -1;
  return <div className="patch-files">
    {patches.length > 1 ? <label className="field">Changed file<select value={index} onChange={e => choose(Number(e.target.value))}>
      <option value={-1}>All changed files ({patches.length})</option>
      {patches.map((p,i) => <option value={i} key={i}>{p.name}</option>)}</select></label>
      : <div className="inspector-filename">{patches[0].name}</div>}
    <DiffBlock text={index < 0 ? text : patches[index].patch} />
  </div>;
}

function taskAttachment(href?:string, chatId?:string) {
  if (!chatId || !href) return;
  const marker = "/task-workspaces/" + chatId + "/workspace/";
  const relative = href.startsWith("task-files/") ? href.slice("task-files/".length)
    : href.startsWith("/") && href.includes(marker) ? href.split(marker).at(-1) : undefined;
  // Strip Markdown section anchors before decoding so %23 stays part of the filename.
  const path = relative?.split("#", 1)[0];
  if (!path) return;
  let file: string;
  try { file = decodeURIComponent(path); } catch { return; }
  const name = file.split("/").at(-1) || file;
  const download = "/api/chats/" + encodeURIComponent(chatId) + "/task-files?path=" + encodeURIComponent(file);
  return {name, download, preview:assetPath(path, {decode:true}) ? download + "&preview=true" : undefined};
}

export function PreviewLink({ href, children, run, chatId, projectId, messageId, worktreeChatId, image, actionOnly }: {
  href?:string; children:ReactNode; run?:Run; chatId?:string; projectId?:string; messageId?:string;
  worktreeChatId?:string; image?:boolean; actionOnly?:boolean;
}) {
  const url = href && evidenceURL(href);
  const path = href && assetPath(href, {decode:image || actionOnly});
  const inspector = useInspectorSource(url ? url.host : path || "Preview");
  const context = useContext(Inspector);
  const previews = useContext(ShowImagePreviews);
  const project = projectId || run?.project_id;
  const task = taskAttachment(href,chatId);
  function withImage(link: ReactNode) {
    if (!previews || actionOnly) return link;
    const src = task ? task.preview : image && project && path
      ? projectImageUrl(project, path, worktreeChatId || (run?.worktree ? run.chat_id || undefined : undefined)) : undefined;
    if (!src) return link;
    const title = typeof children === "string" && children.trim() ? children : task?.name || path || "Image";
    return <span className="inline-image"><AttachmentPreview src={src} title={title}/>{link}</span>;
  }
  if (task) return withImage(<a download={task.name} href={task.download}>{children}</a>);
  if ((!url && !path) || !context) return withImage(<span>{children}</span>);
  const report = browserReport(undefined,[],url ? [url.href] : []);
  if (path) report.images.push({path,title:path});
  const link = <><button className="inspector-text-link" onClick={e => inspector.open(e.currentTarget)}>
    {children}<ExternalLink size={12} aria-hidden="true" />
  </button>{inspector.panel(<InspectorTabs tabs={[{label:"Previews", content:
    <RunBrowserEvidence report={report} run={run} chatId={chatId} projectId={projectId} worktreeChatId={worktreeChatId} messageId={messageId} close={inspector.close} />
  }]} />)}</>;
  return withImage(link);
}
