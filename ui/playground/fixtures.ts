import type { ChatFile } from "../src/types";
import retryScreenshot from "./assets/retry-delivered.png?url";
const retryScreenshotId = "c81fcdac5fcd96dc97327969ce7f1f638cad3ce9bdba6136d22027f39c6e12ea";
import type { Chat, ChatDetail, DesktopBridge, Memory, Message, Project, Run, RunEvent, State, UpdateState } from "../src/types";
import type { CompanionDevice } from "../src/Companions";

const now = (minutes = 0) => new Date(Date.now() - minutes * 60_000).toISOString();
const source = {
  "README.md": "# Juniper SDK\n\nA small client for streaming field observations.\n\nSee src/transport.ts for retry policy.\n",
  "src/transport.ts": "export const RETRY_LIMIT = 3;\n\nexport function canRetry(attempt: number) {\n  return attempt < RETRY_LIMIT;\n}\n",
  "tests/transport.test.ts": "import { canRetry } from '../src/transport';\n\nit('stops at the retry limit', () => {\n  expect(canRetry(3)).toBe(false);\n});\n",
};
const diffText = "diff --git a/src/transport.ts b/src/transport.ts\n--- a/src/transport.ts\n+++ b/src/transport.ts\n@@ -1 +1 @@\n-export const RETRY_LIMIT = 2;\n+export const RETRY_LIMIT = 3;";
const fieldNotes = { "README.md": "# Field Notes\n\nDocumentation for contributors and maintainers.\n", "guide.md": "# Reviewing field reports\n\nCheck that observations include a location and date.\n" };
const chat = (id: string, title: string, project_id: string | null, age: number, origin = "user"): Chat =>
  ({ id, title, project_id, origin, updated_at: now(age) });
const project = (id: string, name: string, role: string): Project =>
  ({ id, name, path: "~/Projects/" + id, role, initiative: role === "Contributor" ? "low" : "medium", created_at: now(800), updated_at: now(28) });
const run = (id: string, chat_id: string, title: string, fields: Partial<Run> = {}): Run => ({
  id, chat_id, title, project_id: "juniper", origin: "user", status: "completed", provider: "codex",
  summary: "", evidence: [], created_at: now(35), updated_at: now(12), session_id: "fixture-" + id, ...fields,
});

function sampleAllowances() {
  const timestamp = Math.floor(Date.now() / 1000);
  return {
    codex: {provider: "codex", observed_at: timestamp - 45, source: "Codex account/rateLimits/read", windows: [
      {name: "codex/primary", remaining_percent: 24, resets_at: timestamp + 5220, duration_minutes: 300, status: "allowed"},
      {name: "codex/secondary", remaining_percent: 68, resets_at: timestamp + 313200, duration_minutes: 10080, status: "allowed"},
    ]},
    claude: {provider: "claude", observed_at: timestamp - 90, source: "Claude Code /usage", windows: [
      {name: "five_hour", remaining_percent: 81, resets_at: timestamp + 7980, duration_minutes: 300, status: "allowed"},
      {name: "seven_day", remaining_percent: 57, resets_at: timestamp + 163800, duration_minutes: 10080, status: "allowed"},
      {name: "seven_day_opus", remaining_percent: 42, resets_at: timestamp + 163800, duration_minutes: 10080, status: "allowed"},
    ]},
  };
}

interface FixtureState extends State {
  memories: Memory[];
}

