// Agents can propose workspace changes and use notebooks the owner already approved.
const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const { createRequire } = require("node:module");
const [dependencyRoot, inbox] = process.argv.slice(2);
const dep = createRequire(path.join(dependencyRoot, "package.json"));
const { Server } = dep("@modelcontextprotocol/sdk/server/index.js");
const { StdioServerTransport } = dep(
  "@modelcontextprotocol/sdk/server/stdio.js",
);
const { ListToolsRequestSchema, CallToolRequestSchema } = dep(
  "@modelcontextprotocol/sdk/types.js",
);
function prToolAllowed(name) {
  if (name !== "run_pr_tests" && name !== "read_pr_file") return true;
  return fs.existsSync(path.join(inbox, "pr-tests-capable"))
    || (name === "read_pr_file" && fs.existsSync(path.join(inbox, "pr-files-capable")));
}
async function listTools() {
  const { Client } = dep("@modelcontextprotocol/sdk/client/index.js");
  const cfg = JSON.parse(fs.readFileSync(0, "utf8"));
  function hostValue(name) {
    if (!process.env[name])
      throw Error("A configured host variable is missing.");
    return process.env[name];
  }
  const headers = cfg.bearer_env
    ? { Authorization: "Bearer " + hostValue(cfg.bearer_env) }
    : {};
  const requestInit = { headers, redirect: "error" };
  let transport;
  if (cfg.type === "http") {
    const { StreamableHTTPClientTransport } = dep(
      "@modelcontextprotocol/sdk/client/streamableHttp.js",
    );
    transport = new StreamableHTTPClientTransport(new URL(cfg.url), {
      requestInit,
    });
  } else if (cfg.type === "sse") {
    const { SSEClientTransport } = dep(
      "@modelcontextprotocol/sdk/client/sse.js",
    );
    transport = new SSEClientTransport(new URL(cfg.url), {
      requestInit,
      eventSourceInit: {
        fetch: (url, init) =>
          fetch(url, {
            ...init,
            redirect: "error",
            headers: { ...init.headers, ...headers },
          }),
      },
    });
  } else {
    const { StdioClientTransport } = dep(
      "@modelcontextprotocol/sdk/client/stdio.js",
    );
    const env = Object.fromEntries(
      Object.entries(cfg.env_refs || {}).map(([key, name]) => [
        key,
        hostValue(name),
      ]),
    );
    transport = new StdioClientTransport({
      command: cfg.command,
      args: cfg.args,
      env,
      stderr: "ignore",
    });
  }
  const client = new Client({ name: "chaathans-settings", version: "1.0.0" });
  try {
    const timeoutSeconds = Number(process.argv[4]) || 18;
    await client.connect(transport, {timeout:timeoutSeconds * 1000});
    const names = [];
    const seen = new Set();
    let cursor;
    do {
      const page = await client.listTools({ cursor });
      names.push(...page.tools.map((tool) => tool.name));
      cursor = page.nextCursor;
      if (cursor && seen.has(cursor))
        throw Error("The server repeated its tools cursor");
      seen.add(cursor);
    } while (cursor && names.length < 250 && seen.size < 40);
    if (cfg.verify_serpapi) {
      if (cfg.url !== "https://mcp.serpapi.com/mcp" || !names.includes("search")) throw Error("Search unavailable");
      const response = await client.callTool({name:"search", arguments:{params:{engine:"google_light", q:"SerpApi", num:1}, mode:"compact"}});
      if (response.isError || !response.content?.length) throw Error("Search failed");
      const result = JSON.parse(response.structuredContent?.result ?? response.content.find(c => c.type === "text").text);
      if (result.error || typeof result !== "object") throw Error("Search unavailable");
    }
    process.stdout.write(JSON.stringify(names.slice(0, 250)));
  } finally {
    await client.close();
  }
}
if (inbox === "--list-tools") {
  listTools().catch(() => {
    process.exitCode = 1;
  });
} else {
  const str = { type: "string" },
    scope = { type: "string", enum: ["global", "project"] };
  const maxExperimentSeconds = 15 * 60;
  const peerQuestion = {
    profile: {type:"string",description:"Saved reviewer profile. Omit when using provider and model."},
    provider: {type:"string",description:"Connector ID from list_peer_models."},
    model: {type:"string",description:"Exact model ID from that connector's review catalog."},
    question: str,
    paths: { type: "array", maxItems: 8, items: str },
  };
  const tools = [
    ["read_review_file", "Read the frozen writer snapshot. Omit path to list files. Lines start at 1. Follow next for the next page.",
      {path:str, line:{type:"integer",minimum:1}, column:{type:"integer",minimum:0}, offset:{type:"integer",minimum:0}}, []],
    ["read_pr_file", "Read a file at the pinned GitHub commit, including files missing from the initial workspace. Follow next to read more.",
      {path:str, offset:{type:"integer",minimum:0}}, ["path"]],
    ["run_pr_tests", "Run a project check against the verified PR revision. Pass argv with the command and its literal arguments, or runner=configured for the owner's saved check. The Linux workspace can fetch public dependencies and keeps them between commands in this run. Native checks run offline. Report which tests exercised the change.",
      {argv:{type:"array",minItems:1,items:{type:"string"}}, runner:{enum:["configured"]}}, []],
    ["set_chat_title", "Set a short sidebar title that summarizes the user's task in this conversation. Use plain text.",
      {title:{type:"string",minLength:1,maxLength:72}}, ["title"]],
    ["show_visual", "Optionally attach one compact explanatory diagram, chart or interactive demo below your final answer. Use only when it adds understanding. For an interactive concept, let the user change a parameter or step through it. No files or permanent tools. State the takeaway in your answer without pasting the HTML.",
      {title:{type:"string",minLength:1,maxLength:80,description:"Short plain title. The host provides the title and reset control."},
       html:{type:"string",minLength:1,maxLength:12000,description:"Self-contained HTML fragment, up to 12 KB. Inline style, SVG and vanilla script work. Fit a narrow chat, ideally under 420px tall. Use responsive widths, accessible labels and the provided CSS variables --text, --muted, --accent, --border, --surface. No viewport heights, external assets, network, links, sensitive data, free-text fields or workspace actions."}},
      ["title","html"]],
    ["inspect_checkout", "Read the current project checkout through the Chaathans Git inspector. Use head for its branch and commit, status for staged, unstaged and untracked paths, or diff for one project file. This reads local state and makes no changes.",
      {action:{enum:["head","status","diff"]},path:{type:"string",maxLength:1000},scope:{enum:["all","staged","unstaged","untracked"]}}, ["action"]],
    ["workspace_terminal", "Run a command in the sidebar of this desktop chat. Use the named directory and Git actions, or run_command with the program and each argument in argv. The owner reviews custom commands once. For save_credential pass only a key_name, such as SDK_TEST_KEY. The user enters the value privately and receives a vault reference. Terminal output stays in the sidebar. Set report_failure:true on a custom command to ask the owner to share a recognized failure category. If the user types in the terminal, only its exit status is returned. Use wait_ms:0 to get a request_id immediately. Poll wait with that ID for status or exit code. Running means the process started. For a development server, inspect its loopback URL with workspace_browser. Use stop with the same ID to terminate your running custom command, then wait for its exit. Only for an explicit keep-running request, pass keep_alive with a name and the requested deadline (until, with time zone). Restart throughout the requested period by default. Only set max_restarts to a number if the user specifies a retry count; null also means retry until the deadline or Stop. Omit until for an open-ended request. The approved preview lives beyond this turn. Use list_previews for status and the reported loopback origin (if printed); inspect it with workspace_browser. Use stop_preview in this chat to end recovery.",
      {action:{enum:["pwd","list_files","git_status","git_branch","git_diff_stat","save_credential","run_command","wait","stop","list_previews","stop_preview"]},keep_alive:{type:"object",additionalProperties:false,required:["name"],properties:{name:{type:"string"},until:{type:"string",format:"date-time"},max_restarts:{type:["integer","null"],minimum:0}}},preview_id:{type:"string"},report_failure:{type:"boolean"},request_id:{type:"string",pattern:"^[a-f0-9]{32}$"},wait_ms:{type:"integer",minimum:0,maximum:20000},argv:{type:"array",minItems:1,maxItems:64,items:{type:"string",maxLength:2048}},key_name:{type:"string",pattern:"^[A-Za-z][A-Za-z0-9_.-]{0,63}$"}}, ["action"]],
    ["workspace_browser", "Open a website or a local preview in the Chaathans browser. Inspect returns headings and named controls. On a local preview it also returns interaction targets, HTTP failures, and error_traces for uncaught JavaScript errors. Frames give 1-based line and column in the original source when mapped, or in the generated script when mapped is false. To interact, inspect the open local page, then click or fill one target by its exact role and name on that page. Use fill for nonsecret text only. A performed action was delivered. Inspect for the expected result before repeating a click. For explicit local project sign-in use sign_in. The desktop handles credentials privately.",
      {action:{enum:["open","inspect","sign_in","click","fill"]},url:{type:"string",maxLength:4096},
       wait_for_server:{type:"boolean",description:"For local open only. Wait up to eight seconds for the development server to accept connections before loading the page."},
       wait_for:{type:"string",minLength:1,maxLength:100,description:"For inspect only. Exact accessible name of a known heading or control."},
       wait_for_heading_prefix:{type:"string",minLength:1,maxLength:100,description:"For inspect only. If a heading ends with a generated ID, count or total, wait up to eight seconds for this prefix and read the actual heading from the result. Choose this or wait_for."},
       role:{enum:["button","checkbox","radio","switch","tab","textbox","searchbox","spinbutton"]},
       name:{type:"string",minLength:1,maxLength:100,description:"Exact accessible name from inspect."},
       text:{type:"string",maxLength:2000,description:"For fill only. Nonsecret text for a textbox or searchbox, or a finite number as a string for a spinbutton. An empty string clears the field."}}, ["action","url"]],
    ["task_workspace", "Work in this chat’s durable task folder. info lists its path, capabilities, managed project and live connections. With owner confirmation, create_project makes a project under ~/Chaathans Projects (project_name, optional folders and move_chat boolean). Action move_chat moves the chat to an open project by name. If info returns managed_project, use save_folders to add new folders from the task workspace, including on scheduled runs. Existing folders cannot be replaced. command reads, edits and tests local files offline. checkout creates an independent public GitHub clone at a full commit SHA. verify runs a fresh Linux guest with public package registries, optional pinned source in checkout/, and named input files copied at their original relative paths beside it. Apply your candidate in the guest before testing. The guest includes uv, Python, Node, npm and Git. For a live check choose a listed connection and route the tested client to CHAATHANS_CONNECTION_URL with the configured path and a dummy credential. Set capture_output:true for a screenshot of actual CLI or API output. For interactive pages set browser:true and use Node: const browser = await require(process.env.CHAATHANS_BROWSER)(); this returns a Playwright Chromium browser in the same Linux guest as the app. Save actual page screenshots under /work and supply their relative paths in images. attach records an existing local image. Keep source, draft PR text, and reproduction files together in the durable workspace.",
      {action:{enum:["info","command","checkout","verify","attach","create_project","move_chat","save_folders"]},
       project_name:{type:"string",description:"Project name only, without a path."},move_chat:{type:"boolean",description:"Move the current chat when creating the new project."},
       folders:{type:"array",maxItems:50,items:{type:"object",additionalProperties:false,required:["name"],properties:{name:{type:"string"},source:{type:"string",description:"Existing subdirectory of the task workspace. Omit to create an empty folder."}}}},
       capture_output:{type:"boolean"},browser:{type:"boolean",description:"Provide a real Chromium browser for this verification."},cwd:{type:"string",description:"For command, isolate this existing task subdirectory."},command:{type:"string",maxLength:12000},timeout_seconds:{type:"integer",minimum:1,maximum:maxExperimentSeconds},repository:{type:"string"},revision:{type:"string"},path:{type:"string"},connection:{type:"string"},inputs:{type:"array",maxItems:80,items:{type:"string"}},images:{type:"array",maxItems:4,items:{type:"string"}}}, ["action"]],
    ["run_experiment_command", "Run a shell command in this experiment’s offline disposable project. Read, edit, rename or delete files, run tests and benchmarks, and iterate on the output. The working directory persists between calls. Inspect exit_code, timed_out and truncated in the result.",
      {command:{type:"string",minLength:1,maxLength:12000}, timeout_seconds:{type:"integer",minimum:1,maximum:maxExperimentSeconds,default:60},
       compare:{type:"object",additionalProperties:false,required:["inputs","changes"],
         description:"After editing, run this same command on two fresh source snapshots. Pin the named test scripts, configuration and fixtures from the current snapshot on both sides. Only the named implementation files may differ. List all changes. Returns baseline and candidate command results.",
         properties:{inputs:{type:"array",minItems:1,uniqueItems:true,items:{type:"string"}},
                     changes:{type:"array",minItems:1,uniqueItems:true,items:{type:"string"}}}}}, ["command"]],
    ["read_github_feedback", "Read the captured feedback for this PR review. Follow next to read the remaining comments.",
      {index: {type: "integer", minimum: 0}, offset: {type: "integer", minimum: 0}}, []],
    ["describe_interface", "Look up Chaathans customization surfaces and extensions. For sidebar layout, ordering, list sizes or appearance, use surface settings for valid preference keys and current values. Use surface style for the action color and CSS selector guide. Pass a name for an extension or surface actions for the catalog of controls that open project tools. For sidebar cleanup, use surface project_sidebar to list projects, folders, repositories and visibility. Follow next_offset with offset and revision until null. Match informal names to these records. When a named repository has multiple checkouts, ask one question showing the matching folders before drafting, unless the user specified a folder or asked to keep all copies.", {name:str,surface:{enum:["project_sidebar","actions","style","settings"]},offset:{type:"integer",minimum:0},revision:str}, []],
    ["notebook_pages", "Read and edit an enabled Chaathans notebook. Start with operation notebooks for visible extension IDs, then list for page IDs. For list or get, continue with next_offset when returned. Read the full Markdown before replacing it with update, and pass the revision you read. Use append to add text. Set parent_id:null to move a page to the root. In a scheduled run only its chosen page is visible; append stages Markdown for delivery once on successful completion. The host saves the final report itself if no entry is staged.", {
      operation:{enum:["notebooks","list","get","create","update","append"]}, extension_id:str, page_id:str,
      title:str, markdown:str, parent_id:{type:["string","null"]}, revision:{type:"integer",minimum:1}, offset:{type:"integer",minimum:0},
    }, ["operation"]],
    ["customize_interface", "Propose a UI change for owner approval. For project_sidebar use global scope and config {visible_project_ids:[exact IDs to show],revision:inventory revision} from describe_interface. To show every project, use {show_all:true,revision:inventory revision}. Other projects are hidden in the sidebar. They keep their files, chats and watches. For button colors, choose kind style with config.button_accent (six-digit hex); it styles action buttons and keeps navigation and icon controls quiet. Add optional config.css for other theme details using describe_interface(surface=style). For settings, read describe_interface with surface settings, then use the listed keys in config. For a view, supply config. For project-tool buttons in views or notebooks, read describe_interface(surface=actions) and declare config.actions. To enable, disable or restore a style or view, supply its name, kind, scope and operation.", {
      kind:{enum:["settings","style","view","project_sidebar"]}, name:str, scope, description:str, config:{type:"object",additionalProperties:true},
      operation:{type:"string",enum:["configure","enable","disable","restore"]},
    }, ["kind","name"]],
    [
      "search_project_chats",
      "Search this project's other chats for past decisions. Set include_current_chat to true to also find independent reviews or peer answers that arrived in this chat after an earlier turn. For full messages in this chat or an explicitly attached chat, supply chat_id and follow next using cursor and offset.",
      { query: { type: "string", minLength: 2, maxLength: 160 }, include_current_chat: { type: "boolean" }, chat_id: str, cursor: {type:"integer",minimum:0}, offset: {type:"integer",minimum:0} },
      [],
    ],
    [
      "draft_git_action",
      "Prepare an exact local Git stage, commit, or ordinary push for human review. It performs no Git write. Commit messages should include applicable co-author trailers.",
      {
        action: { enum: ["stage", "commit", "push"] },
        paths: { type: "array", items: str },
        message: str,
        branch: str,
      },
      ["action"],
    ],
    [
      "propose_watch",
      "Propose a recurring instruction, such as a weekly competitor research report. Use kind schedule, a five-field cron expression, an IANA timezone and a self-contained prompt naming the subjects and desired output. In a one-off chat, reports return to this conversation. Projects also support file and GitHub watches. The owner approves the proposal before it runs.",
      {
        name: str,
        kind: {
          enum: ["local", "github_release", "github_notifications", "schedule"],
        },
        repository: str,
        source_path: {type:"string", description:"For a project experiment’s release follow-up, the project document linking to this upstream."},
        evidence_check: {type:"string", description:"For an experiment, the exact recorded baseline check title or suite that motivates the watch."},
        research_focus: {type:"string", description:"The check to perform on future releases."},
        asset_name: {type:"string", description:"Optional JSON schema asset name."},
        organization: str,
        inbox_mode: { enum: ["mentions", "maintainer", "contributor"] },
        backfill_days: { type: "integer", minimum: 0, maximum: 7 },
        path: str,
        sample_path: str,
        cron: str,
        timezone: str,
        prompt: str,
        web_research: {type:"boolean", description:"For schedules, enable public web search for research or disable it for local-only work."},
        notebook_target: {type:"object", properties:{extension_id:str,page_id:str},required:["extension_id","page_id"],additionalProperties:false},
        interval_seconds: { type: "integer", minimum: 5 },
      },
      ["name", "kind"],
    ],
    [
      "list_peer_models",
      "List connected reviewers and saved profiles. Pass a connector ID to discover its exact available review models. When the owner names a connector, use only that connector. Ask before substituting a different model or connector.",
      {provider: str}, [],
    ],
    [
      "ask_peer",
      "Start a read-only review using a saved profile or a specific connector and model from list_peer_models. Include the relevant project paths. Use read_peer with the returned run_id to collect its answer.",
      peerQuestion,
      ["question"],
    ],
    [
      "ask_peers",
      "Queue independent reviews against the available workers. For each choose either a saved profile or a connector and exact model ID from list_peer_models. Include the draft or relevant project paths. Results follow request order. Use read_peer with a returned run_id to collect that answer.",
      { requests: {type: "array", minItems: 1, items: {type: "object", properties: peerQuestion, required: ["question"], additionalProperties: false}} },
      ["requests"],
    ],
    [
      "read_peer",
      "Read the current status and saved answer of a helper by run_id. It can belong to this turn or an earlier checkpoint of this same goal. To request a fresh review, use ask_peer in the new checkpoint.",
      { run_id: str },
      ["run_id"],
    ],
    [
      "request_independent_review",
      "Request independent review after this turn. Give a reason to run all configured automatic reviewers. Add a profile only when the owner requests a particular reviewer.",
      { profile: str, reason: str },
      [],
    ],
    [
      "propose_view",
      "Design a sidebar view of local runs. Use project scope for this project only, global for the whole workspace. Choose the columns or card details and an optional exact run status.",
      {
        name: str,
        description: str,
        scope,
        layout: { enum: ["board", "table", "list"] },
        fields: {
          type: "array",
          items: {
            enum: [
              "title",
              "status",
              "project",
              "provider",
              "origin",
              "updated_at",
            ],
          },
        },
        status: str,
      },
      ["name", "layout"],
    ],
    [
      "propose_theme",
      "Preview a named appearance palette for the whole Chaathans workspace. Project and chat themes are unavailable.",
      {
        name: str,
        mode: { enum: ["dark", "light"] },
        background: str,
        accent: str,
      },
      ["name", "mode", "background", "accent"],
    ],
    [
      "propose_ide_shortcut",
      "Propose adding or removing the Open in IDE action from the project toolbar.",
      { enabled: { type: "boolean" }, editor: {enum: ["code", "cursor", "zed", "pycharm"]} },
      ["enabled"],
    ],
    [
      "propose_project_automation",
      "Ask the owner to change this project's local experiments or GitHub role. Submit only settings the owner asked to change. Contributor follows feedback on the owner's pull requests. Maintainer also covers incoming issues and pull requests. Local experiments are independent of this role. Workspace Off pauses automatic work.",
      {
        local_experiments: { enum: ["on", "off", "inherit"] },
        role: { enum: ["Contributor", "Maintainer"] },
      },
      [],
    ],
    [
      "propose_memory_suggestions",
      "Ask the owner to turn suggestions of standing rules on or off across the workspace. Explicit 'remember' requests and existing rules are retained.",
      { enabled: {type: "boolean"} },
      ["enabled"],
    ],
    [
      "propose_rule",
      "Learn standing guidance in the owner's language through a save or a scoped revision. In automatic mode pass feedback_basis with the current owner_message_ref. Uncertain changes can go to review. Use chat scope for the owner's standing instructions within this conversation, even when it has no project. Skip directions for a single reply or task and quoted third-party comments. Choose where it applies separately from when it applies. Preserve exceptions, named skills and comparisons requested. A personal preference may be workspace-wide and conditional. Use a condition when the agent must exercise judgment. All workflows listed must match. Keywords are alternative literal task phrases: include natural aliases only when task wording reliably identifies the context. Omit keywords for preferences that guide what work to choose. For changing or retiring existing guidance, first use operation lookup and the relevant scope to find its exact memory_id and expected_revision. Follow next_offset with offset until found. Ask the owner if multiple entries fit. A revision replaces only the supplied fields. For forget, supply only the operation, scope, memory_id and expected_revision.",
      { operation: {enum:["save","lookup","revise","forget"]}, offset: {type:"integer",minimum:0}, scope: {enum:["global","project","chat"]},
        content: str, kind: {enum:["rule","preference","note"]}, condition: str,
        owner_message_ref: {type:"string",description:"For an ordinary standing instruction or correction, pass the current owner message reference on save or revise, together with feedback_basis. Report the returned status. Skip one-time requests and quoted or uncertain preferences."},
        feedback_basis: {enum:["personal_preference","project_practice","conversation_convention"],description:"Identify why this owner's own words express a reusable preference. Personal style or general workflow applies globally; a practice of the current codebase applies to the project; a convention for the ongoing thread applies to this chat. Interpret meaning in the owner's language; the scope or the word remember need not be explicit."},
        owner_excerpt: {type:"string",description:"Usually omit: the host reads the owner message directly. If it includes unrelated tasks in separate paragraphs, quote the complete preference paragraph verbatim, including its exceptions. Never extract a phrase from a quote or an example."},
        workflows: {type:"array", description:"Include the workflow the owner is giving guidance to. All listed workflows must match. proactive covers unattended work and work selection. pull_request covers the initial assessment. independent_review is only for instructions addressed to the second reviewer. A requirement to request a second review belongs to the original worker. interactive means a user-directed turn.",
          items:{enum:["proactive","experiment","pull_request","scheduled","independent_review","interactive"]}},
        keywords: {type:"array", description:"Optional alternatives for task wording. For an identifiable genre, use common aliases an owner might actually request. Leave empty for guidance that must be available before a topic is chosen.", items:str},
        skills: {type:"array", description:"Name each skill the owner requests for matching tasks; use its native name.", items:str},
        prepare_pr_fixes: {type:"boolean", description:"Set true when the owner requests that proactive PR assessments fix confirmed problems locally. Include the pull_request workflow. The draft uses a private copy; publishing requires its own approval."},
        memory_id: str, expected_revision: {type:"integer",minimum:1} },
      ["scope"],
    ],
    [
      "draft_github_reply",
      "Prepare a GitHub comment or PR review for human approval. Never posts directly. For a PR review include the full tested commit SHA.",
      {
        repository: str,
        number: { type: "integer", minimum: 1 },
        body: str,
        action: { enum: ["comment", "review"] },
        revision: str,
      },
      ["repository", "number", "body", "action"],
    ],
  ].map(([name, description, properties, required]) => ({
    name,
    description,
    inputSchema: {
      type: "object",
      properties,
      required,
      additionalProperties: false,
    },
  }));
  const server = new Server(
    { name: "chaathans-workspace", version: "1.0.0" },
    { capabilities: { tools: {} } },
  );
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: tools.filter(
      (tool) => (!["list_peer_models", "ask_peer", "ask_peers", "read_peer"].includes(tool.name) || fs.existsSync(path.join(inbox, "peer-capable")))
        && (tool.name !== "read_review_file" || fs.existsSync(path.join(inbox, "frozen-review-capable")))
        && (tool.name !== "set_chat_title" || fs.existsSync(path.join(inbox, "chat-title-capable"))
          || fs.existsSync(path.join(inbox, "chat-title-listed")))
        && (tool.name !== "show_visual" || fs.existsSync(path.join(inbox, "visual-capable")))
        && (tool.name !== "inspect_checkout" || fs.existsSync(path.join(inbox, "checkout-capable")))
        && (!["describe_interface","customize_interface"].includes(tool.name) || fs.existsSync(path.join(inbox, "peer-capable")))
        && (tool.name !== "propose_project_automation" || fs.existsSync(path.join(inbox, "project-automation-capable")))
        && (tool.name !== "task_workspace" || fs.existsSync(path.join(inbox, "task-capable")))
        && (tool.name !== "run_experiment_command" || fs.existsSync(path.join(inbox, "experiment-capable")))
        && prToolAllowed(tool.name)
        && (tool.name !== "workspace_terminal" || fs.existsSync(path.join(inbox, "terminal-capable")))
        && (tool.name !== "workspace_browser" || fs.existsSync(path.join(inbox, "browser-capable")))
        && (tool.name !== "notebook_pages" || fs.existsSync(path.join(inbox, "notebook-capable")))
        && (tool.name !== "read_github_feedback" || fs.existsSync(path.join(inbox, "github-feedback.packet")))
        && (tool.name !== "search_project_chats" || fs.existsSync(path.join(inbox, "chat-search-capable"))),
    ),
  }));
  server.setRequestHandler(CallToolRequestSchema, async ({ params }) => {
    if (!tools.some((t) => t.name === params.name))
      throw Error("Unknown workspace tool");
    if (params.name === "set_chat_title" && !fs.existsSync(path.join(inbox, "chat-title-capable")))
      throw Error("This chat is not waiting for a title.");
    if (params.name === "show_visual" && !fs.existsSync(path.join(inbox, "visual-capable")))
      throw Error("Visuals are unavailable in this turn.");
    if (params.name === "inspect_checkout" && !fs.existsSync(path.join(inbox, "checkout-capable")))
      throw Error("Open an interactive chat in the Git project you want to inspect.");
    if (params.name === "read_github_feedback") {
      const packet = path.join(inbox, "github-feedback.packet");
      if (!fs.existsSync(packet)) throw Error("This session has no captured GitHub feedback.");
      const rows = JSON.parse(fs.readFileSync(packet, "utf8"));
      let {index = 0, offset = 0} = params.arguments || {};
      if (!Number.isSafeInteger(index) || !Number.isSafeInteger(offset) || index < 0 || index >= rows.length ||
          offset < 0 || offset > rows[index].content.length) throw Error("Choose a valid feedback index and offset.");
      const items = [];
      let remaining = 12000;
      while (index < rows.length && remaining > 0 && items.length < 8) {
        const row = rows[index];
        const content = row.content.slice(offset, offset + remaining);
        items.push({index, offset, id: row.source_id, reviewer: row.reviewer, title: row.title, content,
          url: row.url, truncated: Boolean(row.truncated)});
        remaining -= content.length;
        offset += content.length;
        if (offset === row.content.length) { index++; offset = 0; }
      }
      const result = {items, count:rows.length, next:index < rows.length ? {index, offset} : null};
      return {content: [{type:"text", text:JSON.stringify(result)}]};
    }
    if (["describe_interface", "customize_interface"].includes(params.name) && !fs.existsSync(path.join(inbox, "peer-capable")))
      throw Error("Interface editing is available in an interactive chat.");
    if (params.name === "propose_project_automation" && !fs.existsSync(path.join(inbox, "project-automation-capable")))
      throw Error("Change project automation from an interactive project chat.");
    if (params.name === "notebook_pages" && !fs.existsSync(path.join(inbox, "notebook-capable")))
      throw Error("Notebook access is unavailable in this session.");
    const task = params.name === "task_workspace";
    if (task && !fs.existsSync(path.join(inbox, "task-capable"))) throw Error("No task workspace in this session.");
    const experiment = params.name === "run_experiment_command";
    const frozenRead = params.name === "read_review_file";
    if (frozenRead && !fs.existsSync(path.join(inbox, "frozen-review-capable")))
      throw Error("This session has no frozen review snapshot.");
    const prTests = ["read_pr_file","run_pr_tests"].includes(params.name);
    if (!prToolAllowed(params.name))
      throw Error("PR tests are available during an active maintainer review.");
    if (params.name === "workspace_terminal" && !fs.existsSync(path.join(inbox, "terminal-capable")))
      throw Error("Open the sidebar terminal from an active desktop owner chat.");
    if (params.name === "workspace_terminal" && params.arguments?.action === "save_credential") {
      const args = params.arguments;
      if (Object.keys(args).some(key => !["action", "key_name", "wait_ms"].includes(key))
          || (Object.hasOwn(args, "wait_ms") && (!Number.isInteger(args.wait_ms) || args.wait_ms < 0 || args.wait_ms > 20000))
          || typeof args.key_name !== "string" || !/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(args.key_name))
        throw Error("Supply only a credential name. The owner enters its value privately in the sidebar.");
    }
    if (params.name === "workspace_browser" && !fs.existsSync(path.join(inbox, "browser-capable")))
      throw Error("Open the browser from an active desktop chat.");
    if (experiment && !fs.existsSync(path.join(inbox, "experiment-capable")))
      throw Error("Commands require a disposable experiment workspace.");
    const interfaceProposal = params.name === "customize_interface" && ["settings", "project_sidebar"].includes(params.arguments?.kind);
    const liveProposal = params.name === "propose_rule" || (params.name === "propose_watch" && fs.existsSync(path.join(inbox, "peer-capable")));
    if (task || frozenRead || prTests || experiment || interfaceProposal || liveProposal || ["set_chat_title", "show_visual", "list_peer_models", "ask_peer", "ask_peers", "read_peer", "search_project_chats", "describe_interface", "notebook_pages", "workspace_browser", "workspace_terminal", "inspect_checkout"].includes(params.name)) {
      const search = params.name === "search_project_chats";
      if (search && !fs.existsSync(path.join(inbox, "chat-search-capable")))
        throw Error("Project chat search is unavailable in this session");
      if (!fs.existsSync(path.join(inbox, (prTests || frozenRead) ? "pr-tests-active" : experiment ? "experiment-active" : task ? "task-active" : liveProposal ? "proposals-active" : "peer-enabled")))
        return {
          isError: true,
          content: [
            {
              type: "text",
              text: "The workspace request channel is inactive.",
            },
          ],
        };
      const id = randomUUID(),
        base = path.join(inbox, id);
      if (params.name === "read_peer" && typeof params.arguments?.run_id !== "string")
        throw Error("Choose an existing helper run_id.");
      const body = JSON.stringify(params.name === "list_peer_models" ? {list_models:true, provider:params.arguments?.provider} : params.name === "read_peer" ? {run_id: params.arguments.run_id} : params.arguments || {});
      // A 12 KB visual can expand sixfold when JSON escapes control characters.
      const limit = params.name === "notebook_pages" ? 256000 : params.name === "show_visual" ? 74000
        : interfaceProposal || liveProposal ? 64000 : 16000;
      if (Buffer.byteLength(body) > limit)
        throw Error("Workspace request is too long");
      fs.writeFileSync(base + ".part", body, { mode: 0o600, flag: "wx" });
      const extension = {task_workspace:".task", read_review_file:".frozen", propose_rule:".memory", propose_watch:".watch", run_pr_tests:".prtests", read_pr_file:".prfile", set_chat_title:".title", show_visual:".visual", workspace_terminal:".terminal", inspect_checkout:".checkout", run_experiment_command:".experiment", workspace_browser:".browser", search_project_chats:".search", describe_interface:".interface", customize_interface:".customization", notebook_pages:".pages", list_peer_models:".peer", ask_peer:".peer", ask_peers:".peer", read_peer:".peer"}[params.name];
      fs.renameSync(base + ".part", base + extension);
      try {
        const phases = experiment && params.arguments?.compare ? 2 : 1;
        const waitMs = task ? (2 * maxExperimentSeconds + 20) * 1000 : (experiment || prTests) ? (phases * maxExperimentSeconds + 20) * 1000 : extension === ".peer" ? 160000 : extension === ".terminal" ? 35000 : extension === ".browser" ? 55000 : extension === ".checkout" ? 45000 : 10000;
        const until = Date.now() + waitMs;
        while (Date.now() < until) {
          if (fs.existsSync(base + ".reply")) {
            const reply = JSON.parse(fs.readFileSync(base + ".reply", "utf8"));
            if (params.name === "propose_watch" && !reply.error && !reply.approval_id)
              throw Error("Chaathans did not confirm a watch proposal. Check the pending requests in this chat.");
            if (params.name === "propose_rule" && params.arguments?.operation !== "lookup" && !reply.error && !reply.approval_id
                && reply.status !== "ignored"
                && !(reply.memory_id && ["saved","updated","already_saved","undone"].includes(reply.status)))
              throw Error("Chaathans did not confirm a memory proposal. Check the pending requests in this chat.");
            return {
              isError: Boolean(reply.error),
              content: [{ type: "text", text: JSON.stringify(reply) }],
            };
          }
          await new Promise((resolve) => setTimeout(resolve, 180));
        }
        throw Error("The workspace request timed out");
      } finally {
        for (const suffix of [extension, ".reply"])
          fs.rmSync(base + suffix, { force: true });
      }
    }
    const payload = JSON.stringify({
      tool: params.name,
      arguments: params.arguments || {},
    });
    if (Buffer.byteLength(payload) > 64000)
      throw Error("Proposal exceeds 64 KB");
    if (fs.readdirSync(inbox).length >= 32)
      throw Error("Too many pending proposals in this session");
    const id = randomUUID();
    const tmp = path.join(inbox, id + ".part");
    fs.writeFileSync(tmp, payload, { mode: 0o600, flag: "wx" });
    fs.renameSync(tmp, path.join(inbox, id + ".json"));
    const message =
      params.name === "request_independent_review"
        ? "Review request recorded. When this writer finishes, the host will dispatch the selected configured reviewer in a separate session."
        : params.name === "propose_watch" && params.arguments?.source_path
          ? "Release watch submitted for validation. A matching recorded check and owner approval are required before activation."
          : "Submitted to Chaathans for validation after this turn. Check the chat for the resulting approval before saying it is pending.";
    return { content: [{ type: "text", text: message }] };
  });
  server.connect(new StdioServerTransport()).catch(() => {
    process.exitCode = 1;
  });
}
