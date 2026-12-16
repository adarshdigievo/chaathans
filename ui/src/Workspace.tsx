import { cadence, scheduleTime } from "./scheduleTime";
import { DestinationField, projectChoices } from "./DestinationField";
import { ProjectExperiments } from "./ProjectExperiments";
import { ProjectEditor } from "./ProjectEditor";
import { NotebookTargetField } from "./NotebookTargetField";
import { projectSuggestions } from "./Suggestions";
import { Lightbulb } from "lucide-react";
import "./watches.css";
import { RoleHelpRow } from "./RoleWatchHelp";
import { ReportLink } from "./ReportLink";
import { ProjectMeetingReminders } from "./ProjectMeetingReminders";
import { ProjectCheckFields, type CheckDraft } from "./ProjectCheckFields";
import { ProjectCues } from "./ProjectCues";
import { AgentWorkPreferences } from "./AgentWorkPreferences";
import { attentionItems, chatRoute, chatSignals, decisionRoute, kinds, origin } from "./attention";
import { experimentReviews } from "./experimentReview";
import { ChatSignal } from "./ChatSignal";
import { ChatTime } from "./ChatTime";
import { BoardLaneHeading } from "./BoardLaneHeading";
import { HostFolderChooser, RepositoryInput, ProjectSourcePicker, type ProjectSource } from "./ProjectPicker";
import { ReviewProfiles } from "./ReviewProfiles";
import { chatSections, listOptions, ListHeading } from "./ListOrder";
import { reviewerProfiles } from "./types";
import {
ArrowRight,
ArrowLeft,
Bell,
FlaskConical,
FileText,
GitPullRequest,
Tag,
ChevronDown,
ChevronRight,
CircleCheck,
CircleHelp,
CirclePause,
Clock3,
CircleSlash,
CircleX,
Radio,
Folder,
FolderOpen,
MessageSquare,
LoaderCircle,
Pause,
Pencil,
Play,
Plus,
Trash2,
RefreshCw
} from "lucide-react";
import { useEffect,useId,useLayoutEffect,useRef,useState,type FormEvent } from "react";
import { DisclosureSummary, Dialog,Empty,Field } from "./controls";
import { AgentFields } from "./Settings";
import {
api,
chatActivityAt,
asText,
providerName,
activeRun,
runStatusLabel,
relative,
type Chat,
type Project,
type Route,
type State,
type Extension,
type NotebookTarget,
type Watch
} from "./types";
export type Actions = {
  go: (r: Route) => void;
  sync: () => void;
  toast: (s: string) => void;
};
export type PaneProps = { data: State; project?: Project; actions: Actions };
export function ProjectDialog({
  close,
  done,
  sourceChat = false,
}: {
  close: () => void;
  done: (p: Project, projects?: Project[], chat?: Chat) => void;
  sourceChat?: boolean;
}) {
  const [choice, setChoice] = useState<ProjectSource | null>(sourceChat ? "open" : null);
  const mode = choice === "open" ? "open" : "clone";
  const sourceForm = useRef<HTMLFormElement>(null);
  useEffect(() => { if (choice) sourceForm.current?.querySelector("input")?.focus(); }, [choice]);
  const [path, setPath] = useState("");
  const [source, setSource] = useState("");
  const [multiple, setMultiple] = useState(false);
  const [foldersText, setFoldersText] = useState("");
  const [folderErrors, setFolderErrors] = useState<{path:string; detail:string}[]>([]);
  const [opened, setOpened] = useState<Project[]>([]);
  const paths = [...new Set(foldersText.split("\n").map(line=>line.trim()).filter(Boolean))];
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [browsing, setBrowsing] = useState<"source" | "destination" | null>(null);
  const browseSource = useRef<HTMLButtonElement>(null);
  const browseDestination = useRef<HTMLButtonElement>(null);
  const returnFocusTo = useRef<typeof browsing>(null);
  useLayoutEffect(() => {
    if (browsing || !returnFocusTo.current) return;
    const button = returnFocusTo.current === "source" ? browseSource : browseDestination;
    returnFocusTo.current = null;
    button.current?.focus();
  }, [browsing]);
  const touchedPath = useRef(false);
  useEffect(() => {
    if (!sourceChat) return;
    let current = true;
    api<{path:string|null; repository:string}>("/project-picker/chaathans-source").then(result=>{
      if (!current) return;
      setSource(result.repository);
      if (!touchedPath.current && result.path) setPath(result.path);
    }).catch(e=>{if(current) setError(asText(e));});
    return ()=>{current=false;};
  }, [sourceChat]);

  function endBrowse(folder?: string) {
    if (folder) (browsing === "source" ? setSource : setPath)(folder);
    returnFocusTo.current = browsing;
    setBrowsing(null);
  }
  async function browse(target: "source" | "destination") {
    touchedPath.current = true;
    setError("");
    if (!sourceChat && mode === "open" && target === "destination" && window.chaathansDesktop?.pickFolders) {
      try {
        const picked = await window.chaathansDesktop.pickFolders();
        if (picked.length > 1 || multiple) {
          if (picked.length) {setMultiple(true); setFoldersText(picked.join("\n")); setFolderErrors([]);}
        } else if (picked.length) setPath(picked[0]);
      } catch (e) { setError(asText(e)); }
      return;
    }
    if (!window.chaathansDesktop?.pickFolder) {
      setBrowsing(target);
      return;
    }
    try {
      const folder = await window.chaathansDesktop.pickFolder();
      if (folder) (target === "source" ? setSource : setPath)(folder);
    } catch (e) {
      setError(asText(e));
    }
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (pending) return;
    setPending(true);
    setError("");
    try {
      if (sourceChat) {
        const result = await api<{project:Project;chat:Chat}>("/projects/source-chat", "POST", {path:path.trim(), mode});
        done(result.project, [result.project], result.chat);
        return;
      }
      if (mode === "open" && multiple) {
        const successes = new Map(opened.map(p=>[p.id,p]));
        const failures: {path:string; detail:string}[] = [];
        for (let index = 0; index < paths.length; index += 128) {
          try {
            const result = await api<{projects:Project[]; errors:typeof failures}>("/projects/open-folders","POST",{
              paths:paths.slice(index,index+128),
            });
            for (const p of result.projects) successes.set(p.id,p);
            failures.push(...result.errors);
          } catch (error) {
            setFoldersText([...failures.map(f=>f.path), ...paths.slice(index)].join("\n"));
            setFolderErrors(failures);
            setOpened([...successes.values()]);
            throw error;
          }
        }
        const projects = [...successes.values()];
        setOpened(projects);
        setFolderErrors(failures);
        if (failures.length) setFoldersText(failures.map(f=>f.path).join("\n"));
        else if (projects.length) done(projects[0],projects);
        return;
      }
      done(await api<Project>("/projects", "POST", {
        path: path.trim(),
        mode,
        ...(mode === "clone" ? { source: choice === "github" ? source.trim().replace(/\s*\/\s*/g, "/") : source.trim() } : {}),
      }));
    } catch (e) {
      setError(asText(e));
    } finally {
      setPending(false);
    }
  }
  return (
    <Dialog title={browsing ? "Choose a folder" : sourceChat ? "Customize Chaathans source" : "Add project"} onClose={browsing ? () => endBrowse() : close} closeDisabled={pending}>
      {browsing ? <HostFolderChooser initial={browsing === "source" ? source : path} choose={endBrowse} cancel={() => endBrowse()} /> :
        !choice ? <ProjectSourcePicker choose={setChoice}/> :
        <form ref={sourceForm} onSubmit={submit}>
          {sourceChat ? <Field label="Source checkout">
            <select value={choice} disabled={pending} onChange={e=>{
              touchedPath.current=true; setChoice(e.target.value as ProjectSource); setPath(""); setError("");
            }}>
              <option value="open">Use a local checkout</option>
              <option value="url">Clone from GitHub</option>
            </select>
          </Field> : <button type="button" className="project-source-back" disabled={pending} onClick={() => {setChoice(null);setSource("");setPath("");setError("");setMultiple(false);setFoldersText("");setFolderErrors([]);setOpened([]);}}>
            <ArrowLeft aria-hidden="true"/> Project sources
          </button>}
          {choice === "github" && <RepositoryInput value={source} change={setSource} />}
          {choice === "url" && <Field label="Repository URL">
            <input type="url" pattern="https://.+" value={source} readOnly={sourceChat} required autoComplete="off" spellCheck={false} onChange={e=>setSource(e.target.value)} placeholder="https://github.com/owner/repository"/>
          </Field>}
          {choice === "local-clone" && <div className="field">
            <label htmlFor="source-folder">Source repository folder</label>
            <div className="input-line">
              <input id="source-folder" value={source} required autoComplete="off" spellCheck={false}
                onChange={e=>setSource(e.target.value)} placeholder="/path/to/repository"/>
              <button ref={browseSource} className="secondary" type="button" aria-label="Browse source folder" disabled={pending} onClick={()=>browse("source")}>Browse</button>
            </div>
          </div>}
          {multiple && mode === "open" ? <div className="field">
            <label htmlFor="project-folders">Project folders</label>
            <textarea id="project-folders" rows={4} autoFocus readOnly={pending} value={foldersText} onChange={e=>setFoldersText(e.target.value)}
              placeholder="One folder path per line" autoComplete="off" spellCheck={false} />
            {window.chaathansDesktop?.pickFolders && <button className="secondary" type="button" disabled={pending} onClick={()=>browse("destination")}>Choose folders…</button>}
          </div> : <div className="field">
            <label htmlFor="project-folder">{mode === "clone" ? "Local destination" : "Project folder"}</label>
            <div className="input-line">
              <input id="project-folder" type="text" required data-dialog-focus value={path}
                onChange={e => { touchedPath.current=true; setPath(e.target.value); }} placeholder="/path/to/project" />
              <button ref={browseDestination} className="secondary" type="button" disabled={pending} onClick={()=>browse("destination")}>Browse</button>
            </div>
          </div>}
          {!sourceChat && mode === "open" && !multiple && <button type="button" className="chat-inline-action" disabled={pending}
            onClick={()=>{setFoldersText(path);setMultiple(true);}}>Open several folders…</button>}
          {!multiple && <p className="meta">{mode === "open" ? sourceChat ? "Select the folder that contains the Chaathans source code." : "Use an existing folder, with or without Git."
            : "Create a local copy in a new or empty destination."}</p>}
          {!!folderErrors.length && <div className="inline-error" role="alert">
            {opened.length > 0 && <p>{opened.length} {opened.length === 1 ? "project opened." : "projects opened."}</p>}
            <ul>{folderErrors.map(f=><li key={f.path}>{f.path} · {f.detail}</li>)}</ul></div>}
          {error && <p className="inline-error" role="alert">{error}</p>}
          <div className="dialog-actions">
            <button type="button" disabled={pending} onClick={()=>opened.length ? done(opened[0],opened) : close()}>{opened.length ? "Done" : "Cancel"}</button>
            <button className="primary" disabled={pending || (multiple ? !paths.length : !path.trim()) || (mode === "clone" && !source.trim())}>
              {pending ? (mode === "clone" ? "Cloning…" : "Opening…") : sourceChat ? mode === "clone" ? "Clone and open chat" : "Open source chat" : mode === "clone" ? "Clone project" : multiple ? "Open folders" : "Open project"}
            </button>
          </div>
        </form>}
    </Dialog>
  );
}
function chatList(chats: Chat[], signalFor: ReturnType<typeof chatSignals>, go: Actions["go"], reviews: ReturnType<typeof experimentReviews>) {
  return <div className="list project-chat-list">{chats.map(c => {
    const signal = signalFor(c.id);
    const review = c.experiment_run_id ? reviews.get(c.experiment_run_id) : undefined;
    return <button className="list-row" key={c.id} aria-description={signal.label}
      onClick={() => go(chatRoute(c.id, c.watch_kind === "initiative" ? undefined : signal.pending[0]))}>
      {c.watch_kind === "initiative" ? <FlaskConical aria-hidden="true"/> : c.origin === "watch" ? <Bell/> : <MessageSquare/>}
      <span className="grow">{c.title}{c.watch_kind === "initiative" && <small className="experiment-origin">Project experiment{review && " · " + review.label}</small>}</span><span className="project-chat-meta"><ChatSignal signal={signal} text={!review || signal.status === "unread"}/>
      <ChatTime className="meta" stamp={chatActivityAt(c)}/></span><ChevronRight/>
    </button>;
  })}</div>;
}
function ProjectIdentity({project,changed}: {project:Project;changed:()=>void}) {
  const [name,setName]=useState(project.name);
  const [pending,setPending]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>{setName(project.name);},[project.id,project.name]);
  async function rename(e:FormEvent) {
    e.preventDefault();
    if (pending || !name.trim() || name.trim()===project.name) return;
    setPending(true);setError("");
    try {await api("/projects/"+project.id,"PATCH",{name:name.trim()});changed();}
    catch(e){setError(asText(e));} finally {setPending(false);}
  }
  return <section className="project-identity" aria-label="Project details">
    <form className="settings-row" onSubmit={rename}><label htmlFor="project-display-name">Name</label>
      <div className="project-name-field"><input id="project-display-name" value={name} required maxLength={240}
        onKeyDown={e=>{if(e.key==="Escape" && !e.nativeEvent.isComposing){e.preventDefault();setName(project.name);}}}
        onChange={e=>setName(e.target.value)}/>
        {name.trim()!==project.name && <button className="secondary" disabled={pending || !name.trim()}>Save name</button>}</div>
    </form>
    <div className="settings-row"><strong>Checkout</strong><code className="project-path">{project.path}</code></div>
    {error && <p role="alert" className="inline-error">{error}</p>}
  </section>;
}
const standardRoles = ["Contributor", "Maintainer"];