function initialState(): FixtureState {
  const previewTheme = new URL(location.href).searchParams.get("theme");
  const projects = [project("juniper", "Juniper SDK", "Maintainer"), project("field-notes", "Field Notes", "Contributor")];
  const chats = [
    chat("retry", "Check the transport retry limit", "juniper", 12, "watch"),
    chat("coverage", "Compare transport test coverage", "juniper", 3),
    chat("compat", "Choose a compatibility target", "juniper", 8),
    chat("guide", "Review the contributor guide", "field-notes", 45),
    chat("ideas", "Notes for the next release", null, 74),
  ];
  const runs = [
    run("parallel", "coverage", "Compare timeout and retry coverage", { status: "running", summary: "Reading the transport and its tests in parallel." }),
    run("question", "compat", "Set the compatibility target", { status: "waiting", provider: "claude",
      question: { id: "target-version", message: "Which version should the compatibility check cover?",
        requestedSchema: { type: "object", required: ["target"], properties: { target: { type: "string", title: "Target release", enum: ["stable", "release-candidate"], oneOf:[{const:"stable", title:"Current stable"}, {const:"release-candidate", title:"Next release candidate"}] }, note: { type: "string", title: "Anything else to cover?" } } } } }),
    run("verified", "retry", "Verify the transport retry limit", { origin: "watch", summary: "The retry limit changed from two attempts to three. The regression check covers the final attempt.", snapshots: true,
      evidence: [{kind:"screenshot",title:"Retry result on attempt three",content:"Captured after clicking Run retry.",image_id:retryScreenshotId},
        {kind:"check",title:"Browser check · delivered on attempt three",content:"Chromium, 680 px viewport. Clicked Run retry. Attempt 3 reported Delivered and the button changed to Run again."},
        { kind: "check", title: "Transport tests · 6 passed", content: "$ npm test -- transport\n✓ retries within the budget\n✓ stops after the final attempt\n\nTest files  1 passed\nTests       6 passed\nExit code 0." },
        { kind: "diff", title: "src/transport.ts · changed line", content: diffText },
        { kind: "source", title: "Source revision", content: "Branch: release/1.4\nRevision: 6a1b7cf\nCompared against main." }] }),
    run("guide-check", "guide", "Check contributor instructions", { project_id: "field-notes", provider: "claude", summary: "The guide now includes a sample field report." }),
  ];
  return {
    projects, chats, runs,
    suggestions: [
      {id:"retry-timeout",kind:"research",title:"Compare retry and timeout coverage",reason:"The retry change passed its checks. The coverage chat also flagged timeout handling near the same transport code.",
        prompt:"Compare the timeout and retry tests in Juniper SDK. Identify any untested interaction and show the supporting lines.",
        project_id:"juniper",chat_id:"retry",sources:[{kind:"run",id:"verified",title:"Verify the transport retry limit"},{kind:"chat",id:"coverage",title:"Compare transport test coverage"}],created_at:now(11),status:"pending"},
      {id:"guide-watch",kind:"watch",title:"Watch contributor guide changes",reason:"The issue watch tracks incoming field reports. The guide sets the location and date requirements reviewers check.",
        prompt:"Draft a watch for changes to guide.md in Field Notes. Explain which changes would warrant another review.",
        project_id:"field-notes",chat_id:"guide",sources:[{kind:"chat",id:"guide",title:"Review the contributor guide"},{kind:"watch",id:"watch-guide",title:"New issues and pull requests"}],created_at:now(44),status:"pending"},
    ],
    approvals: [{ id: "draft-limit", title: "Update the retry example", description: "Align the example with the new retry limit.", content: "# Retry example\n\nattempts: 3\n", diff: "--- a/docs/retries.md\n+++ b/docs/retries.md\n@@ -1,3 +1,3 @@\n # Retry example\n \n-attempts: 2\n+attempts: 3\n", path: "docs/retries.md", kind: "file_edit", status: "pending", chat_id: "retry", project_id: "juniper", run_id: "verified" }],
    watches: [
      { id: "watch-schema", kind: "local_file", name: "Transport schema", path: "spec/transport.json", project_id: "juniper", interval_seconds: 900, enabled: true, last_checked_at: now(12), next_check_at: now(-3), last_status: "Change recorded", last_run_id: "verified" },
      { id: "watch-guide", kind: "github_notifications", inbox_mode: "maintainer", repository: "field-labs/field-notes", name: "New issues and pull requests", path: "", project_id: "field-notes", interval_seconds: 1800, enabled: false, last_checked_at: now(120), next_check_at: null, last_status: "No new items" },
    ],
    memories: [
      { id: "rule-1", content: "Include the command and exit status when reporting a check.", project_id: null, source: "Saved by you", created_at: now(200) },
      { id: "rule-2", content: "Keep public transport APIs compatible with the latest stable release.", project_id: "juniper", source: "Project rule", created_at: now(100) },
    ],
    extensions: [
      { id: "ext-board", kind: "kanban", name: "Kanban", enabled: true, description: "Projects, runs and work awaiting a decision." },
      { id: "ext-skill", kind: "skill", name: "release-notes", enabled: true, project_id: "juniper", description: "Write release notes from the verified changes." },
      { id: "ext-mcp", kind: "mcp", name: "Field guide index", enabled: false, config: { command: "field-index", args: ["serve"] }, description: "Search indexed documentation." },
    ],
    allowances: sampleAllowances(),
    providers: [
      { id: "codex", name: "Codex", installed: true, available: true, status: "ready", steering: true, review: true, allowance_supported: true },
      { id: "claude", name: "Claude Code", installed: true, available: true, status: "ready", steering: true, review: true, allowance_supported: true },
      { id: "copilot", name: "GitHub Copilot", installed: true, available: false, status: "signed_out", allowance_supported: true, detail: "Sign in to the CLI to start a session." },
    ],
    preferences: { morning_digest_enabled: true, theme: previewTheme === "dark" || previewTheme === "light" ? previewTheme : "system", custom_theme: null, ide_pinned: false, keep_awake: false, availability: "available", provider: "codex", model: null, effort: null, initiative: "medium", background_daily_limit: 4, background_concurrency: 3,
      reviewer_profiles: [{ name: "Second look", provider: "claude", effort: "medium", automatic: false }] },
    digest: { since: now(780), until: now(5), count: 4, projects: [
      { project_id: "juniper", name: "Juniper SDK", items: [{ kind: "result", status: "completed", outcome: "changed", id: "verified", chat_id: "retry", title: "The transport retry limit changed", summary: "Six checks passed. A documentation edit is ready for review." },
        {kind: "question", id: "question", question_id: "target-version", question_kind: "question", chat_id: "compat", title: "Which version should the compatibility check cover?"},
        {kind: "approval", id: "draft-limit", chat_id: "retry", title: "Update the retry example"}] },
      { project_id: "field-notes", name: "Field Notes", items: [{ kind: "result", status: "completed", outcome: "clean", id: "guide-check", chat_id: "guide", title: "Contributor instructions reviewed", summary: "The sample field report is present in the guide." }] },
    ] },
  };
}

