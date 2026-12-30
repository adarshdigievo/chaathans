export type Initiative = "no" | "medium" | "high";
export interface ThemeColors {
  name: string;
  mode: "light" | "dark";
  background: string;
  accent: string;
}
export interface ReviewLoop {
  enabled: boolean;
  limit?: number;
}
export interface ReviewerProfile {
  name: string; provider: string; model?: string | null; effort?: string | null; automatic: boolean;
}
export type InstalledEditor = {id: string; name: string; available: boolean | null; icon?: string};
export const editors = {code:"VS Code", cursor:"Cursor", zed:"Zed", pycharm:"PyCharm"} as const;
export interface Typography {
  ui_font: string; chat_font: string; code_font: string;
  ui_size: number; chat_size: number; code_size: number;
}
export interface Preferences {
  review_loop?: ReviewLoop | null;
  disabled_providers?: string[];
  background_concurrency?: number | null;
  unlimited_concurrent_experiments?: boolean;
  background_daily_limit?: number | null;
  chat_image_previews?: boolean;
  dynamic_chat_ui?: boolean;
  browser_profile?: "private" | "saved";
  show_top_tabs?: boolean;
  sidebar_recent_chats?: boolean;
  sidebar_chats_first?: boolean;
  sidebar_chat_page_size?: number | null;
  sidebar_width?: number | null;
  inspector_width?: number | null;
  typography?: Typography;
  onboarding_step?: "agents" | "initiative" | "appearance" | "history" | "done";
  onboarding_project_id?: string | null;
  onboarding_dismissed?: boolean;
  personality?: string;
  file_edits?: "native" | "review";
  suggest_rules?: boolean;
  auto_save_preferences?: boolean;
  auto_archive?: {inactive:boolean; inactive_days:number; merged:boolean; merged_days:number};
  next_prompt_suggestions?: boolean;
  auto_suggestions?: boolean;
  research_releases?: boolean;
  suggestion_project_ids?: string[];
  desktop_notifications?: boolean;
  notification_sounds?: "off" | "input" | "completion" | "both";
  morning_digest_enabled?: boolean;
  theme: "system" | "light" | "dark" | "custom";
  color_palette?: "classic" | "slate" | "iris" | "tide";
  interface_density?: "full" | "compact";
  custom_theme: ThemeColors | null;
  previous_theme?: object | null;
  ide_pinned: boolean;
  editor?: string;
  keep_awake: boolean;
  availability: "available" | "sleeping";
  availability_until?: string | null;
  evening_reminder_enabled?: boolean;
  evening_reminder_time?: string;
  evening_reminder_timezone?: string;
  provider: string | null;
  model: string | null;
  effort: string | null;
  reviewer_profiles?: ReviewerProfile[] | null;
  reviewer_provider?: string | null;
  reviewer_model?: string | null;
  reviewer_effort?: string | null;
  initiative: Initiative;
  [key: string]: unknown;
}
export type AgentField =
  | "provider"
  | "model"
  | "effort"
  | "reviewer_provider"
  | "reviewer_model"
  | "reviewer_effort";
export interface Project {
  is_git?: boolean;
  chat_worktrees?: boolean;
  worktree_chat_id?: string;
  review_loop?: ReviewLoop | null;
  local_experiments?: "inherit" | "on" | "off";
  experiments_enabled?: boolean;
  github_role_watch?: boolean;
  top_pinned?: boolean;
  sidebar_pinned?: boolean;
  sidebar_hidden?: boolean;
  personality?: string | null;
  file_edits?: "native" | "review" | null;
  id: string;
  name: string;
  path: string;
  role: string;
  initiative: Initiative | "low";
  provider?: string | null;
  model?: string | null;
  effort?: string | null;
  reviewer_profiles?: ReviewerProfile[] | null;
  reviewer_provider?: string | null;
  reviewer_model?: string | null;
  reviewer_effort?: string | null;
  created_at: string;
  updated_at: string;
}
export interface SuggestionSource {
  kind: "chat" | "run" | "watch" | "project";
  id: string;
  title: string;
}
export interface Suggestion {
  release?: {title:string; url:string; date:string; finding:string; checked_at:string; provider:string};
  id: string;
  kind: "task" | "watch" | "research" | "extension";
  title: string;
  reason: string;
  prompt: string;
  project_id: string | null;
  chat_id: string | null;
  sources: SuggestionSource[];
  created_at: string;
  status: "pending" | "started" | "dismissed";
}
export type PermissionMode = "auto" | "ask" | "full";
export interface RegistryMode { config_id: string; value: string }
export function sameRegistryMode(a?: RegistryMode | null, b?: RegistryMode | null) {
  return a?.config_id === b?.config_id && a?.value === b?.value;
}

