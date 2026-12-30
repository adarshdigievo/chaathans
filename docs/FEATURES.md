# Chaathans feature guide

[Installation](#installation) · [Agents](#connect-an-agent) · [Projects and chats](#projects-and-chats) · [GitHub](#github) · [Background work](#background-work) · [Experiments](#local-experiments) · [Tools](#files-terminals-and-previews) · [Extensions](#extensions-and-customization)

## Installation

### Desktop

Look for the installer for your system on [GitHub Releases](https://github.com/adarshdigievo/chaathans/releases). If you built the app yourself, look in `desktop/out/make/`.

| System | Install |
| --- | --- |
| macOS | Open the DMG for your processor (Apple Silicon or Intel) and drag **Chaathans** to Applications. The app is ad hoc signed. macOS may ask you to approve it in **Privacy & Security**. |
| Windows (x64, alpha) | Run the unsigned Setup executable, then open **Chaathans** from Start. The separate MSIX is available for package testing and Store submissions. |
| Linux (alpha) | Install the Debian package or make the AppImage executable and open it. On Debian, if the AppImage reports that `fusermount` is missing, run `sudo apt install fuse3` and open it again. |

To use Codex on Windows, turn on **Developer Mode** in Windows Settings. Chaathans needs it to share your Codex sign-in with each session.

If Chaathans reports a hard link after an upgrade, close other Codex sessions, sign out of Codex and sign in again. Older sessions can keep a hard link to the account file, which prevents Codex from saving a refreshed sign-in. Chaathans leaves those files in place and checks the account again when you retry.

Open **Settings → Updates** to compare your desktop version with the latest stable GitHub release. **Update and restart** saves unanswered questions and backs up your workspace. Queued jobs and automatic reviews resume after restart. Chaathans waits for other active work to finish. Respond to live permission requests and close any open terminals to let it continue. Other builds offer a verified installer or a link to the release. Microsoft Store installations update through the Store.

Launch the desktop app with `--background` to start its watches without opening the workspace window. On macOS, use `open -gj -a Chaathans --args --background`. Open Chaathans normally when you want to see the results.

### Python package

The Python package serves the workspace in a browser. You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/), Node.js 22 or later and npm. To run from a source checkout, follow the [source instructions](../README.md#run-from-source).

Run `uv tool install chaathans` to install from PyPI. If you downloaded a release wheel, open a terminal in its directory and run `uv tool install ./chaathans-0.1.0-py3-none-any.whl` with the filename you downloaded.

Install the agent adapters, then start the local service.

```sh
chaathans agents install
chaathans serve
```

The URL in the terminal signs you in as the workspace owner. Open it on the same computer and keep it private. Use `chaathans serve --data-dir /path/to/test-workspace` for a separate workspace. Only one service can use a data directory at a time. Quitting the app or stopping the service stops its watches.

Run `chaathans doctor` to check Node.js, npm, the Codex and Claude adapters and which coding clients the host can find. It also looks for the optional GitHub CLI. The check doesn’t sign you in. On an installed Python host, **Settings → Agents → Install adapters** downloads the versions locked to your package and refreshes the client list.

### Upgrade a Python installation

Open **Settings → Updates** or run `chaathans upgrade --check` to compare your version with the latest stable release on PyPI. Package index installs check every six hours while the workspace is open. Use **Check automatically** to change that setting. Source and local wheel installs start with automatic checks off.

Wait for active work to finish and stop every host using this installation. In the terminal where you installed Chaathans, follow the steps for your installation.

| Installation | Upgrade steps |
| --- | --- |
| Version 0.1.0 installed with `uv tool install chaathans` | Run `uv tool upgrade chaathans`, then `chaathans agents install`. Version 0.1.0 predates the upgrade command. |
| Newer uv tool or a dedicated virtual environment installed with uv or pip | On Windows, use the PowerShell command below. On macOS and Linux, run `chaathans upgrade`. If you started the host with `--data-dir`, pass the same option to the upgrade command. |
| Downloaded wheel | Download the new wheel from [GitHub Releases](https://github.com/adarshdigievo/chaathans/releases). For a uv tool, run `uv tool install --force` with the path to that wheel, then `chaathans agents install`. |
| Source checkout or managed project | Update the source or project dependency using your usual workflow. For a checkout, repeat the [build steps](../README.md#run-from-source). |

`chaathans upgrade` checks the workspace lock, backs up an existing database in the workspace’s `backups` folder and uses the original package manager. If you had the packaged adapters installed, the new version refreshes them. The database backup doesn’t include files stored outside SQLite.

On Windows, copy the command from **Settings → Updates** and run it in PowerShell after stopping the host. It uses the installed Python interpreter directly so Windows can replace `chaathans.exe`. With your dedicated environment activated you can also run `python -I -m chaathans upgrade`. If you run `chaathans upgrade` through the locked launcher, it exits with an error and prints the exact PowerShell command for your installation. The upgrade runs synchronously. Wait for the restart instructions before starting the host again.

Restart `chaathans serve` with the same options and open the new sign-in URL.

## Connect an agent

On first use, **Set up Chaathans** lets you choose an agent, set how proactively it works, and pick a role for a local project. Importing past chats is optional. You can start working immediately and resume setup from **Settings → Workspace**.

The desktop app includes Electron, the Python host, Node and the ACP adapters. In **Settings → Agents**, select a coding client. You can copy its setup command or choose **Run in terminal** to run it inside Chaathans. Chats, background work and reviews use the client’s existing sign-in. If it expires, open **Needs you** to reconnect. For an update, open **Settings → Agents → CLI updates** to see the command for your installation.

### Google Antigravity

To use Google Antigravity, sign in with `agy acp --login`, then open **Settings → Agents → Refresh clients**. **Test connection** opens an empty ACP session without sending a message. Select **Google Antigravity** in the model picker. For watches and independent reviews, Chaathans uses a separate CLI profile with strict tool permissions and a private project copy. Older CLIs can still work in interactive chats. [Google’s ACP setup guide](https://antigravity.google/docs/cli/acp/)

### Other ACP agents

To connect another agent, open **Settings → Agents → Browse ACP registry**, search for its name, and choose **Connect**. Chaathans installs the listed release and checks the connection. The agent runs as your OS user and can read files and credentials that account can access. Use the chat’s model picker to choose a model the agent reports. You can chat without an account quota reader. Session usage appears in the inspector when the agent reports it. [Official ACP Registry](https://agentclientprotocol.com/get-started/registry)

Connected registry agents can start chats. On macOS and on Linux with a working `bubblewrap` installation, they can also run watches and independent reviews in a private copy of the project. Choose the connected agent in the watch’s chat or add it under **Settings → Agents → Independent reviewers**.

## Projects and chats

### Projects

Open one or more local folders, including existing Git checkouts, or search for a GitHub repository to clone. Choose a role and an agent. Use the list controls to group projects by role and chats by who started them or when they were active.

### Chat worktrees

New project chats started in the composer get a separate Git worktree and a local branch named `chaathans/chat-…`. Each starts at the current commit of the project folder. Staged changes, local edits, untracked files and ignored dependencies stay in the original checkout. Install dependencies in the chat worktree if needed. When committed files need Git filters such as LFS or the commit includes submodules, choose **Shared project folder** before creating a chat. Chaathans stops and prompts you instead of running checkout filters or fetching submodules.

The chat’s Files, Diff and Project shell use its worktree. The project overview still shows the original folder. A side chat shares its parent's worktree. Return to the same chat to continue after restarting Chaathans. Review before applying sends approved edits to the chat’s worktree.

Leaving a worktree chat for another chat or the shared project closes the embedded project shell and can stop commands running there. This also applies to side chats that share the same checkout. Use **Open in Terminal** to keep a shell open while switching chats.

In **Project settings → Agents**, set **New chat checkout** to **Shared project folder** to work with local changes. This affects future chats. Existing and imported chats keep their locations. Plain folders and repositories without a first commit use the project folder. GitHub watch follow-ups retain their verified PR checkouts.

Git worktrees share repository metadata. A new chat creates a local branch without pushing it. Archiving or deleting a chat retains the branch and files. Use `git worktree list` to find them. After saving your work and finishing any side chats, you can remove a clean worktree with `git worktree remove <path>`. A missing worktree or a changed branch blocks further runs in that chat.

The first push to a new branch can include the repository’s full history in the approval preview. If earlier commits contain binary files or exceed the preview limit, review the history directly in Git. On Windows, Chaathans enables long paths for Git in the chat shell. Other terminals may need `git -c core.longpaths=true status` to show changes in deeply nested files.

After a workspace saves a chat, run, approval or preview tied to a worktree, it requires a host that understands these bindings. This includes previews tied to a GitHub PR checkout. Older hosts refuse to open that workspace because they could otherwise run a command or apply an edit in the wrong checkout. Choosing **Shared project folder** later does not undo this requirement. Workspaces that never save a binding keep their existing compatibility.

### Chats

On desktop, Enter sends or steers and Cmd/Ctrl+Enter queues a turn. On a touch screen, Return starts a new line. Choose **+ → Attach files** or drop up to eight files into the composer. Claude accepts text, code, images and PDFs. Codex and native Copilot sessions accept images when the adapter advertises image support.

### Composer shortcuts

Type `/` to see Chaathans actions, provider commands and available skills. Type `/side` to open the side chat in the right sidebar, or `/side <question>` to send a question there while the main task continues. Use `/watch` to draft a recurring task, `/peer-review` to review a completed turn and `/remember` to preview a saved instruction and choose its scope. Type `/goal` to start a Chaathans goal.

### Goals

Open **Chat settings → Start a goal** or type `/goal` followed by the objective. Add a completion condition and choose how often the agent should check back. You can pause, resume or stop the goal in its chat. Chaathans saves progress between turns and picks up after you reopen the app. The turn limit gives you a chance to review unfinished work.

### Next prompt suggestions

When a chat has a clear next step, it appears in the empty composer. Press **Tab** or tap **Use** to edit the suggestion. To turn suggestions off, open **Settings → Appearance → Next prompt suggestions**.

### Import chats

Open **Settings → Agents → Import chats**. Filter by the original folder to select several conversations together. Imported chats appear under their local project folder alongside chats created in Chaathans. Chats without a folder appear in **One-off chats**. You can change the destination before importing. You can close the panel while the import runs and return to check progress.

### Earlier discussions

Native project chats can search other conversations in the same project. Use **+ → Add related chats** to choose a conversation yourself, including one from another project. Cmd/Ctrl+K opens a matching passage. When you switch agents, Chaathans shares the recent turns the new session missed.

### Memory

Chaathans learns recurring preferences from your feedback and keeps them in the workspace, project, or chat where they apply. One-time requests apply to the current task. You can undo a learned preference in the conversation and see which rules a run received in the Inspector. In **Settings → Memory**, choose automatic learning, review, or off. You can also export rules to Markdown, edit them, and preview an import before applying it. When moving rules to another workspace, choose the matching project or chat.

## Permissions and reviews

### Chat permissions

Select the shield beside Attach to change access for your next turn. In a chat you start, permissions depend on the connector. Codex Auto uses its workspace sandbox and native approval reviewer. Claude Code uses native Auto when the selected model and your account support it. The chat tells you when Claude uses Manual instead. Copilot uses Assisted when its CLI offers it. Antigravity uses its native default. For an agent connected through the ACP registry, the shield shows the modes the agent advertises. Choose **Agent default** to let that agent select its mode.

Every ACP permission request needs a tool call ID (`toolCallId`) so Chaathans can match later changes to the action you approve. If the ID is missing, blank or not a string, Chaathans cancels the request without showing an approval prompt. Update the agent or its ACP adapter and retry the action.

### Permission prompts

Claude and Codex offer Ask. Copilot starts with Auto and adds Ask and Full access when its CLI confirms support for each mode. When Copilot asks to read a path, you can allow it once or remember it for this chat’s Copilot session. A remembered folder includes its contents. Running a command has its own permission. The open lock means Full access for your turns in this chat. A native shell in Full access can write directly with your account credentials. Switching agents or moving the chat clears the grant. Watches, reviewers and experiments have separate permissions.

### Reviewers

Give reviewers names in **Settings → Agents**. Each profile has a provider, model, effort and automatic or on-request mode. At the end of a turn the writer decides whether the work needs a second opinion. Substantial code changes, complex PR reviews, and consequential decisions can go to all automatic reviewers. Routine replies and simple edits usually skip review. Projects can override the list. Ask a writer to send two independent questions to named reviewers in parallel. Each helper gets its own session and the project excerpts selected for its question. You can also request a review of the finished turn using its recorded evidence.

Turn on **Send feedback to the original writer** under **Settings → Agents → Independent reviewers** for automatic reviews of chat turns. Projects can override this setting independently of the reviewer list. The first review counts as round one. The default limit of three allows two writer revisions and three reviews. Choose a limit from 1 to 10. A limit of one reports the first review without another writer turn.

Chaathans waits for every automatic reviewer in the round. If any requests a change, the original writer gets the reports together with the request, previous answer and recorded evidence in a fresh session. Each revision uses additional agent turns and keeps approval requirements. Full access does not carry over. The loop stops when all reviewers request no further changes or the chat reports the limit and any outstanding requests. Incomplete reviews, a newer turn or file edits awaiting approval also stop automatic revisions. Manual reviews, watches and goals keep their existing behavior.

### Git

Review the actual paths, message, commit or destination before an approved Git action. You can save a project rule for commit trailers. GitHub replies show their exact text and PR reviews recheck the head revision before posting.

## GitHub

### Project roles

Sign in with the GitHub CLI and add a checkout as a project. The role watch starts when you choose the role. To work on an older issue, open it in a project chat.

- **Contributor** follows reviews and replies on pull requests you opened, including reviews from Copilot. Your agent checks whether the feedback still applies to the latest revision and can prepare fixes in a private copy.
- **Maintainer** also follows new issues and incoming pull request revisions. Your agent can investigate a report or check the diff and CI results for a particular commit, then draft a review.

Each event opens a project chat. If the writer asks for an independent review, the reviewers finish before you see the proposal in **Needs you**. You can turn off the watch in project settings.

### GitHub Watcher

Turn it on in **Settings → Extensions** to add it to the sidebar. Find your mentions, assigned issues, requested reviews and authored PRs across GitHub.com repositories. Filter by organization, user, repository or state. Sort by date or comment count. Open an item in a matching project chat or choose a checkout to work in. **New issue** lets you review the repository, title and description before posting. The plugin uses your host’s GitHub CLI account. [GitHub CLI installation](https://cli.github.com/) · [Sign in with gh](https://cli.github.com/manual/gh_auth_login)

### Run pull request tests in Linux

In **Settings → Agents → Setup and maintenance**, choose **Set up workspace**. On macOS 13 or later, Chaathans uses Apple’s built-in Virtualization framework. The first setup downloads and prepares a Debian image. Each review boots a fresh copy and shuts it down when finished. Linux hosts can use a local Docker engine or a private VM with QEMU installed. Windows hosts use a local Linux container engine.

Each PR run gets its own copy of the verified revision. Reviewers can fetch public GitHub history, install the project's Python version with uv, download packages from public Python, npm, Rust and Go registries and run the project's tests. Successive commands in the same run keep their dependencies. The worker has no access to your home folder, Docker socket, or GitHub write credentials. GitHub reviews return as local drafts.

For a named Copilot model, sign in to GitHub CLI with the same GitHub account to run Copilot's native tools inside the worker. Chaathans forwards model requests to GitHub. Other agents, Copilot's automatic model selection, and sessions with configured external tools keep their usual ACP connection and run PR commands in the Linux workspace. Turning off the workspace lets active reviews finish, then stops the private VM. Quitting Chaathans also stops its private VM.

## Background work

### Watches

Watch a local schema or a GitHub release. Add a watch for mentions or review requests in a repository or organization. A scheduled instruction takes a five-field cron expression and an IANA timezone. Edit, pause or remove it from Watches. Each project schedule keeps one results chat. After a missed interval, the host runs the overdue instruction once.

### Idle settings

Medium checks for suggestions after 30 idle minutes and High after 10. Turn off **Suggest follow-up work** to keep watches running without generating suggestions. Choose **Available** in the top bar to quiet notifications until a time you set. Your watches continue and approvals wait in **Needs you**. Enable **Morning digest** for a summary when quiet time ends. Off pauses scheduled work across projects.

### Suggestions

At Medium or High initiative, your signed-in agent can suggest a task, watch, research workflow, or extension from recent chats. It checks idle Contributor and Maintainer projects and one-off chats. It considers completed work from the past seven days and spends at most four planning turns per workspace per UTC day, within your background limit. Each idea links to its sources. While the host is running, it checks pending suggestions in the background and closes cards when their source activity changes, a required PR or issue closes, or a newer revision replaces the one reviewed. It also checks code quoted by imported reviews in their original worktrees. While one project or chat waits for your answer, other idle projects and one-off chats can still receive suggestions. Open **Suggestions → Start draft** to edit the request, or dismiss it. In **Settings → Workspace → Cross-project suggestions**, choose projects the agent can consider together.

### Background concurrency

Independent chats can run at the same time without a workspace-wide limit. Messages in the same chat still run in order. Background runs have a separate limit of 100 by default.

To change the background limit, open **Settings → Workspace → Background run limits → At once** and choose 1–100. Existing workspaces keep their saved limit. Lower it if your computer or provider cannot handle that many simultaneous runs. Your availability controls notifications.

Turn on **Unlimited concurrent experiments** in the same section to let every eligible project run an experiment at once. These experiments use no shared slots and still count toward **Per day**. Each project runs one experiment at a time. Running many agents can increase memory use and consume provider quota. Turning this option off restores normal scheduling without stopping active work.

### Sleep

In **Settings → Workspace**, turn on **Keep awake during my tasks** to prevent idle sleep while a chat you started on this desktop is running. The screen can turn off. Chaathans releases its sleep request when the chat finishes or needs your answer. The setting starts off. After the computer wakes, missed cron intervals produce one catch-up run per due schedule.

### Tonight plans

Choose **Plan tonight** from the availability menu or type `/tonight` in a chat. Choose the task, time window and what to include in its report. The host catches up after waking if time remains. When the whole window was missed, the plan records that outcome. The desktop can stay awake on AC power while the agent you assigned is working. Configured reviewers share the same deadline. You can stop remaining reviews and keep the original report. For overnight work with a sleeping laptop, create the plan on an always-on host.

### Desktop notifications

Turn on banners in **Settings → Workspace** for decisions, reminders, release suggestions and watch findings. Click a banner to open its source. Under **Notification sounds**, choose a chime for input requests, completed tasks, or both. Sounds default to **Off** and work with banners turned off. Quiet mode mutes automatic chimes.

### Web research

Claude, Codex and Copilot can research public sources in chats and schedules. Enable web research on the schedule to allow searches. Claude and Copilot can also open source pages. Connect SerpApi for an additional search source.

### Scheduled research

In a chat, ask “Every Monday at 9 am UTC, check the release notes for the libraries we discussed. Post any changes here with links.” Approve the schedule, or create it under **Chat settings → Schedule a task**. Reports appear in that chat and under **Recent responses**. **Search the public web** starts on for chat schedules. For a project schedule, turn it on in **Watches**. The host must be running with background work enabled.

### Provider research

On High initiative, Claude Code can search public announcements in a separate session. Codex and Copilot use their public GitHub release feeds. Claude also uses its release feed if search returns no usable source. Your project and chat text stay out of the lookup. The planner compares the result with recent work and can suggest a local test with a source link. Native searches count toward the background budget. Turn it off under **Settings → Workspace → Research provider releases**.

## Local experiments

Open **Settings → Workspace → Local experiments** to see eligible projects or change one. At High initiative, Maintainer projects can try improvements by default. Contributor projects can opt in at Medium or High and still follow only their own pull requests on GitHub. You can also ask a project chat “Turn on local experiments here and keep my Contributor role.” Review the change in **Needs you**. Workspace Off pauses all automatic experiments. An eligible project can start a trial after 30 idle minutes, even before its first chat. When two chats in a project ask to run the same file by name, the agent can try that check in a private copy alongside unrelated work. The report links to those chats. Choose whether to repeat the check when its inputs change. Trials use your background budget. At High, you can also allow an extra trial near a reported allowance reset.

### Working in a private copy

On a host with a working command sandbox, an experiment can create, edit, rename and delete files, run scripts, and retry failed tests without asking permission. Commands run offline. They can use a disposable database inside the workspace. Your normal checkout changes when you choose **Apply to project**.

### Choosing checks

For an overnight PR review, the agent reads the patch and the project's verification instructions before choosing a command. Checks run against the reviewed commit. Docker is optional. You can configure a container check in project settings. For a local experiment, the agent can run the project's own command before and after a change on macOS or Linux with Bubblewrap. The report records which checks ran and any gaps. A saved routine can repeat a specific supported check with its original inputs.

### Experiment reports

Open the bell or morning digest to review each experiment in its project chat. Compare the baseline and candidate checks, scores and diff. The report identifies improvements, regressions and incomplete comparisons. You can apply the whole patch, choose individual files, or leave the result for later. Pending file changes from a finished experiment can wait while other work continues. If you edited the same file, you can request a fresh draft. After you review any proposals, choose **Useful** or **Skip this idea** to guide future experiments. Later experiments receive your project’s previous decisions. If the host stops mid-experiment, it can make one fresh attempt within your background budget.

### Watch an upstream release

An experiment can recommend a GitHub release watch when a project file links to that repository and the host records a local check. From the project chat or **Needs you**, open the cited file and check result. Review the planned check and its cadence. Choose **Watch future releases**, postpone the suggestion for one week, or mute that repository for the project.

## Files, terminals and previews

### Workspace sidebar

Click **Diff** to filter changed files and inspect a patch. For a file with several hunks, choose one and click **Discuss hunk** to add it to your draft. Use the adjacent menu to browse project files, inspect tool calls, or preview a site. **Terminal** shows the commands and output the agent reported. Under **Project shell**, choose **Start shell** to work inside the app or **Open in Terminal** to use the system terminal.

### Agent terminal

Ask the agent to show Git status or list project files in the sidebar. For another command, review the program and arguments before it runs. The agent can start, check and stop a development server there. You can share a failure category for an individual command. Terminal output and private credential entry stay on your device.

### Browser

Ask the agent to open your local app, fill in a test form, click a named control, and check the result. The built-in preview can wait for a development server to start and report HTTP failures and uncaught JavaScript errors. For development credentials, use **Local sign-in**. The agent can also open a public site and read its headings and controls. **Settings → Computer & browser** has additional MCP browser tools, saved website sessions, and the **Share tab to Chaathans** extension.

### Keep a preview running

Ask a desktop chat to “keep the checkout preview running until 8 am and retry whenever it exits.” Review the command and recovery policy once. The chat shows the preview status, its local address when the server prints one, and a **Stop** button. By default, Chaathans retries until the requested deadline or until you stop it. You can also specify an exact retry count. Chaathans resumes an approved preview when you reopen the app if its deadline still allows it.

### Debug a local preview

Ask the agent to inspect a page that throws a JavaScript error. When a source map is available, the Browser inspector shows the original file, line, column and callers. A missing or invalid map leaves the generated JavaScript location visible.

### Appshot

Open **Settings → Computer & browser → Capture a window**, or use **+ → Capture a window** in a chat. Set a global shortcut to start the picker from another app while Chaathans is running. Review the capture, redact it, and attach it to an unsent draft.

### Usage

Hover or focus **Usage** at the bottom left for account limits and reset times. Click or tap to keep it open. When the sidebar is hidden in a chat, Usage moves beneath the composer. Open a run’s **Inspector → Activity** for context-window use, turn tokens and any cost the agent reports.

### Other devices

Pair another browser or a phone in **Settings → Devices**. Choose its projects and generate a one-time code. The device starts with read access. You can grant steering or approval and revoke that device later. Connect to a different machine through an SSH tunnel. [Companion setup](https://github.com/adarshdigievo/chaathans/blob/main/desktop/COMPANIONS.md)

## Extensions and customization

### Appearance

Color mode follows your system. In **Settings → Appearance**, choose light or dark and adjust the interface, chat, and code fonts. The toolbar bell shows recent replies across projects and one-off chats.

### What reaches the agent?

Chaathans manages schedules, context, approvals and the interface. Each agent manages its model prompt, session and tool calls. In **Settings → Extensions**, enable a skill or server for the whole workspace or a project.

**SerpApi search** is built in. Choose **Connect SerpApi**, enter your key and select **Save and enable**. This runs one test search. Your next native chat can use SerpApi’s hosted MCP server with bearer authentication. Resource support depends on the agent. Ask it to read `serpapi://engines/google_light` for the engine’s parameters. Choose the system credential store to keep the key across restarts or **This host session** for temporary access.

| Component | Claude Code chat | Codex chat | Copilot chat |
| --- | --- | --- | --- |
| Enabled MCP server | ACP session setup | Scoped native `config.toml` | ACP session setup |
| Enabled skill | Session-local skills plugin | Native skills directory | Session-local Copilot skills directory |
| Imported plugin | Supported skills and servers | Supported skills and servers | Supported skills and servers |
| Sidebar view, board or toolbar action | Chaathans renders it | Chaathans renders it | Chaathans renders it |

The enabled global set applies to each matching chat. A project entry can override a same-named global entry. In a native chat, the agent can propose app changes through the built-in workspace MCP. Reviewers and watches use separate tool profiles. A research schedule can use the built-in SerpApi search when connected.

### Change your workspace from chat

For example, ask a project chat to add a text counter to each reply, or ask it to move a control with CSS. The agent can look up available settings, UI elements and existing customizations on demand. Review the proposed source in **Needs you**. An approved tool can open from the sidebar, toolbar, Settings or a reply. Its code runs in an isolated panel. You choose which run summaries, replies or notebook pages the tool can use when you review it. You can ask “Turn off the reply counter,” “Turn it back on,” or “Restore the previous version.” Review the change in **Needs you**, or use **View → Manage interface customizations** to make it yourself. If a style hides the workspace, Chaathans opens recovery. If it hides both navigation bars, choose **Manage interface styles** to get them back. To change built-in actions, open a source chat from **Settings → Appearance** and build the edited app.

Ask “Give my project notebook buttons to open the diff, browse files and draft a review.” Choose **Try preview** on the proposal. You can edit sample pages and try the controls before approval. Closing the preview discards sample edits. After approval, the buttons open the project tools. The review button prepares a message for you to edit and send.

To keep notes, ask “Add a Markdown notebook to this project’s sidebar.” Open the approved notebook to create pages and subpages, or ask the agent to update a page by name. For a notebook shared across projects, ask for a workspace notebook. Choose a result page when creating a scheduled instruction. Chaathans appends each completed report once and records its source run. Renaming or moving the page keeps the schedule attached.

### Import a plugin, skill or server

**Settings → Extensions → Import file or folder** accepts an Agent Skills folder, an MCP configuration file with named servers, or a plugin directory with a supported manifest. The import preview lists each component. Imported servers start disabled. A plugin can include skills, servers, an interface stylesheet or an interactive Chaathans view. Manage installed styles under **Settings → Appearance**. To borrow a feature from another app’s plugin, inspect its local folder under **Settings → Extensions**, describe the feature, and open the draft. The draft includes the available README and license, plus an excerpt from one source file if you select it. Review it before sending.

If you have the Chaathans source, you can import the [Field Notes example](../examples/field-notes/plugin.json) from **Settings → Extensions**. Select the `examples/field-notes` directory, review the import, then enable **Field Notes** under **Sidebar views**. Pages stay in your workspace when you change the view’s design.

The shell uses the same importer. Run it while the host is stopped, or set `CHAATHANS_HOST_URL` in the local shell to the launch URL from a running headless host. Append `--project PROJECT_ID` for project scope.

```sh
chaathans extensions import ./my-plugin --preview
chaathans extensions import ./my-plugin
chaathans extensions list
```

You can import files written by `npx skills`, `npx add-mcp` and plugin installers. Settings can discover project and global `.agents/skills` directories and the universal installer’s global config directory. The importer also reads the `mcp_servers` table from a Codex TOML file. [Installer paths](https://github.com/vercel-labs/skills/blob/main/docs/agents.md) · [MCP configuration paths](https://github.com/neon-solutions/add-mcp#supported-agents) Each upstream installer controls which application names its own command accepts.

## Licenses

Open **Settings → About** for workspace licenses. The desktop application's **About Chaathans** window also includes notices for the bundled runtime. [Chaathans MIT license](https://github.com/adarshdigievo/chaathans/blob/main/LICENSE)
