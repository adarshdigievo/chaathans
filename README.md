# Chaathans

Chaathans is a proactive coding workspace for the agents you already use. It connects to Codex, Claude Code and GitHub Copilot through the Agent Client Protocol (ACP).

**[Download the desktop app from GitHub Releases](https://github.com/adarshdigievo/chaathans/releases)** · [Installation steps](#run-it)

Choose the native package for macOS, Windows or Linux. The **Windows and Linux packages are in alpha**.

Use **Add project** to open a folder or clone a repository. Each project keeps its chats, changes and reviews together. Choose **New chat** for a one-off question.

## Choose what to watch in each project

Choose a role for each repository. You can maintain one and contribute to another.

| Project role | What your agent does |
| --- | --- |
| **Contributor** | Follows reviews on your pull requests. It checks which suggestions still apply to the latest code and can prepare a patch for those that do. |
| **Maintainer** | Also investigates new issues and reviews incoming pull requests. It reads the diff, checks CI results and drafts review comments for you. |

Suppose a reviewer says your CSV importer drops the last row when a file ends without a newline. Your agent can reproduce the bug in a private copy of the project, add a regression test and show you the fix. In **Needs you**, you decide whether to apply the patch and what to post on GitHub.

## Find improvements between reviews

Your agent can suggest follow-up work from recent chats. Turn on **Local experiments** to let it look for improvements in the code and libraries your project uses. It might try a faster CSV parser, for example, and run your project's benchmark before and after the change. You can compare the results and review the diff before keeping the patch.

Set the pace in **Settings → Workspace → Workspace initiative**.

- **Off** pauses automatic work. You can still start a chat or run a task yourself.
- **Medium** runs watches and can suggest follow-up work when you're idle.
- **High** checks for suggestions sooner and enables local experiments by default for Maintainer projects.

At Medium or High, you can turn experiments on or off for each project. For background work, leave Chaathans running and keep your computer awake.

## Run it

### Desktop

Open the [latest release](https://github.com/adarshdigievo/chaathans/releases/latest) and choose the file for your computer under **Assets**. The desktop app includes the local service and agent adapters.

| System | What to download |
| --- | --- |
| macOS | Open the `.dmg` for Apple Silicon (`arm64`) or Intel (`x64`) and drag Chaathans to Applications. |
| Windows (alpha) | Run the `win-x64-Setup.exe` installer. |
| Linux (alpha) | Install the `.deb` for your processor or make the `.AppImage` executable and open it. |

**Upgrading an older Windows installation?** Back up `%LOCALAPPDATA%\Chaathans` outside the install folder before running Setup or uninstalling. Setup can replace the old folder before the app gets a chance to [migrate your workspace](desktop/README.md).

Open Chaathans and [connect your agent](#start-your-first-project).

### Browser

Install the [Python package](https://pypi.org/project/chaathans/) with [uv](https://docs.astral.sh/uv/). You need Python 3.11 or later, Node.js 22 or later and npm.

```sh
uv tool install chaathans
chaathans agents install
chaathans serve
```

Open the URL printed in your terminal. Keep it private because it signs you in as the workspace owner.

Run `chaathans doctor` to check your setup. If the Codex or Claude adapters are missing, choose **Settings → Agents → Install adapters**.

Check for a newer version in **Settings → Updates** or with `chaathans upgrade --check`. On Windows, copy the PowerShell command from Updates before stopping the host. After work finishes, stop the host and run that command on Windows or `chaathans upgrade` on macOS and Linux. Restart `chaathans serve` only after the upgrade succeeds. If you’re upgrading from 0.1.0, use `uv tool upgrade chaathans` followed by `chaathans agents install` for that first upgrade. See [upgrading a Python installation](https://github.com/adarshdigievo/chaathans/blob/main/docs/FEATURES.md#upgrade-a-python-installation) for other install methods and custom workspaces.

### Run from source

If you prefer to run from a checkout, you'll also need Git.

```sh
git clone https://github.com/adarshdigievo/chaathans.git
cd chaathans
uv sync --locked
npm ci --prefix agents --ignore-scripts
npm ci --prefix ui
npm run build --prefix ui
uv run --locked chaathans serve
```

For a downloaded wheel or a separate workspace directory, see the [package installation steps](https://github.com/adarshdigievo/chaathans/blob/main/docs/FEATURES.md#python-package).

## Start your first project

1. Choose an agent in **Set up Chaathans**. Use your existing sign-in or follow the steps in **Settings → Agents**.
2. To follow GitHub activity, run `gh auth login` with the [GitHub CLI](https://cli.github.com/). Add your repository and choose a role. Chaathans watches for new activity from then on.
3. Start a project chat. Try asking, “Run the tests for this project and explain any failures.” Type `/side` followed by a question to ask about the code while the tests run.

## Learn more

- [Feature guide](https://github.com/adarshdigievo/chaathans/blob/main/docs/FEATURES.md) covers schedules, independent reviews, permissions and custom extensions.
- [Contributing](https://github.com/adarshdigievo/chaathans/blob/main/docs/CONTRIBUTING.md) explains how to build, test and package Chaathans.
- [Architecture](https://github.com/adarshdigievo/chaathans/blob/main/docs/ARCHITECTURE.md) follows a task from the local service to the agent and back.

Chaathans is available under the [MIT license](https://github.com/adarshdigievo/chaathans/blob/main/LICENSE).