export interface Chat {
  worktree?: {path:string; branch:string; project_id:string} | null;
  title_source?: string;
  native_options?: Record<string,string>;
  archive_reason?: string;
  parent_chat_id?: string;
  effort?: string | null;
  pending_model_change_id?: string | null;
  permission_mode?: PermissionMode;
  permission_provider?: string | null;
  registry_mode?: RegistryMode | null;
  watch_kind?: string;
  watch_id?: string;
  experiment_run_id?: string;
  top_pinned?: boolean;
  sidebar_pinned?: boolean;
  native_import?: { provider:string; session_id:string; cwd:string | null; can_resume:boolean; imported_at?:string; last_activity_at?:string | null };
  latest_result_id?: string;
  seen_result_id?: string;
  suggestion_id?: string | null;
  initial_draft?: string | null;
  suggestion_sources?: SuggestionSource[];
  archived_at?: string | null;
  archived?: boolean;
  id: string;
  project_id: string | null;
  title: string;
  origin?: string;
  created_by?: string;
  provider?: string;
  model?: string | null;
  created_at?: string;
  updated_at: string;
}
export function chatActivityAt(chat: Chat) {
  const source = chat.native_import;
  if (source && chat.updated_at === (source.imported_at ?? chat.created_at)) return source.last_activity_at ?? null;
  return chat.updated_at;
}
export function compareChatActivity(a: Chat, b: Chat, oldestFirst = false) {
  const left = Date.parse(chatActivityAt(a) ?? "");
  const right = Date.parse(chatActivityAt(b) ?? "");
  if (!Number.isFinite(left) || !Number.isFinite(right)) return Number(Number.isFinite(right)) - Number(Number.isFinite(left));
  return oldestFirst ? left - right : right - left;
}
export interface Evidence {
  command_access?: "isolated" | "unavailable";
  image_id?: string;
  path?: string;
  kind: string;
  title: string;
  content: string;
  status?: string;
}
export interface QuestionField {
  items?: QuestionField;
  minItems?: number;
  maxItems?: number;
  type?: string | string[];
  title?: string;
  description?: string;
  enum?: (string | number | boolean | null)[];
  enumNames?: string[];
  oneOf?: {const: string | number | boolean | null; title?: string; description?: string}[];
  anyOf?: {const: string | number | boolean | null; title?: string; description?: string}[];
  default?: unknown;
  format?: string;
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
}
export interface ConfigOption {
  id?: string;
  type?: string;
  name?: string;
  description?: string;
  category?: string;
  currentValue?: unknown;
  options?: unknown[];
}
export interface OptionChoice {
  value: string;
  name: string;
  group?: string;
  description?: string;
}
export interface RunQuestion {
  delivery_note?: string;
  form_restriction?: string;
  id?: string;
  kind?: string;
  tool?: {title?:string; kind?:string; input?:string};
  message: string;
  requestedSchema?: {
    type?: string;
    properties?: Record<string, QuestionField>;
    required?: string[];
  };
}
export interface Run {
  worktree?: Chat["worktree"];
  network_retry_at?: string | null;
  review_outcome?: "assessed" | "unavailable" | "unconfirmed";
  review_summary?: string;
  review_changes_requested?: boolean;
  revision_of?: string;
  review_parent_id?: string;
  revision_run_id?: string;
  review_source_coverage?: "packet_only" | "partial" | "source_read";
  memory_count?: number;
  memory_snapshot?: RunMemoryEntry[];
  github_work?: "issue_fix" | "feedback_fix" | "pr_review";
  pending_verification?: number;
  github_ci_pending?: boolean;
  repository?: string;
  subject_number?: number;
  reviewer?: string;
  review_state?: string | null;
  watch_id?: string;
  watch_kind?: string;
  watch_name?: string;
  manual_trigger?: boolean;
  requested_schedule?: boolean;
  tonight_id?: string;
  experiment_focus?: string;
  background_provider_reason?: string;
  answer_source?: string;
  reviewer_key?: string;
  review_policy_removed?: boolean;
  permission_mode?: PermissionMode;
  registry_mode?: RegistryMode | null;
  native_permission?: string;
  native_manual?: boolean;
  schedule_owner_chat_id?: string | null;
  experiment?: boolean;
  experiment_result?: {
    verdict?: "improved" | "regressed" | "still_fails" | "unchanged" | "passing" | "mixed" | "changed" | "incomplete";
    workspace?: {title: string; detail?: string; command_access?: "isolated" | "unavailable"};
    checks: {title: string; outcome: string; detail?: string; exit_code?: number | null; phase?: string}[];
    changed_files: string[];
    file_changes?: {operation: "added" | "modified" | "deleted" | "renamed"; path: string; from_path?: string}[];
    restrictions?: string[];
    metrics?: {name: string; suite: string; baseline: number; candidate: number}[];
  };
  experiment_pattern?: {target: string; sources: {chat_id: string; title: string; request: string}[];
    original_chat_id?: string; decision?: "pending" | "always" | "once" | "mute"};
  proactive_outdated?: string;
  experiment_feedback?: {decision: "useful" | "skip"; at: string};
  retry_run_id?: string | null;
  feedback_retryable?: boolean;
  message_id?: string | null;
  final_message_id?: string | null;
  ended_with_activity?: boolean;
  handoff?: {reason: string; turn_ids: string[]; agents: string[]} | null;
  model_change_id?: string;
  source_run_id?: string | null;
  steering?: boolean;
  question?: RunQuestion | null;
  snapshots?: unknown;
  usage?: Record<string, unknown>;
  id: string;
  chat_id: string;
  project_id?: string | null;
  origin: string;
  status: string;
  title: string;
  summary: string;
  evidence: Evidence[];
  evidence_count?: number;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at: string;
  provider?: string | null;
  credential_source?: string;
  model?: string | null;
  effort?: string | null;
  requested_effort?: string | null;
  session_id?: string | null;
  helper_of?: string | null;
  helper_question?: string;
  helper_paths?: string[];
  reviewer_name?: string | null;
  review_requester?: string;
  review_of?: string | null;
  review_digest?: string | null;
  owner_retried?: boolean;
  auto_review?: boolean;
  options?: ConfigOption[];
}
export interface RunEvent {
  at?: string;
  kind?: string;
  type?: string;
  content?: string;
  text?: string;
  created_at?: string;
  [key: string]: unknown;
}
export type SidebarProjectEntry = Pick<Project, "id" | "name"> & { folder: string; repository?: string; visible: boolean };
export interface Approval {
  followup_run_id?: string;
  applying?: boolean;
  base_sha256?: string | null;
  result_sha256?: string | null;
  permission_changed?: boolean;
  executable?: boolean;
  delete?: boolean;
  feedback_target?: Record<string, unknown> | null;
  applied_checkout?: string;
  github_work?: Run["github_work"];
  created_at?: string;
  decided_at?: string;
  watch_id?: string;
  defer_until?: string;
  followup_watch?: {project: string; source: {path: string; line: number}; check: string; phase?: "candidate" | "baseline"; outcome: string; exit_code: number};
  value?: Partial<ThemeColors> & { action?: string; branch?: string; destination?: string; target_ref?: string; revision?: string; commits?: string; diff?: string;
    operation?: "save"|"revise"|"forget"; before?: ProposedMemory;
    kind?: string; config?: Record<string, unknown>; based_on?: Record<string, unknown> | string | null; enabled?: boolean; editor?: string;
    repository?: string; interval_seconds?: number; research_focus?: string; path?: string; sample_path?: string;
    visible?: SidebarProjectEntry[]; hidden?: SidebarProjectEntry[] } & ProposedMemory;
  tool?: string;
  diff?: string;
  kind?: string;
  id: string;
  title: string;
  description: string;
  content: string;
  path?: string;
  status: string;
  chat_id: string;
  project_id: string;
  run_id: string;
}
export function approvalStatus(status: string): string {
  return ({ pending: "Awaiting approval", deferred: "Deferred", approved: "Applied", rejected: "Declined", stale: "Out of date", unconfirmed: "Confirmation needed" })[status] || status.replaceAll("_", " ");
}
function localExperimentFile(approval: Approval, writer?: Run) {
  return writer?.experiment === true && writer.status === "completed" && writer.github_work == null &&
    approval.kind === "file_edit" && !!approval.path && approval.run_id === writer.id &&
    !!approval.chat_id && approval.chat_id === writer.chat_id &&
    !!approval.project_id && approval.project_id === writer.project_id &&
    approval.feedback_target == null && approval.github_work == null && !approval.applying;
}

