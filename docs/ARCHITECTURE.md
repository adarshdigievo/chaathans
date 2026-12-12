# Chaathans architecture

## Overview

A message, a scheduled task or a change on GitHub can start a run. The local Python service decides when to start it, which project it belongs to and which permissions apply. The coding agent chooses how to do the work. You can inspect each run in the desktop app or your browser.

```mermaid
flowchart LR
    UI["Desktop or browser"] <-->|Local API| Host["Python service"]
    Watch["Watch or schedule"] --> Host
    Host <-->|ACP| Agent["Coding agent"]
    Host <--> Records["SQLite and evidence files"]
    Agent --> Tools["Tools in the assigned workspace"]
```

The [React client](https://github.com/adarshdigievo/chaathans/blob/main/ui/src/App.tsx) talks to the [local API](../src/chaathans/api.py). The [host](../src/chaathans/host.py) saves the run before sending it to the selected agent. Both the desktop app and the browser read the same transcript, checks and pending decisions.

## A chat turn over ACP

1. **Send a message.** The [composer](https://github.com/adarshdigievo/chaathans/blob/main/ui/src/Chat.tsx) sends the text, attached files and agent selection. During a turn, Enter can steer the active agent. Cmd+Enter or Ctrl+Enter queues a separate turn with its own attachments.
2. **Start or resume a session.** The [agent runtime](../src/chaathans/agent_runtime.py) uses the Agent Client Protocol (ACP) to talk to the coding client or its adapter. It can reuse a session for later turns in the same chat and scope. A handoff starts a fresh session with selected context.
3. **Use tools.** The client manages the model conversation and calls the tools it can use in that workspace. The [ACP connection](../src/chaathans/acp_transport.py) carries prompts, tool events and questions. When a tool asks for permission, the host records the request and returns your answer.
4. **Record the result.** Chaathans matches updates to tool calls by ID. The transcript shows the events the client reports. Some clients also send a reasoning summary. Private model reasoning stays with the provider.

Available tools depend on the agent, adapter and [permission mode](../src/chaathans/permission_modes.py). For example, when a project requires reviewed edits, Copilot can work from source excerpts.

## Memory and evidence

| Record | Where it lives | How a later turn uses it |
| --- | --- | --- |
| Agent session | The coding client | The client manages conversation history and how it condenses older turns. A session can resume if the client supports it. |
| Visible chat | Chaathans | Claude Code and Codex can look up earlier decisions in visible chats in the project. Attach a chat yourself to share context from another project. |
| Saved instruction | [Workspace memory](../src/chaathans/memory.py) | You can edit or disable a rule and choose its scope. A rule such as “Add a regression test with each bug fix” can apply to a single project. |
| Run evidence | Local database and files | The run keeps the source revision, diff and checks together so a reviewer can see what the agent tested. |

An agent can suggest a rule. An issue description or a tool result cannot grant it new permissions.

## Watches and scheduled work

The host must be running on an awake computer. Closing the desktop window can leave the host running. Quitting the app stops it. Quiet hours defer notifications and leave decisions in **Needs you**. Background watches do not keep the computer awake.

- A [schedule](../src/chaathans/schedules.py) records the instruction, time zone and next occurrence. A watch records how far it has read through a source, such as a release feed.
- When a check is due, the host compares the new event with saved state. It filters duplicates and [queues a run](../src/chaathans/orchestration.py) with the instruction, project and source evidence. **Off** pauses automatic work.
- For GitHub, [project roles](../src/chaathans/role_watches.py) determine the repository and events to follow. The [GitHub reader](../src/chaathans/github_roles.py) tracks reviews of your own pull requests for both roles. Maintainer adds new issues and incoming pull request revisions.
- The agent chooses checks that fit the change and reports any gaps. You can open the resulting project chat from the notification or morning digest.

### Suggestions and experiments

At Medium or High initiative, a separate session can read excerpts from recent work and suggest follow-ups. Each suggestion links to the source chats. **Start draft** opens an editable request. You choose which projects it can consider together.

At High, Claude Code can research public releases in a separate session. Codex and Copilot use public release feeds. The planner looks for changes that affect recent work.

An [experiment](../src/chaathans/initiative.py) can start in an eligible idle project. The agent reads the project's instructions, manifests and scripts to select a test or benchmark. It can run the check in a [private copy](../src/chaathans/experiment_workspace.py), edit that copy and repeat the check. The [comparison](../src/chaathans/experiment_comparisons.py) records what improved, what regressed and what the agent could not measure. At High, you can allow an extra trial when the provider reports a fresh allowance reset.

## Reviews and approvals

A chat you start uses the project and access level you chose. An unattended review runs with limited credentials. A Git worktree separates files but shares repository metadata, so the host also restricts what the worker can access. The [Linux review worker](../src/chaathans/review_worker.py) can run checks on the recorded pull request revision without giving the reviewer your GitHub write credentials.

A writer can ask a named helper a question during a task. For an independent review, a [reviewer](../src/chaathans/reviewers.py) receives the recorded evidence and sends its findings back to the same chat. You can configure automatic reviewers or request one from the writer.

For example, if a Contributor watch receives a review comment, the agent checks the latest revision before preparing a fix. It can leave a patch and draft a reply. In **Needs you**, inspect the diff, destination and message. Applying a patch, committing it, pushing it and posting the reply are separate actions. Chaathans checks the pull request revision again before posting a review.

## Skills, tools and workspace extensions

In **Settings → Extensions**, enable a component for the whole workspace or for a project. A single plugin can include a skill, a tool server and a sidebar view.

| Component | Who runs it |
| --- | --- |
| [Agent skills](../src/chaathans/skill_files.py) | The agent reads `SKILL.md` files. Claude Code uses a session plugin. Codex and Copilot use session skills directories. |
| [Model Context Protocol servers](../src/chaathans/native_extensions.py) | In chats you start, Claude Code and Copilot receive server definitions during ACP setup. Codex reads a scoped `config.toml`. The client connects to the server and calls its tools. |
| [Workspace extensions](../src/chaathans/interface_extensions.py) | Chaathans renders views such as a Kanban board, handles previews and asks for approval before installing proposed changes. |

Watches and independent reviewers use separate profiles. Research schedules can use native search and the built-in SerpApi connection. When enabled, the native MCP client receives the SerpApi credential and reads the available search resources.

Updating a compatible coding client can change its own tools. A new protocol event or interface control may also require changes to the adapter or Chaathans.

## Desktop and storage

The [Electron app](https://github.com/adarshdigievo/chaathans/tree/main/desktop/app) starts the local service and handles windows, the isolated browser, window capture, opening an editor, sleep controls and desktop updates. The Python package serves the same workspace in a browser and has its own update path.

Each host has its own [SQLite store](../src/chaathans/store.py) for chats, instructions, schedules, device access and approvals. Evidence files live alongside the database and have content hashes. Pairing a device gives it access to the original host. Active sessions and project files stay on that host.

After a restart, the host reloads pending work, checks due watches and reconnects sessions where the coding client supports it. Interrupted runs remain visible. See [desktop setup](https://github.com/adarshdigievo/chaathans/blob/main/desktop/README.md#try-the-app) for the data directory on each platform.

## Related implementations and specifications

The original architecture review compared these implementations at the linked revisions.

| Project | Relevant design choices |
| --- | --- |
| T3 Code | The server uses adapters for [Codex](https://github.com/pingdotgg/t3code/blob/cf945982811a4a73863727f10541ab029437b419/apps/server/src/orchestration-v2/Adapters/CodexAdapterV2.ts#L88) and [Claude](https://github.com/pingdotgg/t3code/blob/cf945982811a4a73863727f10541ab029437b419/apps/server/src/orchestration-v2/Adapters/ClaudeAdapterV2.ts#L68). See [context transfer](https://github.com/pingdotgg/t3code/blob/cf945982811a4a73863727f10541ab029437b419/docs/orchestration-v2/thread-lineage-and-context-transfer.md), [scheduling](https://github.com/pingdotgg/t3code/blob/cf945982811a4a73863727f10541ab029437b419/apps/server/src/scheduling/Scheduler.ts), [permissions](https://github.com/pingdotgg/t3code/blob/cf945982811a4a73863727f10541ab029437b419/apps/server/src/orchestration-v2/Adapters/CodexAdapterV2.ts#L751) and [thread organization](https://github.com/pingdotgg/t3code/blob/cf945982811a4a73863727f10541ab029437b419/docs/user/thread-sidebar.md). |
| Pi | Pi runs its own [model and tool loop](https://github.com/earendil-works/pi/blob/780bf31fcaeb252fa9b68df3964c735eae75bde3/packages/agent/src/agent-loop.ts). It supports [branching sessions](https://github.com/earendil-works/pi/blob/780bf31fcaeb252fa9b68df3964c735eae75bde3/packages/coding-agent/docs/sessions.md), [skills](https://github.com/earendil-works/pi/blob/780bf31fcaeb252fa9b68df3964c735eae75bde3/packages/coding-agent/docs/skills.md) and [extensions](https://github.com/earendil-works/pi/blob/780bf31fcaeb252fa9b68df3964c735eae75bde3/packages/coding-agent/docs/extensions.md), including a [file trigger](https://github.com/earendil-works/pi/blob/780bf31fcaeb252fa9b68df3964c735eae75bde3/packages/coding-agent/examples/extensions/file-trigger.ts). |
| Agent Orchestrator | A [daemon](https://github.com/OrchestratorInc/agent-orchestrator/blob/81de505aa5e509c369c567efa605464b12950252/README.md#L36) assigns work to agents. Its implementation shows how it handles [recurring tasks](https://github.com/OrchestratorInc/agent-orchestrator/blob/81de505aa5e509c369c567efa605464b12950252/backend/internal/domain/automation.go#L27), [native thread IDs](https://github.com/OrchestratorInc/agent-orchestrator/blob/81de505aa5e509c369c567efa605464b12950252/backend/internal/adapters/chatdriver/codexappserver/driver.go#L535) and [read-only reviews](https://github.com/OrchestratorInc/agent-orchestrator/blob/81de505aa5e509c369c567efa605464b12950252/backend/internal/adapters/chatdriver/codexappserver/driver.go#L794). |

See [ACP session setup](https://agentclientprotocol.com/protocol/v1/session-setup) for connections and MCP server definitions, the [Agent Skills specification](https://agentskills.io/specification) for portable skill files and [Zed's external agents guide](https://zed.dev/docs/ai/external-agents) for another ACP client.