function initialMessages(): Record<string, Message[]> {
  const message = (id: string, role: string, content: string, run_id?: string): Message =>
    ({ id, role, content, run_id, created_at: now(role === "user" ? 35 : 12) });
  return {
    retry: [message("m1", "user", "Check what changed in the transport retry policy and verify the boundary case."),
      message("m2", "assistant", "The retry limit moved from **two attempts to three**. The transport test stops on attempt three.\n\n| Check | Result |\n| --- | --- |\n| Retry within the limit | Passed |\n| Stop at final attempt | Passed |\n\nThe example in `docs/retries.md` still says two. I drafted a one-line correction.", "verified")],
    coverage: [message("m3", "user", "Compare the retry implementation with the test suite."), message("m4", "assistant", "I’m reading the transport implementation and its regression tests together.", "parallel")],
    compat: [message("m5", "user", "Check compatibility before the next release."), message("m6", "assistant", "The stable and release-candidate schemas differ. I need a target to continue.", "question")],
    guide: [message("m7", "user", "Check the contributor guide."), message("m8", "assistant", "The guide includes a complete sample report.", "guide-check")], ideas: [],
  };
}

const toolRows: RunEvent[] = [
  { seq: 1, type: "tool", id: "read-transport", title: "Read src/transport.ts", kind: "read", status: "in_progress", input: { path: "src/transport.ts" } },
  { seq: 2, type: "tool", id: "read-tests", title: "Read transport tests", kind: "read", status: "in_progress", input: { path: "tests/transport.test.ts" } },
  { seq: 3, type: "tool", id: "read-transport", title: "Read src/transport.ts", status: "completed", result: source["src/transport.ts"], duration_ms: 640 },
  { seq: 4, type: "plan", entries: [
    { content: "Read the transport implementation", status: "completed", priority: "high" },
    { content: "Compare the boundary tests", status: "in_progress", priority: "high" },
    { content: "Report gaps in retry coverage", status: "pending", priority: "medium" },
  ] },
  { seq: 5, type: "tool", id: "test-transport", session_id: "fixture-parallel", kind: "execute",
    title: "Run transport tests", status: "in_progress", input: {command: "npm test -- transport", cwd: "/workspace/juniper"},
    terminal: {id: "term-test", display: true, command: "npm test -- transport", cwd: "/workspace/juniper"} },
  { seq: 6, type: "tool", id: "test-transport", session_id: "fixture-parallel", terminal: {id: "term-test", output_delta: "Running transport.test.ts…\n"} },
];
let state: FixtureState;
let projectCues: {id:string; project_id:string; name:string; instruction:string; sources:string[]}[];
let meetingReminders: {id:string; project_id:string; title:string; due_at:string; chat_id:string}[];