function ProjectRole({role, save}: {role:string; save:(role:string) => void}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const select = useRef<HTMLSelectElement>(null);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { if (editing) input.current?.focus(); }, [editing]);
  function finish() {
    setEditing(false);
    select.current?.focus();
  }
  return <RoleHelpRow id="project-role-help" label={<label htmlFor="project-role">Your role</label>}>
    <div className="project-role-field">
      <div className="project-role-picker">
        <select id="project-role" aria-label="Project role" ref={select} value={editing ? "" : role}
          onChange={e => {
            const value = e.target.value;
            if (value) { setEditing(false); if (value !== role) save(value); }
            else { setDraft(standardRoles.includes(role) ? "" : role); setEditing(true); }
          }}>
          {standardRoles.map(value => <option key={value}>{value}</option>)}
          {!standardRoles.includes(role) && <option>{role}</option>}
          <option value="">Custom role…</option>
        </select>
        <ChevronDown size={15} aria-hidden="true"/>
      </div>
      {editing && <form onSubmit={event => {
        event.preventDefault();
        if (!draft.trim()) return;
        if (draft.trim() !== role) save(draft.trim());
        finish();
      }}>
        <input ref={input} aria-label="Custom project role" placeholder="Role name" maxLength={240} required value={draft}
          onChange={e => setDraft(e.target.value)} onKeyDown={e => {
            if (e.key === "Escape" && !e.nativeEvent.isComposing) { e.preventDefault(); finish(); }
          }}/>
        <div><button type="button" onClick={finish}>Cancel</button><button className="secondary" disabled={!draft.trim()}>Save role</button></div>
      </form>}
    </div>
  </RoleHelpRow>;
}

