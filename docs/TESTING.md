# Test Chaathans

Start with the [build and test commands](CONTRIBUTING.md#test-your-changes). Run the checks below from the repository root unless a step names another directory.

## ACP permission checks

Run `uv run --locked pytest -q tests/test_approval_redaction.py` to exercise the permission handler and transport with disposable projects, synthetic credentials and local streams. No provider sign-in is needed.

Across providers, each permission request needs a nonblank string `toolCallId` and must belong to the active session and prompt. This applies to owner decisions and automatic approvals. An adapter that omits the ID receives a cancellation. An ID alone never authorizes a tool.

The tests verify that a pending choice is withdrawn when the action, remote tool identity, available permissions or patch changes before delivery. A replacement request cannot silently reuse a superseded input. Trailing tool output can still appear in Activity after a turn ends. It cannot authorize work in the next turn.

Run `uv run --locked pytest -q tests/test_approval_redaction.py -k "unmatched_tool_update or repeated_tool_call or followup_prompt or registry_prompt or reused_id or reused_tool_id"` to check these cases with simulated ACP traffic.

- Claude file inputs and Codex edit previews can arrive in a complete permission request. A progress update can withdraw a decision. Only a fresh `tool_call` with an ID unused in earlier prompts lets later updates supply missing inputs. If a retry omits a required input, the earlier queued approval must also be cancelled.
- When a new prompt reuses an ID, the permission request must include the action kind and complete input or patch. Buffered output and exit events still update the earlier action in Activity.
- Claude, Codex and registry agents must start each new action with a distinct ID within a prompt. Starting a second call with the same ID withdraws pending and queued approvals for that ID.
- The Copilot fixtures check that a follow-up prompt cannot inherit the previous prompt’s tool inputs. Registry fixtures also check the selected permission mode before dispatch.

The transport checks the selected mode again before sending a prompt. It withholds the prompt if the mode widened or a pending update prevents confirmation. Retry after pending updates finish. If the agent widened its mode, reconnect the chat first.

## Desktop and browser checks

To test a packaged macOS app while using your desktop, run the native preview check with a hidden window and a temporary profile:

```sh
CHAATHANS_TEST_OFFSCREEN=1 node desktop/scripts/smoke-preview.cjs \
  desktop/out/Chaathans-darwin-arm64/Chaathans.app/Contents/MacOS/Chaathans
```

The check starts its own local site, selects a test folder and closes that instance when it finishes. On macOS the hidden app cannot take keyboard focus. Offscreen mode requires a temporary profile.

Run `npm run smoke:agent-browser --prefix desktop` to trace a real Chromium exception from a minified bundle to its TypeScript source. Run `uv run --locked pytest -q tests/test_preview_services.py` to exercise preview crashes, restart policy, owner approval, deadlines, shutdown and recovery after reopening the host. Both tests use disposable local previews.

For the web client, run `npm test` in `ui` for Chromium, or `npm test -- --browser firefox` for Firefox. Both run headlessly. Install the matching browser first with `npx playwright install chromium` or `npx playwright install firefox` in the same directory. Firefox opens local previews in a separate tab. Electron and Chromium can show them inside the inspector.

Run `npm run smoke:registry --prefix desktop` with a local Docker engine to test a cloud agent. The check builds the wheel, opens Settings in headless Chromium, installs OpenCode from the official ACP registry, selects a free hosted model, sends two related arithmetic questions, and disconnects. The test containers have no host folders or account credentials mounted.

Test the real system capture picker and default-browser handoff separately when you want to see those windows.

## Unattended work

To verify unattended maintainer work locally, run the scheduler, approval and restart tests below. On macOS or Linux with Bubblewrap, the last suite also runs real offline checks in the OS sandbox. The tests use disposable folders and do not need a model account.

```sh
CHAATHANS_TEST_NATIVE_EXPERIMENT=1 uv run --locked pytest -q \
  tests/test_idle_maintainer.py tests/test_experiment_decisions.py \
  tests/test_experiment_checkout_decisions.py tests/test_experiment_recovery.py \
  tests/test_maintainer_experiment.py tests/test_experiment_shell.py tests/test_local_experiment_policy.py \
  tests/test_project_automation_proposals.py tests/test_followup_release_watch.py
```

## Try a sample project

Use a copy of [maintainer-lab](../examples/maintainer-lab) as your disposable project. On macOS, duplicate the folder in Finder. Open Chaathans, choose **Add project**, and select the copy. Start with Medium initiative.

| Try | What to look for |
| --- | --- |
| Create a notebook from chat | Ask “Add a workspace Markdown notebook named Field Notes to the sidebar.” Review the proposal, create a page and a subpage, then open it from another project. Ask for a different title font. The same pages should remain after you approve the change and reopen the app. |
| Preview notebook controls | Ask for a project notebook with buttons for the diff, files and a review draft. Choose **Try preview**, edit a sample page, close it and reopen. The sample resets. Approve, open a changed file in the diff, and create a review draft. The message waits for you to send it. |
| Opt a Contributor into experiments | Set workspace initiative to Medium. In a Contributor project, ask “Run local experiments here and keep my GitHub role.” Approve and open **Settings → Workspace → Local experiments**. The project should be eligible and its role should still read Contributor. Switch workspace initiative Off, then back to Medium to verify the saved choice. |
| Save a scheduled report | Give a scheduled instruction a result page in Field Notes. After it runs, open the source link under **Scheduled results**. It should open the matching checkpoint in its chat. Reopen the notebook and check that the entry appears once. |
| Continue a goal | In **Chat settings → Start a goal**, enter a task with a clear completion condition. Pause and resume it between turns. Quit and reopen the app, then select **Latest checkpoint** to inspect the work in the original chat. |
| Send a file | Choose **+ → Attach files** and select `example.json`. Ask which fields the file contains. While the agent works, attach `new-schema.json` to a second message and press Cmd/Ctrl+Enter. Each message should list its own file. |
| Switch projects | Open two projects. Visit **Watches** in one and **Files** in the other. Switch tabs and reload. Each project should reopen its last view. |
| Set a watch | Choose **Watches → New watch**, select the project, watch `schema.json`, and use `example.json` as the sample. Replace the contents of `schema.json` with `new-schema.json`. Run the check. Its evidence should identify the missing `version` field. |
| Get a second opinion | In **Settings → Agents**, choose a signed-in writer and add a named reviewer using an available model. Open a project chat and ask “Which field does the example lack? Cite the files.” The independent review appears in that chat with its own provider and result. |
| Import a plugin | In **Settings → Extensions**, import the copied `maintainer-kit` folder into your project. Find `spec-check` under **Skills** and enable it. Ask a Claude Code or Codex chat in that project to use it. Open **Maintainer runs** in the sidebar to see the task table. |
| Check memory and scope | Save the project rule “Include the tested filename in each result.” Start a new chat in that project and ask which reporting rule applies. Try a standalone chat to check the scope. |
| Try the Browser | In a project chat, open **Open a surface → Browser**, enter a URL and follow a link. Type another address without submitting it. Click the arrow leaving a square. Your default browser should open the page you were viewing. |
| Attach a screenshot | Open **Appshot**, choose a window or screenshot and redact part of the image. Add it to the chat draft, then inspect or remove the attachment before sending. |
| Connect search | In **Settings → Extensions → Connect SerpApi**, enter a key. Saving runs one test search. In a Claude or Codex chat, ask the native agent to read `serpapi://engines/google_light` for two accepted parameters. |
| Schedule work | Add a scheduled instruction to check the saved example. Use your timezone and `*/5 * * * *` for a five-minute test. Leave the host running. Once the result appears, pause or remove the watch. |
| Review a change | In a disposable Git project, ask the writer to draft staging one named file. Open **Review details** and inspect the branch and diff. Decline it and check `git status`. To exercise approval, request a fresh draft and approve that action. |
| Try a maintainer experiment | In your copy of `maintainer-lab`, set the project role to **Maintainer**, choose **High** in workspace settings, enable **Morning digest**, and select **Sleeping**. Leave the host running. The starter passes three of four cases in `eval.py`. Open the project chat from the bell or digest, inspect the change to `required_fields.py`, and apply or decline it. Run `python eval.py` in the copy to see the effect of your decision. You can also leave availability set to **Available** and wait for 30 minutes of project inactivity. |
| Try a proactive suggestion | In two chats, investigate a recurring compatibility check and leave a concrete follow-up. For chats in different projects, select both under **Settings → Workspace → Cross-project suggestions**. Leave the host running with a signed-in agent. On Medium it can check after 30 idle minutes. If an idea appears, follow its sources, then choose **Start draft**. Edit the request and reload the chat before sending. |
| Check a provider release | Set workspace initiative to High and turn on **Research provider releases**. After a completed chat becomes idle, Workspace settings shows whether the lookup found a source. When a release fits that task, open the suggestion, check the dated source, and inspect the proposed comparison before sending its draft. |

## Agents and permissions

**Provider differences.** In a disposable project, ask each signed-in agent to run the project's test command. Inspect the recorded call and exit status in Activity. Open the permission icon beside Attach. Codex and Claude offer Auto, Ask and Full access. For Copilot, wait for client discovery and check which modes the installed CLI supports. Projects that review file edits restrict Full access. Switch back to Auto and check the next turn. A scheduled job in the same chat uses its own permissions. [How the workspace handles permissions](ARCHITECTURE.md#reviews-and-approvals)

**Try a helper.** Add an on-request profile called “Source reader”. In a Claude or Codex project chat, ask “Have Source reader inspect schema.json and report the required fields. Use its answer in your reply.” Open the helper run in that chat to compare its evidence with the writer’s answer.

**Try parallel helpers.** Configure two named on-request reviewers. Ask the writer to have one inspect the schema and the other inspect its examples in parallel, then identify any disagreement. Each assignment has its own run in the original chat.

**Use another host.** Install the local wheel and run `chaathans serve`. The printed link signs in as the owner of that workspace. Its database, providers and schedules belong to that host. [Installation](../README.md#run-it)
