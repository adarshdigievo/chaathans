# Chaathans

Chaathans runs coding chats and keeps watch over projects between sessions. A maintainer can watch GitHub mentions, schedule a compatibility check, or let an idle agent investigate a change. Each run has a chat with its evidence and any decisions that need a person.

[Architecture map](https://github.com/adarshdigievo/chaathans/blob/main/architecture-review.html) · [Try a project](https://github.com/adarshdigievo/chaathans/blob/main/TESTING.md) · [Desktop packaging](https://github.com/adarshdigievo/chaathans/blob/main/desktop/README.md) · [Release guide](https://github.com/adarshdigievo/chaathans/blob/main/RELEASING.md)

## Run it

For desktop, use the installer for your operating system. Local builds are under `desktop/out/make/`. Published installers belong on the [GitHub Releases page](https://github.com/adarshdigievo/chaathans/releases).

| System | Install |
| --- | --- |
| macOS | Open the DMG for your processor (Apple Silicon or Intel) and drag **Chaathans** to Applications. The app is ad hoc signed. macOS may ask you to approve it in **Privacy & Security**. |
| Windows (x64, experimental) | Run the unsigned Setup executable, then open **Chaathans** from Start. The separate MSIX is available for package testing and Store submissions. |
| Linux | Install the Debian package or make the AppImage executable and open it. On Debian, if the AppImage reports that `fusermount` is missing, run `sudo apt install fuse3` and open it again. |

Desktop releases check GitHub for updates. Open **Settings → Updates** to download the next installer and choose when to install it. Microsoft Store installations update through the Store.

The desktop app includes Electron, the Python host, Node and the ACP adapters. In **Settings → Agents**, select a coding client. You can copy its setup command or choose **Run in terminal** to run it inside Chaathans. Chats, background work and reviews use the client’s existing sign-in. If it expires, open **Needs you** to reconnect. For an update, open **Settings → Agents → CLI updates** to see the command for your installation.

To use Google Antigravity, sign in with `agy acp --login`, then open **Settings → Agents → Refresh clients**. **Test connection** opens an empty ACP session without sending a message. Select **Google Antigravity** in the model picker. For watches and independent reviews, Chaathans uses a separate CLI profile with strict tool permissions and a private project copy. Older CLIs can still work in interactive chats. [Google’s ACP setup guide](https://antigravity.google/docs/cli/acp/)

To connect another agent, open **Settings → Agents → Browse ACP registry**, search for its name, and choose **Connect**. Chaathans installs the listed release and checks the connection. The agent runs as your OS user and can read files and credentials that account can access. Use the chat’s model picker to choose a model the agent reports. You can chat without an account quota reader. Session usage appears in the inspector when the agent reports it. [Official ACP Registry](https://agentclientprotocol.com/get-started/registry)

Connected registry agents can start chats. On macOS and on Linux with a working `bubblewrap` installation, they can also run watches and independent reviews in a private copy of the project. Choose the connected agent in the watch’s chat or add it under **Settings → Agents → Independent reviewers**.

On first use, **Set up Chaathans** lets you choose an agent, set how proactively it works, and pick a role for a local project. Importing past chats is optional. You can start working immediately and resume setup from **Settings → Workspace**.

The Python wheel serves the workspace in a browser. Install Python 3.11 or later, Node.js 22 or later and npm for the adapters. After the first PyPI release, install it with `uv tool install chaathans`. To try a local release wheel now, run the following commands from this checkout. The app prints a private loopback link. Keep that link on the host.

```sh
uv tool install ./dist/chaathans-0.1.0-py3-none-any.whl
chaathans agents install
chaathans serve
```

Use `chaathans serve --data-dir /path/to/test-workspace` for a separate workspace. Each directory has one active host. Closing the macOS window leaves checks running. Quitting the app stops them.

Launch the desktop app with `--background` to start its watches without opening the workspace window. On macOS, use `open -gj -a Chaathans --args --background`. Open Chaathans normally when you want to see the results.

## Projects and proactive work

- **Projects.** Open one or more local folders, including existing Git checkouts, or search for a GitHub repository to clone. Choose a role and an agent. Use the list controls to group projects by role and chats by who started them or when they were active.
- **Appearance.** Color mode follows your system. In **Settings → Appearance**, choose light or dark and adjust the interface, chat, and code fonts. The toolbar bell shows recent replies across projects and one-off chats.
- **Chats.** On desktop, Enter sends or steers and Cmd/Ctrl+Enter queues a turn. On a touch screen, Return starts a new line. Choose **+ → Attach files** or drop up to eight files into the composer. Claude accepts text, code, images and PDFs. Codex and native Copilot sessions accept images when the adapter advertises image support.
- **Next prompt suggestions.** When a chat has a clear next step, it appears in the empty composer. Press **Tab** or tap **Use** to edit the suggestion. To turn suggestions off, open **Settings → Appearance → Next prompt suggestions**.
- **Chat permissions.** Select the shield beside Attach to change access for your next turn. In a chat you start, permissions depend on the connector. Codex Auto uses its workspace sandbox and native approval reviewer. Claude Code uses native Auto when the selected model and your account support it. The chat tells you when Claude uses Manual instead. Copilot uses Assisted when its CLI offers it. Antigravity uses its native default. For an agent connected through the ACP registry, the shield shows the modes the agent advertises. Choose **Agent default** to let that agent select its mode.
- **Permission prompts.** Claude and Codex offer Ask. Copilot starts with Auto and adds Ask and Full access when its CLI confirms support for each mode. When Copilot asks to read a path, you can allow it once or remember it for this chat’s Copilot session. A remembered folder includes its contents. Running a command has its own permission. The open lock means Full access for your turns in this chat. A native shell in Full access can write directly with your account credentials. Switching agents or moving the chat clears the grant. Watches, reviewers and experiments have separate permissions.
- **Keep a preview running.** Ask a desktop chat to “keep the checkout preview running until 8 am and retry whenever it exits.” Review the command and recovery policy once. The chat shows the preview status, its local address when the server prints one, and a **Stop** button. By default, Chaathans retries until the requested deadline or until you stop it. You can also specify an exact retry count. Chaathans resumes an approved preview when you reopen the app if its deadline still allows it.
- **Debug a local preview.** Ask the agent to inspect a page that throws a JavaScript error. When a source map is available, the Browser inspector shows the original file, line, column and callers. A missing or invalid map leaves the generated JavaScript location visible.
- **Composer shortcuts.** Type `/` to see Chaathans actions, provider commands and available skills. Type `/side` to open the side chat in the right sidebar, or `/side <question>` to send a question there while the main task continues. Use `/watch` to draft a recurring task, `/peer-review` to review a completed turn and `/remember` to preview a saved instruction and choose its scope. Type `/goal` to start a Chaathans goal.
- **Goals.** Open **Chat settings → Start a goal** or type `/goal` followed by the objective. Add a completion condition and choose how often the agent should check back. You can pause, resume or stop the goal in its chat. Chaathans saves progress between turns and picks up after you reopen the app. The turn limit gives you a chance to review unfinished work.
- **Import chats.** Open **Settings → Agents → Import chats**. Filter by the original folder to select several conversations together. Imported chats appear under their local project folder alongside chats created in Chaathans. Chats without a folder appear in **One-off chats**. You can change the destination before importing. You can close the panel while the import runs and return to check progress.
- **Earlier discussions.** Native project chats can search other conversations in the same project. Use **+ → Add related chats** to choose a conversation yourself, including one from another project. Cmd/Ctrl+K opens a matching passage. When you switch agents, Chaathans shares the recent turns the new session missed.
- **Workspace sidebar.** Click **Diff** to filter changed files and inspect a patch. For a file with several hunks, choose one and click **Discuss hunk** to add it to your draft. Use the adjacent menu to browse project files, inspect tool calls, or preview a site. **Terminal** shows the commands and output the agent reported. Under **Project shell**, choose **Start shell** to work inside the app or **Open in Terminal** to use the system terminal.
- **Agent terminal.** Ask the agent to show Git status or list project files in the sidebar. For another command, review the program and arguments before it runs. The agent can start, check and stop a development server there. You can share a failure category for an individual command. Terminal output and private credential entry stay on your device.
- **Appshot.** Open **Settings → Computer & browser → Capture a window**, or use **+ → Capture a window** in a chat. Set a global shortcut to start the picker from another app while Chaathans is running. Review the capture, redact it, and attach it to an unsent draft.
- **Browser.** Ask the agent to open your local app, fill in a test form, click a named control, and check the result. The built-in preview can wait for a development server to start and report HTTP failures and uncaught JavaScript errors. For development credentials, use **Local sign-in**. The agent can also open a public site and read its headings and controls. **Settings → Computer & browser** has additional MCP browser tools, saved website sessions, and the **Share tab to Chaathans** extension.
- **Usage.** Hover or focus **Usage** at the bottom left for account limits and reset times. Click or tap to keep it open. When the sidebar is hidden in a chat, Usage moves beneath the composer. Open a run’s **Inspector → Activity** for context-window use, turn tokens and any cost the agent reports.
- **GitHub Watcher.** Turn it on in **Settings → Extensions** to add it to the sidebar. Find your mentions, assigned issues, requested reviews and authored PRs across GitHub.com repositories. Filter by organization, user, repository or state. Sort by date or comment count. Open an item in a matching project chat or choose a checkout to work in. **New issue** lets you review the repository, title and description before posting. The plugin uses your host’s GitHub CLI account. [GitHub CLI installation](https://cli.github.com/) · [Sign in with gh](https://cli.github.com/manual/gh_auth_login)
- **GitHub project roles.** Sign in with the GitHub CLI and open a checkout. Contributor follows reviews on PRs you authored, including Copilot reviews and later replies. Maintainer also triages new issues and reviews incoming PR revisions. Each new review, issue or PR revision opens a project chat. The agent checks the evidence and prepares a fix or review. When the writer requests independent review, the selected reviewers finish before its proposal appears in **Needs you**. Turn this off in project settings.
- **Watches.** Watch a local schema or a GitHub release. Add a watch for mentions or review requests in a repository or organization. A scheduled instruction takes a five-field cron expression and an IANA timezone. Edit, pause or remove it from Watches. Each project schedule keeps one results chat. After a missed interval, the host runs the overdue instruction once.
- **Web research.** Claude, Codex and Copilot can research public sources in chats and schedules. Enable web research on the schedule to allow searches. Claude and Copilot can also open source pages. Connect SerpApi for an additional search source.
- **Scheduled research.** In a chat, ask “Every Monday at 9 am UTC, check the release notes for the libraries we discussed. Post any changes here with links.” Approve the schedule, or create it under **Chat settings → Schedule a task**. Reports appear in that chat and under **Recent responses**. **Search the public web** starts on for chat schedules. For a project schedule, turn it on in **Watches**. The host must be running with background work enabled.
- **Suggestions.** At Medium or High initiative, your signed-in agent can suggest a task, watch, research workflow, or extension from recent chats. It checks idle Contributor and Maintainer projects and one-off chats. It considers completed work from the past seven days and spends at most four planning turns per workspace per UTC day, within your background limit. Each idea links to its sources. While the host is running, it checks pending suggestions in the background and closes cards when their source activity changes, a required PR or issue closes, or a newer revision replaces the one reviewed. It also checks code quoted by imported reviews in their original worktrees. While one project or chat waits for your answer, other idle projects and one-off chats can still receive suggestions. Open **Suggestions → Start draft** to edit the request, or dismiss it. In **Settings → Workspace → Cross-project suggestions**, choose projects the agent can consider together.
- **Local experiments.** Open **Settings → Workspace → Local experiments** to see eligible projects or change one. At High initiative, Maintainer projects can try improvements by default. Contributor projects can opt in at Medium or High and still follow only their own pull requests on GitHub. You can also ask a project chat “Turn on local experiments here and keep my Contributor role.” Review the change in **Needs you**. Workspace Off pauses all automatic experiments. An eligible project can start a trial after 30 idle minutes, even before its first chat. When two chats in a project ask to run the same file by name, the agent can try that check in a private copy alongside unrelated work. The report links to those chats. Choose whether to repeat the check when its inputs change. Trials use your background budget. At High, you can also allow an extra trial near a reported allowance reset.
- **Background concurrency.** Up to three background agents can run alongside a chat you start. Your availability controls notifications. To lower the limit, open **Settings → Workspace → Background runs at once**.
- **Sleep.** In **Settings → Workspace**, turn on **Keep awake during my tasks** to prevent idle sleep while a chat you started on this desktop is running. The screen can turn off. Chaathans releases its sleep request when the chat finishes or needs your answer. The setting starts off. After the computer wakes, missed cron intervals produce one catch-up run per due schedule.
- **Experiment reports.** Open the bell or morning digest to review each experiment in its project chat. Compare the baseline and candidate checks, scores and diff. The report identifies improvements, regressions and incomplete comparisons. You can apply the whole patch, choose individual files, or leave the result for later. Pending file changes from a finished experiment can wait while other work continues. If you edited the same file, you can request a fresh draft. After you review any proposals, choose **Useful** or **Skip this idea** to guide future experiments. Later experiments receive your project’s previous decisions. If the host stops mid-experiment, it can make one fresh attempt within your background budget.
- **Watch an upstream release.** An experiment can recommend a GitHub release watch when a project file links to that repository and the host records a local check. From the project chat or **Needs you**, open the cited file and check result. Review the planned check and its cadence. Choose **Watch future releases**, postpone the suggestion for one week, or mute that repository for the project.
- **Working in a private copy.** On a host with a working command sandbox, an experiment can create, edit, rename and delete files, run scripts, and retry failed tests without asking permission. Commands run offline. They can use a disposable database inside the workspace. Your normal checkout changes when you choose **Apply to project**.
- **Choosing checks.** For an overnight PR review, the agent reads the patch and the project's verification instructions before choosing a command. Checks run against the reviewed commit. Docker is optional. You can configure a container check in project settings. For a local experiment, the agent can run the project's own command before and after a change on macOS or Linux with Bubblewrap. The report records which checks ran and any gaps. A saved routine can repeat a specific supported check with its original inputs.
- **Idle settings.** Medium checks for suggestions after 30 idle minutes and High after 10. Turn off **Suggest follow-up work** to keep watches running without generating suggestions. Choose **Available** in the top bar to quiet notifications until a time you set. Your watches continue and approvals wait in **Needs you**. Enable **Morning digest** for a summary when quiet time ends. Off pauses scheduled work across projects.
- **Tonight plans.** Choose **Plan tonight** from the availability menu or type `/tonight` in a chat. Choose the task, time window and what to include in its report. The host catches up after waking if time remains. When the whole window was missed, the plan records that outcome. The desktop can stay awake on AC power while the agent you assigned is working. Configured reviewers share the same deadline. You can stop remaining reviews and keep the original report. For overnight work with a sleeping laptop, create the plan on an always-on host.
- **Provider research.** On High initiative, Claude Code can search public announcements in a separate session. Codex and Copilot use their public GitHub release feeds. Claude also uses its release feed if search returns no usable source. Your project and chat text stay out of the lookup. The planner compares the result with recent work and can suggest a local test with a source link. Native searches count toward the background budget. Turn it off under **Settings → Workspace → Research provider releases**.
- **Desktop notifications.** Turn on banners in **Settings → Workspace** for decisions, reminders, release suggestions and watch findings. Click a banner to open its source. Under **Notification sounds**, choose a chime for input requests, completed tasks, or both. Sounds default to **Off** and work with banners turned off. Quiet mode mutes automatic chimes.
- **Reviewers.** Give reviewers names in **Settings → Agents**. Each profile has a provider, model, effort and automatic or on-request mode. At the end of a turn the writer decides whether the work needs a second opinion. Substantial code changes, complex PR reviews, and consequential decisions can go to all automatic reviewers. Routine replies and simple edits usually skip review. Projects can override the list. Ask a writer to send two independent questions to named reviewers in parallel. Each helper gets its own session and the project excerpts selected for its question. You can also request a review of the finished turn using its recorded evidence.
- **Git.** Review the actual paths, message, commit or destination before an approved Git action. You can save a project rule for commit trailers. GitHub replies show their exact text and PR reviews recheck the head revision before posting.
- **Memory.** Chaathans learns recurring preferences from your feedback and keeps them in the workspace, project, or chat where they apply. One-time requests apply to the current task. You can undo a learned preference in the conversation and see which rules a run received in the Inspector. In **Settings → Memory**, choose automatic learning, review, or off. You can also export rules to Markdown, edit them, and preview an import before applying it. When moving rules to another workspace, choose the matching project or chat.

Pair another browser or a phone in **Settings → Devices**. Choose its projects and generate a one-time code. The device starts with read access. You can grant steering or approval and revoke that device later. Connect to a different machine through an SSH tunnel. [Companion setup](desktop/COMPANIONS.md)

### Run pull request tests in Linux

In **Settings → Agents → Setup and maintenance**, choose **Set up workspace**. On macOS 13 or later, Chaathans uses Apple’s built-in Virtualization framework. The first setup downloads and prepares a Debian image. Each review boots a fresh copy and shuts it down when finished. Linux hosts can use a local Docker engine or a private VM with QEMU installed. Windows hosts use a local Linux container engine.

Each PR run gets its own copy of the verified revision. Reviewers can fetch public GitHub history, install the project's Python version with uv, download packages from public Python, npm, Rust and Go registries and run the project's tests. Successive commands in the same run keep their dependencies. The worker has no access to your home folder, Docker socket, or GitHub write credentials. GitHub reviews return as local drafts.

For a named Copilot model, sign in to GitHub CLI with the same GitHub account to run Copilot's native tools inside the worker. Chaathans forwards model requests to GitHub. Other agents, Copilot's automatic model selection, and sessions with configured external tools keep their usual ACP connection and run PR commands in the Linux workspace. Turning off the workspace lets active reviews finish, then stops the private VM. Quitting Chaathans also stops its private VM.

## What reaches the agent?

Chaathans manages schedules, context, approvals and the interface. Each agent manages its model prompt, session and tool calls. In **Settings → Extensions**, enable a skill or server for the whole workspace or a project.

**SerpApi search** is built in. Choose **Connect SerpApi**, enter your key and select **Save and enable**. This runs one test search. Your next native chat can use SerpApi’s hosted MCP server with bearer authentication. Resource support depends on the agent. Ask it to read `serpapi://engines/google_light` for the engine’s parameters. Choose the system credential store to keep the key across restarts or **This host session** for temporary access.

| Component | Claude Code chat | Codex chat | Copilot chat |
| --- | --- | --- | --- |
| Enabled MCP server | ACP session setup | Scoped native `config.toml` | ACP session setup |
| Enabled skill | Session-local skills plugin | Native skills directory | Session-local Copilot skills directory |
| Imported plugin | Supported skills and servers | Supported skills and servers | Supported skills and servers |
| Sidebar view, board or toolbar action | Chaathans renders it | Chaathans renders it | Chaathans renders it |

The enabled global set applies to each matching chat. A project entry can override a same-named global entry. In a native chat, the agent can propose app changes through the built-in workspace MCP. Reviewers and watches use separate tool profiles. A research schedule can use the built-in SerpApi search when connected.

**Settings → Extensions → Import file or folder** accepts an Agent Skills folder, an MCP configuration file with named servers, or a plugin directory with a supported manifest. The import preview lists each component. Imported servers start disabled. A plugin can include skills, servers, an interface stylesheet or an interactive Chaathans view. Manage installed styles under **Settings → Appearance**. To borrow a feature from another app’s plugin, inspect its local folder under **Settings → Extensions**, describe the feature, and open the draft. The draft includes the available README and license, plus an excerpt from one source file if you select it. Review it before sending.

For example, ask a project chat to add a text counter to each reply, or ask it to move a control with CSS. The agent can look up available settings, UI elements and existing customizations on demand. Review the proposed source in **Needs you**. An approved tool can open from the sidebar, toolbar, Settings or a reply. Its code runs in an isolated panel. You choose which run summaries, replies or notebook pages the tool can use when you review it. You can ask “Turn off the reply counter,” “Turn it back on,” or “Restore the previous version.” Review the change in **Needs you**, or use **View → Manage interface customizations** to make it yourself. If a style hides the workspace, Chaathans opens recovery. If it hides both navigation bars, choose **Manage interface styles** to get them back. To change built-in actions, open a source chat from **Settings → Appearance** and build the edited app.

Ask “Give my project notebook buttons to open the diff, browse files and draft a review.” Choose **Try preview** on the proposal. You can edit sample pages and try the controls before approval. Closing the preview discards sample edits. After approval, the buttons open the project tools. The review button prepares a message for you to edit and send.

To keep notes, ask “Add a Markdown notebook to this project’s sidebar.” Open the approved notebook to create pages and subpages, or ask the agent to update a page by name. For a notebook shared across projects, ask for a workspace notebook. Choose a result page when creating a scheduled instruction. Chaathans appends each completed report once and records its source run. Renaming or moving the page keeps the schedule attached.

If you have the Chaathans source, you can import the [Field Notes example](examples/field-notes/plugin.json) from **Settings → Extensions**. Select the `examples/field-notes` directory, review the import, then enable **Field Notes** under **Sidebar views**. Pages stay in your workspace when you change the view’s design.

The shell uses the same importer. Run it while the host is stopped, or set `CHAATHANS_HOST_URL` in the local shell to the launch URL from a running headless host. Append `--project PROJECT_ID` for project scope.

```sh
chaathans extensions import ./my-plugin --preview
chaathans extensions import ./my-plugin
chaathans extensions list
```

You can import files written by `npx skills`, `npx add-mcp` and plugin installers. Settings can discover project and global `.agents/skills` directories and the universal installer’s global config directory. The importer also reads the `mcp_servers` table from a Codex TOML file. [Installer paths](https://github.com/vercel-labs/skills/blob/main/docs/agents.md) · [MCP configuration paths](https://github.com/neon-solutions/add-mcp#supported-agents) Each upstream installer controls which application names its own command accepts.

## Develop and test

From the repository root, use Python 3.11+, uv and Node.js 22+.

```sh
uv sync --locked
npm ci --prefix agents --ignore-scripts
npm ci --prefix ui
npm ci --prefix desktop
npm run build --prefix ui
npm start --prefix desktop
```

Run `uv run pytest`, `npm test --prefix desktop` and `npm test --prefix ui`. Playwright can use its installed Chromium or a Chrome executable specified by `CHAATHANS_TEST_CHROME`. Use `npm run smoke --prefix desktop` for an Electron smoke test and `npm run make --prefix desktop` to build installers on the current platform. Use `uv build` after building the UI to regenerate the wheel and source distribution.

## License

Open **Settings → About** for workspace licenses. The desktop application's **About Chaathans** window also includes notices for the bundled runtime. [Chaathans MIT license](https://github.com/adarshdigievo/chaathans/blob/main/LICENSE)
