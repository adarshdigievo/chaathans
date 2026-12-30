import { Suggestions, SuggestionSources, chatSuggestions } from "./Suggestions";
import { Pencil as ChatPencil, Folder as ChatFolder, Trash2 } from "lucide-react";
import { actionableApproval, attentionItems, chatRoute, chatSignals } from "./attention";
import { ChatSignal, FoldedProjectSignal, foldedProjectSignals } from "./ChatSignal";
import { folderPreferences, folderQualifiers } from "./projectTree";
import { ChatTime } from "./ChatTime";
import { ArchivedChats, ArchiveAction, ChatActionDialog, type ChatAction } from "./ChatArchive";
import { AttentionSidebar, AttentionInbox, DigestEntries } from "./AttentionInbox";
import { AgentSignIn } from "./AgentSignIn";
import { EvidenceDraftContext, VisualReminderNotice } from "./EvidenceDraft";
import { ShowImagePreviews } from "./AttachmentPreview";
import { ModelHistory, usePreloadModels } from "./useProviderOptions";
import { CurrentMemories } from "./RunMemory";
import { InspectorLayout, NavigationDivider } from "./Inspector";
import { openSideChat, SideChat, type SideChatRequest } from "./SideChat";
import { AppshotLauncher } from "./Appshot";
import { WorkspaceSurfaces } from "./WorkspaceSurfaces";
import { ProjectTerminalLauncher, supportsProjectShell } from "./ProjectShell";
import { CommandPalette } from "./CommandPalette";
import { UsageIndicator } from "./UsageIndicator";
import { RecentResponses } from "./RecentResponses";
import { AvailabilityButton, AvailabilityDialog } from "./Availability";
import { TonightDialog, TonightHistory } from "./Tonight";
import { AgentUpdateBanner, AgentUpdateHost } from "./AgentUpdates";
import { OpenProjectTabs } from "./OpenProjectTabs";
import { HeaderActions, WorkspaceHeader } from "./WorkspaceHeader";
import { ContextMenu, type MenuAnchor, SidebarPins, SidebarPinMenu, ItemContextRow, type PinMenuTarget } from "./SidebarPins";
import { ProjectNavigation } from "./ProjectNavigation";
import { ChatPullRequestIcon, PullRequestLink, usePullRequests } from "./PullRequestLink";
import { HiddenProjectsDialog } from "./SidebarProjects";
import { RecentChatContent, RecentSidebarChats, sidebarPullRequests, type RecentRow } from "./RecentChats";
import { useSavedPreference } from "./useSavedPreference";
import { ProjectDiffSurface, ProjectFilesSurface } from "./ProjectSurfaces";
import { ExtensionSettings, ExtensionView } from "./Extensions";
import { GitHubWatcher } from "./GitHubWatcher";
import { ExtensionLaunchers, extensionScopes, hasPlacement, InterfaceStyles } from "./InterfaceExtensions";
import { ProjectEditor } from "./ProjectEditor";
import {
Activity,
Archive,
GitPullRequest,
ArrowRight,
ArrowUpCircle,
Bell,
CalendarClock,
Bot,
FlaskConical,
ChevronRight,
CircleAlert,
Folder,
FolderOpen,
FolderPlus,
FolderClosed,
History,
Kanban,
NotebookPen,
LoaderCircle,
Ellipsis,
Lightbulb,
MessageSquare,
Menu,
PanelLeftClose,
PanelLeftOpen,
Plus,
Search,
Settings2,
SquarePen,
Sun,
X
} from "lucide-react";
import { Fragment,useCallback,useEffect,useLayoutEffect,useMemo,useRef,useState } from "react";
import { chatSections, listOptions, ListHeading, projectSections } from "./ListOrder";
import { GoalDialog, GoalStatus } from "./ChatGoal";
import { Flag } from "lucide-react";
import { appendCapturedFile, copyDraftFiles, sendWithFiles, type DraftFile, type AgentSelection } from "./chatFiles";
import { bindReviewedFile } from "./reviewedAttachments";
import { draftStorage, readDraftWriter, type DraftWriter } from "./draftStorage";
import { canFocusComposer, canRequestReview, Composer, RunDetails, Transcript } from "./Chat";
import { ChatCommandDialog, type CommandDraft } from "./ChatCommandDialog";
import { BrandMark,Dialog,Empty,Field,IconButton } from "./controls";
import { Settings } from "./Settings";
import type { SettingHit } from "./SettingsSearch";
import { NativeChatImport } from "./NativeChatImport";
import { Import as ImportIcon } from "lucide-react";
import { Onboarding } from "./Onboarding";
import { useAppearance } from "./theme";
import {
activeRun,
chatActivityAt,
api,
pollSnapshot,
RequestError,
type Snapshot,
asText,
routeFromHash,
routeHash,
type Chat,
type ChatDetail,
type PermissionMode,
type RegistryMode,
type Route,
type State
} from "./types";
import {
Board,
NewWatchDialog,
ProjectDialog,
ProjectPane,
WatchesPane,
} from "./Workspace";
const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform),
  MOD = IS_MAC ? "⌘" : "Ctrl+";
const brand = (
  <span className="brand-mark">
    <BrandMark />
  </span>
);
function byProject<T extends {project_id?: string | null}>(items: T[]) {
  const grouped = new Map<string, T[]>();
  for (const item of items) {
    const id = item.project_id || "";
    const group = grouped.get(id);
    if (group) group.push(item);
    else grouped.set(id, [item]);
  }
  return grouped;
}
function AgentSetupHint({open}: {open: () => void}) {
  return <p className="compose-session-notice setup-hint">
    <span>Connect an agent to send. Your draft stays here.</span>
    <button type="button" className="chat-inline-action" onClick={open}>Connect agent</button>
  </p>;
}
function readFailure(error: unknown) {
  return error instanceof Error ? error : new Error(asText(error));
}
function lostConnection(error: Error | null) {
  return error instanceof RequestError && (error.status === 0 || error.status === 408);
}
function UpdateShortcut({data, open}: {data: State; open: () => void}) {
  const bridge = window.chaathansDesktop;
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    if (!bridge?.onUpdateAvailable || !bridge.getUpdateState) return;
    let initial = true;
    const unsubscribe = bridge.onUpdateAvailable(next => {
      initial = false;
      setVersion(next);
    });
    void bridge.getUpdateState().then(state => {
      if (initial) setVersion(state.availableVersion);
    }).catch(() => {});
    return () => { initial = false; unsubscribe(); };
  }, [bridge]);
  const available = bridge ? version : data.host_update?.available && data.host_update.latest;
  if (!available) return null;
  return <button className="side-row" onClick={open}>
    <ArrowUpCircle aria-hidden="true"/>Update to {available}
  </button>;
}