export function optionalExperimentFile(approval: Approval, writer?: Run) {
  return approval.status === "pending" && localExperimentFile(approval, writer);
}

export function proposalStatusLabel(approval: Approval, writer?: Run) {
  if (approval.tool === "draft_github_reply" && approval.status === "superseded" && approval.followup_run_id) return "Feedback sent to agent";
  if (optionalExperimentFile(approval, writer)) return "Ready to apply";
  if (approval.status === "stale" && localExperimentFile(approval, writer)) return "Checkout changed";
  if (!writer?.github_work) return undefined;
  if (approval.status === "preparing") return writer.status === "completed" ? "Waiting for independent review" : "Preparing draft";
  if (approval.status === "pending" && approval.kind === "file_edit") return "Ready to apply";
  if (approval.status === "pending" && approval.tool === "draft_github_reply") return "Ready to post";
  return undefined;
}
export interface Proposal {
  approval_id?: string;
  kind: "theme" | "appearance" | "extension" | "pin_ide";
  editor?: string;
  title: string;
  description: string;
  value: unknown;
}
export interface ChatFile { id: string; name: string; mime: string; kind: "text" | "image" | "pdf"; size: number }
export interface LearnedMemoryReceipt {
  memory_id: string;
  memory_saved_revision?: number;
  memory_saved_scope?: "chat" | "project" | "workspace";
  memory_previous_revision?: number;
  source_excerpt?: string;
  undone?: boolean;
}
export interface Message {
  visual_title?: string;
  model_name?: string;
  effort_name?: string;
  mode?: string;
  question?: string;
  first_event_seq?: number;
  imported?: boolean;
  native_time_unknown?: boolean;
  provider?: string | null;
  model?: string | null;
  effort?: string | null;
  attachments?: ChatFile[];
  image_refs?: [string,string][];
  memory_id?: string;
  memory_undo?: boolean;
  memory_saved_scope?: "chat" | "project" | "workspace";
  memory_saved_revision?: number;
  memory_previous_revision?: number;
  learned_memories?: LearnedMemoryReceipt[];
  id: string;
  role: string;
  content: string;
  run_id?: string;
  created_at: string;
  proposal?: Proposal;
}
export interface ChatDetail extends Chat {
  timeline?: TranscriptNotice[];
  previews?: {id: string; name: string; status: "starting" | "running" | "retrying" | "stopping";
    until: string | null; max_restarts: number | null; restarts: number; next_retry: number | null; exit_code: number | null; reported_origin?: string | null}[];
  scheduled_reminders?: import("./EvidenceDraft").VisualReminder[];
  messages: Message[];
  runs: Run[];
}
export interface TranscriptNotice {
  model_name?: string;
  effort_name?: string;
  id: string;
  mode: "model_change" | "permission";
  created_at: string;
  after_message_id?: string | null;
  before_message_id?: string;
  provider?: string;
  model?: string;
  effort?: string;
  run_id?: string;
  first_event_seq?: number;
  content?: string;
  question?: string;
}
export type NotebookTarget = { extension_id: string; page_id: string };
export interface Watch {
  retryable_report_ids?: string[];
  current_recovered_report_ids?: string[];
  follows_project_role?: boolean;
  role_retired?: boolean;
  web_research?: boolean | null;
  notebook_target?: NotebookTarget | null;
  chat_id?: string | null;
  watch_chat_id?: string | null;
  schedule_chat_id?: string | null;
  sample_path?: string | null;
  example_check?: {outcome: string; detail: string; checked_at: string} | null;
  last_catchup?: {due_at: string; checked_at: string; detail: string} | null;
  cue_sources?: string[];
  minimum_changed?: number;
  research_focus?: string | null;
  project_check?: {image:string; argv:string[]; output:"text" | "image"} | null;
  inbox_mode?: "mentions" | "maintainer" | "contributor" | "assigned";
  coverage?: string | null;
  last_error?: string | null;
  github_retry_at?: string;
  retry_at?: string;
  cron?: string;
  prompt?: string;
  timezone?: string;
  kind?: string;
  organization?: string;
  repository?: string;
  id: string;
  name: string;
  path: string;
  project_id: string | null;
  interval_seconds: number;
  enabled: boolean;
  last_status: string;
  last_checked_at: string | null;
  next_check_at: string | null;
  last_run_id?: string;
}
export interface MemorySummary {
  revision?: number;
  chat_id?: string | null;
  active?: boolean;
  id: string;
  project_id: string | null;
}
export interface Memory extends MemorySummary {
  condition?: string;
  workflows?: string[];
  keywords?: string[];
  skills?: string[];
  prepare_pr_fixes?: boolean;
  content: string;
  source?: string;
  created_at: string;
}
export interface RunMemoryEntry {
  id: string;
  revision: number;
  content: string;
  scope: "global" | "project" | "chat";
  kind?: string;
  condition?: string;
  workflows?: string[];
  keywords?: string[];
  skills?: string[];
  prepare_pr_fixes?: boolean;
  source?: string;
  source_chat_id?: string;
  source_message_id?: string;
  deleted?: boolean;
}
export type ProposedMemory = Partial<Pick<RunMemoryEntry,"scope"|"kind"|"content"|"condition"|"workflows"|"keywords"|"skills"|"prepare_pr_fixes">>;
export interface Extension {
  updated_at?: string;
  has_previous?: boolean;
  config?: Record<string,unknown>;
  description?: string;
  components?: string[];
  tested_tools?: string[];
  unattended_tools?: string[];
  id: string;
  kind: string;
  name: string;
  project_id?: string | null;
  enabled: boolean;
}
export interface CommandAction {
  id: string;
  command: string | null;
  runnable: boolean;
  detail?: string;
}
export interface Provider {
  id: string;
  registry_id?: string;
  connection_test?: boolean;
  permission_modes?: PermissionMode[];
  auth_recovery?: {since: string; command: string; chat_id?: string};
  signin_action?: CommandAction;
  setup_action?: CommandAction;
  custom?: boolean;
  project_id?: string | null;
  allowance_supported?: boolean;
  allowance_account?: string;
  catalog_revision?: string;
  model_catalogs?: Partial<Record<"writer"|"review", {
    models: OptionChoice[];
    default_model?: string;
    efforts: Record<string, OptionChoice[]>;
  }>>;
  name?: string;
  available?: boolean;
  installed?: boolean;
  status?: string;
  detail?: string;
  [key: string]: unknown;
}
export interface Digest {
  revision?: string;
  since: string;
  until: string;
  count: number;
  projects: {
    project_id: string | null;
    name: string;
    items: {
      kind: string;
      id: string;
      chat_id?: string;
      title: string;
      summary?: string;
      outcome?: string;
      experiment?: boolean;
      status?: string;
      question_id?: string | null;
      approval_ids?: string[];
      question_kind?: string;
      source?: {id: string; outcome?: string; summary?: string; evidence_count: number; checks: {title: string; content: string}[]};
    }[];
  }[];
}
export interface AllowanceWindow {
  name: string;
  credits_used?: number;
  remaining_amount?: number;
  remaining_percent?: number;
  resets_at?: number;
  duration_minutes?: number;
  status?: string;
}
export interface AllowanceReport {
  provider?: string;
  observed_at: number;
  source?: string;
  windows: AllowanceWindow[];
}
export interface AllowanceResult {
  provider: string;
  status: "fresh" | "stale" | "unavailable" | "unsupported";
  checked_at: number;
  retry_after_seconds: number;
  detail: string;
  report: AllowanceReport | null;
}
export interface State {
  host_update?: HostUpdate;
  github_watcher_enabled?: boolean;
  goals?: import("./ChatGoal").ChatGoal[];
  agent_update_notice?: import("./AgentUpdates").AgentUpdateNotice | null;
  release_checks?: Record<string, {checked_at:string; found:boolean}>;
  suggestions?: Suggestion[];
  removed_projects?: {id:string; name:string}[];
  visual_reminders?: import("./EvidenceDraft").VisualReminder[];
  allowances?: Record<string, AllowanceReport>;
  digest?: Digest | null;
  projects: Project[];
  chats: Chat[];
  runs: Run[];
  approvals: Approval[];
  watches: Watch[];
  memories: MemorySummary[];
  extensions: Extension[];
  providers: Provider[];
  disabled_providers?: Provider[];
  providers_pending?: boolean;
  preferences: Preferences;
}
export type View =
  | "archive"
  | "github-watcher"
  | "new"
  | "chat"
  | "project"
  | "settings"
  | "setup"
  | "watches"
  | "approvals"
  | "extension"
  | "board"
  | "activity"
  | "files"
  | "changes"
  | "digest"
  | "suggestions";
