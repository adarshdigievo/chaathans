import { hasUpdateFeed, revealSetting, SettingsSearch, type SettingHit } from "./SettingsSearch";
import { BackgroundRunLimits, MAX_BACKGROUND_RUNS } from "./BackgroundRunLimits";
import { ReportedAllowance } from "./UsageIndicator";
import { DestinationField, projectChoices } from "./DestinationField";
import { ExperimentCoverage } from "./ProjectExperiments";
import { ComputerBrowserSettings } from "./ComputerBrowserSettings";
import { AutoArchiveSettings } from "./AutoArchiveSettings";
import { About } from "./About";
import { AvailabilityButton, EveningReminder } from "./Availability";
import { AppearanceChoices } from "./AppearanceChoices";
import { ProviderInventory } from "./ProviderInventory";
import { AgentRegistry } from "./AgentRegistry";
import { RegisteredAdapters } from "./RegisteredAdapters";
import { AgentWorkPreferences } from "./AgentWorkPreferences";
import { ReviewWorkerSettings } from "./ReviewWorkerSettings";
import { AgentUpdates } from "./AgentUpdates";
import { CommandStep } from "./CommandStep";
import { MemoryConditions } from "./RunMemory";
import { MemoryMarkdown } from "./MemoryMarkdown";
import { useMemoryResource } from "./useMemoryResource";
import { useProviderOptions } from "./useProviderOptions";
import { useSavedPreference } from "./useSavedPreference";
import { ReviewProfiles } from "./ReviewProfiles";
import { RoleHelpRow } from "./RoleWatchHelp";
import { PreferredEditor } from "./ProjectEditor";
import { reviewerProfiles } from "./types";
import { ExtensionSettings, type ToolPreset } from "./Extensions";
import { CompanionSettings,CompanionsIcon } from "./Companions";
import {
Archive,
BookOpen,
CodeXml,
Box,
Info,
Clock3,
Download,
ExternalLink,
FlaskConical,
Folder,
Globe2,
Layers,
LoaderCircle,
MessageSquare,
Monitor,
Palette,
Play,
Plus,
RefreshCw,Search,
RotateCw,
Settings2,
Undo2,
X
} from "lucide-react";
import { useEffect,useId,useLayoutEffect,useRef,useState } from "react";
import { ChoiceField,Prose } from "./Chat";
import { DisclosureSummary, Dialog,Field } from "./controls";
import {
activeRun,
api,
RequestError,
asText,
providerName,
relative,
type AgentField,
type Memory,
type State,
type UpdateState
} from "./types";
import type { Actions } from "./Workspace";
function Row({
  title,
  detail,
  hint,
  children,
}: {
  title: string;
  detail?: string;
  hint?: string;
  children: React.ReactNode;
}) {
  const helpId = useId();
  const [expanded, setExpanded] = useState(false);
  return (
    <div className="settings-row">
      <div>
        {hint ? <div className="setting-title"><strong>{title}</strong>
          <button type="button" className="icon setting-info" title={"About " + title.toLowerCase()}
            aria-label={"About " + title.toLowerCase()} aria-controls={helpId} aria-expanded={expanded}
            onClick={() => setExpanded(value => !value)}
            onKeyDown={e => { if (e.key === "Escape") setExpanded(false); }}><Info aria-hidden="true"/></button>
        </div> : <strong>{title}</strong>}
        {detail && <p>{detail}</p>}
        {hint && <p className="setting-hint" id={helpId} hidden={!expanded}>{hint}</p>}
      </div>
      {children}
    </div>
  );
}
export type AgentValues = Partial<Record<AgentField, string | null>>;
/**
 * Agent, model and effort rows for the writer or the reviewer. Pass
 * `inherited` for a project: its empty settings use those workspace values.
 * A cleared field is sent as null, including when a project inherits its value.
 */