function GitHubRoleWatch({project, watch, initiativeOff, save, openWatches}: {
  project:Project; watch?:Watch; initiativeOff:boolean; save:(enabled:boolean)=>Promise<void>; openWatches:()=>void;
}) {
  const [pending, setPending] = useState<boolean | null>(null);
  const enabled = pending ?? project.github_role_watch !== false;
  const standard = standardRoles.some(role => role.toLowerCase() === project.role.toLowerCase());
  let status = "Chaathans uses a matching watch or creates one from this folder’s github.com Git remote. You can also add a repository in Watches.";
  if (!standard) status = "Custom roles use the watches you add in Watches.";
  else if (!enabled) status = "Automatic GitHub checks are off for this project.";
  else if (watch?.repository) {
    const scope = watch.inbox_mode === "maintainer" ? "Issues, pull requests and reviews on your PRs" : "Reviews on pull requests you opened";
    const state = initiativeOff ? "Paused while workspace initiative is Off."
      : !watch.enabled ? "Paused in Watches." : watch.last_error || "Watching.";
    status = scope + " in " + watch.repository + ". " + state;
  }
  return <div className="settings-row">
    <div><strong id="github-role-watch-label">Watch GitHub for my role</strong><p id="github-role-watch-status">{status}</p>
      <button type="button" className="watch-result" onClick={openWatches}>Open project watches<ArrowRight aria-hidden="true"/></button></div>
    {standard && <input type="checkbox" role="switch" aria-labelledby="github-role-watch-label" aria-describedby="github-role-watch-status"
      checked={enabled} disabled={pending !== null} onChange={async event => {
        const next = event.target.checked;
        setPending(next);
        try { await save(next); } finally { setPending(null); }
      }}/>}
  </div>;
}