export interface Route {
  allWatches?: boolean;
  path?: string;
  line?: number;
  check?: string;
  chat?: string;
  run?: string;
  decision?: string;
  message?: string;
  view: View;
  id?: string;
  project?: string;
}
export type UpdateStatus =
  | "local"
  | "managed"
  | "idle"
  | "checking"
  | "current"
  | "available"
  | "downloading"
  | "ready"
  | "waiting"
  | "installing"
  | "error";
export interface HostUpdate {
  shell?: "PowerShell";
  version: string;
  installation: string;
  command?: string;
  instructions?: string;
  checked_at: string | null;
  check_failed: boolean;
  automatic: boolean;
  latest: string | null;
  available: boolean;
}
export interface UpdateState {
  version: string;
  updateMode?: "github";
  githubReleasePageOnly?: boolean;
  githubUpdateId?: string | null;
  githubDmgId?: string | null;
  status: UpdateStatus;
  message: string;
  automatic: boolean;
  lastChecked: string | null;
  availableVersion: string | null;
  notes: string;
  /** Whole percent while a download runs. */
  progress: number | null;
}
export type CaptureImage = {src:string; title:string; source:string; capturedAt?:string; accessibleText?:string};
export type WebsiteState = {url:string; back:boolean; forward:boolean; loading:boolean; error:string; status?:number};
export interface AppshotSettings {
  shortcut: string | null;
  shortcutActive: boolean;
  shortcutError: string | null;
  screenPermission: "not-determined" | "granted" | "denied" | "restricted" | "unknown" | "unavailable";
}
export interface DesktopDraftFile {
  key:string; name:string; type:string; lastModified:number; bytes:Uint8Array<ArrayBuffer>;
}
export type ProjectDevScript = {worktreeChatId?:string; command:string; detail:string; revision:string};
export type PreviewResult = {ok:boolean; message?:string; unreachable?:boolean};
export type BrowserRequest = {id:string; chat_id:string; action:"open"|"inspect"|"sign_in"|"click"|"fill"; url:string; preserve?:boolean};
export type AgentTerminalRequest = {id:string; chat_id:string; action:string; label:string; private_input:boolean};
export interface DesktopBridge {
  previewNotificationSound?(kind: "input" | "completion"): Promise<void>;
  toggleWindowMaximized?():Promise<void>;
  showApplicationMenu?():Promise<void>;
  onBrowserRequest?(listener:(request:BrowserRequest)=>void):()=>void;
  setBrowserChat?(chatId:string|null):Promise<void>;
  acceptBrowserRequest?(id:string):Promise<boolean>;
  browserRequestReady?(id:string):Promise<void>;
  setLocalLogin?(projectId:string,url:string,pair:{username:string;password:string}|null,remember:boolean):Promise<void>;
  draftValue?(key:string, value?:string | null): string | null;
  readDraftFiles?(scope:string): Promise<DesktopDraftFile[]>;
  writeDraftFiles?(scope:string, files:DesktopDraftFile[]): Promise<void>;
  getAppshotSettings?(): Promise<AppshotSettings>;
  setAppshotShortcut?(accelerator: string | null): Promise<AppshotSettings>;
  openScreenRecordingSettings?(): Promise<void>;
  onAppshotShortcut?(listener: () => void): () => void;
  prepareTabExtension?(): Promise<string>;
  showTabExtensionFolder?(): Promise<void>;
  openSetupBrowser?(browser: "chrome" | "edge" | "brave"): Promise<void>;
  onBrowserShortcut?(listener:(mode:"local"|"website",action:"back"|"forward"|"reload")=>void):()=>void;
  openBrowserPage?(mode:"local"|"website"):Promise<void>;
  openPullRequest?(url: string): Promise<void>;
  navigatePreview?(action:"back"|"forward"|"reload"):Promise<WebsiteState>;
  onPreviewState?(listener:(state:WebsiteState)=>void):()=>void;
  website?(request: {action:"snapshot"}): Promise<CaptureImage>;
  website?(request: {action:"open"|"back"|"forward"|"reload"|"bounds"|"close"|"clear-profile"; url?:string; profile?:"private"|"saved"; bounds?:{x:number;y:number;width:number;height:number}|null}): Promise<WebsiteState>;
  onWebsiteState?(listener:(state:WebsiteState)=>void):()=>void;
  onWebsiteAddress?(listener:()=>void):()=>void;
  captureWindow?(withText:boolean, token?:string):Promise<CaptureImage|null>;
  listWindows?():Promise<{id:string; name:string}[]>;
  armWindow?(id:string):Promise<void>;
  cancelCapture?():Promise<void>;
  platform: string;
  inspectPreview?(url:string):Promise<{id:string;role:string;name:string}[]>;
  inspectPreview?(url:string, element:string):Promise<CaptureImage>;
  onPreviewReturn?(callback:()=>void):()=>void;
  capturePreview?(url: string): Promise<{ src:string; url:string; width:number; height:number }>;
  setPreview?(request: { url: string; revision?: number; bounds: { x: number; y: number; width: number; height: number } | null } | null): Promise<PreviewResult>;
  projectDevScript?(projectId:string, chatId?:string):Promise<ProjectDevScript|null>;
  startProjectDevShell?(projectId:string, revision:string, cols:number, rows:number, chatId?:string):Promise<{id:string}>;
  startShell?(projectId: string, cols: number, rows: number, chatId?: string): Promise<{ id: string }>;
  setTerminalChat?(chatId: string | null): Promise<void>;
  onTerminalRequest?(listener: (request: AgentTerminalRequest) => void): () => void;
  startAgentTerminal?(requestId: string, chatId: string, cols: number, rows: number): Promise<{ id: string }>;
  detachAgentTerminal?(sessionId: string): Promise<void>;
  startActionTerminal?(actionId: string, cols: number, rows: number, expectedCommand: string): Promise<{ id: string }>;
  openSystemTerminal?(projectId: string, chatId?: string): Promise<void>;
  readShell?(id: string): Promise<{ data: string; ended: boolean; exitCode?: number | null }>;
  writeShell?(id: string, command: { type: "input"; data: string } | { type: "size"; cols: number; rows: number }): Promise<void>;
  closeShell?(id: string): Promise<void>;
  pickFolder(): Promise<string | null>;
  pickFolders?(): Promise<string[]>;
  listEditors?(): Promise<InstalledEditor[]>;
  openInEditor(projectId: string, editor?: string): Promise<void>;
  reconnectWorkspace?(): Promise<void>;
  /** Missing on desktop builds that predate in-app updates. */
  getUpdateState?(): Promise<UpdateState>;
  onUpdateAvailable?(callback: (version: string | null) => void): () => void;
  checkForUpdates(): Promise<UpdateState>;
  downloadUpdate(dmgId?: string): Promise<UpdateState>;
  updateAndRestart?(id: string): Promise<UpdateState>;
  installUpdate(whenIdle?: boolean): Promise<UpdateState | void>;
  setAutomaticUpdates(enabled: boolean): Promise<UpdateState>;
  cancelPendingUpdate(): Promise<UpdateState>;
}
declare global {
  interface Window {
    chaathansDesktop?: DesktopBridge;
  }
}
export class RequestError extends Error {
  constructor(
    message: string,
    public status: number,
    public code?: string,
  ) {
    super(message);
  }
}
function transportError(error: unknown) {
  return error instanceof TypeError
    ? new RequestError("Could not reach the Chaathans workspace service.", 0)
    : error;
}