export function App() {
  const [planRevision, setPlanRevision] = useState(0);
  const [data, setData] = useState<State | null>(null),
    [route, setRoute] = useState<Route>(routeFromHash),
    [detail, setDetail] = useState<ChatDetail | null>(null),
    [readError, setReadError] = useState<Error | null>(null),
    [detailError, setDetailError] = useState<Error | null>(null),
    [reconnecting, setReconnecting] = useState(false),
    [restartFailed, setRestartFailed] = useState(false);
  const [dialog, setDialog] = useState(""),
    [optionHeld, setOptionHeld] = useState(false),
    [hidden, setHidden] = useState(false),
    [mobile, setMobile] = useState(false),
    [narrow, setNarrow] = useState(() => matchMedia("(max-width: 719px)").matches),
    [folderOverrides, setFolderOverrides] = useState(folderPreferences),
    [revealedFolder, setRevealedFolder] = useState<string>(),
    [toast, setToast] = useState(""),
    [draftWriter, setDraftWriter] = useState<{scope: string; writer: DraftWriter}>(),
    [seed, setSeed] = useState<{
      key: number;
      text: string;
      context?: string[];
      appendTo?: string;
      onlyIfEmpty?: boolean;
    } | null>(null),
    [sending, setSending] = useState(false);
  const [manageChat,setManageChat] = useState<{chat:Chat;action:ChatAction} | null>(null);
  const [chatAction, setChatAction] = useState<"title"|"project"|null>(null);
  const [commandDraft, setCommandDraft] = useState<CommandDraft>();
  const [sideChatRequest, setSideChatRequest] = useState<SideChatRequest>();
  const [toolsMenu, setToolsMenu] = useState<MenuAnchor | null>(null);
  const [pinMenu,setPinMenu] = useState<PinMenuTarget | null>(null);
  const workspaceHeading = useRef<HTMLElement>(null);
  const [selectedTabId, setSelectedTabId] = useState<string>();
  const launchProjectShell = useRef<(()=>void) | null>(null);
  const [terminalNotice, setTerminalNotice] = useState<HTMLDivElement|null>(null);
  const [chatLimits, setChatLimits] = useState<Record<string, {size:number; limit:number}>>({});
  function toggleFolder(id: string, wasOpen: boolean) {
    if (revealedFolder === id) setRevealedFolder(undefined);
    const next = {...folderOverrides, [id]: !wasOpen};
    setFolderOverrides(next);
    try { localStorage.setItem("chaathans.expandedProjects", JSON.stringify(next)); } catch {}
  }
  const [editTitle, setEditTitle] = useState(""),
    [attach, setAttach] = useState(""),
    [dialogError, setDialogError] = useState(""),
    [settingsTab, setSettingsTab] = useState("Appearance");
  const [personalityDraft, setPersonalityDraft] = useState<string>();
  const routeRef = useRef(route),
    request = useRef(0),
    first = useRef(true);
  const workspaceSnapshot = useRef<Snapshot<State> | null>(null);
  const chatSnapshot = useRef<Snapshot<ChatDetail> | null>(null);
  const pollController = useRef<AbortController | null>(null);
  const sidebar = useRef<HTMLElement>(null);
  const [composerFooter, setComposerFooter] = useState<HTMLDivElement | null>(null);
  const sidebarTrigger = useRef<HTMLButtonElement>(null);
  const previousNav = useRef({ narrow, hidden, mobile });
  const restoredFocus = useRef("");
  const openingFocus = useRef<Element | null>(null);
  useLayoutEffect(() => {
    openingFocus.current = document.activeElement;
  }, [route.view, route.id, route.project]);
  useEffect(() => {
    const query = matchMedia("(max-width: 719px)");
    function viewportChanged() {
      setNarrow(query.matches);
      if (!query.matches) setMobile(false);
    }
    query.addEventListener("change", viewportChanged);
    return () => query.removeEventListener("change", viewportChanged);
  }, []);
  useLayoutEffect(() => {
    const prev = previousNav.current;
    previousNav.current = { narrow, hidden, mobile };
    if (document.querySelector("dialog[open]")) return;
    if (prev.mobile !== mobile || (!narrow && prev.hidden !== hidden)) {
      const visible = narrow ? mobile : !hidden;
      const button = visible ? sidebar.current?.querySelector("button") : sidebarTrigger.current;
      button?.focus({ preventScroll: true });
    } else if (narrow && !prev.narrow && sidebar.current?.contains(document.activeElement)) {
      sidebarTrigger.current?.focus({ preventScroll: true });
    }
  }, [narrow, mobile, hidden]);
  function toggleNavigation() {
    if (narrow) setMobile(value => !value);
    else setHidden(value => !value);
  }
  routeRef.current = route;
  const go = useCallback((r: Route) => {
    setSideChatRequest(undefined);
    if (r.message && r.view === "chat" && r.id === routeRef.current.id && routeRef.current.view === "chat") {
      requestAnimationFrame(() => window.dispatchEvent(new CustomEvent("chaathans:focus-message", {detail:{chatId:r.id,message:r.message}})));
    }
    if (r.view === "chat" && r.decision && r.id === routeRef.current.id && routeRef.current.view === "chat") {
      // Closing the mobile navigation restores focus before the next frame.
      requestAnimationFrame(() => window.dispatchEvent(new CustomEvent("chaathans:focus-decision", { detail: { chatId: r.id, decision: r.decision } })));
    }
    if (r.view === "settings" && r.id === "agent-updates" && routeRef.current.view === r.view && routeRef.current.id === r.id) {
      requestAnimationFrame(() => window.dispatchEvent(new Event("chaathans:focus-agent-updates")));
    }
    setDialog("");
    setMobile(false);
    setSeed(null);
    setDetailError(null);
    if (r.view !== "chat" || r.id !== routeRef.current.id) setDetail(null);
    routeRef.current = r;
    setRoute(r);
    location.hash = routeHash(r);
    try {
      localStorage.setItem("chaathans.lastRoute", routeHash(r));
    } catch {}
  }, []);
  const recoverStyles = useCallback(() => go({view:"settings", id:"interface-recovery"}), [go]);
  const readWorkspace = useCallback(async () => {
    const seq = ++request.current;
    const target = routeRef.current;
    const controller = new AbortController();
    pollController.current = controller;
    const deadline = window.setTimeout(() => controller.abort(
      new RequestError("The workspace service took too long to respond.", 408)), 15000);
    const detailRead = target.view === "chat" && target.id
      ? pollSnapshot("/chats/" + target.id, chatSnapshot.current, "owner", controller.signal).then(snapshot => {
          if (seq === request.current && routeRef.current.id === target.id) {
            chatSnapshot.current = snapshot;
            setDetail(snapshot.data);
            setDetailError(null);
          }
        }, e => {
          if (seq === request.current) setDetailError(readFailure(controller.signal.reason ?? e));
        })
      : undefined;
    try {
      const snapshot = await pollSnapshot("/state", workspaceSnapshot.current, "owner", controller.signal);
      if (seq !== request.current) return;
      workspaceSnapshot.current = snapshot;
      const d = snapshot.data;
      setData(d);
      setReadError(null);
      setRestartFailed(false);
      if (first.current) {
        first.current = false;
        if (!location.hash) {
          const pending = attentionItems(d).filter(item => item.kind !== "experiment");
          if (pending.length) {
            go({ view: "approvals", id: pending.length === 1 ? pending[0].key : undefined });
            return;
          }
          let saved = "";
          try {
            saved = localStorage.getItem("chaathans.lastRoute") || "";
          } catch {}
          if (
            saved.startsWith("#/chat?") &&
            d.chats.some((c) => saved.includes(c.id))
          ) {
            location.hash = saved;
            // Restore the route with the first workspace snapshot, before hashchange fires.
            setRoute(routeFromHash());
            return;
          }
        }
      }
    } catch (e) {
      if (seq === request.current) setReadError(readFailure(controller.signal.reason ?? e));
    } finally {
      await detailRead;
      window.clearTimeout(deadline);
    }
  }, [go]);
  const poll = useRef<{enabled:boolean; timer?:number; reading:Promise<void>|null; again:boolean}>({
    enabled:false, reading:null, again:false,
  });
  const sync = useCallback(function refresh():Promise<void> {
    const current = poll.current;
    if (!current.enabled) return Promise.resolve();
    window.clearTimeout(current.timer);
    current.again = true;
    if (!current.reading) {
      current.reading = (async () => {
        try {
          // An action may have changed the host during an earlier read. Fold all
          // such refresh requests into one trailing read before scheduling again.
          do {
            current.again = false;
            await readWorkspace();
          } while (current.enabled && current.again);
        } finally {
          current.reading = null;
          if (current.enabled) {
            const state = workspaceSnapshot.current?.data;
            const active = state?.providers_pending || state?.runs.some(activeRun);
            current.timer = window.setTimeout(refresh, active ? 850 : 4500);
          }
        }
      })();
    }
    return current.reading;
  },[readWorkspace]);
  async function retryWorkspace() {
    if (reconnecting) return;
    setReconnecting(true);
    setRestartFailed(false);
    try {
      if (lostConnection(readError)) await window.chaathansDesktop?.reconnectWorkspace?.();
      await sync();
    } catch {
      setRestartFailed(true);
    } finally {
      setReconnecting(false);
    }
  }
  useEffect(() => {
    const current = poll.current;
    current.enabled = true;
    void sync();
    return () => {
      current.enabled = false;
      ++request.current;
      pollController.current?.abort();
      window.clearTimeout(current.timer);
    };
  }, [route.view, route.id, route.project, sync]);
  useEffect(() => {
    const locationChanged = () => {
      const r = routeFromHash();
      if (routeHash(r) !== routeHash(routeRef.current)) {
        setSideChatRequest(undefined);
        if (r.view !== "chat" || routeRef.current.view !== "chat" || r.id !== routeRef.current.id) setDetail(null);
        setSeed(null);
        setMobile(false);
        setDialog("");
        setDetailError(null);
        routeRef.current = r;
        setRoute(r);
      }
    };
    window.addEventListener("hashchange", locationChanged);
    // A deep link can arrive between the initial render and listener registration.
    locationChanged();
    return () => window.removeEventListener("hashchange", locationChanged);
  }, []);
  const prefs = data?.preferences;
  useEffect(() => {
    if (route.view !== "digest" || route.message !== "tonight") return;
    const clean: Route = {view: "digest"};
    history.replaceState(null, "", routeHash(clean));
    routeRef.current = clean;
    setRoute(clean);
    setDialog("tonight");
  }, [route.view, route.message]);
  usePreloadModels(data?.providers, prefs);
  useAppearance(prefs);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 3800);
    return () => clearTimeout(t);
  }, [toast]);
  function openDialog(name: string, opener?: HTMLElement) {
    opener?.focus({preventScroll: true});
    setDialogError("");
    setDialog(name);
  }
  // Leaving an update shortcut replaces the keyed Settings tree. Carry the
  // search hit across that mount only, including a resolved desktop feed.
  const [settingsHit,setSettingsHit] = useState<SettingHit>();
  useEffect(() => {
    if (settingsHit) setSettingsHit(undefined);
  }, [settingsHit]);
  function settings(tab = "Appearance", hit?:SettingHit) {
    setSettingsHit(hit);
    setSettingsTab(tab);
    go({ view: "settings" });
  }
  function openSetup() {
    const previous = routeRef.current;
    go({view: "setup"});
    history.replaceState({...history.state, chaathansSetupReturn: previous}, "");
  }
  function leaveSetup() {
    const previous: Route = history.state?.chaathansSetupReturn ?? {view: "new"};
    if (previous.view === "settings") setSettingsTab("Workspace");
    go(previous);
    requestAnimationFrame(() => {
      const target = previous.view === "settings" ? '.settings-nav [aria-current="page"]' : '.composer textarea';
      document.querySelector<HTMLElement>(target)?.focus({preventScroll:true});
    });
  }
  const openingTheme = useRef(false);
  async function themeChat() {
    if (openingTheme.current) return;
    openingTheme.current = true;
    const origin = routeRef.current;
    try {
      // A theme request must not reuse the one-off composer's text, files or related chats.
      const theme = await api<Chat>("/chats", "POST", {title:"Customize theme"});
      if (routeRef.current !== origin) return;
      setData(current => current && (current.chats.some(c => c.id === theme.id) ? current :
        {...current, chats:[...current.chats, theme]}));
      go({view:"chat", id:theme.id});
      setSeed({key:Date.now(), appendTo:theme.id, onlyIfEmpty:true,
        text:"Give Chaathans a graphite theme with a mint accent."});
    } catch (error) {
      setToast(asText(error));
    } finally {
      openingTheme.current = false;
    }
  }
  useEffect(() => {
    function release() { setOptionHeld(false); }
    function modifier(event: KeyboardEvent) {
      if (event.type === "keydown") {
        if (event.key === "Alt" && !event.repeat) setOptionHeld(true);
      } else if (!event.altKey && (event.key === "Alt" || event.code === "AltLeft" || event.code === "AltRight")) {
        release();
      }
    }
    window.addEventListener("keydown", modifier, true);
    window.addEventListener("keyup", modifier, true);
    window.addEventListener("blur", release);
    return () => {
      window.removeEventListener("keydown", modifier, true);
      window.removeEventListener("keyup", modifier, true);
      window.removeEventListener("blur", release);
    };
  }, []);
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || document.querySelector("dialog[open]")) return;
      if (e.key === "Escape") {
        setMobile(false);
        return;
      }
      if (e.key === "F10" && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey && window.chaathansDesktop?.showApplicationMenu) {
        e.preventDefault();
        if (!e.repeat) void window.chaathansDesktop.showApplicationMenu();
        return;
      }
      if (!(e.ctrlKey || e.metaKey)) return;
      const k = e.key.toLowerCase();
      if (!["b", "k", "n", "o", ","].includes(k)) return;
      e.preventDefault();
      if (k === "k") openDialog("search");
      if (k === "o") openDialog("project");
      if (k === ",") {
        if (e.altKey) go({view:"settings", id:"interface-recovery"});
        else settings();
      }
      if (k === "b") toggleNavigation();
      if (k === "n")
        go({ view: "new", project: e.shiftKey ? activeProjectId : undefined });
    }
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  });
  const chat = route.view === "chat" ? data?.chats.find((c) => c.id === route.id) : undefined;
  const scheduleChat = route.view === "watches" && route.chat ? data?.chats.find(c => c.id === route.chat) : undefined;
  const hasChatSchedules = !!chat && data?.watches.some(w => w.chat_id === chat.id);
  const chatGoal = chat && data?.goals?.filter(goal => goal.chat_id === chat.id)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
  useEffect(() => {
    if (route.view !== "chat" || chat?.archived || chat?.id !== restoredFocus.current) return;
    const input = document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message"]');
    if (input) {
      restoredFocus.current = "";
      if (canFocusComposer(openingFocus.current)) input.focus();
    }
  }, [chat?.id, chat?.archived, route.view, detail?.id]);
  // A project opened from another window can arrive before the next workspace snapshot.
  const activeProjectId = chat ? chat.project_id || undefined : route.project;
  const project = data?.projects.find(p => p.id === activeProjectId);
  const checkoutId = route.view === "files" || route.view === "changes" ? route.chat : undefined;
  const toolChat = checkoutId
    ? data?.chats.find(c => c.id === checkoutId && c.project_id === project?.id && c.worktree?.project_id === project?.id)
    : chat;
  // A stale or mismatched link must never give shell access to the shared checkout.
  const toolProject = project && toolChat?.worktree
    ? {...project, path:toolChat.worktree.path, worktree_chat_id:toolChat.id}
    : checkoutId ? undefined : project;
  const pullRequests = usePullRequests(chat?.id, project?.id);
  const newDraftScope = "new-" + (activeProjectId || "general");
  const composerScope = route.view === "chat" ? route.id! : newDraftScope;
  const storedWriter = useMemo<DraftWriter>(() => route.view === "new" || route.view === "chat"
    ? readDraftWriter(composerScope) : {choices: {}}, [composerScope, route.view]);
  const writerDraft = draftWriter?.scope === composerScope ? draftWriter.writer : storedWriter;
  const provider = route.view === "new" ? writerDraft.provider : undefined;
  const showTopTabs = data?.preferences.show_top_tabs !== false;
  const [showRecent, setShowRecent] = useSavedPreference(data?.preferences.sidebar_recent_chats === true, async value => {
    try {
      await api("/preferences", "PATCH", {sidebar_recent_chats: value});
      await sync();
    } catch (error) {
      setToast("Could not save the sidebar view. " + asText(error));
      throw error;
    }
  });
  function openChatSettings() {
    if (!chat) return;
    setChatAction(null);
    setEditTitle(chat.title);
    setAttach(chat.project_id || "");
    openDialog("chat");
  }
  async function changeTabVisibility(visible:boolean) {
    workspaceHeading.current?.focus({preventScroll:true});
    try {
      await api("/preferences","PATCH",{show_top_tabs:visible});
      await sync();
    } catch (error) { setToast(asText(error)); }
  }
  useEffect(() => {
    setRevealedFolder(chat?.archived ? undefined : project?.id);
  }, [route.view, route.id, project?.id, chat?.archived]);
  const sidebarProjects = useMemo(() => (data?.projects ?? []).filter(p => !p.sidebar_hidden), [data?.projects]);
  const hiddenProjects = useMemo(() => (data?.projects ?? []).filter(p => p.sidebar_hidden), [data?.projects]);
  const pathQualifiers = useMemo(() => folderQualifiers(sidebarProjects), [sidebarProjects]);
  const actions = {
    go,
    sync,
    toast: setToast,
  };
  const sidebarViews = useMemo(() => byProject((data?.extensions || []).filter(x =>
    x.enabled && (x.kind === "kanban" || x.kind === "view" && hasPlacement(x,"sidebar")))), [data?.extensions]);
  const sidebarScopes = useMemo(() => extensionScopes([...sidebarViews.values()].flat(), data?.projects || []), [sidebarViews, data?.projects]);
  const globalViews = sidebarViews.get("") || [];
  const visibleChats = useMemo(() => (data?.chats || []).filter(c => !c.archived), [data?.chats]);
  const chatsByProject = useMemo(() => {
    const parents = new Map(visibleChats.map(c => [c.id, c]));
    return byProject(visibleChats.filter(c => !c.parent_chat_id || parents.get(c.parent_chat_id)?.project_id !== c.project_id));
  }, [visibleChats]);
  const standaloneChats = chatsByProject.get("") || [];
  const navigationVisible = narrow ? mobile : !hidden;
  const quotaAnchor = navigationVisible ? null : composerFooter;
  // Same precedence as the host: this message, the chat, its project, the
  // workspace default, then the first signed-in agent.
  const selectedProvider =
    provider ||
    chat?.provider ||
    project?.provider ||
    prefs?.provider ||
    data?.providers.find((p) => !p.custom && (p.subscription_available ?? p.available))?.id ||
    "";
  // A provider change resets inherited model choices on the host.
  const firstSignedIn=data?.providers.find(p=>!p.custom && (p.subscription_available ?? p.available))?.id;
  const workspaceProvider = prefs?.provider || firstSignedIn;
  const defaultProvider = project?.provider || workspaceProvider;
  const inheritsWorkspace = workspaceProvider && defaultProvider === workspaceProvider;
  const defaultModel = project?.model || (inheritsWorkspace ? prefs?.model : undefined) || undefined;
  // Keep the defaults tied to their provider, even while the chat uses a different one.
  const defaults = {
    provider: defaultProvider, model: defaultModel,
    effort: project?.effort || (inheritsWorkspace && (!project?.model || project.model === prefs?.model)
      ? prefs?.effort : undefined) || undefined,
  };
  const configuredModel = selectedProvider === defaults.provider ? defaults.model : undefined;
  const configuredEffort = selectedProvider === defaults.provider ? defaults.effort : undefined;
  const composerSelection = chat
    ? {model: chat.model ?? undefined, effort: chat.effort ?? undefined, native_options: chat.native_options}
    : (provider || !configuredModel) ? writerDraft.choices[selectedProvider] : undefined;
  function rememberWriter(chosen: string, value: AgentSelection) {
    const writer = {provider: chosen, choices: {...writerDraft.choices, [chosen]: value}};
    setDraftWriter({scope: composerScope, writer});
    try { draftStorage.setItem("chaathans.draft-model." + composerScope, JSON.stringify(writer)); } catch { /* Keep it in this window. */ }
  }
  const suggestionDraft = route.view === "chat" && detail?.id === route.id && detail?.suggestion_id &&
    !detail.messages.length && !detail.runs.length ? detail : undefined;
  const suggestionCount = data?.suggestions?.filter(s => s.status === "pending").length || 0;
  const attention = useMemo(() => data ? attentionItems(data) : [], [data]);
  const signalFor = useMemo(() => data ? chatSignals(data, attention, chat?.id) : null, [data, attention, chat?.id]);
  const requestRows = useMemo(() => sidebarPullRequests(data?.chats ?? [], data?.runs ?? []), [data?.chats, data?.runs]);
  const chatSignal = chat && signalFor?.(chat.id);
  const folderSignal = useMemo(() => data ? foldedProjectSignals(data, attention, chat?.id) : null, [data, attention, chat?.id]);
  const latestResult = chat && detail?.id === chat.id && detail.latest_result_id !== detail.seen_result_id
    ? detail.latest_result_id : undefined;
  const openedResult = latestResult && detail?.experiment_run_id === latestResult && (
    (route.run && route.run !== latestResult) ||
    (route.message && !detail.messages.some(m => m.id === route.message && m.run_id === latestResult)) ||
    (route.decision?.startsWith("approval:") && !data?.approvals.some(a => "approval:" + a.id === route.decision && a.run_id === latestResult))
  ) ? undefined : latestResult;
  useEffect(() => {
    if (!chat?.id || !openedResult) return;
    let cancelled = false, pending = false, retry: number | undefined;
    function acknowledge() {
      if (cancelled || pending || document.visibilityState !== "visible") return;
      pending = true;
      void api("/chats/" + chat!.id + "/results/" + openedResult + "/seen", "POST")
        .then(() => { if (!cancelled) void sync(); })
        .catch(() => {
          pending = false;
          if (!cancelled) retry = window.setTimeout(acknowledge, 5000);
        });
    }
    acknowledge();
    document.addEventListener("visibilitychange", acknowledge);
    return () => {
      cancelled = true;
      window.clearTimeout(retry);
      document.removeEventListener("visibilitychange", acknowledge);
    };
  }, [chat?.id, openedResult, sync]);
  const chatRuns = data?.runs.filter(r => r.chat_id === chat?.id && !r.review_of && !r.network_retry_at && activeRun(r)) || [];
  const reconnect = data?.providers.find(p => p.id === selectedProvider && p.auth_recovery)
    || (route.view === "chat" && data?.providers.find(p => p.auth_recovery?.chat_id === route.id));
  const agentSetupNeeded = !reconnect && !readError && !!data?.providers.length && data.providers.every(
    p => p.available === false && (p.status === "signed_out" || p.status === "unavailable"),
  );
  const running = chatRuns.find(r => r.status !== "queued") || chatRuns[0];
  const disabledAgent = data?.disabled_providers?.find(p => p.id === selectedProvider);
  const allAgentsDisabled = !!prefs?.disabled_providers?.length && !data?.providers.length && !data?.providers_pending;
  const currentTitle =
    route.view === "chat"
      ? chat?.title || "Chat"
      : route.view === "project"
        ? project?.name || "Project"
        : {
            new: "New chat",
            "github-watcher": "GitHub Watcher",
            settings: "Settings",
            setup: "Workspace setup",
            approvals: "Needs you",
            suggestions: "Suggestions",
            watches: route.chat ? "Chat schedules" : "Watches",
            files: "Files",
            changes: "Changes",
            board: "Kanban",
            extension: data?.extensions.find(x=>x.id===route.id)?.name||"Sidebar view",
            activity: "Activity",
            archive: "Archived chats",
            digest: "Morning digest",
          }[route.view] || "Workspace";
  useEffect(() => {
    document.title = currentTitle + " · Chaathans";
  }, [currentTitle]);
  function createComposerChat(selection: AgentSelection, permission: PermissionMode, registryMode?: RegistryMode | null, title?: string) {
    return api<Chat>("/chats", "POST", {
      project_id: activeProjectId || null, title, model:selection.model, effort:selection.effort, native_options:selection.native_options,
      provider:(permission !== "auto" || registryMode || selection.model || selection.effort || selection.native_options ? selectedProvider : provider) || undefined, permission_mode:permission,
      ...(permission === "full" || registryMode ? {permission_provider:selectedProvider} : {}),
      ...(registryMode ? {registry_mode:registryMode} : {}),
    });
  }
  async function startSideChat(question: string, selection: AgentSelection, permission: PermissionMode,
    clearDraft: () => void, registryMode?: RegistryMode | null) {
    const origin = routeRef.current;
    const parent = chat || await createComposerChat(selection, permission, registryMode);
    const reveal = () => {
      if (routeRef.current !== origin) return;
      if (!chat) {
        setData(current => current && (current.chats.some(c => c.id === parent.id) ? current :
          {...current, chats:[...current.chats, parent]}));
        go({view:"chat", id:parent.id});
      }
      setSideChatRequest({parentId:parent.id});
    };
    try {
      if (question) {
        const child = await openSideChat(parent.id);
        // A busy side chat queues the question. An idle one starts immediately.
        await api("/chats/" + child.id + "/messages", "POST", {content:question, mode:"queue"});
      }
    } catch (error) {
      if (chat || routeRef.current !== origin) throw error;
      // A slow parent transcript may not mount the new composer before reload.
      try { draftStorage.setItem("chaathans.draft."+parent.id, "/side " + question); }
      catch { throw error; } // Keep the original draft when saving fails.
      clearDraft();
      reveal();
      setToast(asText(error));
      return;
    }
    clearDraft();
    reveal();
  }
  async function send(
    text: string,
    mode: "send" | "steer" | "queue",
    context: string[],
    files: DraftFile[],
    selection: AgentSelection,
    permission: PermissionMode,
    nativeCommand?: string,
    registryMode?: RegistryMode | null,
  ) {
    if (sending) return;
    const initialRoute = routeRef.current;
    setSending(true);
    // Capture the combination shown at Send. Another client can change the
    // workspace default, and multiple connectors can advertise the same model.
    const model = selection.model || configuredModel;
    const message = {
      content: text,
      model,
      effort: selection.effort || (model === configuredModel ? configuredEffort : undefined),
      mode,
      provider: selectedProvider || undefined,
      permission_mode: permission,
      ...(data?.providers.some(p => p.id === selectedProvider && p.registry_id) ? {registry_mode:registryMode ?? null} : {}),
      ...(nativeCommand ? {native_command:nativeCommand} : {}),
      ...(context.length ? { context_chat_ids: context } : {}),
    };
    const post = (id: string) => sendWithFiles(id,files,text,(attachment_ids,content)=>api("/chats/"+id+"/messages","POST",{
      ...message, content, ...(attachment_ids.length?{attachment_ids}:{})
    }));
    try {
      let id = route.view === "chat" ? route.id : undefined;
      if (!id) {
        const c = await createComposerChat(selection,permission,registryMode);
        id = c.id;
        try {
          await post(id);
        } catch (e) {
          if(files.length) await copyDraftFiles(id,files);
          if (nativeCommand) {
            try { draftStorage.setItem("chaathans.draft." + id + ".native-command", JSON.stringify({provider:selectedProvider,invocation:nativeCommand})); }
            catch { throw e; }
          }
          // The composer stays unmounted until its transcript arrives. Persist
          // the retry before navigation so a reload cannot drop the draft.
          try {
            draftStorage.setItem("chaathans.draft."+id,text);
            if (context.length) draftStorage.setItem("chaathans.draft-context."+id,JSON.stringify(context));
          } catch {
            setToast(asText(e));
            throw e; // Keep the original draft if storage is unavailable.
          }
          if (routeRef.current === initialRoute) go({ view: "chat", id });
          else await sync();
          setToast(asText(e));
          return;
        }
        // The new chat retains its own override. The next blank draft should
        // follow its project or workspace settings again.
        try { draftStorage.removeItem("chaathans.draft-model." + composerScope); } catch { /* Storage may be unavailable. */ }
        setDraftWriter(current => current?.scope === composerScope ? undefined : current);
        if (routeRef.current === initialRoute) go({ view: "chat", id });
      } else await post(id);
      await sync();
    } finally {
      setSending(false);
    }
  }
  function chatRow(c: Chat, recent?: RecentRow) {
    const signal = signalFor!(c.id);
    const item={kind:"chat" as const,id:c.id,name:c.title,sidebar_pinned:c.sidebar_pinned,top_pinned:c.top_pinned};
    const pr = recent && requestRows.get(c.id);
    const linked = pullRequests.forChat(c.id, c.project_id);
    const label = [pr?.kind, pr?.problem, recent?.title ?? c.title, recent?.project].filter(Boolean).join(" · ");
    return (
      <ItemContextRow className="sidebar-pin-row" key={c.id} item={item} open={setPinMenu}><button
        className="side-row thread chat-tree-row"
        aria-keyshortcuts="Shift+F10"
        aria-label={label}
        title={signal.status === "idle" ? label : label + " · " + signal.label}
        aria-current={
          route.view === "chat" && c.id === route.id ? "page" : undefined
        }
        aria-description={c.watch_kind === "initiative" ? "Project experiment · " + signal.label : signal.label}
        onClick={() => go(chatRoute(c.id, c.watch_kind === "initiative" ? undefined : signal.pending[0]))}
      >
        {recent ? <RecentChatContent chat={c} row={recent} pr={pr} linked={linked} signal={signal}/> : <>
          {c.watch_kind === "initiative" ? <FlaskConical aria-hidden="true"><title>Project experiment</title></FlaskConical> : !c.project_id && (c.origin === "watch" ? (
            <Bot aria-label="Started by Chaathans" />
          ) : (
            <MessageSquare />
          ))}
          <span className="ellipsis">{c.title}</span>
          <ChatPullRequestIcon pr={linked} />
          {signal.status === "idle"
            ? <ChatTime className="chat-tree-age" stamp={chatActivityAt(c)} compact/>
            : <ChatSignal signal={signal}/>}
        </>}
      </button></ItemContextRow>
    );
  }
  const workspaceNotice = restartFailed ? "Could not restart the workspace service. Try again or reopen Chaathans."
    : readError instanceof RequestError && readError.status === 401
      ? (window.chaathansDesktop ? "Reopen Chaathans to renew your workspace session."
        : "Your workspace session has expired. Open the sign-in link from your Chaathans host.")
      : lostConnection(readError) ? "Connection to the workspace service was interrupted. Checking again automatically."
        : readError?.message;
  // A temporary read failure should leave a loaded conversation and its controls mounted.
  const hasTranscript = detail !== null && detail.id === route.id;
  const keepTranscript = hasTranscript && detailError instanceof RequestError &&
    (lostConnection(detailError) || detailError.status >= 500);
  const notice = workspaceNotice || (keepTranscript ? "This chat could not refresh. Showing its last update." : "");
  const retryButton = <button type="button" className="secondary" disabled={reconnecting} onClick={retryWorkspace}>
    {reconnecting ? "Reconnecting…" : "Retry now"}
  </button>;
  if (!data)
    return (
      <div className="boot">
        {brand}
        <h1>Chaathans</h1>
        {readError ? (
          <>
            <p role="status">{workspaceNotice}</p>
            {retryButton}
          </>
        ) : (
          <p>
            <LoaderCircle className="spin" />
            Opening workspace…
          </p>
        )}
      </div>
    );
  const compact = prefs?.interface_density === "compact";
  const shortcutLabelClass = compact ? (optionHeld ? "sr-only" : "ellipsis") : undefined;
  const workspaceTools = [
    {label:"Archived chats", icon:Archive, view:"archive", visible:data.chats.some(c => c.archived)},
    {label:"Suggestions", icon:Lightbulb, view:"suggestions", visible:true},
    {label:"Morning digest", icon:Sun, view:"digest", visible:prefs?.morning_digest_enabled && !!data.digest?.count},
    {label:"Watches", icon:Bell, view:"watches", visible:true},
  ] as const;
  const toolLinks = workspaceTools.map(({label,icon:Icon,view,visible}) => visible && (
    <button key={view} className={compact ? undefined : "side-row"} role={compact ? "menuitem" : undefined}
      aria-current={route.view === view && !route.project && !route.chat && !route.id ? "page" : undefined}
      onClick={() => { setToolsMenu(null); go({view}); }}>
      <Icon aria-hidden="true"/>{label}
      {view === "suggestions" && suggestionCount > 0 && <span className="suggestion-nav-count">{suggestionCount}</span>}
    </button>
  ));
  const reviewableRuns = (detail && detail.id === chat?.id ? detail.runs : chatRuns)
    .filter(run => canRequestReview(run,data)).sort((a,b) => b.created_at.localeCompare(a.created_at));
  const newProject = (event?: { currentTarget: HTMLButtonElement }) => openDialog("project", event?.currentTarget);
  const questionItem = chatSignal?.pending.find(item => item.kind === "question");
  function chooseChatAction(action: ChatAction) {
    const target = data?.chats.find(c => c.id === pinMenu?.item.id);
    setPinMenu(null);
    pinMenu?.trigger.focus({preventScroll:true});
    if (target) setManageChat({chat:target,action});
  }
  const archiveBusy = chat && data.runs.some(r => r.chat_id === chat.id && activeRun(r));
  const approvalBlocksArchive = chat && !archiveBusy && data.approvals.some(a =>
    a.chat_id === chat.id && ["preparing","pending","unconfirmed","checking","applying","sending"].includes(a.status));
  const blockingApproval = approvalBlocksArchive && chatSignal?.pending.find(item => item.kind === "approval" || item.kind === "experiment");
  const archiveBlock = chat && (
    archiveBusy ? "Finish or stop this chat’s active work before archiving." :
    approvalBlocksArchive ? "Resolve the pending approval to archive this chat." :
    chatGoal?.status === "active" ? "Pause or finish this chat’s goal before archiving." :
    detail?.id === chat.id && detail.scheduled_reminders?.length ? "Finish or cancel this chat’s scheduled reminders before archiving." : undefined
  );
  function restoreChat(id: string) {
    restoredFocus.current = id;
    go({view: "chat", id});
    setToast("Chat restored");
    void sync();
  }
  function appendChatDraft(id: string, text: string) {
    if (route.view === "chat" && route.id === id && hasTranscript) {
      setSeed({key: Date.now(), text, appendTo:id});
      return;
    }
    // The composer cannot consume a seed yet. Keep every selection, even on reload.
    const key = "chaathans.draft." + id;
    try {
      const saved = draftStorage.getItem(key) || "";
      const separator = !saved || saved.endsWith("\n\n") ? "" : saved.endsWith("\n") ? "\n" : "\n\n";
      draftStorage.setItem(key, saved + separator + text);
      // The explicit draft action supersedes the original navigation opener.
      openingFocus.current = document.activeElement;
      restoredFocus.current = id;
      if (checkoutId === id) go({view:"chat", id});
    } catch {
      setToast("Could not add this selection to the saved draft. Try again when the chat opens.");
    }
  }
  function appendProjectDraft(text: string) {
    if (!project) return;
    if (toolChat?.archived && toolChat.worktree) {
      setToast("Restore this chat before adding a draft.");
      return;
    }
    const existing = toolChat?.project_id === project.id && !toolChat.archived ? toolChat : undefined;
    if (existing) return appendChatDraft(existing.id, text);
    if (route.view !== "new") go({ view: "new", project: project.id });
    setSeed({ key: Date.now(), text, appendTo: "new-" + project.id });
  }
  const projectOrder = listOptions("projects", data.preferences);
  const chatOrder = listOptions("chats", data.preferences);
  const chatPageSize = data.preferences.sidebar_chat_page_size;
  function chatRows(chats: Chat[], projectId = "") {
    const pageSize = chatPageSize ?? (projectId ? 8 : 15);
    const expanded = chatLimits[projectId];
    const limit = expanded?.size === pageSize ? expanded.limit : pageSize;
    const groups = chatSections(chats, chatOrder.order, limit, chat?.id);
    const remaining = chats.length - groups.reduce((count, group) => count + group.items.length, 0);
    return <>{groups.map(group =>
      <Fragment key={group.label}>
        {group.label && <h3 className="order-group-label">{group.label}</h3>}
        {group.items.map(c => chatRow(c))}
      </Fragment>)}
      {remaining > 0 && <button className="side-row thread sidebar-more" onClick={() =>
        setChatLimits(previous => ({...previous, [projectId]: {size:pageSize, limit:limit + pageSize}}))}>
        Show more chats ({remaining})
      </button>}
    </>;
  }
  const oneOffSection = !showRecent && standaloneChats.length > 0 && (
    <div className="side-group" role="group" aria-label="One-off chats">
      <div className="side-heading">One-off chats</div>
      {chatRows(standaloneChats)}
    </div>
  );
  return (
    <InspectorLayout navigationVisible={!hidden && !narrow} sidebarWidth={data.preferences.sidebar_width}
      inspectorWidth={data.preferences.inspector_width} saveWidth={async (pane, width) => {
        try {
          await api("/preferences", "PATCH", { [pane]: width });
          await sync();
        } catch (error) {
          setToast("Could not save the pane width. " + asText(error));
          throw error;
        }
      }}>
    <ShowImagePreviews.Provider value={data.preferences.chat_image_previews !== false}>
    <ProjectTerminalLauncher.Provider value={project && supportsProjectShell() ? {projectId:project.id,open:()=>launchProjectShell.current?.()} : null}>
    <ModelHistory.Provider value={data.runs}><CurrentMemories.Provider value={data}><EvidenceDraftContext.Provider value={(chatId, text) => {
      const target = data.chats.find(chat => chat.id === chatId);
      if (!target) return;
      if (target.archived) { setToast("Restore this chat before adding a draft."); return; }
      go({ view: "chat", id: chatId });
      appendChatDraft(chatId, text);
    }}>
    <div
      className={
        "shell " +
        (hidden ? "collapsed " : "") +
        (mobile ? "drawer-open " : "") +
        (window.chaathansDesktop?.platform === "darwin" ? "mac" : "")
      }
    >
      <InterfaceStyles extensions={data.extensions} project={project?.id} onRecover={recoverStyles}
        recovery={route.view === "approvals" || route.view === "settings" && route.id === "interface-recovery"}/>
      {mobile && (
        <button
          className="backdrop"
          aria-label="Close navigation"
          aria-hidden="true"
          tabIndex={-1}
          onClick={() => setMobile(false)}
        />
      )}
      <aside className="sidebar" id="workspace-navigation" ref={sidebar} aria-label="Workspace navigation"
        role={narrow && mobile ? "dialog" : undefined} aria-modal={narrow && mobile || undefined}
        inert={narrow ? !mobile : hidden}
        onKeyDown={event => {
          if (!narrow || !mobile || event.key !== "Tab") return;
          const buttons = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), [tabindex="0"]')].filter(button => button.getClientRects().length);
          const firstButton = buttons[0], lastButton = buttons.at(-1);
          if (event.shiftKey && document.activeElement === firstButton) {
            event.preventDefault();
            lastButton?.focus();
          } else if (!event.shiftKey && document.activeElement === lastButton) {
            event.preventDefault();
            firstButton?.focus();
          }
        }}>
        <div className="side-title">
          {window.chaathansDesktop?.showApplicationMenu && <IconButton icon={Menu} label="Application menu (F10)"
            onClick={() => void window.chaathansDesktop?.showApplicationMenu?.()} />}
          <IconButton
            icon={PanelLeftClose}
            label="Hide sidebar"
            onClick={toggleNavigation}
          />
          {brand}
          <strong>Chaathans</strong>
        </div>
        <div className="side-scroll">
          <div className="side-group">
            <button className="side-row sidebar-search" aria-keyshortcuts="Meta+K Control+K" onClick={e => openDialog("search", e.currentTarget)}>
              <Search />
              <span className={shortcutLabelClass}>Search</span>
              {optionHeld && <kbd aria-hidden="true">{MOD}K</kbd>}
            </button>
            <button
              className="side-row"
              title="New chat"
              aria-keyshortcuts="Meta+N Control+N"
              aria-current={
                route.view === "new" && !project ? "page" : undefined
              }
              onClick={() => go({ view: "new" })}
            >
              <SquarePen />
              <span className={shortcutLabelClass}>New chat</span>
              {optionHeld && <kbd aria-hidden="true">{MOD}N</kbd>}
            </button>
            {data.github_watcher_enabled && <button className="side-row" title="GitHub Watcher"
              aria-current={route.view === "github-watcher" ? "page" : undefined}
              onClick={() => go({view:"github-watcher"})}><GitPullRequest/><span>GitHub Watcher</span></button>}
          </div>
          <AttentionSidebar items={attention} data={data} route={route} go={go}/>
          <SidebarPins data={data} hiddenProjects={hiddenProjects} route={route} go={go} open={setPinMenu} chatPullRequest={pullRequests.forChat} signalFor={signalFor!}/>
          {data.preferences.sidebar_chats_first && oneOffSection}
          <div className="side-group">
            <ListHeading sidebar options={projectOrder} also={chatOrder} refresh={sync}
              onOpen={showRecent ? () => setShowRecent(false) : undefined}>
              <span className="sidebar-list-title ellipsis">{showRecent ? "Recent" : "Projects"}</span>
              <button type="button" className="icon recent-chats-toggle" aria-label="Recent chats" aria-pressed={showRecent}
                title={showRecent ? "Return to project folders" : "Show recent chats"}
                onClick={() => setShowRecent(!showRecent)}><History aria-hidden="true" /></button>
              <IconButton
                icon={FolderPlus}
                label="Add project"
                onClick={newProject}
              />
            </ListHeading>
            {showRecent ? <RecentSidebarChats key={chatPageSize ?? "default"} pageSize={chatPageSize ?? 15} chats={visibleChats} projects={sidebarProjects}
              qualifiers={pathQualifiers} renderChat={chatRow} requests={requestRows} signalFor={signalFor!} current={chat?.id} /> : data.projects.length === 0 ? (
              <button className="side-row" aria-keyshortcuts="Meta+O Control+O" onClick={newProject}>
                <FolderOpen />
                <span className={shortcutLabelClass}>Open folder…</span>
                {optionHeld && <kbd aria-hidden="true">{MOD}O</kbd>}
              </button>
            ) : (
              projectSections(sidebarProjects, visibleChats, projectOrder.order).map(section => (
                <Fragment key={section.label}>
                {section.label && <h3 className="order-group-label">{section.label}</h3>}
                {section.items.map((p) => {
                const list = chatsByProject.get(p.id) || [];
                const expanded = revealedFolder === p.id || (folderOverrides[p.id] ?? sidebarProjects.length <= 12);
                const qualifier = pathQualifiers.get(p.id);
                const folderLabel = qualifier ? p.name + " · " + qualifier : p.name;
                const item={kind:"project" as const,id:p.id,name:folderLabel,sidebar_pinned:p.sidebar_pinned,top_pinned:p.top_pinned};
                return (
                  <div key={p.id} className="project-group" role="group" aria-label={folderLabel}>
                    <ItemContextRow className="project-row" item={item} open={setPinMenu}>
                      <button
                        className="disclosure"
                        onClick={() => toggleFolder(p.id, expanded)}
                        aria-label={"Toggle " + folderLabel}
                        aria-expanded={expanded}
                      >
                        <ChevronRight className="disclosure-mark" aria-hidden="true" />
                        {expanded ? <FolderOpen aria-hidden="true"/> : <Folder aria-hidden="true"/>}
                      </button>
                      <button
                        className="project-link"
                        aria-keyshortcuts="Shift+F10"
                        title={p.path}
                        aria-label={folderLabel}
                        aria-current={
                          route.view === "project" && project?.id === p.id
                            ? "page"
                            : undefined
                        }
                        onClick={() => go({ view: "project", project: p.id })}
                      >
                        <span className="project-tree-name"><span className="ellipsis">{p.name}</span>
                          {qualifier && <small className="ellipsis" title={"Folder path for this copy of " + p.name + ": " + p.path}>{qualifier}</small>}</span>
                      </button>
                      <IconButton
                        icon={Plus}
                        label={"New chat in " + folderLabel}
                        onClick={() => go({ view: "new", project: p.id })}
                      />
                      {!expanded && <FoldedProjectSignal data={data} projectId={p.id} name={folderLabel} signal={folderSignal!(p.id)} go={go}/>}
                    </ItemContextRow>
                    {expanded && (
                      <>
                        {chatRows(list, p.id)}
                        {(sidebarViews.get(p.id) || [])
                          .map((x) => (
                            <button
                              className="side-row thread"
                              aria-label={sidebarScopes.has(x.id) ? x.name + " · " + sidebarScopes.get(x.id) : undefined}
                              key={x.id}
                              aria-current={route.project === p.id && (x.kind === "view" ? route.view === "extension" && route.id === x.id : route.view === "board") ? "page" : undefined}
                              onClick={() =>
                                go(x.kind === "view" ? {view:"extension",id:x.id,project:p.id} : { view: "board", project: p.id })
                              }
                            >
                              {x.config?.pages === true ? <NotebookPen /> : <Kanban />}
                              {x.name}{sidebarScopes.has(x.id) && <small className="extension-scope">{sidebarScopes.get(x.id)}</small>}
                            </button>
                          ))}
                      </>
                    )}
                  </div>
                );
              })}
                </Fragment>
              ))
            )}
            {!showRecent && hiddenProjects.length > 0 && <button className="side-row sidebar-more" onClick={e => openDialog("hidden-projects", e.currentTarget)}>
              <FolderClosed aria-hidden="true"/>Hidden projects ({hiddenProjects.length})
            </button>}
          </div>
          {!data.preferences.sidebar_chats_first && oneOffSection}
          {globalViews.length > 0 && <section className="side-group" aria-label="Views">
            <div className="side-heading">Views</div>
            {globalViews.map((x) => (
              <button
                key={x.id}
                className="side-row"
                aria-label={sidebarScopes.has(x.id) ? x.name + " · " + sidebarScopes.get(x.id) : undefined}
                aria-current={(x.kind === "view" ? route.view === "extension" && route.id === x.id : !route.project && route.view === "board") ? "page" : undefined}
                onClick={() => go(x.kind==="view" ? {view:"extension",id:x.id,project:project?.id} : { view: "board" })}
              >
                {x.config?.pages === true ? <NotebookPen /> : <Kanban />}
                {x.name}{sidebarScopes.has(x.id) && <small className="extension-scope">{sidebarScopes.get(x.id)}</small>}
              </button>
            ))}
          </section>}
        </div>
        {pinMenu && <SidebarPinMenu target={pinMenu} showTopTabs={showTopTabs} close={()=>setPinMenu(null)} choose={field=>{
          const {item,trigger}=pinMenu;
          setPinMenu(null);
          trigger.focus();
          void api("/"+(item.kind==="chat" ? "chats" : "projects")+"/"+encodeURIComponent(item.id),"PATCH",{[field]:!item[field]})
            .then(sync).catch(err=>setToast(asText(err)));
        }}>
          {pinMenu.item.kind === "chat" && <>
            <button role="menuitem" onClick={()=>chooseChatAction("rename")}><ChatPencil/>Rename chat…</button>
            <button role="menuitem" onClick={()=>chooseChatAction("archive")}><Archive/>Archive chat…</button>
            <button role="menuitem" className="chat-delete" onClick={()=>chooseChatAction("delete")}><Trash2/>Delete chat…</button>
          </>}
        </SidebarPinMenu>}
        <div className="side-footer">
          {compact ? <>
            <button className="side-row" aria-haspopup="menu" aria-expanded={!!toolsMenu} onClick={e => {
              const trigger = e.currentTarget, box = trigger.getBoundingClientRect();
              setToolsMenu({trigger, x:box.left, y:box.top - 148});
            }}>
              <Ellipsis/>More{suggestionCount > 0 && <span className="suggestion-nav-count">{suggestionCount}</span>}
            </button>
            {toolsMenu && <ContextMenu label="More workspace tools" target={toolsMenu} close={() => setToolsMenu(null)}>
              {toolLinks}
            </ContextMenu>}
          </> : toolLinks}
          <button
            className="side-row"
            aria-current={route.view === "settings" ? "page" : undefined}
            onClick={() => settings()} title={`Settings (${MOD},)`}
          >
            <Settings2 />
            Settings
          </button>
          <UpdateShortcut data={data} open={() => settings("Updates")} />
          <UsageIndicator providers={data.providers} selected={selectedProvider}
            anchor={quotaAnchor} visible={navigationVisible || !!quotaAnchor} />
        </div>
        <NavigationDivider />
      </aside>
      <main className="work" inert={narrow && mobile}>
        <WorkspaceHeader headerRef={workspaceHeading} routeKey={JSON.stringify(route)} tabsEnabled={showTopTabs}
          changeTabs={visible=>void changeTabVisibility(visible)} chatSettings={chat && !chat.archived ? openChatSettings : undefined}
          appSettings={()=>settings()} report={setToast}>
        <div className="workbar">
          <button
            className="sidebar-trigger icon"
            title="Show navigation"
            aria-label="Show navigation"
            ref={sidebarTrigger}
            aria-controls="workspace-navigation"
            aria-expanded={narrow ? mobile : !hidden}
            onClick={toggleNavigation}
          >
            <PanelLeftOpen />
          </button>
          {project && route.view !== "project" && (
            <>
              <button
                className="crumb-project"
                title={project.name}
                onClick={() => go({ view: "project", project: project.id })}
              >
                <Folder />
                <span className="ellipsis">{project.name}</span>
              </button>
              <span className="crumb-sep">/</span>
            </>
          )}
          {pullRequests.current && <PullRequestLink pr={pullRequests.current} linked={pullRequests.linked} report={setToast}/>}
          <span className="title ellipsis" title={currentTitle}>{currentTitle}</span>
          {route.view === "chat" && chatSignal && (chatSignal.status === "running" || chatSignal.status === "waiting") &&
            <span className="chat-run-status" role="status"><ChatSignal signal={chatSignal}/>
              {chatSignal.status === "waiting" && <span className="status-count" aria-hidden="true">{chatSignal.pending.filter(item=>item.kind!=="experiment").length}</span>}
              <span className={chatSignal.working ? "working-text status-label" : "status-label"}>
              {chatSignal.working && chatSignal.label === "In progress" ? "Working" : chatSignal.label}</span></span>}
          <div className="right">
            <HeaderActions collapsed={compact} routeKey={JSON.stringify(route)} recent={<RecentResponses data={data} go={go}/>}>
            {project && route.view !== "project" && <button className="header-project-action" type="button"
              onClick={() => go({view:"project", project:project.id})}><Folder aria-hidden="true"/>Open {project.name}</button>}
            <ExtensionLaunchers extensions={data.extensions} projects={data.projects} placement="toolbar" project={project?.id}/>
            {project && prefs?.ide_pinned && window.chaathansDesktop && (
              <ProjectEditor key={"editor-"+project.id} projectId={project.id} preferred={prefs.editor} refresh={sync} report={setToast}/>
            )}
            {chat && chatSuggestions(data, chat.id).length > 0 && <button className="tool-button"
              aria-label="Suggestions for this chat" title="Suggestions for this chat"
              onClick={() => go({view:"suggestions",id:chat.id,project:chat.project_id || undefined})}>
              <Lightbulb aria-hidden="true"/><span>Suggestions</span></button>}
            {chat && hasChatSchedules && <button className="tool-button" aria-label="Chat schedules" title="Chat schedules"
              onClick={() => go({view:"watches", chat:chat.id})}><CalendarClock aria-hidden="true"/><span>Schedules</span></button>}
            {route.view === "chat" && chat && (
              <button
                className="icon"
                aria-label="Chat settings"
                title="Chat settings"
                onClick={openChatSettings}
              >
                <Settings2 aria-hidden="true"/>
              </button>
            )}
            {prefs && <AvailabilityButton compact preferences={prefs} open={() => openDialog("availability")}/>}
            </HeaderActions>
            {/* A temporary workspace inspector would close when the chat snapshot arrives. */}
            {(route.view !== "chat" || chat) && <WorkspaceSurfaces key={toolProject?.worktree_chat_id || toolProject?.id || chat?.id || "workspace"}
              sideChatRequest={chat && sideChatRequest?.parentId === chat.id ? sideChatRequest : undefined}
              sideChat={chat && !chat.archived && !chat.parent_chat_id ? <SideChat key={chat.id} parent={chat} data={data} refresh={sync}
                request={sideChatRequest?.parentId === chat.id ? sideChatRequest : undefined}
                openChat={id => go({view:"chat", id})}/> : undefined}
              launchProjectShell={launchProjectShell} terminalNotice={terminalNotice}
              onDraft={appendProjectDraft} browserProfile={prefs?.browser_profile}
              pageSurface={route.view === "files" ? "Files" : route.view === "changes" ? "Diff" : undefined}
              showBesideOverview={() => {
                if (toolProject?.worktree_chat_id) go({view:"chat",id:toolProject.worktree_chat_id});
                else if (toolProject) go({view:"project",project:toolProject.id});
              }}
              newDraft={route.view === "new"}
              project={toolProject}
              chatId={toolChat?.archived ? undefined : toolChat?.id} chats={visibleChats} refresh={sync} runs={detail?.id === chat?.id && detail ? detail.runs : data.runs} />}
          </div>
        </div>
        {showTopTabs && <OpenProjectTabs data={data} project={project} chat={chat} route={route} go={go} refresh={sync} notify={setToast}
          hideTabs={()=>void changeTabVisibility(false)} onSelect={setSelectedTabId}/>}
        </WorkspaceHeader>
        <div className="workspace-content" id="project-workspace-content" role={showTopTabs && selectedTabId ? "tabpanel" : undefined}
          aria-labelledby={showTopTabs ? selectedTabId : undefined}
          aria-label={chat?.title || project?.name}>
        <ProjectNavigation project={project} checkoutId={checkoutId} view={route.view} go={go} />
        <AgentUpdateBanner notice={data.agent_update_notice} sleeping={prefs?.availability==="sleeping"} providers={data.providers}
          onOpen={()=>go({view:"settings",id:"agent-updates"})}/>
        <AgentUpdateHost>
        <VisualReminderNotice reminders={data.visual_reminders} openChat={id=>go({view:"chat",id})} changed={sync}/>
        {notice && (
          <div className="connection-error" role="status">
            <CircleAlert aria-hidden="true"/><span>{notice}</span>
            {retryButton}
          </div>
        )}
        {route.view === "new" || route.view === "chat" ? (
          <div className={"chat-view " + (route.view === "new" ? "fresh" : "")}>
            {chatGoal && <GoalStatus key={chatGoal.id} goal={chatGoal} changed={sync} />}
            {route.view === "new" ? (
              <div className="new-center">
                <div className="new-symbol" aria-hidden="true">{brand}</div>
                <h1>What would you like to work on?</h1>
              </div>
            ) : detailError && !keepTranscript ? (
              <Empty icon={CircleAlert} title="Could not open chat">
                {detailError.message}
              </Empty>
            ) : hasTranscript ? (
              <Transcript key={"transcript-" + detail.id} detail={detail} data={data} decision={route.decision} message={route.message} run={route.run} check={route.check} changed={actions.sync} report={setToast}
                onQuote={chat && !chat.archived ? text => setSeed({key: Date.now(), text, appendTo: chat.id}) : undefined}
                emptySetup={detail.suggestion_id ? <>
                  <p>Review the suggested draft below before sending.</p>
                  <SuggestionSources sources={detail.suggestion_sources || []} data={data} go={go} scope={detail.project_id}/>
                </> : undefined} />
            ) : (
              <div className="chat-opening" role="status">
                <LoaderCircle className="spin" size={16} aria-hidden="true" />
                Opening chat…
              </div>
            )}
            {chat && !chat.archived && <div className="terminal-notice" ref={setTerminalNotice}/>}
            {(route.view === "new" || hasTranscript) && (chat?.archived ? <div className="archived-chat-bar"><span>Archived chat</span>
              <ArchiveAction chat={chat} complete={()=>restoreChat(chat.id)}/></div> : <Composer
              footerRef={setComposerFooter}
              signInNotice={disabledAgent || allAgentsDisabled ? <p className="compose-session-notice">
                {allAgentsDisabled ? "Enable an agent to start a new turn." : (disabledAgent?.name || selectedProvider) + " is disabled. Choose another agent for your next turn."}
                {" "}<button className="text-button" onClick={()=>settings("Agents")}>Agent settings</button></p>
                : reconnect ? <AgentSignIn key={reconnect.id} provider={reconnect} refresh={sync}/>
                : agentSetupNeeded ? <AgentSetupHint open={() => settings("Agents")}/> : undefined}
              startsImportedSession={route.view === "chat" && detail?.id === route.id && !!detail?.native_import
                && !detail.native_import.can_resume && !detail.runs.length}
              key={composerScope}
              scope={composerScope}
              openingFocus={openingFocus}
              providers={data.providers.filter(p=>!p.custom || !p.project_id || p.project_id===activeProjectId)}
              provider={selectedProvider}
              defaults={defaults}
              selection={composerSelection}
              agentChoices={writerDraft.choices}
              savedPermission={chat?.permission_mode}
              savedRegistryMode={chat?.registry_mode}
              permissionProvider={chat?.permission_provider}
              providersPending={!!data.providers_pending}
              reviewEdits={!!project && (project.file_edits || prefs?.file_edits) === "review"}
              savePermission={async (mode, agent, registryMode) => {
                if (route.view !== "chat" || !route.id) {
                  if (project && mode === "full") {
                    await api("/projects/" + project.id + "/check-permissions", "POST", {provider:agent, permission_mode:mode});
                  }
                  return;
                }
                await api("/chats/" + route.id, "PATCH", {
                  permission_mode: mode,
                  ...(registryMode !== undefined ? {registry_mode:registryMode} : {}),
                  ...(mode === "full" || registryMode !== undefined ? {permission_provider: agent} : {}),
                });
                await sync();
              }}
              rememberWriter={rememberWriter}
              persistSelection={route.view === "chat" && route.id ? async (agent, value, names) => {
                await api("/chats/" + route.id, "PATCH", {
                  provider: agent, model: value.model ?? null, effort: value.effort ?? null, native_options: value.native_options ?? {}, selection_names: names,
                });
                await sync();
              } : undefined}
              reviewable={reviewableRuns.length > 0}
              mainChat={route.view === "new" || (!!chat && !chat.parent_chat_id)}
              openCommand={(command,args,selection,permission,clearDraft,registryMode) => {
                if (command === "side") return startSideChat(args, selection, permission, clearDraft, registryMode);
                setCommandDraft({command,args,clearDraft,createChat:() => createComposerChat(selection,permission,registryMode,args.slice(0,100) || undefined)});
                openDialog("chat-command");
              }}
              openAgentSetup={() => settings("Agents")}
              goToQuestion={questionItem && chat ? () => go(chatRoute(chat.id,questionItem)) : undefined}
              running={running}
              send={send}
              cancel={async (id) => {
                await api("/runs/" + id + "/cancel", "POST", {});
                await sync();
              }}
              seed={seed}
              initialDraft={suggestionDraft?.initial_draft}
              initialContext={suggestionDraft?.suggestion_sources?.filter(source => source.kind === "chat" &&
                visibleChats.some(c => c.id === source.id && c.id !== suggestionDraft.id && c.project_id === suggestionDraft.project_id)).map(source => source.id)}
              busy={sending}
              promptHistory={route.view === "chat" && detail?.id === route.id && data.preferences.next_prompt_suggestions !== false
                && !disabledAgent && !allAgentsDisabled && !reconnect
                && !data.approvals.some(item => item.chat_id === route.id && actionableApproval(item))
                ? detail?.messages : undefined}
              chatRuns={detail?.id === route.id ? detail?.runs : undefined}
              related={visibleChats.filter((c) => c.id !== chat?.id)}
              projects={data.projects}
              projectId={activeProjectId || null}
            />)}
            {route.view === "new" && (
              <div className="starters">
                {project ? (
                  <button onClick={e => openDialog("watch", e.currentTarget)}><Bell />Set up a watch</button>
                ) : (
                  <button onClick={newProject}><FolderOpen />Open project</button>
                )}
                {!project && !data.chats.length && <button onClick={e=>openDialog("import-chats", e.currentTarget)}><ImportIcon/>Import chats</button>}
                {!project && !prefs?.onboarding_dismissed && prefs?.onboarding_step !== "done" &&
                  <button onClick={openSetup}><Settings2/>Set up Chaathans</button>}
              </div>
            )}
          </div>
        ) : (
          <div className="page-scroll" key={route.view + (route.project || "")}>
            {route.view === "setup" && <Onboarding data={data} refresh={sync} openChat={id => go({view:"chat", id})}
              leave={leaveSetup} />}
            {route.view === "project" && (
              <ProjectPane key={project?.id} data={data} project={project} actions={actions} onDraft={appendProjectDraft} />
            )}
            {(route.view === "files" || route.view === "changes") && <section className="page project-surface-page">
              <h1>{route.view === "files" ? "Files" : "Changes"}</h1>
              {route.view === "files" ? <ProjectFilesSurface project={toolProject} initialPath={route.path} initialLine={route.line}/> : <ProjectDiffSurface project={toolProject} onDraft={appendProjectDraft}/>}
            </section>}
            {route.view === "watches" && (
              route.chat && !scheduleChat ? <Empty icon={CalendarClock} title="Chat unavailable"/> :
              <WatchesPane key={route.chat || project?.id || "workspace-watches"} data={data} project={project}
                chat={scheduleChat} actions={actions} selectedWatch={route.id} allWatches={route.allWatches} />
            )}
            {route.view === "settings" && route.id === "interface-recovery" && <section className="page settings-page">
              <h1>Manage interface customizations</h1>
              <p className="meta">Custom styles are paused on this page. Disable a style or restore its previous version before returning to your workspace.</p>
              <ExtensionSettings directory="recovery" data={data} changed={actions.sync}/>
              <button className="secondary" onClick={() => settings("Appearance")}>Back to Appearance</button>
            </section>}
            {route.view === "settings" && route.id !== "interface-recovery" && (
              <Settings
                key={route.id || settingsTab}
                personalityDraft={personalityDraft}
                setPersonalityDraft={setPersonalityDraft}
                data={data}
                actions={actions}
                initial={route.id==="agents" || route.id==="agent-updates" ? "Agents" : settingsTab}
                openAgentUpdates={route.id==="agent-updates"}
                initialHit={settingsHit}
                onLeaveLinkedTab={settings}
                onThemeChat={themeChat}
                onSourceChat={()=>openDialog("source-chat")}
                onExtensionDraft={(text, projectId) => {
                  go({view:"new", project:projectId});
                  setSeed({key:Date.now(), text, appendTo:"new-"+(projectId || "general")});
                }}
                onImportChats={()=>openDialog("import-chats")}
                onOpenSetup={openSetup}
                onAvailability={() => openDialog("availability")}
              />
            )}
            {route.view === "github-watcher" && (data.github_watcher_enabled
              ? <GitHubWatcher data={data} actions={actions}/>
              : <Empty icon={GitPullRequest} title="GitHub Watcher is off" action="Open Extensions"
                  act={() => { setSettingsTab("Extensions"); go({view:"settings"}); }}/>)}
            {route.view === "extension" && <ExtensionView key={route.id} data={data} id={route.id} message={route.message} replyChat={route.chat} projectId={route.project} go={go} addProject={() => openDialog("project")}
              draftReview={id => {
                go({view:"new",project:id});
                setSeed({key:Date.now(), text:"Review the current project changes and report any issues.", appendTo:"new-"+id});
              }}/>}
            {route.view === "board" && (
              <Board data={data} project={project} actions={actions} />
            )}
            {route.view === "suggestions" && <Suggestions key={route.id || route.project || "global"} data={data} route={route} go={go} refresh={sync} openSettings={() => settings("Workspace")}/>}
            {route.view === "approvals" && <AttentionInbox data={data} items={attention} route={route} go={go} refresh={actions.sync} report={setToast}/>}
            {route.view === "archive" && <ArchivedChats chats={data.chats} projects={data.projects} removedProjects={data.removed_projects} open={id=>go({view:"chat",id})} restored={restoreChat} deleted={async()=>{await sync(); setToast("Chat deleted");}}/>}
            {route.view === "digest" && (
              <div className="page">
                <p className="eyebrow">While you were away</p>
                <h1>Morning digest</h1>
                <TonightHistory go={go} planTonight={() => openDialog("tonight")} revision={planRevision} attention={attention}/>
                {!prefs?.morning_digest_enabled ? <p className="empty-line">Morning digest is off. Enable it in Settings → Workspace.</p> : data.digest?.count ? (
                  <>
                    <DigestEntries data={data} items={attention} go={go}/>
                    <button
                      className="secondary digest-dismiss"
                      onClick={async () => {
                        try {
                          const revision = data.digest?.revision;
                          if (!revision) { await sync(); return; }
                          const {dismissed} = await api<{dismissed:boolean}>("/digest?revision=" + encodeURIComponent(revision), "DELETE");
                          await sync();
                          if (dismissed) go({ view: "new" });
                          else setToast("The digest has changed. Review the latest results.");
                        } catch (e) {
                          setToast(asText(e));
                        }
                      }}
                    >
                      Dismiss digest
                    </button>
                  </>
                ) : (
                  <Empty icon={Sun} title="No new items" />
                )}
              </div>
            )}
            {route.view === "activity" && (
              <ActivityList key={project?.id} data={data} project={project?.id} changed={actions.sync} go={go}/>
            )}
          </div>
        )}
        </AgentUpdateHost>
        </div>
      </main>
      <AppshotLauncher destination={{
        chatId: chat && !chat.archived ? chat.id : undefined,
        projectId: activeProjectId, newDraft: true, chats: visibleChats, refresh: sync,
        readWindowText: prefs?.appshot_read_text === true,
        stageNewDraft: route.view === "new" ? undefined : async (file, text) => {
          if (file) text=bindReviewedFile(text,await appendCapturedFile(newDraftScope, file));
          go({view: "new", project: activeProjectId});
          setSeed({key: Date.now(), text, appendTo: newDraftScope});
        },
      }}/>
      {dialog === "hidden-projects" && <HiddenProjectsDialog projects={hiddenProjects} close={() => setDialog("")} changed={sync}/>}
      {dialog === "import-chats" && <NativeChatImport providers={data.providers} projects={data.projects} preferredProvider={data.preferences.provider} changed={sync}
        close={()=>setDialog("")} openChat={id=>go({view:"chat",id})}/>}
      {dialog === "availability" && prefs && <AvailabilityDialog preferences={prefs} close={() => setDialog("")} changed={sync}
        tonight={() => openDialog("tonight")} digest={() => go({view: "digest"})}/>}
      {dialog === "tonight" && <TonightDialog projects={data.projects} project={project} chat={chat?.archived ? undefined : chat}
        close={() => setDialog("")} saved={() => {
          setPlanRevision(value => value + 1); go({view: "digest"}); setToast("Tonight plan saved"); void sync();
        }}/>}
      {dialog === "chat-command" && commandDraft && <ChatCommandDialog draft={commandDraft} data={data} chat={chat} project={project}
        runs={reviewableRuns} close={()=>setDialog("")} finish={(notice,id)=>{
          if (routeRef.current === route) {setDialog(""); if (id) go({view:"chat",id});}
          setToast(notice); void sync();
        }}/>}
      {dialog === "watch" && (project || chat) && <NewWatchDialog projects={data.projects} extensions={data.extensions}
        project={project} chat={chat} initiative={prefs?.initiative} close={() => setDialog("")}
        created={watch => {
          setDialog("");
          if (chat) setToast("Schedule created");
          else go({view:"watches", project:watch.project_id || undefined});
          void sync();
        }} />}
      {(dialog === "project" || dialog === "source-chat") && (
        <ProjectDialog
          sourceChat={dialog === "source-chat"}
          close={() => setDialog("")}
          done={(p, projects = [p], sourceChat) => {
            setData(previous => previous && {
              ...previous, projects: [...new Map([...previous.projects,...projects].map(project => [project.id,project])).values()],
              chats: sourceChat ? [...new Map([...previous.chats,sourceChat].map(chat => [chat.id,chat])).values()] : previous.chats,
            });
            go(sourceChat ? {view:"chat", id:sourceChat.id} : { view: "project", project: p.id });
            if (sourceChat) setSeed({
              key:Date.now(), appendTo:sourceChat.id, onlyIfEmpty:true,
              text:"Change the Chaathans interface so that [describe the change].\n\nWork in this source checkout. Test the change and build a local preview. Let me review it before replacing the running app.",
            });
            void sync();
          }}
        />
      )}
      {dialog === "search" && (
        <CommandPalette narrow={narrow} optionHeld={optionHeld} githubWatcherEnabled={!!data.github_watcher_enabled} digestEnabled={prefs?.morning_digest_enabled === true} projects={data.projects} chats={visibleChats} go={go}
          openProject={newProject} openSettings={() => settings()} close={() => setDialog("")} />
      )}
      {manageChat && <ChatActionDialog {...manageChat} close={()=>setManageChat(null)} complete={async()=>{
        const current = routeFromHash();
        if (manageChat.action !== "rename" && current.view === "chat" && current.id === manageChat.chat.id)
          go(manageChat.action === "archive" ? {view:"archive"} : {view:"new",project:manageChat.chat.project_id ?? undefined});
        await sync();
        setToast({rename:"Chat renamed",archive:"Chat archived",delete:"Chat deleted"}[manageChat.action]);
      }}/>}
      {dialog === "chat" && chat && (
        <Dialog title="Chat settings" onClose={() => setDialog("")}>
          {!chatAction && <div className="chat-action-list">
            <button type="button" onClick={()=>setChatAction("title")}><ChatPencil size={16}/>Rename chat…</button>
            <button type="button" onClick={()=>setChatAction("project")}><ChatFolder size={16}/>Move to project…</button>
            {!chat.archived && <button type="button" onClick={()=>openDialog("watch")}><CalendarClock size={16}/>Schedule a task…</button>}
            {!chat.archived && (!chatGoal || ["completed","cancelled"].includes(chatGoal.status)) &&
              <button type="button" onClick={()=>openDialog("goal")}><Flag size={16}/>Start a goal…</button>}
            <button type="button" className="chat-delete" onClick={()=>{
              setDialog(""); setManageChat({chat,action:"delete"});
            }}><Trash2 size={16}/>Delete chat…</button>
          </div>}
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              try {
                await api("/chats/" + chat.id, "PATCH", {
                  ...(chatAction==="title"?{title:editTitle}:{project_id:attach || null}),
                });
                setDialog("");
                await sync();
              } catch (e) {
                setDialogError(asText(e));
              }
            }}
          >
            {chatAction==="title" && <Field label="Title">
              <input
                required autoFocus
                value={editTitle}
                onChange={(e) => setEditTitle(e.target.value)}
                maxLength={240}
              />
            </Field>}
            {chatAction==="project" && <Field label="Project">
              <select autoFocus
                value={attach}
                onChange={(e) => setAttach(e.target.value)}
              >
                <option value="">One-off chat</option>
                {data.projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </Field>}
            {dialogError && <p className="inline-error">{dialogError}</p>}
            <div className="dialog-actions">
              {!chatAction && <ArchiveAction chat={chat} blocked={chat.archived ? undefined : archiveBlock}
                review={archiveBlock && blockingApproval ? () => go(chatRoute(chat.id,blockingApproval)) : undefined}
                complete={()=>{
                if (chat.archived) { restoreChat(chat.id); return; }
                go({view:"archive"});
                setToast("Chat archived");
                void sync();
              }}/>}
              {chatAction && <><button type="button" onClick={()=>{setChatAction(null);setDialogError("");}}>Back</button><button className="primary">Save changes</button></>}
            </div>
          </form>
        </Dialog>
      )}
      {dialog === "goal" && chat && <GoalDialog chatId={chat.id} close={()=>setDialog("")} changed={sync}/>}
      {toast && (
        <div className="toast" role="status">
          {toast}
          <IconButton icon={X} label="Dismiss" onClick={() => setToast("")} />
        </div>
      )}
    </div>
    </EvidenceDraftContext.Provider></CurrentMemories.Provider></ModelHistory.Provider>
    </ProjectTerminalLauncher.Provider>
    </ShowImagePreviews.Provider>
    </InspectorLayout>
  );
}