let reviewedImages: Map<string, Blob>;
let files: Record<string, {chat:string; descriptor:ChatFile; bytes:Blob}>;
let conversations: Record<string, Message[]>;
let events: Record<string, RunEvent[]>;
let devices: CompanionDevice[];
let pairing: Record<string,unknown> | null;
let count: number;
export function resetFixtures(): void {
  state = initialState();
  projectCues = [{id:"retry-review",project_id:"juniper",name:"Check retry coverage",instruction:"Compare the retry policy with its unit test.",sources:["src/transport.ts","tests/transport.test.ts"]}];
  meetingReminders = [{id:"transport-review",project_id:"juniper",title:"Transport review",due_at:now(-60),chat_id:"retry"}];
  reviewedImages = new Map();
  files = {};
  conversations = initialMessages();
  events = { parallel: structuredClone(toolRows), verified: [
    { seq: 1, type: "tool", id: "test", title: "Run transport tests", kind: "execute", status: "in_progress",
      input: {command: "npm test -- transport"}, terminal: {command: "npm test -- transport", cwd: "/workspace/juniper"} },
    { seq: 2, type: "tool", id: "test", terminal: {output_delta: "Running transport.test.ts…\n"} },
    { seq: 3, type: "tool", id: "test", status: "completed", terminal: {output_delta: "6 passed\n", exit_code: 0, exited: true},
      result: "6 passed", duration_ms: 835 },
  ] };
  devices = [{ id: "reading-tablet", name: "Reading tablet", projects: ["juniper"], grants: { read: true, steer: false, approve: false }, created_at: now(800), last_seen_at: now(20), last_action_at: now(50) }];
  pairing = null;
  count = 0;
}
export function screenReviewData() {
  return {state, messages: conversations, events};
}
export function fixtureState(): State {
  const memories = state.memories.map(({id, project_id, chat_id = null, revision = 1, active = true}) =>
    ({id, project_id, chat_id, revision, active}));
  return structuredClone({...state, memories});
}
export function fixtureChat(id: string): ChatDetail {
  return structuredClone({ ...state.chats.find(c => c.id === id)!, messages: conversations[id] || [], runs: state.runs.filter(r => r.chat_id === id) });
}
resetFixtures();
const json = (data: unknown, status = 200) => Response.json(data, { status });
const missing = () => json({ detail: "This item is unavailable in the playground fixture." }, 404);
const uid = (name: string) => name + "-local-" + ++count;