async function workspaceFetch(url: string, options: RequestInit) {
  try {
    return await fetch(url, options);
  } catch (error) {
    throw transportError(error);
  }
}

export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await workspaceFetch("/api" + path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    signal,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return decodeResponse<T>(response);
}
export type Snapshot<T> = { path: string; tag: string | null; data: T };
export async function pollSnapshot<T>(path: string, cached: Snapshot<T> | null, scope: "owner"|"companion" = "owner", signal?: AbortSignal): Promise<Snapshot<T>> {
  const current = cached?.path === path ? cached : null;
  const headers = new Headers({"X-Chaathans-View":"summary"});
  if (current?.tag) headers.set("If-None-Match", current.tag);
  const response = await workspaceFetch((scope === "owner" ? "/api" : "/companion/api") + path, {cache:"no-store", credentials:"same-origin", headers, signal});
  if (response.status === 304 && current) return current;
  return { path, tag: response.headers.get("etag"), data: await decodeResponse<T>(response) };
}
async function decodeResponse<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  let body;
  try {
    body = await response.json();
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw transportError(error);
    if (response.ok) throw new RequestError("The workspace service sent an unreadable reply. Try again.", 502);
  }
  if (!response.ok) {
    const detail = body?.detail ?? body?.error;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((x: { msg?: string } | null) => x?.msg).filter(Boolean).join(". ") || "The request was invalid."
          : "Could not complete this request (" + response.status + ").";
    throw new RequestError(message, response.status, body?.code);
  }
  return body as T;
}
export const activeRun = (r: Pick<Run, "status">) =>
  [
    "queued",
    "running",
    "waiting_input",
    "waiting_user",
    "waiting",
    "cancelling",
    "starting",
  ].includes(r.status);