export function ProjectPane({ data, project: p, actions: a, onDraft }: PaneProps & {onDraft?: (text:string)=>void}) {
  const [error, setError] = useState("");
  const [agentsOpen, setAgentsOpen] = useState(false);
  const [removing, setRemoving] = useState(false);
  if (!p) return <Empty icon={FolderOpen} title="Project unavailable" />;
  const chats = data.chats.filter(c => c.project_id === p.id && !("archived" in c && c.archived));
  const chatOrder = listOptions("chats", data.preferences);
  const signalFor = chatSignals(data, attentionItems(data));
  const reviews = experimentReviews(data);
  async function update(changes: object, onSaved?: () => void) {
    setError("");
    try {
      await api("/projects/" + p!.id, "PATCH", changes);
      await a.sync();
      onSaved?.();
    } catch (e) {
      setError(asText(e));
    }
  }
  const prefs = data.preferences;
  const writer = p.provider || prefs.provider,
    reviewers = reviewerProfiles(prefs,p);
  return (
    <div className="page project-home">
      <div className="page-head">
        <div>
          <h1>{p.name}</h1>
        </div>
        <div className="project-heading-actions">
          <ProjectCues key={p.id} project={p} onDraft={onDraft} refresh={a.sync}/>
          {projectSuggestions(data, p.id).length > 0 && <button className="secondary"
            aria-label="Suggestions for this project" onClick={() => a.go({view:"suggestions",project:p.id})}>
            <Lightbulb aria-hidden="true"/> Suggestions</button>}
          {window.chaathansDesktop && !prefs.ide_pinned && (
            <ProjectEditor key={"editor-"+p.id} projectId={p.id} preferred={prefs.editor} refresh={a.sync} report={setError}/>
          )}
          <button className="primary" onClick={() => a.go({ view: "new", project: p.id })}>
            <Plus aria-hidden="true" /> New chat
          </button>
        </div>
      </div>
      <ProjectIdentity project={p} changed={a.sync}/>
      <ListHeading options={chatOrder} refresh={a.sync}>
        <h2>Chats</h2>
        <span>{chats.length}</span>
      </ListHeading>
      {chats.length ? (
        chatSections(chats, chatOrder.order).map(group => <div key={group.label}>
          {group.label && <h3 className="order-group-label">{group.label}</h3>}
          {chatList(group.items, signalFor, a.go, reviews)}
        </div>)
      ) : (
        <p className="empty-line">
          Chats you start and results from watches will appear here.
        </p>
      )}
      <section>
      <div className="section-head">
        <h2>Project settings</h2>
      </div>
      <ProjectExperiments project={p} paused={data.watches.some(w=>w.kind==="initiative" && w.project_id===p.id && !w.enabled)}
        save={local_experiments=>update({local_experiments})} openWatches={()=>a.go({view:"watches",project:p.id})}/>
      <ProjectRole role={p.role} save={role => { void update({role}); }}/>
      <GitHubRoleWatch project={p} watch={data.watches.find(w => w.project_id === p.id && w.follows_project_role && !w.role_retired)}
        initiativeOff={prefs.initiative === "no"} save={enabled => update({github_role_watch:enabled})}
        openWatches={() => a.go({view:"watches",project:p.id})}/>
      <details className="settings-group" onToggle={event => setAgentsOpen(event.currentTarget.open)}>
        <DisclosureSummary>
          Agents
          <span className="meta">
            {(writer
              ? providerName(data.providers, writer)
              : "First signed-in agent") +
              " writes · " +
              (reviewers.length
                ? reviewers.map(r => r.name).join(", ")
                : "no automatic review")}
          </span>
        </DisclosureSummary>
        <p className="meta">Empty settings use the workspace default.</p>
        {agentsOpen && <AgentFields
          role="writer"
          data={data}
          values={p}
          projectId={p.id}
          inherited={prefs}
          save={update}
        />}
        <ReviewProfiles data={data} project={p} save={update} />
        {agentsOpen && <AgentWorkPreferences key={p.id} preferences={prefs} project={p} save={update}/>}
      </details>
      <div className="settings-row">
        <div><strong>Remove from workspace</strong><p>Archive project chats and pause its watches.</p></div>
        <button className="secondary danger" onClick={() => setRemoving(true)}>Remove project…</button>
      </div>
      {removing && <RemoveProject project={p} data={data} actions={a} close={() => setRemoving(false)} />}</section>
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
function RemoveProject({project, data, actions, close}: {project:Project; data:State; actions:Actions; close:()=>void}) {
  const [pending,setPending] = useState(false), [error,setError] = useState("");
  const attention = attentionItems(data).find(item => item.projectId === project.id);
  const run = data.runs.find(item => item.project_id === project.id && activeRun(item));
  async function remove() {
    setPending(true); setError("");
    try {
      await api("/projects/" + project.id, "DELETE");
      close(); actions.go({view:"new"}); actions.sync(); actions.toast("Project removed");
    } catch(e) {setError(asText(e)); setPending(false);}
  }
  return <Dialog title={"Remove " + project.name + "?"} onClose={() => {if (!pending) close();}}>
    <p>Chaathans will archive this project’s chats and pause its watches. Past runs remain available in Activity.</p>
    <p>Your folder and Git repository stay on disk. Open the same folder to restore the project, its chats and settings. Resume watches when you’re ready.</p>
    <p className="mono meta project-path">{project.path}</p>
    {error && <><p className="inline-error" role="alert">{error}</p>
      {attention ? <button className="secondary" onClick={() => {close(); actions.go(decisionRoute(data,attention));}}>Open item needing attention</button>
        : run && <button className="secondary" onClick={() => {close(); actions.go({view:"chat",id:run.chat_id});}}>Open active chat</button>}
    </>}
    <div className="dialog-actions">
      <button data-dialog-focus disabled={pending} onClick={close}>Keep project</button>
      <button className="secondary danger" disabled={pending} onClick={remove}><Trash2 aria-hidden="true" />Remove project</button>
    </div>
  </Dialog>;
}
export function WatchesPane({ data, project, actions: a, selectedWatch, chat, allWatches }: PaneProps & {selectedWatch?:string; chat?:Chat; allWatches?:boolean}) {
  const [editing, setEditing] = useState<Watch>();
  const [calendarProject, setCalendarProject] = useState<string>();
  const newButton = useRef<HTMLButtonElement>(null);
  const selectedHeading = useRef<HTMLHeadingElement>(null);
  const workspace = !project && !chat;
  const scopedWatches = data.watches.filter(w => !w.role_retired && (!project || w.project_id === project.id) && (!chat || w.chat_id === chat.id));
  const selected = selectedWatch && scopedWatches.find(w => w.id === selectedWatch);
  const jobsOnly = workspace && !allWatches && (!selected || selected.kind === "schedule");
  const watches = jobsOnly ? scopedWatches.filter(w => w.kind === "schedule") : scopedWatches;
  const hasSelectedWatch = !!selectedWatch && watches.some(w => w.id === selectedWatch);
  useEffect(() => {
    if (hasSelectedWatch) selectedHeading.current?.focus();
  }, [selectedWatch, hasSelectedWatch]);
  const [adding, setAdding] = useState<"file" | "github_notifications" | "github_release" | "schedule" | null>(null),
    [pending, setPending] = useState<Record<string, string>>({}),
    [error, setError] = useState("");
  const oneOffChats = data.chats.filter(c => !c.project_id && !c.archived);
  const canCreate = chat ? !chat.archived : !!(data.projects.length || oneOffChats.length);
  const groups = new Map<string, Watch[]>();
  const assessments = new Map(data.runs.filter(r => r.source_run_id && !r.review_of && !r.helper_of).map(r => [r.source_run_id, r]));
  for (const watch of watches) {
    const key = watch.project_id || ("chat:" + (watch.chat_id || ""));
    const group = groups.get(key);
    if (group) group.push(watch);
    else groups.set(key, [watch]);
  }

  async function action(id: string, operation: string, fn: () => Promise<unknown>) {
    setError("");
    setPending((current) => ({ ...current, [id]: operation }));
    try {
      await fn();
      await a.sync();
    } catch (e) {
      setError(asText(e));
    } finally {
      setPending((current) => {
        const next = { ...current };
        delete next[id];
        return next;
      });
    }
  }
  return (
    <div className="page">
      {chat && <ReportLink className="chat-schedule-back" source={"watch-chat:"+chat.id} go={a.go}
        target={{view:"chat", id:chat.id}}><ArrowLeft aria-hidden="true"/>Back to chat</ReportLink>}
      <div className="page-head">
        <div>
          {workspace && <p className="eyebrow">Workspace</p>}
          <h1>{chat ? "Chat schedules" : "Watches"}</h1>
        </div>
        <div className="watch-heading-actions">
        {project && !chat && <button type="button" onClick={() => setCalendarProject(project.id)}>Import calendar file…</button>}
        {canCreate && <button
          className="primary"
          ref={newButton}
          onClick={() => setAdding(jobsOnly || chat || !data.projects.length ? "schedule" : "file")}
        >
          <Plus />
          {jobsOnly || chat ? "New schedule" : "New watch"}
        </button>}
        </div>
      </div>
      {workspace && <div className="seg" role="group" aria-label="Show watches">
        <button type="button" aria-pressed={jobsOnly} onClick={() => a.go({view:"watches"})}>Schedules</button>
        <button type="button" aria-pressed={!jobsOnly} onClick={() => a.go({view:"watches", allWatches:true})}>All watches</button>
      </div>}
      {project && !chat && <ProjectMeetingReminders key={project.id} projectId={project.id}
        deliveredIds={data.visual_reminders?.map(reminder => reminder.id).join(",") || ""}
        importing={calendarProject === project.id} onClose={() => setCalendarProject(undefined)} refresh={a.sync}/>}
      {data.projects.length > 0 && !chat && !jobsOnly && !watches.length &&
        <nav className="watch-starters" aria-label="Watch templates">
          <button onClick={() => setAdding("github_notifications")}><GitPullRequest aria-hidden="true"/><span>Mentions and reviews</span></button>
          <button onClick={() => setAdding("github_release")}><Tag aria-hidden="true"/><span>New releases</span></button>
          <button onClick={() => setAdding("file")}><FileText aria-hidden="true"/><span>Specification changes</span></button>
        </nav>}
      {watches.length === 0 ? (
        <Empty
          icon={Bell}
          title={jobsOnly ? "No schedules yet" : chat ? "No schedules yet" : "No watches yet"}
          action={!chat && !canCreate ? "Start a chat" : undefined}
          act={() => a.go({view:"new"})}
        >
          {jobsOnly ? (canCreate ? "Use New schedule to set up a recurring task." : "Start a chat to schedule a recurring task.")
            : chat ? "Schedule a task to receive results in this chat." : canCreate
            ? "Schedule a task in a chat or watch a project for changes."
            : "Start a chat to schedule research, or open a project to watch its files and GitHub activity."}
        </Empty>
      ) : (
        Array.from(groups, ([key, projectWatches]) => {
          const first = projectWatches[0];
          const owner = data.projects.find(p => p.id === first.project_id);
          const ownerName = owner?.name || data.chats.find(c => c.id === first.chat_id)?.title || "One-off chats";
          return <section className="watch-group" key={key} aria-label={!project && !chat ? ownerName : undefined}>
            {!project && !chat && <h2 className="watch-group-title">{owner ? <Folder aria-hidden="true"/> : <MessageSquare aria-hidden="true"/>}{ownerName}</h2>}
            <ul className="watch-list" role="list">
              {projectWatches.map(w => {
                const initiative = owner?.initiative ?? data.preferences.initiative;
                const automatic = w.enabled && initiative !== "no" && (w.kind !== "initiative" || (owner?.experiments_enabled ?? initiative === "high"));
                const rateLimited = automatic && !!w.github_retry_at;
                const stateLabel = !w.enabled ? "Paused" : initiative === "no" ? "Workspace initiative off"
                  : rateLimited ? "GitHub rate limit" : automatic ? (w.kind === "schedule" ? "Schedule active" : "Watching") : "Project experiments off";
                const StatusIcon = rateLimited ? Clock3 : automatic ? Radio : w.enabled ? CircleSlash : CirclePause;
                const CheckIcon = w.example_check?.outcome === "passed" ? CircleCheck : w.example_check?.outcome === "failed" ? CircleX : CircleHelp;
                const assessment = w.last_run_id ? assessments.get(w.last_run_id) : undefined;
                const scheduledOutcome = w.kind === "schedule" ? assessment : undefined;
                const scheduleError = scheduledOutcome && ["blocked","failed","interrupted"].includes(scheduledOutcome.status);
                const source = w.kind === "schedule" ? [w.cron, w.timezone].filter(Boolean).join(" · ") : w.organization || w.repository || w.path;
                const mode = w.kind === "github_notifications" && (w.inbox_mode === "assigned" ? "Issues assigned to me" : w.inbox_mode === "maintainer" ? "Issues, PRs and review feedback" : w.inbox_mode === "contributor" ? "Feedback on my PRs" : "Mentions and reviews");
                const status = scheduledOutcome ? (scheduledOutcome.status === "completed" ? "Last run completed" : "Last run · " + runStatusLabel(scheduledOutcome.status))
                  : w.last_status === "baseline" ? "Baseline saved" : w.last_status === "queued" && assessment ? "Trigger recorded" : (w.last_status || "Waiting for changes").replaceAll("_", " ");
                const openChat = async (): Promise<Route> => {
                  const result = await api<{chat:Chat; run_id:string | null}>("/watches/"+w.id+"/chat", "POST", {});
                  await a.sync();
                  return {view:"chat", id:result.chat.id, run:result.run_id || undefined};
                };
                const chatLink = {go:a.go, target:openChat, onError:(err:unknown) => setError(asText(err))};
                return <li className="watch-row" key={w.id}>
                  <div className="watch-row-heading">
                    <h3 tabIndex={w.id === selectedWatch ? -1 : undefined} ref={w.id === selectedWatch ? selectedHeading : undefined}>
                      <ReportLink {...chatLink} className="watch-title" source={"watch-title:"+w.id}>{w.name}</ReportLink>
                    </h3>
                    <span className="watch-state" data-state={rateLimited ? "waiting" : automatic ? "active" : w.enabled ? "initiative-paused" : "paused"}><StatusIcon aria-hidden="true"/>{stateLabel}</span>
                  </div>
                  <div className="watch-outcome-line">
                    <div className="watch-outcome">
                      <strong className={scheduleError ? "watch-run-error" : undefined}>{status}</strong>
                      <ReportLink {...chatLink} className="watch-result" source={"watch:"+w.id}>{scheduledOutcome ? "Open result" : "Open chat"}<ArrowRight aria-hidden="true"/></ReportLink>
                    </div>
                    <div className="watch-actions">
                      <button
                        className="watch-action"
                        disabled={!!pending[w.id]}
                        aria-busy={pending[w.id] === "check" || undefined}
                        onClick={() =>
                          action(w.id, "check", async () => {
                            const r = await api<{ status: string; retry_at?: string; error?: string; watch?: Watch; chat?: Chat; chat_id?: string; run?: {id:string}; agent_run?: {id:string} }>(
                              "/watches/" + w.id + "/check",
                              "POST",
                              {},
                            );
                            if (r.status === "backoff" || r.status === "error") {
                              const retry = r.retry_at || r.watch?.retry_at;
                              const reason = r.error || r.watch?.last_error || "This watch could not check for updates.";
                              const when = retry ? " Try again after " + new Date(retry).toLocaleString() + "." : "";
                              a.toast(reason + when);
                            } else a.toast(r.status.replaceAll("_", " "));
                            const chatId = r.chat?.id || r.chat_id;
                            if (chatId) a.go({ view: "chat", id: chatId, run: (r.agent_run || r.run)?.id });
                          })
                        }
                      >
                        {pending[w.id] === "check" ? <LoaderCircle aria-hidden="true" /> : <RefreshCw aria-hidden="true" />}
                        {w.kind === "schedule" ? "Run now" : "Check now"}
                      </button>
                      <button
                        className="watch-icon-action"
                        aria-label={(w.enabled ? "Pause " : "Resume ") + w.name}
                        title={(w.enabled ? "Pause " : "Resume ") + w.name}
                        disabled={!!pending[w.id]}
                        aria-busy={pending[w.id] === "toggle" || undefined}
                        onClick={() =>
                          action(w.id, "toggle", () =>
                            api("/watches/" + w.id, "PATCH", { enabled: !w.enabled }),
                          )
                        }
                      >
                        {pending[w.id] === "toggle" ? <LoaderCircle aria-hidden="true" />
                          : w.enabled ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}
                      </button>
                      {w.kind === "schedule" && <button className="watch-action" disabled={!!pending[w.id]}
                        onClick={() => setEditing(w)}><Pencil aria-hidden="true" />Edit schedule</button>}
                    </div>
                  </div>
                  {scheduledOutcome?.status === "completed" && scheduledOutcome.summary &&
                    <p className="watch-note watch-summary" title={scheduledOutcome.summary}>{scheduledOutcome.summary}</p>}
                  <div className="watch-history">
                    {source && <span>{w.kind === "schedule" ? <span title={source}>{[cadence(w.cron),w.timezone].filter(Boolean).join(" · ")}</span> : <code>{source}</code>}</span>}
                    {mode && <span>{mode}</span>}
                    <span>{w.last_checked_at ? <>Last checked <time dateTime={w.last_checked_at} title={new Date(w.last_checked_at).toLocaleString()}>{relative(w.last_checked_at).toLowerCase()}</time></> : "Awaiting first check"}</span>
                    {automatic && w.next_check_at && <span>Next {w.kind === "schedule" ? "run" : "check"} <time dateTime={w.next_check_at} title={new Date(w.next_check_at).toLocaleString()}>{scheduleTime(w.next_check_at, w.kind === "schedule" ? w.timezone : undefined)}</time></span>}
                  </div>
                  {w.example_check && <div className="watch-check" data-outcome={w.example_check.outcome}>
                    <CheckIcon aria-hidden="true"/>
                    <strong>Example {w.example_check.outcome}</strong>{w.sample_path && <code>{w.sample_path}</code>}
                    {w.example_check.outcome !== "passed" && <p>{w.example_check.detail}</p>}
                  </div>}
                  {scheduleError && scheduledOutcome.summary && <p className="watch-note watch-run-reason">{scheduledOutcome.summary}</p>}
                  {assessment && !scheduledOutcome && <p className="watch-note">Agent assessment · {assessment.status.replaceAll("_", " ")}</p>}
                  {!!w.cue_sources?.length && <details><DisclosureSummary>Research sources</DisclosureSummary>
                    <p>Report after {w.minimum_changed || 1} changed sources.</p>
                    <ul>{w.cue_sources.map(path=><li key={path}><code>{path}</code></li>)}</ul></details>}
                  {w.research_focus && <p className="watch-note">Review focus · {w.research_focus}</p>}
                  {w.project_check && <details><DisclosureSummary>Approved revision command</DisclosureSummary><pre>{JSON.stringify(w.project_check.argv)}</pre>
                    <p>{w.project_check.image} · {w.project_check.output === "image" ? "Preview image" : "Test report"}</p></details>}
                  {w.last_catchup && <details><DisclosureSummary>Last catch-up</DisclosureSummary><p>
                    {new Date(w.last_catchup.checked_at).toLocaleString()} · {w.last_catchup.detail}</p></details>}
                  {w.coverage && <p className="watch-note">{w.coverage}</p>}
                  {w.last_error && <p className="inline-error">{w.last_error}</p>}
                </li>;
              })}
            </ul>
          </section>;
        })
      )}
      {error && !adding && (
        <p role="alert" className="inline-error">
          {error}
        </p>
      )}
      {adding && <NewWatchDialog projects={data.projects} chats={oneOffChats} extensions={data.extensions} project={project} chat={chat}
        initiative={data.preferences.initiative} initialKind={adding} close={() => setAdding(null)}
        created={watch => {
          setAdding(null);
          if (jobsOnly && watch.kind !== "schedule") a.go({view:"watches", allWatches:true, id:watch.id});
          a.sync();
        }} />}
      {editing && <EditSchedule watch={editing} extensions={data.extensions} close={() => setEditing(undefined)} saved={removed => {
        setEditing(undefined);
        a.sync();
        a.toast(removed ? "Schedule removed" : "Schedule updated");
        if (removed) requestAnimationFrame(() => newButton.current?.focus());
      }} />}
    </div>
  );
}
function SchedulePreview({cron,zone,setCron}: {cron:string; zone:string; setCron:(value:string)=>void}) {
  const [preview, setPreview] = useState<{key:string; due?:string; error?:string}>();
  const key = new URLSearchParams({cron:cron.trim(),zone:zone.trim()}).toString();
  const complete = !!(cron.trim() && zone.trim());
  useEffect(() => {
    if (!complete) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const result = await api<{next_run:string}>("/schedules/preview?"+key,"GET",undefined,controller.signal);
        if (!controller.signal.aborted) setPreview({key,due:result.next_run});
      } catch (cause) {
        if (!controller.signal.aborted) setPreview({key,error:asText(cause)});
      }
    },250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [key,complete]);
  const current = preview?.key === key ? preview : undefined;
  return <div className="schedule-preview">
    <span role="status" className={current?.error ? "inline-error" : "meta"}>
      {current?.error || (current?.due ? <>{cadence(cron)} · Next run <time dateTime={current.due}>{scheduleTime(current.due,zone.trim())}</time></>
        : complete ? "Checking schedule…" : "Enter a cron expression and timezone.")}
    </span>
    {cron.trim() !== "0 9 * * 1-5" && <button className="text-button" type="button" onClick={()=>setCron("0 9 * * 1-5")}>Use weekdays at 09:00</button>}
  </div>;
}

function ScheduleFields({prompt, setPrompt, cron, setCron, zone, setZone, webResearch, setWebResearch, focus}: {
  prompt:string; setPrompt:(v:string)=>void; cron:string; setCron:(v:string)=>void;
  zone:string; setZone:(v:string)=>void; focus?:boolean;
  webResearch:boolean; setWebResearch:(value:boolean)=>void;
}) {
  const searchHelp = useId();
  return <>
    <Field label="Agent instruction"><textarea data-dialog-focus={focus || undefined} required rows={3} value={prompt} onChange={e=>setPrompt(e.target.value)} /></Field>
    <Field label="Cron schedule"><input required value={cron} onChange={e=>setCron(e.target.value)} /></Field>
    <Field label="Timezone"><input required value={zone} onChange={e=>setZone(e.target.value)} /></Field>
    <SchedulePreview cron={cron} zone={zone} setCron={setCron}/>
    <div>
      <label className="extension-switch"><input type="checkbox" checked={webResearch} aria-describedby={searchHelp} onChange={e=>setWebResearch(e.target.checked)}/>Search the public web</label>
      <p className="meta" id={searchHelp}>Claude and Codex can use native search and, when connected, SerpApi.</p>
    </div>
  </>;
}

function EditSchedule({watch, extensions, close, saved}: {watch:Watch; extensions:Extension[]; close:()=>void; saved:(removed:boolean)=>void}) {
  const [webResearch, setWebResearch] = useState(watch.web_research ?? Boolean(watch.chat_id));
  const [prompt,setPrompt] = useState(watch.prompt || ""), [cron,setCron] = useState(watch.cron || ""),
    [zone,setZone] = useState(watch.timezone || "UTC"), [confirm,setConfirm] = useState(false),
    [busy,setBusy] = useState(false), [error,setError] = useState("");
  const [target,setTarget] = useState<NotebookTarget | null>(watch.notebook_target ?? null);
  function confirmRemoval(value: boolean) {
    setError("");
    setConfirm(value);
  }
  async function submit(e:FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError(""); setBusy(true);
    try {
      await api("/watches/" + watch.id, confirm ? "DELETE" : "PATCH",
        confirm ? undefined : {prompt,cron,timezone:zone, web_research:webResearch, ...(target !== (watch.notebook_target ?? null) && {notebook_target:target})});
      saved(confirm);
    } catch(e) {
      setError(asText(e)); setBusy(false);
    }
  }
  return <Dialog key={confirm ? "remove" : "edit"} title={confirm ? "Remove schedule?" : "Edit schedule"}
    onClose={() => { if (!busy) { if (confirm) confirmRemoval(false); else close(); } }}>
    <form onSubmit={submit}>
      {confirm ? <><strong>{watch.name}</strong>
        <p>Future runs will stop and queued schedule runs will be cancelled. {watch.chat_id
          ? "Past results stay in the chat." : "Completed runs stay in Activity. Chats used only by this schedule leave the sidebar."}</p></>
        : <ScheduleFields prompt={prompt} setPrompt={setPrompt} cron={cron} setCron={setCron} zone={zone} setZone={setZone} webResearch={webResearch} setWebResearch={setWebResearch} focus />}
      {!confirm && <NotebookTargetField extensions={extensions} project={watch.project_id} target={target} setTarget={setTarget}/>}
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="dialog-actions">
        {!confirm && <button type="button" className="danger" disabled={busy} onClick={()=>confirmRemoval(true)}><Trash2 aria-hidden="true" />Remove schedule…</button>}
        <button type="button" data-dialog-focus={confirm || undefined} disabled={busy} onClick={()=>confirm ? confirmRemoval(false) : close()}>{confirm ? "Keep schedule" : "Cancel"}</button>
        <button className={confirm ? "secondary danger" : "primary"} disabled={busy}>{confirm ? "Remove schedule" : "Save changes"}</button>
      </div>
    </form>
  </Dialog>;
}
export function NewWatchDialog({ projects, chats = [], extensions = [], project, chat, initiative, close, created, initialKind = "file", initialPrompt = "", createChat }: {
  extensions?: Extension[];
  projects: Project[]; chats?: Chat[]; project?: Project; chat?: Chat; initiative?: string;
  close: () => void; created: (watch: Watch) => void;
  initialKind?: "file" | "github_notifications" | "github_release" | "schedule";
  initialPrompt?: string; createChat?: () => Promise<string>;
}) {
  const [projectCheck, setProjectCheck] = useState<CheckDraft | null>(null);
  const [researchFocus, setResearchFocus] = useState("");
  const [searchChoice, setSearchChoice] = useState<boolean | null>(null);
  const [target,setTarget] = useState<NotebookTarget | null>(null);
  const [projectKind, setKind] = useState<string>(initialKind),
    [cron,setCron] = useState("0 9 * * 1-5"),
    [zone,setZone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"),
    [scheduledPrompt,setScheduledPrompt] = useState(initialPrompt),
    [repo, setRepo] = useState(""),
    [inboxScope,setInboxScope] = useState("repository"),
    [inboxMode,setInboxMode] = useState("mentions"),
    [backfill,setBackfill] = useState(0),
    [organization,setOrganization] = useState(""),
    [destination, setDestination] = useState(chat ? "chat:" + chat.id
      : project?.id || projects[0]?.id || (chats.length ? "chat:" + chats[0].id : "")),
    [path, setPath] = useState(""),
    [sample, setSample] = useState(""),
    [minutes, setMinutes] = useState(5),
    [saving, setSaving] = useState(false),
    [error, setError] = useState("");
  const destinationChat = chat || (destination.startsWith("chat:") ? chats.find(c => c.id === destination.slice(5)) : undefined);
  const chatSchedule = Boolean(destinationChat || createChat);
  const projectId = destinationChat ? destinationChat.project_id : createChat ? project?.id ?? null : destination;
  const kind = chatSchedule ? "schedule" : projectKind;
  const webResearch = searchChoice ?? chatSchedule;
  const sourceReady = kind === "schedule" ? scheduledPrompt.trim() && cron.trim() && zone.trim()
    : kind === "file" ? path.trim()
    : kind === "github_notifications" && inboxScope === "organization" ? organization.trim() : repo.trim();
  const canStart = Boolean(sourceReady && (chatSchedule || projectId));
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving || !canStart) return;
    setSaving(true);
    setError("");
    let result: Watch;
    try {
      result = await api<Watch>("/watches", "POST", {
        ...(chatSchedule ? {chat_id:destinationChat?.id ?? await createChat!()} : {project_id:projectId}),
        ...(kind.startsWith("github_") && researchFocus.trim() ? {research_focus: researchFocus.trim()} : {}),
        ...(kind === "github_notifications" && inboxMode === "maintainer" && inboxScope === "repository" && projectCheck
          ? { project_check: { image: projectCheck.image.trim(), argv: projectCheck.program.split("\n").map(v=>v.trim()).filter(Boolean), output: projectCheck.output } } : {}),
        ...(kind === "schedule" ? {kind, cron, timezone:zone, prompt:scheduledPrompt, web_research:webResearch, ...(target && {notebook_target:target})} : kind === "file"
          ? { path }
          : {
              kind,
              ...(kind==="github_notifications" && inboxScope==="organization" ? {organization} : {repository:repo}),
              ...(kind==="github_notifications" ? {inbox_mode:inboxMode,backfill_days:backfill} : {}),
              ...(kind === "github_release" && path ? { path } : {}),
            }),
        ...(kind !== "github_notifications" && kind !== "schedule"
          ? { sample_path: sample || null }
          : {}),
        interval_seconds: Math.round(minutes * 60),
      });
    } catch (e) {
      setError(asText(e));
      setSaving(false);
      return;
    }
    created(result);
  }
  return (
    <Dialog title={chat || createChat ? "Schedule a task" : initialKind === "schedule" && kind === "schedule" ? "New schedule" : "New watch"} onClose={() => { if (!saving) close(); }} closeDisabled={saving}>
      <form onSubmit={submit}>
        {!chat && !createChat && <DestinationField label={project || !chats.length ? "Project" : "Destination"}
          dialogFocus required value={destination} change={value => { setDestination(value); setTarget(null); setSearchChoice(null); }}
          groups={[{label:"Projects",choices:projectChoices(projects)}, {label:"One-off chats",
            choices:project ? [] : chats.map(c => ({id:"chat:"+c.id,name:c.title}))}]}/>}
        {!chatSchedule && <Field label="Source">
          <select aria-label="Watch source" value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="file">Local specification file</option>
            <option value="schedule">Schedule</option>
            <option value="github_release">GitHub releases</option>
            <option value="github_notifications">
              GitHub issues, pull requests and feedback
            </option>
          </select>
        </Field>}
        {kind === "schedule" && <ScheduleFields prompt={scheduledPrompt} setPrompt={setScheduledPrompt}
          cron={cron} setCron={setCron} zone={zone} setZone={setZone} webResearch={webResearch} setWebResearch={setSearchChoice} focus={chatSchedule}/>}
        {kind === "schedule" && <NotebookTargetField extensions={extensions} project={projectId} target={target} setTarget={setTarget}/>}
        {kind==="github_notifications" && <>
          <Field label="Watch for"><select aria-label="Watch for" value={inboxMode} onChange={e=>setInboxMode(e.target.value)}>
            <option value="mentions">Mentions and review requests</option>
            <option value="maintainer">Issues, pull requests and reviews on my PRs</option>
            <option value="assigned">Issues assigned to me</option>
            <option value="contributor">Feedback on pull requests I authored</option>
          </select></Field>
          <Field label="Include earlier activity"><select aria-label="Include earlier activity" value={backfill} onChange={e=>setBackfill(Number(e.target.value))}>
            <option value={0}>Start now</option><option value={1}>Past day</option><option value={7}>Past week</option>
          </select></Field></>}
        {kind==="github_notifications" && <Field label="Notification scope"><select aria-label="Notification scope" value={inboxScope} onChange={e=>setInboxScope(e.target.value)}>
          <option value="repository">Repository</option><option value="organization">Organization</option></select></Field>}
        {kind === "github_notifications" && inboxMode === "maintainer" && inboxScope === "repository" &&
          <ProjectCheckFields value={projectCheck} set={setProjectCheck}/>}
        {kind==="github_notifications" && inboxScope==="organization" && <Field label="GitHub organization">
          <input required placeholder="organization" value={organization} onChange={e=>setOrganization(e.target.value)}/></Field>}
        {kind !== "file" && kind !== "schedule" && (kind!=="github_notifications" || inboxScope==="repository") && (
          <Field label="GitHub repository">
            <input
              required
              placeholder="owner/repository"
              value={repo}
              onChange={(e) => setRepo(e.target.value)}
            />
          </Field>
        )}
        {kind === "github_notifications" && (
          <p className="meta">
            {inboxMode!=="mentions" ? "Use the signed-in GitHub account to check activity in the selected scope. Each result opens a project chat." : inboxScope==="organization" ? "Filter the signed-in account’s notification feed on this host. Matching organization mentions and review requests open project chats." :
            "Read matching repository notifications from the account signed in with gh on this host."}
          </p>
        )}
        {kind !== "github_notifications" && kind !== "schedule" && (
          <Field
            label={
              kind === "file"
                ? "Specification file"
                : "Local schema for comparison (optional)"
            }
          >
            <input
              required={kind === "file"}
              placeholder="spec/schema.json"
              value={path}
              onChange={(e) => setPath(e.target.value)}
            />
          </Field>
        )}
        {kind !== "github_notifications" && kind !== "schedule" && (
          <Field label="Example JSON to validate (optional)">
            <input
              placeholder="fixtures/example.json"
              value={sample}
              onChange={(e) => setSample(e.target.value)}
            />
          </Field>
        )}
        {kind.startsWith("github_") && <Field label="Review focus (optional)"><input maxLength={1200} value={researchFocus}
          placeholder="For example, check compatibility with our transport" onChange={e=>setResearchFocus(e.target.value)}/></Field>}
        {kind !== "schedule" && <Field label="Check every (minutes)">
          <input
            type="number"
            min={1}
            max={44640}
            required
            value={minutes}
            onChange={(e) => setMinutes(Number(e.target.value))}
          />
        </Field>}
        <p className="meta">{(projects.find(p => p.id === projectId)?.initiative ?? initiative) === "no"
          ? "Initiative is off. You can still run this task from Watches."
          : chatSchedule ? `Each result appears in ${destinationChat?.title || "this chat"}.`
          : kind === "file" ? (sample.trim() ? "The first check validates your example locally. Later specification changes open a project chat." : "The first check saves a baseline. Later specification changes open a project chat.")
          : kind === "github_release" ? "The first check records the latest release. A newer release opens a project chat with its revision and available checks."
          : kind === "schedule" ? "Results stay in one project chat for this schedule. You can also run it immediately from Watches."
          : "Matching activity opens a project chat. Any proposed GitHub response waits for your approval."}</p>
        {error && (
          <p className="inline-error" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" disabled={saving} onClick={close}>
            Cancel
          </button>
          <button className="primary" disabled={saving || !canStart}>
            {kind === "schedule" ? "Create schedule" : "Start watching"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
export function Board({ data, project, actions }: PaneProps) {
  const pending = attentionItems(data).filter(item => !project || item.projectId === project.id);
  type Lane = "attention" | "active" | "results";
  const cards: Record<Lane, { key: string; title: string; description: string; failed?:boolean; reason?:string; target: Route }[]> = {
    attention: [], active: [], results: [],
  };
  for (const item of pending) {
    const source = origin(data, item);
    cards.attention.push({key:item.key, title:item.title,
      description:[kinds[item.kind].label, !project && source.projectName, source.chatName].filter(Boolean).join(" · "),
      target:decisionRoute(data, item, project?.id)});
  }
  const decisionRuns = new Set(pending.map(item => item.run?.id || item.approval?.run_id));
  for (const chat of data.chats.filter(c => !c.archived && (!project || c.project_id === project.id))) {
    const runs = data.runs.filter(r => r.chat_id === chat.id);
    const projectName = !project ? (data.projects.find(p => p.id === chat.project_id)?.name || (chat.project_id ? "Unavailable project" : "One-off chat")) : null;
    for (const run of runs) {
      if (decisionRuns.has(run.id) && (!activeRun(run) || run.question)) continue;
      cards[activeRun(run) ? "active" : "results"].push({key:"run-" + run.id, title: run.title || chat.title,
        failed:run.status === "failed", reason:run.status === "failed" ? run.summary : undefined,
        description: (run.status === "failed" ? ["Failed", projectName] : [projectName, runStatusLabel(run.status)]).filter(Boolean).join(" · "), target: {view:"chat", id:chat.id, run:run.id}});
    }
    if (!runs.length && !pending.some(item => item.chatId === chat.id)) {
      cards.results.push({key:"chat-" + chat.id, title:chat.title, description:[projectName, "Chat"].filter(Boolean).join(" · "), target:{view:"chat", id:chat.id}});
    }
  }
  return <div className="page wide"><p className="eyebrow">{project?.name || "All projects"}</p><h1>Kanban</h1>
    <div className="board">{([["attention","Needs you"], ["active","In progress"], ["results","Chats & results"]] as const).map(([lane,label]) =>
      <section key={lane} aria-label={label}><BoardLaneHeading label={label} status={lane} count={cards[lane].length}/>
        {cards[lane].map(card => <button key={card.key} onClick={() => actions.go(card.target)}>
          <span><strong>{card.title}</strong><small className={card.failed ? "board-failed" : undefined}>{card.description}</small>{card.reason && <small className="board-reason">{card.reason}</small>}</span><ArrowRight/>
        </button>)}
      </section>)}
    </div>
  </div>;
}