export async function fixtureResponse(path: string, method: string, body: Record<string, any>, query: URLSearchParams): Promise<Response> {
  const [resource, id, action, item, operation] = path.split("?")[0].replace(/^\/(?:api\/)?/, "").split("/");
  method = method.toUpperCase();
  body ||= {};
  if (resource === "state") return json(fixtureState());
  if (resource === "responses" && id === "recent" && method === "GET") {
    const runs = new Map(state.runs.map(run => [run.id,run]));
    const replies = state.chats.filter(chat => !chat.archived).flatMap(chat =>
      (conversations[chat.id] ?? []).flatMap(message => {
        if (message.role !== "assistant" || message.imported || !message.content.trim()) return [];
        const run = message.run_id ? runs.get(message.run_id) : undefined;
        if (message.run_id && run?.status !== "completed") return [];
        if (run?.final_message_id && run.final_message_id !== message.id) return [];
        return [{id:message.id, chat_id:chat.id, preview:message.content.trim().slice(0,200),
          at:run?.finished_at ?? message.created_at}];
      }));
    return json(replies.sort((a,b) => b.at.localeCompare(a.at)).slice(0,30));
  }
  if (resource === "memories" && !id && method === "GET") return json(state.memories);
  if (resource === "suggestions" && method === "POST") {
    const suggestion = state.suggestions?.find(s => s.id === id);
    if (!suggestion) return missing();
    if (action === "start") {
      const existing = state.chats.find(c => c.suggestion_id === id);
      if (existing) return json({suggestion,chat:existing,prompt:suggestion.prompt});
      const draft = {...chat(crypto.randomUUID(), suggestion.title, suggestion.project_id, 0), suggestion_id:id,
        initial_draft:suggestion.prompt, suggestion_sources:suggestion.sources};
      suggestion.status = "started"; state.chats.unshift(draft); conversations[draft.id] = [];
      return json({suggestion,chat:draft,prompt:suggestion.prompt});
    }
    if (action === "dismiss") { suggestion.status = "dismissed"; return json(suggestion); }
    return missing();
  }
  if (resource === "registered-adapters" && method === "GET") return json({adapters: [], supported: false});
  if (resource === "builtins" && id === "serpapi") {
    if (method === "GET") return json({connected: false, enabled: false, storage: null});
    return json({detail: "Open the app to test and save a SerpApi key. The playground does not store credentials."}, 422);
  }
  if (resource === "search" && id === "messages") {
    const terms = (query.get("q") || "").toLowerCase().trim().split(/\s+/).filter(Boolean);
    if (!terms.length) return json([]);
    return json(state.chats.filter(chat => !chat.archived).flatMap(chat =>
      (conversations[chat.id] || []).filter(m => ["user","assistant"].includes(m.role) && terms.every(t => m.content.toLowerCase().includes(t)))
        .map(m => ({chat_id:chat.id, chat_title:chat.title, project_id:chat.project_id, message_id:m.id, role:m.role, snippet:m.content.slice(0,230)}))
    ).slice(0,12));
  }
  if (resource === "allowances" && method === "GET") {
    const report = state.allowances?.[id];
    const signedOut = state.providers.find(p => p.id === id)?.status === "signed_out";
    const detail = report ? "" : signedOut ? "Sign in to the provider CLI to check subscription quotas." : "This provider does not report subscription quotas.";
    return json({provider: id, status: report ? "fresh" : signedOut ? "unavailable" : "unsupported", checked_at: Math.floor(Date.now()/1000),
      retry_after_seconds: 300, detail, report: report || null});
  }
  if (resource === "providers" && action === "options") {
    const agent = state.providers.find(p => p.id === id);
    if (!agent?.available) return json({ source: "unavailable", options: [], detail: "Sign in with the local agent to load its choices." });
    const standard = id + "-sample-standard", fast = id + "-sample-fast";
    const model = query.get("model") || standard;
    return json({ source: "live", detail: "", options: [
      { id: "model", category: "model", currentValue: model, options: [
        { value: standard, name: "Sample Standard" }, { value: fast, name: "Sample Fast" }] },
      ...(model === standard ? [{ id: "effort", category: "thought_level", currentValue: "medium",
        options: [{ value: "medium", name: "Medium" }, { value: "high", name: "High" }] }] : []),
    ] });
  }
  if (resource === "project-picker" && id === "folders") {
    const home = "/home/demo";
    const path = (query.get("path") || home).replace(/^~(?=\/|$)/, home).replace(/\/$/, "") || "/";
    const folders: Record<string, string[]> = {
      "/": ["home"], "/home": ["demo"], [home]: ["Documents", "Projects"],
      [home + "/Projects"]: ["field-notes", "juniper", "new-workspace"],
    };
    const parent = path.slice(0, path.lastIndexOf("/")) || "/";
    const name = path.split("/").pop()!;
    if (!(path in folders) && !folders[parent]?.includes(name)) return json({ detail: "Folder unavailable. Enter a readable folder path." }, 422);
    return json({ path, parent: path === "/" ? null : parent, selectable: path.startsWith(home + "/"),
      entries: (folders[path] || []).map(name => ({ name, path: (path === "/" ? "" : path) + "/" + name })), truncated: false });
  }
  if (resource === "project-picker" && id === "repositories") {
    const term = (query.get("q") || "").toLowerCase();
    return json([
      { name: "juniper-labs/juniper", private: false },
      { name: "juniper-labs/field-notes", private: true },
      { name: "juniper-labs/release-tools", private: false },
    ].filter(repo => repo.name.includes(term)));
  }
  if (resource === "health") return json({ version: "0.1.0" });
  if (resource === "digest" && method === "DELETE") { state.digest = null; return json({ dismissed: true }); }
  if (resource === "preferences") {
    if (id === "undo-theme") Object.assign(state.preferences, state.preferences.previous_theme || { theme: "system" }, { previous_theme: null });
    else if (method === "PATCH") {
      if (body.theme) state.preferences.previous_theme = { theme: state.preferences.theme, custom_theme: state.preferences.custom_theme };
      Object.assign(state.preferences, body);
    }
    return json(state.preferences);
  }
  if (resource === "projects") {
    if (!id && method === "POST") {
      const p = { ...project(uid("project"), body.name || body.path?.split("/").pop() || "New project", "Maintainer"), ...body };
      state.projects.push(p); return json(p);
    }
    const p = state.projects.find(x => x.id === id);
    if (!p) return missing();
    if (!action && method === "PATCH") { Object.assign(p, body); return json(p); }
    const files: Record<string,string> = id === "juniper" ? source : id === "field-notes" ? fieldNotes : {};
    if (action === "cues") {
      const cue = projectCues.find(c=>c.project_id===id && c.id===item);
      if (!item && method==="GET") return json(projectCues.filter(c=>c.project_id===id));
      if (!item && method==="POST") {
        const saved={id:uid("cue"),project_id:id,name:body.name,instruction:body.instruction,sources:body.sources||[]};
        projectCues.push(saved); return json(saved,201);
      }
      if (!cue) return missing();
      if (method==="GET" && operation==="draft") return json({text:[cue.instruction,...cue.sources.map(path=>path+"\n"+(files[path]||"Source unavailable."))].join("\n\n")});
      if (method==="PUT" && !operation) {Object.assign(cue,body);return json(cue);}
      if (method==="DELETE" && !operation) {projectCues=projectCues.filter(c=>c!==cue);return json({removed:true});}
      if (method==="POST" && operation==="schedules") {
        const watch={id:uid("watch"),project_id:id,name:cue.name,path:"",kind:"schedule",enabled:true,interval_seconds:0,cron:body.cron,
          last_status:"Waiting for first run",last_checked_at:null,next_check_at:null};
        state.watches.push(watch);return json(watch,201);
      }
      return missing();
    }
    if (action==="calendar") {
      if (item==="reminders" && method==="GET") return json(meetingReminders.filter(r=>r.project_id===id));
      return json({detail:"The playground shows a sample reminder. Import a calendar in your local workspace."},422);
    }
    const target = query.get("path") || "";
    if (action === "files") {
      const prefix = target ? target + "/" : "";
      const children = new Map<string,object>();
      for (const key of Object.keys(files).filter(k => k.startsWith(prefix))) {
        const name = key.slice(prefix.length).split("/")[0], child = prefix + name;
        children.set(name, { name, path: child, kind: key === child ? "file" : "directory",
          size: key === child ? new TextEncoder().encode(files[key]).length : null });
      }
      return json({ path: target, entries: [...children.values()], truncated: false });
    }
    if (action === "file") return Object.hasOwn(files,target)
      ? json({ path: target, content: files[target], size: new TextEncoder().encode(files[target]).length, binary: false, truncated: false }) : missing();
    if (action === "diff" || action === "changes") {
      const base = "refs/remotes/origin/main";
      const head = "14b2a89bcb141ec5c98c8ec95c12c98157082707";
      const mergeBase = "ed72acfbaaa6aa28ff066f73ba62fa9d8367a4ab";
      const comparison = {base: "origin/main", base_ref: base, head: "feature/retry-budget", from_oid: mergeBase, to_oid: head};
      const branch = query.get("base");
      if (branch && (branch !== base || id !== "juniper")) return missing();
      const working = {path: "src/transport.ts", status: "M", added: 1, deleted: 1};
      const staged = {path: "README.md", status: "M", added: 1, deleted: 0};
      const untracked = {path: "tests/transport.test.ts", status: "?", added: 5, deleted: 0};
      if (action === "changes") {
        if (branch) return json({is_git:true, entries:[working], groups:{committed:[working]}, comparison, truncated:false});
        const hasFiles = id === "juniper";
        return json({is_git:true, entries:hasFiles ? [working, staged, {...untracked, status:"??"}] : [],
          groups: {staged: hasFiles ? [staged] : [], unstaged: hasFiles ? [working] : [], untracked: hasFiles ? [untracked] : []},
          branches: {head: hasFiles ? "feature/retry-budget" : "main", refs: hasFiles ? [{id:base, name:"origin/main"}] : [], truncated:false}, truncated:false});
      }
      const scope = query.get("scope");
      if (target === working.path && (!scope || scope === "unstaged" || (scope === "committed" && branch))) {
        const patch = branch ? diffText.replace("= 2;", "= 1;").replace("= 3;", "= 2;") : diffText;
        return json({...working, content:patch, truncated:false, ...(branch ? {comparison} : {})});
      }
      if (target === staged.path && (!scope || scope === "staged"))
        return json({...staged, content:"--- a/README.md\n+++ b/README.md\n@@ -4,0 +5 @@\n+See src/transport.ts for retry policy.\n", truncated:false});
      if (target === untracked.path && (!scope || scope === "untracked")) {
        const content = source["tests/transport.test.ts"];
        return json({...untracked, content: scope ? "--- /dev/null\n+++ b/" + target + "\n@@ -0,0 +1,5 @@\n" + content.trimEnd().split("\n").map(line => "+"+line+"\n").join("") : content,
          untracked:true, truncated:false});
      }
      return missing();
    }
    return json(p);
  }
  if (resource === "chats") {
    if (action==="reminders" && item && method==="DELETE") {
      meetingReminders=meetingReminders.filter(r=>r.id!==item || r.chat_id!==id);
      return json({removed:true});
    }

    if (!id && method === "POST") {
      const created = { ...chat(uid("chat"), body.title || "New chat", body.project_id || null, 0), ...body };
      state.chats.unshift(created); conversations[created.id] = []; return json(created);
    }
    const c = state.chats.find(x => x.id === id);
    if (!c) return missing();
    if (!action && method === "PATCH") Object.assign(c, body);
    if (action === "attachments") {
      if (method === "POST") {
        const image=body.bytes;
        if (!(image instanceof Blob) || !["image/png","image/jpeg","image/webp"].includes(image.type) || !image.size || image.size>3*1024*1024)
          return json({detail:"Choose a PNG, JPEG or WebP up to 3 MB for this sample."},422);
        const digest=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",await image.arrayBuffer())),
          byte=>byte.toString(16).padStart(2,"0")).join("");
        reviewedImages.set(id+"/"+digest,image);
        return json({digest,marker:"[Chaathans image: chat-"+id+"/"+digest+"]"});
      }
      const key=id+"/"+item, image=reviewedImages.get(key);
      if(!image) return missing();
      if(method==="DELETE"){reviewedImages.delete(key);return new Response(null,{status:204});}
      return new Response(image,{headers:{"Content-Type":image.type,"Cache-Control":"no-store"}});
    }
    if (action === "files") {
      if(method==="POST" && body.bytes instanceof Blob) {
        const name=query.get("name") || "file.txt", key=uid("file");
        const kind=/\.pdf$/i.test(name)?"pdf":/\.(png|jpe?g|webp)$/i.test(name)?"image":"text";
        const descriptor:ChatFile={id:key,name,kind,mime:kind==="text"?"text/plain":kind==="pdf"?"application/pdf":"image/"+(name.split(".").pop()||"png"),size:body.bytes.size};
        files[key]={chat:id,descriptor,bytes:body.bytes};return json(descriptor,201);
      }
      if(!files[item] || files[item].chat!==id)return missing();
      if(method==="DELETE"){delete files[item];return json({});}
      return new Response(files[item].bytes,{headers:{"Content-Disposition":"attachment","Content-Type":files[item].descriptor.mime}});
    }
    if (action === "messages" && method === "POST") {
      const text = String(body.content || "").trim();
      if (!text && !body.attachment_ids?.length) return json({ detail: "Enter a message." }, 422);
      const running = state.runs.find(r => r.chat_id === id && ["running","waiting"].includes(r.status));
      if (body.mode === "steer" && !running) return json({ detail: "This run has ended." }, 409);
      if (c.title === "New chat") c.title = text.slice(0,72);
      c.updated_at = now();
      const row: Message = { id: uid("message"), role: "user", content: text, created_at: now(), attachments: (body.attachment_ids||[]).map((key:string)=>files[key]?.descriptor).filter(Boolean) };
      (conversations[id] ||= []).push(row);
      if (body.mode === "steer" && running) {
        const records = events[running.id] ||= [];
        records.push({ seq: records.length + 1, type: "steer", text });
        conversations[id].push({ ...row, id: uid("message"), role: "system", content: "Steering message delivered to the playground run." });
        return json({ run: running, message: row });
      }
      const queued = body.mode === "queue" && !!running;
      const next = run(uid("run"), id, text.slice(0, 72), { project_id: c.project_id, provider: body.provider || "codex", status: queued ? "queued" : "completed" });
      row.run_id=next.id;
      state.runs.unshift(next);
      conversations[id].push({ ...row, attachments:undefined, id: uid("message"), role: queued ? "system" : "assistant", run_id: next.id,
        content: queued ? "Follow-up queued after the current run." : "Your message was received in this playground conversation." });
      return json({ run: next, message: row });
    }
    return json(fixtureChat(id));
  }
  if(resource==="runs" && action==="queue"){
    const r=state.runs.find(r=>r.id===id);
    if(!r || r.status!=="queued")return json({detail:"This follow-up is no longer in the queue."},409);
    const message=conversations[r.chat_id]?.find(m=>m.role==="user" && m.run_id===r.id);
    if(method==="PATCH" && message){if(message.content!==body.previous)return json({detail:"This message changed."},409); message.content=body.content;r.title=body.content.trim()||message.attachments?.[0]?.name||r.title;}
    if(method==="DELETE"){r.status="cancelled";r.summary="You removed this queued follow-up.";}
    return json(r);
  }
  if (resource === "runs" && id === "verified" && action === "screenshots" && path.endsWith("/" + retryScreenshotId))
    return fetch(retryScreenshot);
  if (resource === "runs") {
    const r = state.runs.find(x => x.id === id); if (!r) return missing();
    if (action === "events") return json((events[id] || []).filter(e => Number(e.seq) > Number(query.get("after") || 0)));
    if (action === "answer") {
      if (!r.question || r.question.id !== body.question_id) return json({ detail: "This question was already answered." }, 409);
      const target = body.values?.target;
      if (!["stable", "release-candidate"].includes(target)) return json({detail:"Choose a target release."}, 422);
      r.status = "completed"; r.question = null;
      const note = "Compatibility target recorded: " + (target === "stable" ? "Current stable." : "Next release candidate.");
      r.summary = note; conversations[r.chat_id].push({ id: uid("answer"), run_id: id, role: "assistant", content: note, created_at: now() });
    }
    if (action === "cancel") {
      r.status = "cancelled";
      const next = state.runs.find(x => x.chat_id === r.chat_id && x.status === "queued");
      if (next) next.status = "running";
    }
    if (action === "retry") r.status = "queued";
    if (action === "replay") return json({ outcome: "6 passed" });
    if (action === "review") {
      const review = run(uid("review"), r.chat_id, "Review " + r.title, { project_id: r.project_id, origin: "review", review_of: id, reviewer_name: body.profile, provider: body.provider || "claude", status: "queued" });
      state.runs.unshift(review); return json(review);
    }
    return json(r);
  }
  if (resource === "approvals" && method === "POST" && ["approve","reject"].includes(action)) {
    const status = action === "approve" ? "approved" : "rejected";
    const item = state.approvals.find(a => a.id === id);
    if (item) item.status = status;
    return json(item || { id, status });
  }
  if (resource === "companions") {
    if (id === "devices") {
      const device = devices.find(d => d.id === action); if (!device) return missing();
      if (method === "DELETE") devices = devices.filter(d => d.id !== action);
      if ("projects" in body) device.projects = body.projects;
      for (const grant of ["approve","steer"] as const) if (grant in body) device.grants[grant] = !!body[grant];
      return json(device);
    }
    if (id === "pairings") {
      if (method === "POST") pairing = { id: uid("pair"), status: "pending", code: "SAMPLE-7846", expires_at: now(-5), expires_in: 300, projects: body.projects ?? null, device: null };
      if (!pairing || (action && action !== pairing.id)) return missing();
      if (method === "DELETE") pairing.status = "cancelled";
      return json(pairing);
    }
    return json({ devices, pairing, pairing_seconds: 300 });
  }
  if (resource === "extensions") {
    if (id === "effective") return json({ components: state.extensions.filter(e => e.enabled && ["skill","mcp"].includes(e.kind) && (!e.project_id || e.project_id === query.get("project_id")))
      .map(e => ({ name: e.name, kind: e.kind, scope: e.project_id ? "Project" : "Global", delivery: query.get("mode") === "chat" ? "Available to the interactive agent" : "Restricted by run permissions" })) });
    if (id === "discover") return json({ skills: [{ path: "/playground/skills/check-release/SKILL.md", name: "check-release" }] });
    if (id === "import") {
      const component = { kind: "skill", name: "check-release" };
      if (!body.preview) state.extensions.push({ ...component, id: uid("skill"), enabled: true, project_id: body.project_id });
      return json({ components: [component] });
    }
  }
  if (resource === "watches" || resource === "memories" || resource === "extensions") {
    const collection: Record<string,any>[] = state[resource];
    if (!id && method === "POST") {
      const record = { id: uid(resource), created_at: now(), enabled: true, last_checked_at: null, last_status: "Waiting for changes", ...body };
      collection.unshift(record); return json(record);
    }
    const ix = collection.findIndex(x => x.id === id); if (ix < 0) return missing();
    const item = collection[ix];
    if (resource === "watches" && method === "POST" && action === "chat") {
      const run = state.runs.find(r => r.id === item.last_run_id && r.project_id === item.project_id);
      let existing = state.chats.find(c => c.id === (item.watch_chat_id || run?.chat_id) && c.project_id === item.project_id && !c.archived);
      if (!existing) {
        existing = chat(uid("watch-chat"), item.name, item.project_id, 0, "watch");
        state.chats.unshift(existing);
      }
      item.watch_chat_id = existing.id;
      return json({chat:existing,run_id:run?.chat_id === existing.id ? run.id : null});
    }
    if (action === "check") { item.last_checked_at = now(); item.last_status = "No changes"; return json({ status: "no_changes" }); }
    if (action === "test") item.tested_tools = ["search_docs", "get_page"];
    if (resource === "memories" && method === "PATCH") item.revision = (item.revision ?? 1) + 1;
    if (method === "PATCH") Object.assign(item, body);
    if (method === "DELETE") collection.splice(ix,1);
    return json(item);
  }
  return missing();
}

/** The update controls use Electron IPC in production. Keep that interface local to this story. */
export function desktopFixture(): DesktopBridge {
  let current: UpdateState = { version: "0.1.0", availableVersion: "0.1.1", status: "available", automatic: false,
    message: "Version 0.1.1 is available.", notes: "Improved transport diagnostics and keyboard navigation.", lastChecked: now(6), progress: null };
  const update = (values: Partial<UpdateState>) => ({ ...current, ...Object.assign(current, values) });
  return {
    platform: "playground", pickFolder: async () => null, openInEditor: async () => undefined,
    getUpdateState: async () => ({ ...current }),
    checkForUpdates: async () => update({ status: "available", lastChecked: now(), message: "Version 0.1.1 is available." }),
    downloadUpdate: async () => update({ status: "ready", progress: 100, message: "The sample update is ready." }),
    installUpdate: async whenIdle => update(whenIdle ? { status: "waiting", message: "Waiting for running tasks to finish." } :
      { status: "current", version: "0.1.1", availableVersion: null, message: "The playground installation is up to date." }),
    setAutomaticUpdates: async enabled => update({ automatic: enabled }),
    cancelPendingUpdate: async () => update({ status: "ready", message: "The sample update is ready." }),
  };
}