export function runStatusLabel(status: string) {
  if (["waiting", "waiting_input", "waiting_user"].includes(status)) return "Awaiting input";
  const words = status.replaceAll("_", " ");
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Unknown";
}
export function assignmentStatusLabel(run: Run) {
  if (run.status === "queued" && run.network_retry_at) {
    const time = new Date(run.network_retry_at).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
    return `Network retry at ${time}`;
  }
  if (run.review_source_coverage === "partial" && ["blocked", "completed"].includes(run.status)) return "Partial source coverage";
  if (run.review_source_coverage === "packet_only" && run.status === "completed" && run.review_outcome === "assessed") return "Assessed from packet";
  if (run.status === "completed" && (run.review_of || run.helper_of || run.origin === "review")) {
    return run.review_outcome === "assessed" ? "Assessed" : "Assessment unverified";
  }
  return runStatusLabel(run.status);
}
export const asText = (err: unknown) =>
  err instanceof Error ? err.message : String(err);
export const MAX_CONTEXT_CHATS = 8;
const nativeProviderNames: Record<string,string> = {codex: "Codex", claude: "Claude", copilot: "GitHub Copilot", antigravity: "Google Antigravity"};
export const providerName = (providers: Provider[], id: string) =>
  providers.find((p) => p.id === id)?.name || (Object.hasOwn(nativeProviderNames, id) ? nativeProviderNames[id] : id);