function ActivityList({data,project,changed,go}: {
  data: State; project?: string; changed: () => Promise<void>; go: (route: Route) => void;
}) {
  const [filter, setFilter] = useState("All");
  const runs = data.runs.filter(run => !project || run.project_id === project);
  const group = (r: State["runs"][number]) =>
    r.status === "failed" ? "Failed" : r.status.startsWith("waiting") ? "Waiting" :
      activeRun(r) ? "Active" : r.status === "completed" ? "Completed" : "Other";
  const matches = (r: State["runs"][number], name:string) => name === "All" || group(r) === name;
  const visible = runs.filter(r => matches(r,filter));
  return <div className="page">
    <h1>Activity</h1>
    {runs.length > 0 && <div className="activity-filters" role="group" aria-label="Filter runs">
      {["All","Active","Waiting","Failed","Completed","Other"].map(name => {
        const count = runs.filter(r=>matches(r,name)).length;
        return (count || name === filter) ? <button key={name} type="button" aria-pressed={filter === name}
          onClick={()=>setFilter(name)}>{name} <span>{count}</span></button> : null;
      })}
    </div>}
    {visible.map(r =>
      <div className="activity-entry" key={r.id}>
        <RunDetails run={r} data={data} changed={changed} />
        <button className="activity-open" onClick={() => go({view:"chat", id:r.chat_id,run:r.id})}>
          Open chat<ArrowRight/>
        </button>
      </div>)}
    {!visible.length && <Empty icon={Activity} title={runs.length ? "No matching runs" : "No runs yet"}/>}
  </div>;
}