export function AgentFields({
  role,
  data,
  values,
  inherited,
  projectId,
  save,
}: {
  role: "writer" | "reviewer";
  data: State;
  values: AgentValues;
  inherited?: AgentValues;
  projectId?: string;
  save: (changes: AgentValues) => Promise<void>;
}) {
  const pending = useRef(Promise.resolve());
  function submit(changes: AgentValues) {
    const write = () => save(changes);
    pending.current = pending.current.then(write, write);
  }
  const reviewer = role === "reviewer",
    scoped = inherited !== undefined;
  const key = (field: "provider" | "model" | "effort") =>
    ((reviewer ? "reviewer_" : "") + field) as AgentField;
  const own = (field: "provider" | "model" | "effort") =>
    values[key(field)] || "";
  const base = (field: "provider" | "model" | "effort") =>
    inherited?.[key(field)] || "";
  const provider = own("provider"),
    first = data.providers.find(p => !p.custom && (p.subscription_available ?? p.available))?.id || "",
    parent = base("provider") || (reviewer ? "" : first),
    effective = provider || parent;
  const inheritsModel = scoped && effective === parent;
  const inheritsEffort = inheritsModel && (!own("model") || own("model") === base("model"));
  const { models, efforts, detail, unavailable } = useProviderOptions(
    data.providers.find(p => p.id === effective), own("model") || (inheritsModel ? base("model") : ""),
    reviewer,
  );
  const label = (text: string) =>
    scoped ? "Project " + text.toLowerCase() : text;
  const unset = scoped
    ? "Workspace default · " +
      (base("provider")
        ? providerName(data.providers, base("provider"))
        : reviewer
          ? "off"
          : "first signed-in agent")
    : reviewer
      ? "Off"
      : "First signed-in agent";
  const fallback = (field: "model" | "effort") =>
    (field === "model" ? inheritsModel : inheritsEffort) && base(field)
      ? "Workspace default · " + base(field)
      : "Agent default";
  const names = {
    provider: reviewer ? "Reviewer" : scoped ? "Agent" : "Default agent",
    model: reviewer ? "Reviewer model" : scoped ? "Model" : "Preferred model",
    effort: reviewer ? "Reviewer effort" : "Reasoning effort",
  };
  return (
    <>
      <Row
        title={names.provider}
        detail={
          reviewer && !scoped
            ? "Reviews each completed agent turn in a separate session."
            : !scoped && !reviewer ? "Starts new chats unless you choose another agent." : undefined
        }
      >
        <select
          aria-label={label(names.provider)}
          value={provider}
          onChange={(e) => {
            const next = e.target.value;
            // A model ID belongs to one agent. Turning review off clears it all.
            submit({
              [key("provider")]: next || null,
              [key("model")]: null,
              [key("effort")]: null,
            });
          }}
        >
          <option value="">{unset}</option>
          {provider && !data.providers.some((p) => p.id === provider) && (
            <option value={provider} disabled>{providerName(data.disabled_providers || [],provider)} {data.preferences.disabled_providers?.includes(provider) ? "(disabled)" : "(not on this host)"}</option>
          )}
          {data.providers.filter(p=>(!reviewer || p.review !== false) && (!p.custom || (!reviewer && (!p.project_id || p.project_id===projectId)))).map((p) => (
            <option key={p.id} value={p.id}>
              {(p.name || p.id) + (p.available ? "" : " (setup needed)")}
            </option>
          ))}
        </select>
      </Row>
      {(!reviewer || effective) && (
        <>
          <Row
            title={names.model}
            detail={
              !scoped && !reviewer ? "Choose a model or let the agent use its own default."
                : detail || (models.length ? undefined : "This agent reported no model choices.")
            }
          >
            <ChoiceField
              label={label(names.model)}
              value={own("model")}
              choices={models}
              placeholder={fallback("model")}
              onCommit={(v) => submit({
                ...(!provider && effective && v ? { [key("provider")]: effective } : {}),
                [key("model")]: v || null, [key("effort")]: null,
              })}
            />
          </Row>
          {!scoped && !reviewer && unavailable && detail && <details className="model-availability">
            <DisclosureSummary>Model availability</DisclosureSummary><p className="meta">{detail}</p>
          </details>}
          <Row
            title={names.effort}
            detail={
              !scoped && !reviewer ? (efforts.length ? "Higher effort gives the model more time to reason." : "How long the model spends reasoning. This model uses its own default.")
                : efforts.length || detail ? undefined : "This model has no reported effort settings."
            }
          >
            <ChoiceField
              label={label(names.effort)}
              value={own("effort")}
              choices={efforts}
              placeholder={fallback("effort")}
              onCommit={(v) => submit({
                ...(!provider && effective && v ? { [key("provider")]: effective } : {}),
                [key("effort")]: v || null,
              })}
            />
          </Row>
        </>
      )}
    </>
  );
}
function HostAdapters({sync}: {sync: () => void}) {
  type Status = {ready: boolean; managed: boolean};
  const [status, setStatus] = useState<Status>();
  const [installing, setInstalling] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    api<Status>("/host/adapters", "GET", undefined, controller.signal)
      .then(setStatus).catch(() => {
        if (!controller.signal.aborted) setError("Run chaathans doctor to check your adapters.");
      });
    return () => controller.abort();
  }, []);
  async function install() {
    setInstalling(true);
    setError("");
    try {
      setStatus(await api<Status>("/host/adapters/install", "POST", {}));
      sync();
    } catch (e) {
      setError(asText(e));
    } finally {
      setInstalling(false);
    }
  }
  return <>
    {status?.managed && <Row title="Codex and Claude adapters" detail={status.ready
      ? "The adapters for this version of Chaathans are installed."
      : "Download the versions pinned by Chaathans using npm. Requires Node.js 22 or later."}>
      {!status.ready && <button className="secondary" disabled={installing} onClick={install}>
        {installing ? <LoaderCircle className="spin"/> : <Download/>}
        {installing ? "Installing…" : "Install adapters"}
      </button>}
    </Row>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </>;
}
function HostUpdates({data, busy, act}: {
  data: State; busy: boolean; act: (action: () => Promise<unknown>) => Promise<void>;
}) {
  const host = data.host_update;
  const [automatic, setAutomatic] = useSavedPreference(host?.automatic ?? false,
    enabled => act(() => api("/host/updates/automatic", "POST", {enabled})));
  if (!host) return <p className="meta">Open Settings → Updates in the desktop app that runs this workspace.</p>;
  const {checked_at, latest, available} = host;
  const failed = host.check_failed || (checked_at && !latest);
  const when = relative(checked_at);
  return <>
    <Row title="Chaathans host" detail={"Version " + host.version + (checked_at
      ? " · Checked " + (when === "Just now" ? "just now" : when) : " · Not checked yet")}>
      <button className="secondary" disabled={busy} onClick={() => void act(() => api("/host/updates/check", "POST"))}>
        {busy ? <LoaderCircle className="spin"/> : <RefreshCw/>}
        {busy ? "Checking…" : failed ? "Try again" : "Check for updates"}
      </button>
    </Row>
    {failed ? <p className="inline-error" role="alert">Could not verify the latest stable release on PyPI.
      {available && " The last successful check found version " + latest + "."}</p> :
      <p className="meta update-status" role="status">{available ? "Version " + latest + " is available on PyPI."
        : latest ? "No newer stable release on PyPI." : "Check PyPI for a stable release."}</p>}
    <Row title="Check automatically" detail="Check PyPI every six hours while the workspace is open.">
      <input type="checkbox" role="switch" aria-label="Check automatically" checked={automatic} disabled={busy}
        onChange={e => setAutomatic(e.target.checked)}/>
    </Row>
    <Row title="Upgrade the Python host" detail={data.runs.some(activeRun)
      ? "Work is running. Wait for it to finish before stopping the host."
      : host.shell ? "Stop chaathans serve, then run the command below in " + host.shell + "."
      : "Stop chaathans serve before upgrading. Use the terminal where you installed Chaathans."}>
      {latest && <a className="version-guide" target="_blank" rel="noreferrer"
        href={"https://github.com/adarshdigievo/chaathans/releases/tag/v" + latest}>View release <ExternalLink/></a>}
    </Row>
    {host.command ? <CommandStep action={{id:"host.upgrade", runnable:false, command:host.command,
        detail:"This backs up the workspace database and refreshes installed adapters."}}/> :
      <p className="meta update-note">{host.instructions} Then run <code>chaathans agents install</code>.</p>}
    <p className="meta update-note">After the upgrade succeeds, restart <code>chaathans serve</code> with your usual options and open the new sign-in link.</p>
    <p className="meta update-note">Run <code>chaathans doctor</code> to check Node.js, npm, coding clients and adapters.</p>
  </>;
}
const UPDATE_STAGE: Partial<Record<UpdateState["status"], string>> = {
  available: "Available",
  downloading: "Downloading",
  ready: "Ready to install",
  waiting: "Scheduled",
  installing: "Installing",
};
/** Mounted only while its tab shows, so the desktop is polled only then. */
function Updates({ data, snapshot }: { data: State; snapshot?:UpdateState }) {
  const bridge = window.chaathansDesktop;
  const native =
    bridge && typeof bridge.getUpdateState === "function" ? bridge : null;
  const [state, setState] = useState<UpdateState | null>(snapshot ?? null),
    [error, setError] = useState(""),
    [unread, setUnread] = useState(""),
    [pending, setPending] = useState(false);
  const live = useRef(true),
    reading = useRef(false);
  /** The poll skips a tick while one is in flight or the window is hidden. */
  async function read(now = false) {
    if (!native || (!now && (reading.current || document.hidden))) return;
    reading.current = true;
    try {
      const next = await native.getUpdateState!();
      if (live.current) {
        setState(next);
        setUnread("");
      }
    } catch (e) {
      if (live.current) setUnread(asText(e));
    } finally {
      reading.current = false;
    }
  }
  useEffect(() => {
    live.current = true;
    void read();
    const timer = native ? window.setInterval(read, 1000) : undefined;
    return () => {
      live.current = false;
      clearInterval(timer);
    };
  }, []);
  if (!native)
    return (
      <p className="meta">
        This desktop build cannot report update status. Install the current
        desktop release to update from here.
      </p>
    );
  if (!state)
    return unread ? (
      <p className="inline-error" role="alert">
        {unread}
      </p>
    ) : (
      <p className="empty-line">Reading update status…</p>
    );
  /**
   * A `long` action such as a download resolves minutes later. Its controls
   * are released once the desktop shows it started; the poll reports the rest.
   */
  async function run(
    action: () => Promise<UpdateState | void>,
    long = false,
  ) {
    setPending(true);
    setError("");
    const done = action().then(
      (next) => {
        if (live.current && next) setState(next);
      },
      (e) => {
        if (live.current) setError(asText(e));
      },
    );
    await (long ? read(true) : done);
    if (live.current) setPending(false);
  }
  const s = state.status,
    github = state.updateMode === "github",
    updateId = github && native.updateAndRestart && state.githubUpdateId,
    dmgId = github && s === "available" && state.githubDmgId,
    releasePage = github && state.githubReleasePageOnly === true,
    feed = hasUpdateFeed(state),
    working = data.runs.some(r =>
      (r.status === "running" && !(r.auto_review && r.review_of && r.review_digest && !r.helper_of && !r.stop_requested)) ||
      (r.status === "waiting" && !r.detached &&
        (r.helper_of || r.native_command || r.stop_requested || !r.question || r.question.kind === "permission"))),
    when = relative(state.lastChecked);
  const check = (text: string) => (
    <button
      className="secondary"
      disabled={pending}
      onClick={() => run(() => native.checkForUpdates())}
    >
      <RefreshCw />
      {text}
    </button>
  );
  const download = (
    <button
      className={updateId ? "secondary" : "primary"}
      disabled={pending}
      onClick={() => run(() => native.downloadUpdate(dmgId || undefined), !github || !!dmgId)}
    >
      {releasePage ? <ExternalLink /> : <Download />}
      {releasePage ? "View release on GitHub" : dmgId ? "Download and open DMG" : github ? "Download installer" : "Download update"}
    </button>
  );
  const update = updateId && (
    <button className="primary" disabled={pending}
      onClick={() => run(() => native.updateAndRestart!(updateId), true)}>
      <RotateCw />{working ? "Update when work finishes" : "Update and restart"}
    </button>
  );
  return (
    <>
      <Row
        title="Chaathans desktop"
        detail={
          (state.availableVersion && s !== "current" ? state.version + " installed → " + state.availableVersion + " available" : "Version " + state.version) +
          (feed
            ? state.lastChecked
              ? " · Checked " + (when === "Just now" ? "just now" : when)
              : " · Not checked yet"
            : "")
        }
      >
        <div className="actions">
          {(s === "idle" || s === "current") && check("Check for updates")}
          {s === "checking" && (
            <button className="secondary" disabled>
              <LoaderCircle className="spin" />
              Checking…
            </button>
          )}
          {s === "available" && <>{github && check("Check again")}{update || download}</>}
          {s === "error" && (
            <>
              {state.availableVersion && download}
              {check("Try again")}
              {update}
            </>
          )}
          {s === "ready" && (
            <>
              <button
                className={working ? "secondary" : "primary"}
                disabled={pending}
                onClick={() => run(() => native.installUpdate())}
              >
                <RotateCw />
                Restart and update
              </button>
              <button
                className={working ? "primary" : "secondary"}
                disabled={pending}
                onClick={() => run(() => native.installUpdate(true))}
              >
                <Clock3 />
                Update when work finishes
              </button>
            </>
          )}
          {s === "waiting" && (
            <button
              className="secondary"
              disabled={pending}
              onClick={() => run(() => native.cancelPendingUpdate())}
            >
              <X />
              Cancel scheduled update
            </button>
          )}
        </div>
      </Row>
      {s === "error" ? (
        <p className="inline-error" role="alert">
          {state.message}
        </p>
      ) : s === "available" && state.availableVersion && [
        "Version " + state.availableVersion + " is available.", "An update is available.",
      ].includes(state.message) ? null : (
        <p className="meta update-status" role="status">
          {(s === "downloading" || s === "installing") && (
            <LoaderCircle className="spin" />
          )}
          {state.message}
        </p>
      )}
      {s === "downloading" && (
        <div className="update-progress">
          <progress
            aria-label="Download progress"
            max={100}
            value={state.progress ?? undefined}
          />
          {state.progress != null && (
            <span className="meta">{Math.round(state.progress)}%</span>
          )}
        </div>
      )}
      {state.availableVersion && s !== "current" && (s !== "available" || state.notes.trim()) && (
        <div className="record">
          <div className="record-head">
            <Download />
            <strong>{state.notes.trim() ? "Release notes" : "Update status"}</strong>
            {s !== "available" && UPDATE_STAGE[s] && <span className="tag">{UPDATE_STAGE[s]}</span>}
          </div>
          {state.notes.trim() && <Prose>{state.notes}</Prose>}
        </div>
      )}
      {feed && (
        <Row
          title="Check automatically"
          detail="Look for stable releases while Chaathans is open."
        >
          <input
            type="checkbox" role="switch"
            aria-label="Check automatically"
            checked={state.automatic}
            onChange={(e) => {
              const enabled = e.target.checked;
              void run(() => native.setAutomaticUpdates(enabled));
            }}
          />
        </Row>
      )}
      {(error || unread) && (
        <p className="inline-error" role="alert">
          {error || unread}
        </p>
      )}
    </>
  );
}
export function Settings({
  data,
  actions: a,
  initial = "Appearance",
  openAgentUpdates = false,
  initialHit,
  onLeaveLinkedTab,
  onThemeChat,
  onSourceChat,
  onExtensionDraft,
  onImportChats,
  onOpenSetup,
  onAvailability,
  personalityDraft,
  setPersonalityDraft,
}: {
  data: State;
  actions: Actions;
  initial?: string;
  openAgentUpdates?: boolean;
  initialHit?: SettingHit;
  onLeaveLinkedTab?: (tab:string,hit?:SettingHit)=>void;
  onThemeChat: () => void;
  onSourceChat: () => void;
  onExtensionDraft?: (text:string, project?:string) => void;
  onImportChats?: () => void;
  onOpenSetup?: () => void;
  onAvailability: () => void;
  personalityDraft?: string;
  setPersonalityDraft: React.Dispatch<React.SetStateAction<string | undefined>>;
}) {
  const [tab, setTab] = useState(initial),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [adding, setAdding] = useState(false),
    [editingRule, setEditingRule] = useState<Pick<Memory,"id"|"revision"> | null>(null),
    [content, setContent] = useState(""),
    [scope, setScope] = useState("");
  const pref = data.preferences;
  const [undoRules,setUndoRules] = useState<{rule:Memory; expires:number}[]>([]);
  const nextExpiry = undoRules[0]?.expires;
  function dismissUndo(rule: Memory) {
    setUndoRules(items => items.filter(item => item.rule !== rule));
  }
  const [restored,setRestored] = useState(false);
  const reviewers = reviewerProfiles(pref);
  const automatic = reviewers.filter(r => r.automatic).length;
  const sounds = pref.notification_sounds ?? "off";
  const alerts = pref.availability === "sleeping" ? "Quiet mode" :
    [pref.desktop_notifications ? "Banners on" : "Banners off",
      {off:"Sounds off",input:"Input sounds",completion:"Completion sounds",both:"Both sounds"}[sounds]].join(" · ");
  useEffect(() => {
    if (!nextExpiry) return;
    const timeout = window.setTimeout(() => {
      setUndoRules(items => items.filter(item => item.expires > nextExpiry));
    }, Math.max(0, nextExpiry - Date.now()));
    return () => clearTimeout(timeout);
  }, [nextExpiry]);
  useEffect(() => {
    if (!restored) return;
    const timeout = window.setTimeout(() => setRestored(false), 3500);
    return () => clearTimeout(timeout);
  }, [restored]);
  const previewSound = window.chaathansDesktop?.previewNotificationSound;
  const memoryVersion = tab === "Memory" ? JSON.stringify(data.memories.map(m=>[m.id,m.revision,m.active,m.project_id,m.chat_id])) : undefined;
  const inventory = useMemoryResource<Memory[]>(tab === "Memory" ? "/memories" : undefined,memoryVersion);
  const [browseRegistry, setBrowseRegistry] = useState(false);
  const [justConnected, setJustConnected] = useState("");
  const [toolPreset, setToolPreset] = useState<ToolPreset | null>(null);
  const [projectSelection, setProjectSelection] = useState<string[] | null>(null);
  const [projectQuery,setProjectQuery] = useState("");
  const matchingProjects = data.projects.filter(p=>(p.name+" "+p.path).toLowerCase().includes(projectQuery.trim().toLowerCase()));
  const connectedProjects = data.projects.filter(project => pref.suggestion_project_ids?.includes(project.id));
  const nav = useRef<HTMLElement>(null);
  async function act(f: () => Promise<unknown>, onSaved?: () => void) {
    setBusy(true);
    setError("");
    try {
      await f();
      await a.sync();
      onSaved?.();
    } catch (e) {
      setError(asText(e));
    } finally {
      setBusy(false);
    }
  }
  const save = (v: object, onSaved?: () => void) => act(() => api("/preferences", "PATCH", v), onSaved);
  const [dynamicChat, setDynamicChat] = useSavedPreference(pref.dynamic_chat_ui === true,
    value => save({dynamic_chat_ui:value}));
  const groups = [
    ["Appearance", Palette],
    ["Agents", Layers],
    ["Workspace", Settings2],
    ["Auto-archive", Archive],
    ["Memory", BookOpen],
    ["Extensions", Box],
    ["Computer & browser", Monitor],
    ["Devices", CompanionsIcon],
    ["Experimental", FlaskConical],
    ["Updates", Download],
    ["About", Info],
  ] as const;
  const [hit,setHit] = useState(initialHit);
  useLayoutEffect(() => {
    if (hit) revealSetting(tab,hit.title);
  }, [tab,hit]);
  function switchTab(t: string, selection?:SettingHit) {
    if (onLeaveLinkedTab && ((openAgentUpdates && t !== "Agents") || (initial === "Updates" && t !== "Updates"))) {
      onLeaveLinkedTab(t,selection);
      return;
    }
    setToolPreset(null);
    nav.current?.closest(".page-scroll")?.scrollTo({top:0, behavior:"instant"});
    setHit(selection);
    setTab(t);
    setError("");
    setAdding(false);
  }
  const navigation = <nav ref={nav} className="settings-nav" aria-label="Settings sections">
    <SettingsSearch select={switchTab} hostUpdates={!!data.host_update}/>
    <select className="settings-section-picker" aria-label="Settings section" value={tab} onChange={e => switchTab(e.target.value)}>
      {groups.map(([name]) => <option key={name}>{name}</option>)}
    </select>
    {groups.map(([name, Icon]) =>
      <button key={name} aria-current={name === tab ? "page" : undefined} onClick={() => switchTab(name)}>
        <Icon/>{name}
      </button>)}
  </nav>;
  return (
    <div className="page settings-page">
      <h1>Settings</h1>
      <div className="settings-layout">
        {navigation}
        <section className="settings-main">
          <h2>{tab}</h2>
          {tab === "Appearance" && (
            <>
              <AppearanceChoices preferences={pref} save={save} busy={busy}/>
              <ExtensionSettings directory="appearance" data={data} changed={a.sync}/>
              <Row
                title="Custom theme"
                detail="Describe a palette and preview it in chat."
              >
                <button className="secondary" onClick={onThemeChat}>
                  <Palette />
                  Create in chat
                </button>
              </Row>
              {pref.previous_theme && (
                <Row title="Previous appearance">
                  <button
                    className="secondary"
                    disabled={busy}
                    onClick={() =>
                      act(() => api("/preferences/undo-theme", "POST", {}))
                    }
                  >
                    <Undo2 />
                    Restore theme
                  </button>
                </Row>
              )}
              <Row title="Customize the app source" detail="Change built-in screens and behavior in a project chat. Test a local build and review it before replacing your app.">
                <button className="secondary" onClick={onSourceChat}><CodeXml/>Open source chat…</button>
              </Row>
            </>
          )}
          {tab === "Auto-archive" && <AutoArchiveSettings preferences={pref} save={save} busy={busy}
            sync={a.sync} open={()=>a.go({view:"archive"})}/>}
          {tab === "Agents" && (
            <div className="agents-settings">
              <section className="agent-settings-section" aria-labelledby="chat-defaults">
                <h3 id="chat-defaults">Chat defaults</h3>
                <AgentFields role="writer" data={data} values={pref} save={save}/>
              </section>
              <details className="settings-group agent-settings-section reviewer-section">
                <DisclosureSummary><span className="section-summary"><strong>Independent reviewers</strong>
                  <small>{automatic ? "Automatic reviewers check changes that need a second look." : "Request a second opinion from a finished response."}</small></span>
                  <span className="meta">{automatic} automatic · {reviewers.length-automatic} on request</span>
                </DisclosureSummary>
                <ReviewProfiles data={data} save={save}/>
              </details>
              <section className="agent-settings-section" aria-label="Agent availability">
              <div className="settings-section-head"><h3>Local coding clients</h3>
                <div className="agent-discovery-actions">
                <button type="button" className="secondary" onClick={()=>setBrowseRegistry(true)}>
                  <Search aria-hidden="true"/>Browse ACP registry
                </button>
                <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api("/providers/refresh", "POST", {}))}>
                  <RefreshCw aria-hidden="true"/>Refresh clients
                </button>
                </div>
              </div>
              <p className="section-description">Choose which agents can start chats, reviews, and background tasks. Turning one off lets its current turn finish.</p>
              {browseRegistry && <AgentRegistry providers={[...data.providers,...(data.disabled_providers || [])]} close={()=>setBrowseRegistry(false)} connected={id=>{
                setJustConnected(id);
                setBrowseRegistry(false);
                void a.sync();
              }}/>}
              <ProviderInventory providers={[...data.providers,...(data.disabled_providers || [])].sort((a,b)=>(a.name || a.id).localeCompare(b.name || b.id))}
                disabledIds={pref.disabled_providers || []} busy={busy}
                setEnabled={(id,enabled)=>act(()=>api("/providers/"+encodeURIComponent(id)+"/enabled","PUT",{enabled}))}
                refresh={a.sync} justConnected={justConnected}
                tested={id=>setJustConnected(value=>value===id ? "" : value)}/>
              </section>
              <section className="agent-settings-section agent-tools" aria-labelledby="agent-tools">
              <h3 id="agent-tools">Setup and maintenance</h3>
              {data.host_update && !window.chaathansDesktop && <HostAdapters sync={a.sync}/>}
              <ReviewWorkerSettings/>
              <AgentUpdates providers={data.providers} initiallyOpen={openAgentUpdates} onCloseLink={()=>onLeaveLinkedTab?.("Agents")}/>
              {onImportChats && <Row title="Chat history" detail="Choose chats from a connected agent and assign them to projects.">
                <button className="secondary" onClick={onImportChats}>Import chats</button>
              </Row>}
              <RegisteredAdapters projects={data.projects} changed={a.sync}/>
              </section>
            </div>
          )}
          {tab === "Workspace" && (
            <>
              {onOpenSetup && <RoleHelpRow id="workspace-role-help" label={<strong>Workspace setup</strong>} detail="Choose an agent, set initiative and project roles, or import chats.">
                <button type="button" className="secondary" onClick={onOpenSetup}>Open setup</button>
              </RoleHelpRow>}
              <section className="workspace-settings-group" aria-labelledby="background-work"><h3 id="background-work">Background work</h3>
              <Row title="Workspace initiative" detail={pref.initiative === "no" ? "Automatic watches are paused. You can still start a task yourself."
                : pref.initiative === "high" ? "Scheduled watches run, and eligible projects can start experiments."
                : "Scheduled watches run while this computer is awake."}
                hint="Medium runs scheduled watches. High enables experiments by default for non-contributor projects. You can choose projects individually at Medium or High. Off pauses automatic watches. You can still start a task yourself.">
                <select
                  aria-label="Workspace initiative"
                  value={pref.initiative}
                  onChange={(e) => save({ initiative: e.target.value })}
                >
                  {["no", "medium", "high"].map((x) => (
                    <option key={x} value={x}>
                      {x === "no" ? "Off" : x === "medium" ? "Medium" : "High"}
                    </option>
                  ))}
                </select>
              </Row>
              <ExperimentCoverage projects={data.projects} watches={data.watches}
                save={(id,local_experiments)=>act(()=>api("/projects/"+encodeURIComponent(id),"PATCH",{local_experiments}))}
                openWatches={id=>a.go({view:"watches",project:id})}/>
              <BackgroundRunLimits concurrency={pref.background_concurrency ?? MAX_BACKGROUND_RUNS} daily={pref.background_daily_limit ?? 0}
                unlimitedExperiments={pref.unlimited_concurrent_experiments}
                busy={busy} save={save}/>
              <Row title="Use allowance before reset" detail="On High, use an expiring allowance for an extra experiment." hint="Your provider must report a recent balance and reset time. The daily limit still applies."><input type="checkbox" role="switch" aria-label="Use allowance before reset" checked={Boolean(pref.use_expiring_allowance)} onChange={e=>save({use_expiring_allowance:e.target.checked})}/></Row>
              {!!Object.keys(data.allowances || {}).length && <details className="settings-group allowance-reports">
                <DisclosureSummary>Reported agent allowances</DisclosureSummary>
                {Object.entries(data.allowances || {}).map(([id,report])=><ReportedAllowance key={id} report={report} provider={id}
                  name={providerName(data.providers,id)}/>)}
              </details>}
              </section>
              <section className="workspace-settings-group" aria-labelledby="workspace-suggestions"><h3 id="workspace-suggestions">Suggestions</h3>
              <Row title="Suggest follow-up work" detail={"Find follow-up work using up to 4 model turns per UTC day. " + (pref.background_daily_limit ? "These count toward your daily limit of " + pref.background_daily_limit + "." : "Your daily background runs are unlimited.")}
                hint="This allowance includes agent searches for provider releases. Each turn also counts toward any daily background run limit.">
                <input type="checkbox" role="switch" aria-label="Suggest follow-up work" checked={pref.auto_suggestions !== false}
                  disabled={busy} onChange={e => save({ auto_suggestions: e.target.checked })}/>
              </Row>
              {pref.auto_suggestions !== false && pref.initiative === "high" && <><Row title="Research provider releases"
                detail="Check provider announcements for changes worth testing." hint="Claude Code searches public announcements. Codex and Copilot read their public release feeds. Relevant changes appear in Suggestions.">
                <input type="checkbox" role="switch" aria-label="Research provider releases" checked={pref.research_releases !== false}
                  disabled={busy} onChange={e => save({research_releases:e.target.checked})}/>
              </Row>
                {Object.entries(data.release_checks || {}).map(([id,check])=><p className="meta" key={id}>
                  {data.providers.find(p=>p.id===id)?.name || id} · {new Date(check.checked_at).toLocaleDateString()} · {check.found?"Found a release source":"No recent source confirmed"}
                </p>)}</>}
              {pref.auto_suggestions !== false && data.projects.length > 0 && <Row title="Cross-project suggestions"
                detail={connectedProjects.length > 3 ? connectedProjects.length + " projects selected" : connectedProjects.length ? connectedProjects.map(project => project.name).join(", ") : "Choose which projects the agent can consider together."}>
                <button type="button" className="secondary" onClick={() => {setProjectQuery("");setProjectSelection(connectedProjects.map(project => project.id));}}>Choose projects</button>
              </Row>}
              {projectSelection !== null && <Dialog title="Projects for suggestions" onClose={() => setProjectSelection(null)}>
                <p className="meta">Choose at least two projects to compare recent chats across them. Clear the selection to keep projects separate.</p>
                {data.projects.length > 12 && <Field label="Find projects"><input type="search" data-dialog-focus value={projectQuery}
                  placeholder="Search by name or folder" onChange={e=>setProjectQuery(e.target.value)}/></Field>}
                <div className="suggestion-project-picker">
                  {!matchingProjects.length && <p className="meta" role="status">No matching projects.</p>}
                  {matchingProjects.map(project => <label key={project.id}>
                    <input type="checkbox" checked={projectSelection.includes(project.id)} onChange={e =>
                      setProjectSelection(e.target.checked ? [...projectSelection, project.id] : projectSelection.filter(id => id !== project.id))} />
                    <span>{project.name}<small>{project.path}</small></span>
                  </label>)}
                </div>
                {error && <p role="alert">{error}</p>}
                <div className="dialog-actions">
                  <span className="meta selection-count" role="status">{projectSelection.length} selected{projectSelection.length === 1 ? " · Choose one more or clear" : ""}</span>
                  <button type="button" className="secondary" onClick={() => setProjectSelection(null)}>Cancel</button>
                  <button type="button" className="primary" disabled={busy || projectSelection.length === 1} onClick={() => act(async () => {
                    await api("/preferences", "PATCH", { suggestion_project_ids: projectSelection });
                    setProjectSelection(null);
                  })}>Save projects</button></div>
              </Dialog>}
              </section>
              <section className="workspace-settings-group" aria-labelledby="availability-notifications"><h3 id="availability-notifications">Availability and notifications{window.chaathansDesktop && <span className="meta">{alerts}</span>}</h3>
              {window.chaathansDesktop && <>
                <Row title="Desktop notifications" detail="Show banners for decisions, reminders, release suggestions and background findings.">
                  <input type="checkbox" role="switch" aria-label="Desktop notifications" checked={!!pref.desktop_notifications}
                    disabled={busy} onChange={e => save({desktop_notifications:e.target.checked})}/>
                </Row>
                <Row title="Notification sounds" detail="Play a short chime, even with banners off. Quiet mode mutes alerts.">
                  <div className="notification-sound-controls">
                    <select aria-label="Notification sounds" value={sounds} disabled={busy}
                      onChange={e => save({notification_sounds:e.target.value})}>
                      <option value="off">Off</option>
                      <option value="input">Input needed</option>
                      <option value="completion">Task complete</option>
                      <option value="both">Both</option>
                    </select>
                    {previewSound && sounds !== "off" && <div className="sound-previews" role="group" aria-label="Preview sounds">
                      {(["input", "completion"] as const).filter(kind => sounds === "both" || sounds === kind).map(kind =>
                        <button type="button" key={kind} aria-label={`Preview ${kind} chime`} disabled={busy}
                          onClick={() => { setError(""); void previewSound(kind).catch(cause => setError(asText(cause))); }}>
                          <Play aria-hidden="true"/>{sounds !== "both" ? "Preview" : kind === "input" ? "Input" : "Completion"}
                        </button>)}
                    </div>}
                  </div>
                </Row>
              </>}
              <Row
                title="Availability"
                detail="Quiet notifications for a set time. Background work can run in either mode."
              >
                <AvailabilityButton preferences={pref} open={onAvailability}/>
              </Row>
              <Row
                title="Keep awake during my tasks"
                detail="Release the sleep request when the last user-started task stops."
              >
                <input
                  type="checkbox" role="switch"
                  aria-label="Keep awake during my tasks"
                  checked={!!pref.keep_awake}
                  onChange={(e) => save({ keep_awake: e.target.checked })}
                />
              </Row>
              <EveningReminder preferences={pref} busy={busy} save={save}/>
              <Row title="Morning digest" detail="Collect results and pending decisions when your quiet period ends.">
                <input type="checkbox" role="switch" aria-label="Morning digest" checked={pref.morning_digest_enabled === true}
                  disabled={busy} onChange={e => save({ morning_digest_enabled: e.target.checked })}/>
              </Row>
              </section>
              <section className="workspace-settings-group" aria-labelledby="chat-project-defaults"><h3 id="chat-project-defaults">Chat and project defaults</h3>
              <AgentWorkPreferences preferences={pref} workspaceDraft={personalityDraft} onDraft={setPersonalityDraft}
                save={values => save(values, () => {
                  if ("personality" in values) setPersonalityDraft(current => current?.trim() === values.personality ? undefined : current);
                })}/>
              <Row title="Preferred editor">
                <PreferredEditor value={pref.editor || "code"} onChange={editor => save({editor})}/>
              </Row>
              <Row title="Pin Open in IDE to the toolbar">
                <input
                  type="checkbox" role="switch"
                  aria-label="Pin Open in IDE"
                  checked={!!pref.ide_pinned}
                  onChange={(e) => save({ ide_pinned: e.target.checked })}
                />
              </Row>
            </section>
            </>
          )}
          {tab === "Memory" && (
            <>
              <Row title="Learn from feedback" detail="Automatic learning saves standing preferences for the workspace, project or chat where they apply. You can undo a change in the chat.">
                <select aria-label="Learn from feedback" disabled={busy}
                  value={pref.suggest_rules === false ? "off" : pref.auto_save_preferences === false ? "review" : "auto"}
                  onChange={e => save({suggest_rules:e.target.value !== "off", auto_save_preferences:e.target.value === "auto"})}>
                  <option value="off">Off</option>
                  <option value="review">Review suggestions</option>
                  <option value="auto">Save automatically</option>
                </select>
              </Row>
              <MemoryMarkdown projects={data.projects} chats={data.chats} changed={a.sync}/>
              <div className="section-head">
                <h3>Saved rules</h3>
                <button
                  onClick={e => {
                    e.currentTarget.focus({preventScroll:true});
                    setEditingRule(null);
                    setAdding(true);
                    setContent("");
                    setScope("");
                  }}
                  className="secondary"
                >
                  <Plus />
                  Add rule
                </button>
              </div>
              {inventory.error && <div><p role="alert">{inventory.error}</p><button type="button" onClick={inventory.retry}>Retry loading memories</button></div>}
              {!inventory.data && !inventory.error && <p role="status">Loading saved rules…</p>}
              {restored && <p className="meta" role="status">Rule restored.</p>}
              {undoRules.map(({rule:forgotten}) => <div key={forgotten.id} role="status" className="rule-undo">
                <span>{forgotten.chat_id ? "Chat" : forgotten.project_id ? "Project" : "Global"} rule removed · {forgotten.content}</span>
                <button type="button" className="text-button" disabled={busy} onClick={()=>void act(
                  async () => {
                    try {
                      await api("/memories/"+forgotten.id,"PATCH",{active:true,expected_revision:forgotten.revision});
                    } catch (error) {
                      if (error instanceof RequestError && error.status === 409) dismissUndo(forgotten);
                      throw error;
                    }
                    dismissUndo(forgotten);
                    setRestored(true);
                  }
                )}>Undo</button>
              </div>)}
              <ul className="memory-list" aria-label="Saved rules">{inventory.data
                ?.filter((m) => m.active !== false)
                .map((m) => {
                  const ScopeIcon = m.chat_id ? MessageSquare : m.project_id ? Folder : Globe2;
                  return <li key={m.id} className="memory-row">
                    <div className="memory-rule">
                      <p>{m.content}</p>
                      <MemoryConditions memory={m}/>
                      <div className="memory-origin">
                        <span className="rule-scope"><ScopeIcon aria-hidden="true"/>
                          {m.chat_id ? "Chat · " + (data.chats.find(c => c.id === m.chat_id)?.title || "Archived chat")
                            : m.project_id ? "Project · " + (data.projects.find(p => p.id === m.project_id)?.name || "Unknown project") : "Global"}
                        </span><span>{m.source || "Saved by you"}</span>
                      </div>
                    </div>
                    <div className="memory-actions">
                      <button disabled={busy} onClick={e => {
                        e.currentTarget.focus({preventScroll:true});
                        setEditingRule({id:m.id,revision:m.revision || 1});
                        setContent(m.content);
                        setAdding(true);
                      }}>Edit</button>
                      <button
                        className="forget-rule" disabled={busy}
                        onClick={() =>
                          act(async () => {
                            const removed = await api<Memory>("/memories/"+m.id,"PATCH",{
                              active:false, expected_revision:m.revision || 1,
                            });
                            if (removed.revision && !removed.active) {
                              setRestored(false);
                              const entry = {rule:removed, expires:Date.now()+15000};
                              setUndoRules(items => [...items.filter(item => item.rule.id !== removed.id), entry]);
                            }
                          })
                        }
                      >
                        Forget
                      </button>
                    </div>
                  </li>;
                })}</ul>
              {inventory.data && !inventory.data.some(
                (m) => !("active" in m) || m.active !== false,
              ) && <p className="empty-line">No saved rules yet.</p>}
            </>
          )}
          {tab === "Extensions" && <ExtensionSettings initialPreset={toolPreset} data={data} changed={a.sync} onDraft={onExtensionDraft}/>}
          {tab === "Computer & browser" && <ComputerBrowserSettings preferences={pref} save={save} busy={busy}
            configureTools={preset => { switchTab("Extensions"); setToolPreset(preset); }}/>}
          {tab === "Devices" && <CompanionSettings data={data} />}
          {tab === "Experimental" && (
            <Row title="Dynamic chat UI"
              detail="Let agents add a diagram, chart or interactive example when it helps explain an answer. Turning this off hides visuals and keeps written replies."
              hint="Visuals can run agent-written JavaScript in an isolated frame. You can show existing visuals again by turning this back on.">
              <input type="checkbox" role="switch" aria-label="Dynamic chat UI" disabled={busy}
                checked={dynamicChat} onChange={e => setDynamicChat(e.target.checked)}/>
            </Row>
          )}
          {tab === "Updates" && (window.chaathansDesktop
            ? <Updates data={data} snapshot={hit?.snapshot} />
            : <HostUpdates data={data} busy={busy} act={act} />)}
          {tab === "About" && <About/>}
          {error && (
            <p className="inline-error" role="alert">
              {error}
            </p>
          )}
        </section>
      </div>
      {adding && tab === "Memory" && <Dialog title={editingRule ? "Edit rule" : "Add a rule"} onClose={()=>setAdding(false)}>
        <form onSubmit={e=>{e.preventDefault();void act(async()=>{if (editingRule) await api("/memories/"+editingRule.id,"PATCH",{content,expected_revision:editingRule.revision});
          else await api("/memories","POST",{content,project_id:scope||null});
          setAdding(false)})}}>
        {!editingRule && <DestinationField label="Scope" value={scope} change={setScope}
          groups={[{choices:[{id:"",name:"Global"}]},{label:"Projects",choices:projectChoices(data.projects)}]}/>}
        <Field label="Rule"><textarea maxLength={64000} required data-dialog-focus rows={4} value={content} onChange={e=>setContent(e.target.value)}/></Field>
        {error&&<p role="alert">{error}</p>}<div className="dialog-actions"><button type="button" onClick={()=>setAdding(false)}>Cancel</button><button className="primary" disabled={busy || !content.trim()}>Save</button></div>
        </form></Dialog>}
    </div>
  );
}