/** Flatten one adapter-reported config option, including grouped choices. */
export function optionChoices(option: ConfigOption | undefined) {
  const found: OptionChoice[] = [];
  const seen = new Set<string>();
  const read = (items: unknown, group?: string) => {
    if (!Array.isArray(items)) return;
    for (const item of items) {
      if (!item || typeof item !== "object") continue;
      const entry = item as { value?: unknown; name?: unknown; description?: unknown; group?: unknown; options?: unknown };
      const name = typeof entry.name === "string" && entry.name ? entry.name : undefined;
      if (Array.isArray(entry.options)) {
        read(entry.options, name ?? (typeof entry.group === "string" ? entry.group : group));
      } else if (typeof entry.value === "string" && entry.value && !seen.has(entry.value)) {
        seen.add(entry.value);
        found.push({value:entry.value, name:name ?? entry.value, group,
          description:typeof entry.description === "string" ? entry.description : undefined});
      }
    }
  };
  read(option?.options);
  return found;
}
/** A session reports its current model after applying the requested configuration. */
export function runModel(run: Pick<Run, "model" | "options">) {
  const current = run.options?.find((o) => o.category === "model")?.currentValue;
  return (typeof current === "string" && current) || run.model || "";
}
export function runModelName(run: Pick<Run, "model" | "options">) {
  const option = run.options?.find(o => o.category === "model");
  const model = runModel(run);
  return optionChoices(option).find(choice => choice.value === model)?.name || model;
}
export function runEffort(run: Pick<Run, "effort" | "options">) {
  const current = run.options?.find(option => option.category === "thought_level")?.currentValue;
  return (typeof current === "string" && current) || run.effort || "";
}
export function runEffortName(run: Pick<Run, "effort" | "options">) {
  const option = run.options?.find(option => option.category === "thought_level");
  const effort = runEffort(run);
  return optionChoices(option).find(choice => choice.value === effort)?.name || effort;
}
export function relative(stamp: string | undefined | null) {
  if (!stamp) return "Never";
  const t = Date.parse(stamp);
  if (!Number.isFinite(t)) return stamp;
  const secs = Math.max(0, (Date.now() - t) / 1000);
  if (secs < 60) return "Just now";
  if (secs < 3600) return Math.floor(secs / 60) + "m ago";
  if (secs < 86400) return Math.floor(secs / 3600) + "h ago";
  return new Date(t).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}
export function routeHash(r: Route) {
  const q = new URLSearchParams();
  if (r.id) q.set("id", r.id);
  if (r.project) q.set("project", r.project);
  if (r.view === "watches" && r.allWatches) q.set("show", "all");
  if ((r.view === "files" || r.view === "changes" || r.view === "watches" || (r.view === "extension" && r.message)) && r.chat) q.set("chat", r.chat);
  if (r.view === "chat" && r.decision) q.set("decision", r.decision);
  if (r.view === "chat" && r.run) q.set("run", r.run);
  if (r.view === "chat" && r.run && r.check) q.set("check", r.check);
  if (r.view === "files" && r.path) {
    q.set("path", r.path);
    if (r.line && Number.isSafeInteger(r.line) && r.line > 0) q.set("line", String(r.line));
  }
  if ((r.view === "chat" || r.view === "extension" || r.view === "digest") && r.message) q.set("message", r.message);
  return "#/" + r.view + (q.size ? "?" + q : "");
}
export function routeFromHash(): Route {
  const [view, query] = location.hash.slice(2).split("?"),
    q = new URLSearchParams(query);
  const views = [
    "archive",
    "github-watcher",
    "new",
    "chat",
    "project",
    "settings",
    "setup",
    "watches",
    "approvals",
    "extension",
    "board",
    "activity",
    "files",
    "changes",
    "digest",
    "suggestions",
  ];
  return {
    view: views.includes(view) ? (view as View) : "new",
    id: q.get("id") || undefined,
    project: q.get("project") || undefined,
    allWatches: view === "watches" && q.get("show") === "all" || undefined,
    chat: view === "files" || view === "changes" || view === "watches" || (view === "extension" && q.has("message")) ? q.get("chat") || undefined : undefined,
    decision: view === "chat" ? q.get("decision") || undefined : undefined,
    run: view === "chat" ? q.get("run") || undefined : undefined,
    check: view === "chat" && q.has("run") ? q.get("check") || undefined : undefined,
    path: view === "files" ? q.get("path") || undefined : undefined,
    line: view === "files" && q.has("path") && /^[1-9]\d{0,6}$/.test(q.get("line") || "") ? Number(q.get("line")) : undefined,
    message: view === "chat" || view === "extension" || view === "digest" ? q.get("message") || undefined : undefined,
  };
}

export function reviewerProfiles(prefs: Preferences, project?: Project): ReviewerProfile[] {
  for (const scope of [project, prefs]) {
    if (!scope) continue;
    if (scope.reviewer_profiles != null) return scope.reviewer_profiles;
    if (scope.reviewer_provider) return [{
      name: "Default reviewer", provider: scope.reviewer_provider,
      model: scope.reviewer_model || undefined, effort: scope.reviewer_effort || undefined, automatic: true,
    }];
  }
  return [];
}

