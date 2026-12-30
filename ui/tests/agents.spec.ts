import { test as base, expect, type Locator, type Page } from "@playwright/test";
import { tabKey } from "./keyboard";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { once } from "node:events";
import { mkdtemp, mkdir, realpath, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

// Each test serves the built client from a real host with disposable data.
// Agent turns and the desktop bridge are fixtures: no provider account runs.
const root = fileURLToPath(new URL("../../", import.meta.url));
const python = resolve(
  root,
  process.platform === "win32"
    ? ".venv/Scripts/python.exe"
    : ".venv/bin/python",
);
const test = base.extend<{ workspace: { url: string; dir: string }; copilotHost: boolean }>({
  copilotHost: [false, {option:true}],
  workspace: async ({page,copilotHost}, use) => {
    await page.route("**/api/providers/*/options*", route => route.fulfill({json:{source:"unavailable",options:[],detail:"Fixture agent"}}));
    await page.route("**/api/allowances/*", route => route.fulfill({status:503, json:{detail:"No test subscription."}}));
    const dir = await mkdtemp(join(tmpdir(), "Chaathans UI "));
    const proc = spawn(
      python,
      [...(copilotHost ? [join(root,"ui/tests/fixtures/copilot_host.py")] : ["-m", "chaathans.cli"]),
       "serve", "--data-dir", join(dir, "state")],
      {
        cwd: root,
        env: { ...process.env, CHAATHANS_DESKTOP_CHILD: "1" },
        stdio: ["pipe", "pipe", "pipe"],
      },
    );
    const exit = once(proc, "exit");
    const lines = createInterface({ input: proc.stdout });
    try {
      const [line] = await Promise.race([
        once(lines, "line"),
        exit.then(() => {
          throw Error("Test host exited before listening");
        }),
      ]);
      await use({ url: JSON.parse(line).url, dir });
    } finally {
      // A running chat can poll while the fixture tears down. Finish request
      // interceptors before shutting down their upstream host.
      await page.unrouteAll({behavior: "wait"});
      await page.close();
      lines.close();
      proc.stdin.end();
      await exit;
      await rm(dir, { recursive: true, force: true });
    }
  },
});

type Json = Record<string, any>;
const stamp = new Date().toISOString();
const agents = [
  { id: "codex", name: "Codex", available: true, status: "ready" },
  { id: "claude", name: "Claude", available: true, status: "ready" },
  { id: "fixture", name: "Fixture agent", available: false, status: "signed_out" },
];
const run = (fields: Json) => ({
  origin: "user",
  status: "completed",
  title: "Fixture turn",
  summary: "",
  evidence: [],
  project_id: null,
  created_at: stamp,
  updated_at: stamp,
  ...fields,
});
/** Serve the host's real state with fixture agents and turns laid over it. */
async function overlay(page: Page, edit: (state: Json) => void) {
  await page.route("**/api/providers/*/options*", route => {
    const url = new URL(route.request().url());
    const agent = url.pathname.split("/").at(-2);
    const model = url.searchParams.get("model");
    const models = agent === "claude"
      ? [{value: "fixture-opus", name: "Fixture Opus"}, {value: "fixture-sonnet", name: "Fixture Sonnet"}]
      : agent === "codex" ? [{value: "fixture-gpt", name: "Fixture GPT"}] : [];
    return route.fulfill({json: {source: "live", detail: "", options: [
      {id: "model", category: "model", options: models},
      ...(agent === "claude" && model !== "fixture-sonnet" ? [{id: "effort", category: "thought_level",
        options: [{ group: "levels", options: [{value: "medium", name: "Medium"}, {value: "high", name: "High"}]}]}] : []),
    ]}});
  });
  await page.route("**/api/state", async (route) => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
    const state = await response.json();
    state.providers = agents.map(agent => ({...agent}));
    edit(state);
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json: state });
  });
}
const origin = (page: Page) => new URL(page.url()).origin;
function tonightDate(hoursAhead: number) {
  const date = new Date(Date.now() + hoursAhead * 3_600_000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

test("quiet mode stays visible and returns to Available, with optional evening reminders", async ({page, workspace}, info) => {
  await page.addInitScript(() => { (window as any).chaathansDesktop = {platform: "darwin"}; });
  await page.goto(workspace.url);
  const header = page.locator(".workbar");
  const available = header.getByRole("button", {name: "Availability · Available"});
  await expect(available).toHaveText("");
  await expect(available).toHaveAttribute("title", "Availability · Available");
  await expect(available.locator("svg.lucide-sun")).toBeVisible();
  const triggerWidth = (await available.boundingBox())!.width;
  await available.focus();
  await page.keyboard.press("Enter");
  const quiet = page.getByRole("dialog", {name: "Availability"});
  await expect(quiet.getByRole("status")).toHaveText("Available");
  await expect(quiet.getByLabel("Keep quiet")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(available).toBeFocused();
  await available.press("Space");
  await page.screenshot({path: info.outputPath("availability.png")});
  await quiet.getByLabel("Keep quiet").selectOption("1");
  await quiet.getByRole("button", {name: "Turn on quiet mode"}).click();
  const quietButton = header.getByRole("button", {name: /Availability · Quiet until/});
  await expect(quietButton.locator("svg.lucide-moon")).toBeVisible();
  await expect(quietButton).toHaveText("");
  expect((await quietButton.boundingBox())!.width).toBe(triggerWidth);
  const desktopViewport = page.viewportSize()!;
  await page.setViewportSize({width:390, height:844});
  await header.getByRole("button",{name:"More toolbar actions"}).click();
  await expect(quietButton).toBeInViewport({ratio:1});
  const prefs = (await hostState(page)).preferences;
  expect(Math.abs(Date.parse(prefs.availability_until) - Date.now() - 3_600_000)).toBeLessThan(60000);
  await quietButton.click();
  await expect(quiet.getByRole("status")).toHaveText(/^Quiet until /);
  await quiet.getByRole("button", {name: "Resume notifications"}).click();
  await header.getByRole("button",{name:"More toolbar actions"}).click();
  await expect(header.getByRole("button", {name: "Availability · Available"})).toBeVisible();
  await page.setViewportSize(desktopViewport);
  await page.getByRole("button", {name: "Settings", exact: true}).click();
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button", {name: "Workspace"}).click();
  await expect(page.locator(".settings-row").getByRole("button", {name: "Availability · Available"})).toHaveText("Available");
  await expect(page.getByRole("switch", {name: "Evening reminder"})).not.toBeChecked();
  await page.getByRole("switch", {name: "Evening reminder"}).click();
  await expect(page.getByText("Turn on Desktop notifications to receive reminders.")).toBeVisible();
  await page.getByRole("switch", {name:"Desktop notifications"}).click();
  await expect(page.getByRole("switch", {name:"Desktop notifications"})).toBeChecked();
  await page.getByLabel("Evening reminder time").fill("21:15");
  await page.getByRole("button", {name: "Save time"}).click();
  await expect.poll(async () => (await hostState(page)).preferences.evening_reminder_time).toBe("21:15");
});

test("notification sounds are independent of banners, can be previewed, and stay off after reload", async ({page, workspace}) => {
  const previews: string[] = [];
  await page.exposeFunction("recordSoundPreview", (kind: string) => { previews.push(kind); });
  await page.addInitScript(() => {
    (window as any).chaathansDesktop = {platform:"darwin", previewNotificationSound:(window as any).recordSoundPreview};
  });
  await page.goto(workspace.url + "#/settings");
  await section(page, "Workspace").click();
  const sounds = page.getByRole("combobox", {name:"Notification sounds"});
  const banners = page.getByRole("switch", {name:"Desktop notifications"});
  const input = page.getByRole("button", {name:"Preview input chime"});
  const completion = page.getByRole("button", {name:"Preview completion chime"});
  const saved = async () => (await hostState(page)).preferences.notification_sounds;
  await expect(sounds).toHaveValue("off");
  await expect(banners).not.toBeChecked();
  await expect(page.getByRole("group", {name:"Preview sounds"})).toHaveCount(0);

  await sounds.selectOption("input");
  await expect.poll(saved).toBe("input");
  await expect(completion).toHaveCount(0);
  await input.click();
  await sounds.selectOption("completion");
  await expect.poll(saved).toBe("completion");
  await expect(input).toHaveCount(0);
  await completion.click();
  await sounds.selectOption("both");
  await expect.poll(saved).toBe("both");
  await expect(input).toBeVisible();
  await expect(completion).toBeVisible();
  await expect(banners).not.toBeChecked();
  await page.setViewportSize({width:390, height:844});
  await expect.poll(() => fits(page)).toBe(true);
  expect(previews).toEqual(["input", "completion"]);

  await banners.click();
  await expect(banners).toBeChecked();
  await expect(sounds).toHaveValue("both");
  await sounds.selectOption("off");
  await expect.poll(saved).toBe("off");
  await page.reload();
  await page.getByRole("combobox", {name:"Settings section", exact:true}).selectOption("Workspace");
  await expect(sounds).toHaveValue("off");
  await expect(banners).toBeChecked();
  await expect(page.getByRole("group", {name:"Preview sounds"})).toHaveCount(0);
  expect(previews).toEqual(["input", "completion"]);
});

test("Tonight slash command previews scoped plans, schedules once and retains cancellation receipts", async ({page, workspace}, info) => {
  await overlay(page, state => { state.preferences.provider = "codex"; });
  await page.goto(workspace.url);
  const folder = join(workspace.dir, "SDK");
  await mkdir(folder);
  const project = await post(page, "/api/projects", {path: folder});
  for (const projectId of [null, project.id]) {
    await page.goto(origin(page) + "/#/new" + (projectId ? "?project=" + projectId : ""));
    const message = page.getByRole("textbox", {name: "Message", exact: true});
    const task = projectId ? "Review SDK changes" : "Compare public releases";
    await message.fill("/tonight " + task);
    await message.press("Enter");
    const form = page.getByRole("dialog", {name:"Plan tonight", exact:true});
    await expect(form.getByRole("textbox", {name:"Task", exact:true})).toHaveValue(task);
    await form.getByRole("combobox", {name:"Start", exact:true}).selectOption("later");
    const before = tonightDate(1);
    await form.getByLabel("Start at").fill(before);
    await form.getByLabel("End by").fill(tonightDate(2));
    await form.getByLabel("What should the agent report back?").fill("List sources.");
    await form.getByRole("button", {name:"Review plan"}).click();
    const review = page.getByRole("dialog", {name:"Review Tonight plan"});
    await expect(review).toContainText("List sources.");
    if (projectId) await page.screenshot({path:info.outputPath("tonight-plan.png")});
    await expect(review).toContainText(projectId ? "New chat in SDK" : "New one-off chat");
    await review.getByRole("button", {name:"Edit"}).click();
    await expect(form.getByLabel("Start at")).toHaveValue(before);
    await form.getByRole("button", {name:"Review plan"}).click();
    await review.getByRole("button", {name:"Confirm plan"}).click();
    await expect(page).toHaveURL(/#\/chat\?id=/);
    const chatId = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id");
    const list = await (await page.request.get(origin(page) + "/api/tonight")).json();
    expect(list.plans.filter((row:Json) => row.instruction === task)).toEqual([
      expect.objectContaining({chat_id:chatId, project_id:projectId, status:"scheduled", digest_instruction:"List sources.", keep_awake:false}),
    ]);
    await page.getByRole("button", {name:"Availability · Available"}).click();
    await page.getByRole("button",{name:"Morning digest & plans"}).click();
    const record = page.getByRole("region", {name:"Tonight plans"}).getByRole("article").filter({hasText:task});
    await expect(record.getByText("Scheduled", {exact:true})).toBeVisible();
    await record.getByRole("button", {name:"Cancel plan"}).click();
    await page.getByRole("dialog", {name:"Cancel this plan?"}).getByRole("button", {name:"Cancel plan"}).click();
    await expect(record.getByText("Cancelled", {exact:true})).toBeVisible();
    await expect(record).toContainText("You cancelled this plan.");
    await record.getByRole("button", {name:"Open chat"}).click();
    await expect(page).toHaveURL(new RegExp("id=" + chatId));
  }
});

test("evening notification opens an editable plan without starting work", async ({page, workspace}) => {
  await page.goto(workspace.url + "#/digest?message=tonight");
  const form = page.getByRole("dialog", {name:"Plan tonight", exact:true});
  await expect(form.getByLabel("Task", {exact:true})).toBeFocused();
  await form.getByRole("button", {name:"Cancel"}).click();
  await expect(page).toHaveURL(/#\/digest$/);
  await page.reload();
  await expect(page.getByRole("heading", {name:"Morning digest", exact:true})).toBeVisible();
  await expect(form).toHaveCount(0);
  expect((await (await page.request.get(origin(page) + "/api/tonight")).json()).plans).toEqual([]);
});

test("Tonight keeps long destination lists compact and schedules the selected project", async ({page, workspace}, info) => {
  await overlay(page, state => {
    for (let i = 1; i <= 48; i++) state.projects.push({id:"picker-" + i, name:"Project " + i, path:"/projects/" + i});
  });
  await page.goto(workspace.url);
  const name = "Long-project-name-".repeat(5) + "SDK";
  const folder = join(workspace.dir, name);
  await mkdir(folder);
  const project = await post(page, "/api/projects", {path:folder});
  const plannerUrl = origin(page) + "/#/digest?message=tonight";
  await page.goto("about:blank");
  await page.goto(plannerUrl);
  const form = page.getByRole("dialog", {name:"Plan tonight"});
  const trigger = form.getByRole("button", {name:/^Work in /});
  await expect(trigger).toContainText("New one-off chat");
  const task = form.getByPlaceholder("What should your agent work on?");
  await task.fill("Check the SDK");
  const list = form.getByRole("listbox", {name:"Destinations"});
  const search = form.getByRole("combobox", {name:"Search destinations"});
  for (const width of [1100,390]) {
    await page.setViewportSize({width,height:740});
    await page.emulateMedia({colorScheme:width === 390 ? "dark" : "light"});
    expect((await trigger.boundingBox())!.width).toBeLessThan((await task.boundingBox())!.width * .75);
    await trigger.click();
    await expect(search).toBeFocused();
    await expect(list.getByRole("option")).toHaveCount(50);
    expect(await list.evaluate(el => el.clientHeight < 200 && el.scrollHeight > el.clientHeight && el.scrollWidth === el.clientWidth)).toBe(true);
    await page.screenshot({path:info.outputPath("destinations-" + width + ".png")});
    await search.fill("does-not-exist");
    await expect(form.getByRole("status")).toContainText("No matching destinations");
    await search.press("Enter");
    await search.press("Escape");
    await expect(trigger).toBeFocused();
    await expect(trigger).toContainText("New one-off chat");
  }
  await trigger.press("ArrowDown");
  await search.fill("Project 47");
  await list.getByRole("option", {name:"Project 47", exact:true}).click();
  await expect(trigger).toContainText("Project 47");
  await trigger.click();
  await search.fill("sdk");
  await expect(list.getByRole("option")).toHaveCount(1);
  await search.press("Enter");
  await expect(trigger).toContainText(name);
  expect(await form.evaluate(el => el.scrollWidth === el.clientWidth)).toBe(true);
  await form.getByRole("combobox", {name:"Start", exact:true}).selectOption("later");
  await form.getByLabel("Start at").fill(tonightDate(1));
  await form.getByLabel("End by").fill(tonightDate(2));
  await form.getByRole("button", {name:"Review plan"}).click();
  const review = page.getByRole("dialog", {name:"Review Tonight plan"});
  await expect(review).toContainText("New chat in " + name);
  await review.getByRole("button", {name:"Confirm plan"}).click();
  await expect(review).toHaveCount(0);
  const plans = await (await page.request.get(origin(page) + "/api/tonight")).json();
  expect(plans.plans).toEqual([expect.objectContaining({project_id:project.id, status:"scheduled"})]);
});

test.describe("daylight-saving transitions", () => {
  test.use({timezoneId:"America/New_York"});
  test("quiet mode and Tonight reject the missing spring-forward hour", async ({page, workspace}) => {
    await page.clock.setFixedTime(new Date("2027-03-13T18:00:00-05:00"));
    await page.goto(workspace.url);
    await page.getByRole("button", {name:"Availability · Available"}).click();
    const quiet = page.getByRole("dialog", {name:"Availability"});
    await quiet.getByLabel("Keep quiet").selectOption("custom");
    await quiet.getByLabel("Return to Available").fill("2027-03-14T02:30");
    await quiet.getByRole("button", {name:"Turn on quiet mode"}).click();
    await expect(quiet.getByRole("alert")).toContainText("That local time does not exist.");
    await quiet.getByRole("button", {name:"Plan tonight"}).click();
    const plan = page.getByRole("dialog", {name:"Plan tonight"});
    await plan.getByRole("textbox", {name:"Task", exact:true}).fill("Review public updates");
    await plan.getByLabel("End by").fill("2027-03-14T02:30");
    await plan.getByRole("button", {name:"Review plan"}).click();
    await expect(plan.getByRole("alert")).toContainText("That local time does not exist.");
    await plan.getByLabel("End by").fill("2027-03-14T03:30");
    await plan.getByRole("button", {name:"Review plan"}).click();
    await expect(page.getByRole("dialog", {name:"Review Tonight plan"})).toBeVisible();
  });
});

test("Tonight receipts open the specific approval and native question", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Check a release"});
  const turn = run({id:"tonight-question", title:"Release check", chat_id:chat.id, status:"waiting",
    question:{id:"which-release",kind:"question",message:"Which release should I check?"}});
  const approval = {id:"tonight-decision",status:"pending",title:"Apply release note",description:"Add the note.",
    path:"release.md",content:"New entry",chat_id:chat.id,run_id:"tonight-finished"};
  await overlay(page, state => { state.approvals.push(approval); state.runs.push(turn); });
  await page.route("**/api/tonight", route => route.fulfill({json:{host:"Test host",plans:[
    {id:"a",title:"Completed task",starts_at:stamp,ends_at:stamp,status:"completed",chat_id:chat.id,
      run_id:"tonight-finished",pending_approval_id:approval.id,pending_approvals:1},
    {id:"b",title:"Waiting task",starts_at:stamp,ends_at:stamp,status:"waiting",chat_id:chat.id,run_id:turn.id},
  ]}}));
  await page.goto(origin(page) + "/#/digest");
  await page.getByRole("button", {name:"Needs you · 1",exact:true}).click();
  await expect(page.getByRole("button", {name:/Apply release note.*Hide details/})).toHaveAttribute("aria-expanded", "true");
  await page.goto(origin(page) + "/#/digest");
  await page.getByRole("button", {name:"Open request in chat",exact:true}).click();
  await expect(page).toHaveURL(new RegExp("id=" + chat.id + "&decision=question%3Atonight-question%3Awhich-release"));
});
test("workspace reconnect commands run interactively and keep their result when the request clears", async ({page,workspace}, info) => {
  let recovered = false, checks = 0;
  await overlay(page, state => {
    state.providers = state.providers.map((provider:Json) => provider.id === "claude" && !recovered ? {
      ...provider, available:false, status:"signed_out", auth_recovery:{since:stamp,command:"claude auth login"},
      signin_action:{id:"claude.signin",command:"claude auth login",runnable:true},
    } : provider);
  });
  await page.route("**/api/providers/claude/check-sign-in", route => {
    checks++; recovered = true;
    return route.fulfill({json:{connected:true}});
  });
  await page.addInitScript(() => {
    const calls:unknown[][] = [];
    let finish:(value:{data:string;ended:boolean;exitCode:number})=>void;
    (window as any).__shellCalls = calls;
    (window as any).chaathansDesktop = {
      platform:"darwin",
      async startActionTerminal(...args:unknown[]) { calls.push(["start", ...args]);return {id:"fixture-terminal"}; },
      readShell:() => new Promise(resolve => {finish=resolve;}),
      async writeShell(id:string, event:{type:string;data?:string}) {
        if (event.type==="input") {calls.push(["input", id, event.data]);finish({data:btoa("Connected"),ended:true,exitCode:0});}
      },
      async closeShell(id:string) {calls.push(["close", id]);},
    };
    Object.defineProperty(navigator,"clipboard",{value:{writeText:async(text:string)=>calls.push(["copy",text])}});
  });
  await page.goto(workspace.url + "#/approvals?id=signin-claude");
  const main=page.getByRole("main");
  await expect(main.getByText("Workspace sign-in")).toBeVisible();
  await expect(main.locator(".command-line code")).toHaveText("claude auth login");
  await main.getByRole("button",{name:"Copy command"}).click();
  const calls = () => page.evaluate(()=>(window as any).__shellCalls as unknown[][]);
  expect(await calls()).toEqual([["copy","claude auth login"]]);
  await page.evaluate(()=>{ document.documentElement.dataset.theme="dark"; });
  await main.getByRole("heading",{name:"Needs you"}).focus();
  await page.screenshot({path:info.outputPath("reconnect-dark.png")});
  await page.setViewportSize({width:390,height:780});
  expect(await fits(page)).toBe(true);
  await page.screenshot({path:info.outputPath("reconnect-narrow.png")});
  await main.getByRole("button",{name:"Run in terminal"}).click();
  const terminal=page.getByRole("dialog",{name:"Sign in to Claude"});
  await expect(terminal.getByRole("button",{name:"Stop command",exact:true})).toBeVisible();
  expect(await fits(page)).toBe(true);
  expect((await calls())[1]).toEqual(["start","claude.signin",expect.any(Number),expect.any(Number),"claude auth login"]);
  await terminal.getByRole("button",{name:"Close",exact:true}).click();
  await terminal.getByRole("button",{name:"Keep running"}).click();
  expect((await calls()).length).toBe(2);
  await terminal.locator(".xterm-helper-textarea").focus();
  await page.keyboard.press("Enter");
  await expect(terminal.getByText("Command completed.")).toBeVisible();
  await expect.poll(()=>checks).toBe(1);
  await terminal.getByRole("button",{name:"Done"}).click();
  await expect(terminal).toHaveCount(0);
  await expect(main.getByRole("heading",{name:"All caught up"})).toBeVisible();
});
test("CLI updates stay in the workspace while switching to chat, and refresh after success", async ({page,workspace},info)=>{
  let checks=0;
  const codex={provider:"codex",installed_version:"1.0",latest_version:"2.0",status:"update_available",
    channel:"latest",url:"https://developers.openai.com/codex/cli/",update_action:{id:"codex.update",command:"codex update",runnable:true}};
  const copilot={...codex,provider:"copilot",update_action:{id:"copilot.update",command:"brew upgrade --cask copilot-cli",runnable:true}};
  const report={checked_at:stamp,agents:[codex,copilot]};
  await page.route("**/api/agents/updates",route=>route.fulfill({json:report}));
  await page.route("**/api/agents/updates/check",route=>{
    checks++;
    report.agents[0]={...codex,installed_version:"2.0",status:"current"};
    return route.fulfill({json:report});
  });
  await page.addInitScript(()=>{
    const fixture=(window as any).updateFixture={starts:[] as string[],closes:[] as string[],finish:{} as Record<string,(code:number)=>void>};
    const started = new Set<string>();
    (window as any).chaathansDesktop={
      platform:"darwin",
      startActionTerminal:async(id:string,_cols:number,_rows:number,expected:string)=>{
        fixture.starts.push(id+" "+expected);
        return {id};
      },
      readShell:async(id:string)=>{
        if (!started.has(id)) {
          started.add(id);
          return {ended:false,data:btoa(id==="codex.update" ? "Downloading Codex 2.0\r\n" : "Downloading Copilot\r\n")};
        }
        return new Promise(resolve=>{fixture.finish[id]=(exitCode:number)=>resolve({ended:true,exitCode,data:btoa("Finished")});});
      },
      writeShell:async()=>{},
      closeShell:async(id:string)=>{fixture.closes.push(id);fixture.finish[id]?.(1);},
    };
  });
  await page.setViewportSize({width:1120,height:720});
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  const progress=page.getByRole("region",{name:"Codex update",exact:true});
  const copilotProgress=page.getByRole("region",{name:"GitHub Copilot update",exact:true});
  const show=progress.getByRole("button",{name:"Show output"});
  await expect(page.getByRole("button",{name:"Update Codex"})).toBeInViewport();
  await page.screenshot({path:info.outputPath("cli-settings.png")});
  await page.getByRole("button",{name:"Update Codex"}).click();
  await expect(show).toHaveAttribute("aria-expanded","false");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("button",{name:"Updating Codex"})).toBeDisabled();
  await page.getByRole("button",{name:"Update GitHub Copilot"}).click();
  await page.getByRole("button",{name:/^New chat/}).first().click();
  const editor=page.locator(".composer textarea").first();
  await editor.fill("Keep working during an update");
  await expect.poll(()=>page.evaluate(()=>Object.keys((window as any).updateFixture.finish).length)).toBe(2);
  await expect(editor).toBeFocused();
  await expect(progress).toContainText("Updating Codex");
  await page.screenshot({path:info.outputPath("cli-chat.png")});
  await show.click();
  await expect(progress.getByRole("button",{name:"Stop command"})).toBeInViewport();
  await expect(editor).toBeInViewport();
  await expect(progress.locator(".xterm-rows")).toContainText("Downloading Codex 2.0");
  await page.screenshot({path:info.outputPath("cli-output.png")});
  await progress.getByRole("button",{name:"Hide output"}).click();
  await editor.focus();
  await page.keyboard.type(".");
  expect(await page.evaluate(()=>{const {starts,closes}=(window as any).updateFixture;return {starts,closes};}))
    .toEqual({starts:["codex.update codex update","copilot.update brew upgrade --cask copilot-cli"],closes:[]});
  await page.evaluate(()=>(window as any).updateFixture.finish["codex.update"](0));
  await expect(progress).toContainText("Codex update completed");
  await expect.poll(()=>checks).toBe(1);
  await expect(editor).toBeFocused();
  await expect(editor).toHaveValue("Keep working during an update.");
  await page.goBack();
  await expect(page.locator(".agent-version").filter({hasText:"Codex"})).toContainText("Up to date");
  await expect(page.getByRole("button",{name:"Updating GitHub Copilot"})).toBeDisabled();
  await progress.getByRole("button",{name:"Dismiss update result"}).click();
  await copilotProgress.getByRole("button",{name:"Show output"}).click();
  await expect(copilotProgress.locator(".xterm-rows")).toContainText("Downloading Copilot");
  await page.setViewportSize({width:390,height:620});
  await page.evaluate(()=>{document.documentElement.dataset.theme="dark";});
  await expect(copilotProgress.getByRole("button",{name:"Stop command"})).toBeInViewport();
  expect(await fits(page)).toBe(true);
  await page.screenshot({path:info.outputPath("cli-narrow-output.png")});
  await copilotProgress.getByRole("button",{name:"Stop command"}).click();
  await expect(copilotProgress).toContainText("GitHub Copilot update stopped");
  await expect(page.getByRole("button",{name:"Update GitHub Copilot"})).toBeEnabled();
  expect(checks).toBe(1);
});

test("an unsuccessful CLI update keeps its instructions and never opens the sign-in flow", async ({page,workspace}) => {
  let checks=0;
  const report = {checked_at:stamp,agents:[{provider:"codex",installed_version:"1.0",latest_version:"2.0",status:"update_available",
    channel:"latest",url:"https://developers.openai.com/codex/cli/",update_action:{id:"codex.update",command:"codex update",runnable:true}}]};
  await page.route("**/api/agents/updates",route=>route.fulfill({json:report}));
  await page.route("**/api/agents/updates/check",route=>{checks++;return route.fulfill({json:report});});
  await page.addInitScript(()=>{(window as any).chaathansDesktop={
    platform:"darwin",
    startActionTerminal:async(id:string,_cols:number,_rows:number,expected:string)=>{
      if (id!=="codex.update" || expected!=="codex update") throw Error("Wrong command");
      return {id:"fixture-update"};
    },
    readShell:async()=>({data:btoa("Update failed"),ended:true,exitCode:7}),
    writeShell:async()=>{}, closeShell:async()=>{},
  };});
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  const updates = page.locator("details").filter({has:page.locator("summary").filter({hasText:"CLI updates"})});
  await updates.getByRole("button",{name:"Update Codex"}).click();
  const terminal=page.getByRole("region",{name:"Codex update"});
  await expect(terminal).toContainText("Codex update failed");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await terminal.getByRole("button",{name:"Show output"}).click();
  await expect(terminal.getByText("Command exited with code 7.")).toBeVisible();
  await terminal.getByRole("button",{name:"Dismiss update result"}).click();
  await expect(terminal).toHaveCount(0);
  await expect(updates.getByRole("button",{name:"Update Codex"})).toBeEnabled();
  await expect(updates.locator(".command-line code")).toHaveText("codex update");
  expect(checks).toBe(0);
});

test("a concurrent check cannot erase instructions when an updater fails", async ({page,workspace})=>{
  const agents=["claude","codex"].map(provider=>({provider,status:"update_available",installed_version:"1.0.0",
    latest_version:"2.0.0",channel:"latest",url:"https://example.invalid",
    update_action:{id:provider+".update",command:provider+" update",runnable:true}}));
  let checks=0;
  await page.route("**/api/agents/updates",route=>route.fulfill({json:{checked_at:stamp,agents}}));
  await page.route("**/api/agents/updates/check",route=>{
    const claude = {...agents[0],status:"current",installed_version:"2.0.0"};
    // The first check runs while Codex is replacing its executable.
    // The registry is still down on the retry, but we can read the local version.
    const local = {...agents[1],installed_version:"1.1.0",channel:"beta",
      status:"unknown",latest_version:null,update_action:undefined};
    const rows = ++checks===1 ? [claude] : [claude, checks===2 ? local : agents[1]];
    return route.fulfill({json:{checked_at:stamp,agents:rows}});
  });
  await page.addInitScript(()=>{
    const finish:Record<string,(code:number)=>void> = {};
    (window as any).finishUpdates=finish;
    (window as any).chaathansDesktop={
      platform:"darwin", startActionTerminal:async(id:string)=>({id}),
      readShell:(id:string)=>new Promise(resolve=>{
        finish[id]=(exitCode:number)=>resolve({data:"",ended:true,exitCode});
      }), writeShell:async()=>{}, closeShell:async()=>{},
    };
  });
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  await page.getByRole("button",{name:"Update Codex"}).click();
  await page.getByRole("button",{name:"Update Claude"}).click();
  await expect.poll(()=>page.evaluate(()=>Object.keys((window as any).finishUpdates).length)).toBe(2);
  await page.evaluate(()=>(window as any).finishUpdates["claude.update"](0));
  await expect(page.getByText("Claude update completed")).toBeVisible();
  const instructions=page.locator(".agent-version").filter({hasText:"Codex"});
  await expect(instructions.locator("code")).toHaveText("codex update");
  await expect(instructions.getByRole("button",{name:"Updating Codex"})).toBeDisabled();
  // Read another section with keyboard focus still on the CLI summary.
  const summary=page.locator("#agent-updates summary");
  await summary.focus();
  await page.locator(".page-scroll").evaluate(el=>el.scrollTop=0);
  await expect(summary).not.toBeInViewport();
  await page.evaluate(()=>(window as any).finishUpdates["codex.update"](7));
  await expect(page.getByText("Codex update failed")).toBeVisible();
  await expect(summary).not.toBeInViewport();
  await expect(instructions.locator(".agent-version-numbers")).toContainText("1.1.0");
  await expect(instructions.getByText("beta")).toBeVisible();
  await expect(instructions.locator("code")).toHaveText("codex update");
  await expect(instructions.getByRole("button",{name:"Update Codex"})).toHaveCount(0);
  expect(checks).toBe(2);
  const result=page.getByRole("region",{name:"Codex update",exact:true});
  await result.getByRole("button",{name:"Dismiss update result"}).click();
  await expect(result).toHaveCount(0);
  await expect(instructions.locator("code")).toHaveText("codex update");
  await expect(instructions.getByRole("button",{name:"Update Codex"})).toHaveCount(0);
  await page.getByRole("button",{name:"Check now",exact:true}).click();
  await expect(instructions.getByRole("button",{name:"Update Codex"})).toBeEnabled();
  expect(checks).toBe(3);
});

test("a second CLI can finish during verification and a zero exit alone does not confirm the update", async ({page,workspace})=>{
  const agents=["claude","codex"].map(provider=>({provider,status:"update_available",installed_version:"1.0.0",
    latest_version:"2.0.0",channel:"latest",url:"https://example.invalid",
    update_action:{id:provider+".update",command:provider+" update",runnable:true}}));
  let checks=0, release!:()=>void;
  const firstCheck=new Promise<void>(done=>{release=done;});
  await page.route("**/api/agents/updates",route=>route.fulfill({json:{checked_at:stamp,agents}}));
  await page.route("**/api/agents/updates/check",async route=>{
    if (++checks===1) await firstCheck;
    else agents[1]={...agents[1],status:"current",installed_version:"2.0.0"};
    await route.fulfill({json:{checked_at:stamp,agents}});
  });
  await page.addInitScript(()=>{(window as any).chaathansDesktop={
    platform:"darwin", startActionTerminal:async(id:string)=>({id}),
    readShell:async()=>({data:"",ended:true,exitCode:0}), writeShell:async()=>{}, closeShell:async()=>{},
  };});
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  try {
    await page.getByRole("button",{name:"Update Claude"}).click();
    await expect.poll(()=>checks).toBe(1);
    await page.getByRole("button",{name:"Update Codex"}).click();
    await expect(page.getByText("Checking Codex version…")).toBeVisible();
    expect(checks).toBe(1);
  } finally { release(); }
  await expect(page.getByText("Claude still has an update available")).toBeVisible();
  await expect(page.getByRole("button",{name:"Update Claude"})).toBeEnabled();
  await expect(page.getByText("Codex update completed")).toBeVisible();
  await expect(page.getByRole("button",{name:"Update Codex"})).toHaveCount(0);
  expect(checks).toBe(2);
});

test("one sign-in request links the inbox and affected chat and clears after reconnecting the native client", async ({page,workspace})=>{
  let required = false;
  let recovered = false;
  let chatId = "";
  await overlay(page,state=>{
    state.providers = state.providers.map((p:Json)=>p.id === "codex" ? {
      ...p, available:!required, status:required ? "signed_out" : "ready",
      ...(required ? {auth_recovery:{since:stamp,command:"codex login",chat_id:chatId}} : {}),
    } : p);
  });
  await page.route("**/api/providers/codex/check-sign-in",r=>{
    expect(r.request().postDataJSON()).toEqual({});
    if (!recovered) return r.fulfill({status:409,json:{detail:"The local client is still signed out."}});
    required = false;
    return r.fulfill({json:{connected:true}});
  });
  await page.goto(workspace.url);
  await expect(page.getByRole("textbox", {name:"Message", exact:true})).toBeVisible();
  chatId = (await post(page,"/api/chats",{title:"Release checks",provider:"codex"})).id;
  const other = await post(page,"/api/chats",{title:"Notes",provider:"claude"});
  required = true;
  await page.goto(origin(page)+"/#/approvals");
  await page.reload();
  const inbox=page.getByRole("main");
  const row=inbox.getByRole("button",{name:/Agent sign-in.*Reconnect Codex/});
  await expect(row).toHaveCount(1);
  await expect(row).toHaveAttribute("aria-expanded","false");
  const chatRow = page.getByRole("group",{name:"One-off chats",exact:true}).getByRole("button",{name:"Release checks",exact:true});
  await chatRow.click();
  await expect(page).toHaveURL(origin(page)+"/#/chat?id="+chatId);
  await expect(page.getByRole("region",{name:"Chat transcript"})).toBeVisible();
  await expect(page.locator(".compose-wrap").getByRole("group",{name:"Reconnect Codex"})).toBeVisible();
  await page.goBack();
  await row.click();
  await expect(inbox.locator("code",{hasText:"codex login"})).toBeVisible();
  await inbox.getByRole("button",{name:"Open chat",exact:true}).click();
  await expect(page).toHaveURL(new RegExp(chatId));
  const prompt=page.locator(".compose-wrap").getByRole("group",{name:"Reconnect Codex"});
  await expect(prompt.getByRole("textbox")).toHaveCount(0);
  await prompt.getByRole("button",{name:"Check sign-in"}).click();
  await expect(prompt.getByRole("alert")).toHaveText("The local client is still signed out.");
  await page.goto(origin(page)+"/#/chat?id="+other.id);
  await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeVisible();
  await expect(prompt).toHaveCount(0);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  const client=page.getByRole("list",{name:"Local coding clients"}).getByRole("group",{name:"Reconnect Codex"});
  await expect(client.locator("code")).toHaveText("codex login");
  recovered = true;
  await client.getByRole("button",{name:"Check sign-in"}).click();
  await expect(client).toHaveCount(0);
  await page.goto(origin(page)+"/#/approvals");
  await expect(page.getByRole("heading",{name:"All caught up"})).toBeVisible();
  await page.goto(origin(page)+"/#/chat?id="+chatId);
  await expect(prompt).toHaveCount(0);
});
test("computer settings records, cancels and clears an appshot shortcut without losing it on conflict", async ({page,workspace},info) => {
  await page.addInitScript(() => {
    const result = () => {
      const shortcut = localStorage.getItem("fixture-appshot-shortcut");
      return {shortcut, shortcutActive:!!shortcut, shortcutError:null, screenPermission:"granted"};
    };
    (window as any).chaathansDesktop = {
      platform:"darwin", getAppshotSettings:async()=>result(), async setAppshotShortcut(key:string|null) {
        if (key === "Alt+K") throw new Error("Already in use");
        if (key) localStorage.setItem("fixture-appshot-shortcut",key);
        else localStorage.removeItem("fixture-appshot-shortcut");
        return result();
      },
    };
  });
  await page.goto(workspace.url);
  const open = async () => {
    await page.evaluate(() => { location.hash = "#/settings"; });
    await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser",exact:true}).click();
  };
  await open();
  const set=page.getByRole("button",{name:"Set appshot shortcut",exact:true});
  await set.click();
  await page.keyboard.press("Escape");
  await expect(set).toBeVisible();
  await set.click();
  await page.keyboard.press("Control+Shift+Y");
  const change=page.getByRole("button",{name:"Change appshot shortcut",exact:true});
  await expect(change).toHaveText(/Y/);
  await change.click(); await page.keyboard.press("Alt+K");
  await expect(page.getByRole("alert")).toContainText("Already in use");
  await expect(change).toHaveText(/Y/);
  await page.reload();
  await open();
  await expect(change).toHaveText(/Y/);
  await page.screenshot({path:info.outputPath("computer-browser-desktop.png")});
  await page.getByRole("button",{name:"Clear",exact:true}).click();
  await expect(set).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await expect(set).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({path:info.outputPath("computer-browser-narrow.png")});
});

test("browser and computer setup use the native MCP catalog without enabling a server implicitly", async ({page,workspace}) => {
  await page.addInitScript(() => { (window as any).chaathansDesktop={platform:"darwin"}; });
  await page.goto(workspace.url);
  await page.evaluate(() => { location.hash = "#/settings"; });
  const setup = page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser"});
  await setup.click();
  await page.getByRole("button",{name:"Set up computer tools"}).click();
  const dialog=page.getByRole("dialog");
  await expect(dialog.getByLabel("Server template")).toHaveValue("Peekaboo");
  await expect(dialog.getByLabel("Server configuration (JSON)")).toHaveValue(/peekaboo/);
  await dialog.getByRole("button",{name:"Cancel"}).click();
  await setup.click();
  await page.getByRole("button",{name:"Set up browser tools"}).click();
  await expect(dialog.getByLabel("Name",{exact:true})).toHaveValue("Playwright");
  await dialog.getByRole("button",{name:"Save disabled",exact:true}).click();
  await expect(dialog).toHaveCount(0);
  await expect.poll(async()=>{
    const {extensions} = await (await page.request.get(origin(page)+"/api/state", {headers:{"X-Chaathans-View":"summary"}})).json();
    return extensions.filter((ext:any)=>ext.name==="Playwright").map((ext:any)=>({enabled:ext.enabled,config:ext.config}));
  }).toMatchObject([{enabled:false,config:{command:"npx",args:["-y","@playwright/mcp","--isolated"]}}]);
  await setup.click();
  await page.getByRole("button",{name:"Set up browser tools"}).click();
  await expect(page.getByRole("button",{name:"Test connection"})).toBeVisible();
  await expect(dialog).toHaveCount(0);
});

test("appearance previews, saves and restores the three fonts on a real host", async ({page, workspace}) => {
  await page.goto(workspace.url);
  await page.evaluate(() => { location.hash = "#/settings"; });
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button",{name:"Appearance"}).click();
  await page.getByRole("textbox", {name:"Interface font",exact:true}).or(page.getByRole("combobox", {name:"Interface font",exact:true})).fill("Georgia");
  await page.getByRole("combobox", {name:"Interface font size"}).selectOption("18");
  await page.getByRole("combobox", {name:"Chat font size"}).selectOption("24");
  await page.getByRole("combobox", {name:"Code and terminal font size"}).selectOption("19");
  const preview = page.getByLabel("Font preview");
  await expect(preview.locator("strong")).toHaveCSS("font-size","18px");
  await expect(preview.locator("span")).toHaveCSS("font-size","24px");
  await expect(preview.locator("code")).toHaveCSS("font-size","19px");
  await page.getByRole("button",{name:"Apply fonts"}).click();
  await expect(page.locator("html")).toHaveCSS("font-size","18px");
  await page.reload();
  await expect(page.locator("html")).toHaveCSS("font-family",/Georgia/);
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button",{name:"Appearance"}).click();
  await page.getByRole("button",{name:"Reset fonts"}).click();
  await expect(page.locator("html")).toHaveCSS("font-size","13px");
});

test("settings section icons and labels line up in narrow workspaces", async ({page,workspace},info) => {
  await page.setViewportSize({width:664,height:830});
  await page.goto(workspace.url+"#/settings");
  const nav = page.getByRole("navigation",{name:"Settings sections"});
  const browser = nav.getByRole("button",{name:"Computer & browser"});
  await browser.click();
  await expect(browser).toHaveAttribute("aria-current","page");
  await page.screenshot({path:info.outputPath("settings-narrow.png")});
  async function measure() {
    return nav.locator(":scope > button").evaluateAll(buttons => buttons.map(button => {
      const icon = button.querySelector("svg")!;
      const range = document.createRange();
      range.setStartAfter(icon);
      range.setEnd(button,button.childNodes.length);
      const lines = Array.from(range.getClientRects());
      return {icon:icon.getBoundingClientRect().left, labels:lines.map(line=>line.left),
        overflow:button.scrollWidth > button.clientWidth + 1};
    }));
  }
  const normal = await measure();
  expect(normal.every(row=>row.labels.length === 1 && !row.overflow)).toBe(true);
  await nav.getByRole("button",{name:"Appearance"}).click();
  await page.getByRole("combobox",{name:"Interface font size"}).selectOption("20");
  await page.getByRole("button",{name:"Apply fonts"}).click();
  await expect(page.locator("html")).toHaveCSS("font-size","20px");
  await browser.click();
  const large = await measure();
  const navWidth = await nav.evaluate(el => el.clientWidth / el.parentElement!.clientWidth);
  expect(navWidth).toBeLessThan(0.34);
  for (const rows of [normal,large]) {
    expect(rows.every(row=>!row.overflow && row.icon === rows[0].icon)).toBe(true);
    expect(rows.flatMap(row=>row.labels).every(x=>Math.abs(x-rows[0].labels[0]) < 1)).toBe(true);
  }
  await page.screenshot({path:info.outputPath("settings-large-text.png")});
  await page.setViewportSize({width:390,height:844});
  await expect(browser).toBeHidden();
  await expect(nav.getByRole("combobox",{name:"Settings section"})).toHaveValue("Computer & browser");
});

test("recent responses aligns Retry with the error and reloads the feed", async ({page,workspace},info) => {
  await page.setViewportSize({width:664,height:760});
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Retry policy"});
  const message = "Recent responses are temporarily unavailable. Please try again.";
  let offline = true;
  await page.route("**/api/responses/recent",route=>offline
    ? route.fulfill({status:503,json:{detail:message}})
    : route.fulfill({json:[{id:"answer",chat_id:chat.id,preview:"All tests passed.",at:stamp}]}));
  await page.reload();
  await page.getByRole("button",{name:"Recent responses",exact:true}).click();
  const panel = page.getByRole("dialog",{name:"Recent responses"});
  const alert = panel.getByRole("alert");
  await expect(alert).toContainText(message);
  await panel.screenshot({path:info.outputPath("retry.png")});
  const boxes = await alert.evaluate(el => {
    function bounds(node: Node) {
      const range = document.createRange();
      range.selectNodeContents(node);
      const {left,top,bottom} = range.getBoundingClientRect();
      return {left,top,bottom};
    }
    return {message:bounds(el.firstChild!),retry:bounds(el.querySelector("button")!)};
  });
  expect(Math.abs(boxes.message.left-boxes.retry.left)).toBeLessThan(1);
  expect(boxes.retry.top).toBeGreaterThan(boxes.message.bottom);
  offline = false;
  await alert.getByRole("button",{name:"Retry"}).click();
  await expect(alert).toHaveCount(0);
  await expect(panel.getByText("All tests passed.")).toBeVisible();
});

test("the response bell opens the exact reply in a project or one-off chat", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Catalog");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder});
  const projectChat = await post(page,"/api/chats",{title:"Schema review",project_id:project.id});
  const oneOff = await post(page,"/api/chats",{title:"Quick question"});
  const replies = [
    {id:"reply-project",chat_id:projectChat.id,preview:"The schema is valid.",at:stamp},
    {id:"reply-quick",chat_id:oneOff.id,preview:"Here is the answer.",at:stamp},
  ];
  let feedRequests = 0;
  await page.route("**/api/responses/recent",route=>{feedRequests++; return route.fulfill({json:replies});});
  for (const chat of [projectChat,oneOff]) {
    const reply=replies.find(r=>r.chat_id===chat.id)!;
    await page.route("**/api/chats/"+chat.id, route=>route.fulfill({json:{...chat,runs:[],
      messages:[{id:reply.id,role:"assistant",content:reply.preview,created_at:stamp}]}}));
  }
  await page.reload();
  const bell=page.getByRole("button",{name:"Recent responses",exact:true});
  const panel=page.getByRole("dialog",{name:"Recent responses",exact:true});
  await expect(bell).toBeVisible();
  expect(feedRequests).toBe(0);
  await bell.click();
  await expect(panel).toContainText("One-off chat");
  await expect(panel).toContainText("Catalog");
  const titleInset = await panel.locator("li button").first().evaluate(button =>
    button.querySelector("strong")!.getBoundingClientRect().left - button.getBoundingClientRect().left);
  expect(titleInset).toBeLessThan(16);
  await page.screenshot({path:info.outputPath("recent-responses.png")});
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  for (const reply of replies) {
    await bell.click();
    await panel.getByRole("button").filter({hasText:reply.preview}).click();
    await expect(page).toHaveURL(new RegExp("message="+reply.id));
    await expect(page.locator('[data-message-id="'+reply.id+'"]')).toBeFocused();
  }
});
test("notification targets scroll within the transcript and keep the window in place", async ({page,workspace},info) => {
  await page.addInitScript(() => { (window as any).chaathansDesktop = {platform:"darwin"}; });
  await page.setViewportSize({width:1280,height:850});
  await page.goto(workspace.url);
  const projectDir = join(workspace.dir, "Review fixture");
  await mkdir(projectDir);
  const project = await post(page, "/api/projects", {path:projectDir});
  const chat = await post(page, "/api/chats", {project_id:project.id,title:"Review a pull request"});
  const at = (i:number) => new Date(Date.UTC(2026,0,1,0,0,i)).toISOString();
  const reviews: Json[] = Array.from({length:8}, (_,i) => run({
    id:"review-"+i, project_id:project.id, chat_id:chat.id, title:"Review module "+i,
    origin:"watch", status:"completed", created_at:at(i*3), final_message_id:"result-"+i,
  }));
  const messages = reviews.flatMap((review,i) => [
    {id:"request-"+i, run_id:review.id, role:"user", created_at:at(i*3+1), content:"Check module "+i},
    {id:review.final_message_id, run_id:review.id, role:"assistant", created_at:at(i*3+2),
      content:Array.from({length:14},(_,n) => `Check ${n} passed for module ${i}.`).join("\n\n")},
  ]);
  const last = reviews[reviews.length-1];
  const earlier = reviews[3];
  const approval = {id:"review-approval",chat_id:chat.id,project_id:project.id,run_id:earlier.id,
    title:"Post review",status:"pending",tool:"draft_github_reply",value:{action:"review",repository:"example/sdk",number:83,
      body:messages.map(message => message.content).join("\n\n")}};
  // Chat detail and workspace state load independently. Let the link hit the
  // bottom of the chat before the workspace adds a long approval underneath.
  let showApproval = false;
  await overlay(page, state => {
    state.runs = reviews;
    state.providers_pending = !showApproval;
    state.approvals = showApproval ? [approval] : [];
  });
  await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat,origin:"watch",runs:reviews,messages}}));
  await page.route("**/api/chats/"+chat.id+"/pull-request", route => route.fulfill({json:{
    pull_request:{number:83,title:"Review module coverage",url:"https://github.com/example/sdk/pull/83",state:"open"},chat_linked:true,
  }}));
  const transcript = page.getByRole("region", {name:"Chat transcript"});
  const cases = [
    {query:"run="+last.id, target:transcript.locator(".run-toggle").filter({hasText:last.title}), purpose:last.title},
    {query:"message="+last.final_message_id, target:transcript.locator('[data-message-id="'+last.final_message_id+'"]'), purpose:last.title},
    {query:"decision=approval:"+approval.id, target:page.getByRole("group",{name:"Pending approvals"}).getByRole("region",{name:approval.title}), purpose:earlier.title},
  ];
  for (const {query,target,purpose} of cases) {
    if (query.startsWith("decision=")) await page.setViewportSize({width:960,height:640});
    await page.goto(origin(page)+"/#/new");
    await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeVisible();
    await page.goto(origin(page)+"/#/chat?id="+chat.id+"&"+query);
    await expect(target).toBeFocused();
    if (query.startsWith("message=")) {
      showApproval = true;
      await expect(page.getByRole("group",{name:"Pending approvals"})).toBeVisible();
    }
    await expect(target).toBeInViewport();
    await expect(page.getByRole("region",{name:"Task purpose"})).toContainText(purpose);
    expect(await transcript.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
    const bounds = await page.evaluate(() => ({
      windowScroll:window.scrollY,
      documentOverflow:document.scrollingElement!.scrollHeight-innerHeight,
      titlebarTop:document.querySelector(".workbar")!.getBoundingClientRect().top,
      sidebarGap:innerHeight-document.querySelector(".sidebar")!.getBoundingClientRect().bottom,
      composerGap:innerHeight-document.querySelector(".composer")!.getBoundingClientRect().bottom,
    }));
    expect(bounds,query).toMatchObject({windowScroll:0,documentOverflow:0,titlebarTop:0,sidebarGap:0});
    expect(bounds.composerGap,query).toBeGreaterThanOrEqual(0);
    expect(bounds.composerGap,query).toBeLessThan(40);
  }
  const review = transcript.getByRole("region",{name:"Post review",exact:true});
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height:850});
    const first = review.locator(".markdown p").first();
    await first.scrollIntoViewIfNeeded();
    await first.hover();
    const before = await transcript.evaluate(el => el.scrollTop);
    await page.mouse.wheel(0,250);
    await expect.poll(() => transcript.evaluate(el => el.scrollTop)).toBeGreaterThan(before);
    await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeInViewport();
    const raw = review.getByText("Raw JSON",{exact:true});
    await raw.click();
    const code = review.locator("details[open] pre");
    expect(await code.evaluate(el => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    await raw.click();
    await review.getByRole("button",{name:"Approve and post to GitHub"}).scrollIntoViewIfNeeded();
  }
  await page.setViewportSize({width:960,height:640});
  const draft = page.getByRole("textbox",{name:"Message",exact:true});
  await draft.fill("Does the changed behavior have coverage?");
  const attachmentGap = () => page.locator(".composer-context").evaluate(el =>
    el.nextElementSibling!.getBoundingClientRect().top - el.getBoundingClientRect().bottom);
  expect(await attachmentGap()).toBe(0);
  await expect(page.getByRole("tab",{name:project.name,exact:true})).toBeInViewport();
  const readingPosition = await transcript.evaluate(el => el.scrollTop);
  await transcript.hover();
  await page.mouse.wheel(0,-160);
  await expect.poll(() => transcript.evaluate(el => el.scrollTop)).toBeLessThan(readingPosition);
  await expect(draft).toHaveValue("Does the changed behavior have coverage?");

  // A valid review draft used to grow taller than the desktop window and move
  // the title bar offscreen when Chromium revealed the insertion point.
  await page.setViewportSize({width:800,height:420});
  const files = Array.from({length:8}, (_,i) => ({
    name:`Review coverage for missing query and pagination fields in module ${i}.md`,
    mimeType:"text/markdown",buffer:Buffer.from("Test fixture"),
  }));
  await page.getByLabel("Choose files to attach").setInputFiles(files);
  const chips = page.getByRole("list", {name:"Files to send"});
  await expect(chips.getByRole("listitem")).toHaveCount(files.length);
  expect(await attachmentGap()).toBeGreaterThanOrEqual(8);
  const reviewDraft = "Verify the boundary conditions.\n".repeat(18);
  await draft.fill(reviewDraft);
  await draft.press("End");
  const titleTop = () => page.locator(".workbar").evaluate(el => el.getBoundingClientRect().top);
  expect(await titleTop()).toBe(0);
  expect(await page.locator(".side-title").evaluate(el => el.getBoundingClientRect().top)).toBe(0);
  expect(await transcript.evaluate(el => el.clientHeight)).toBeGreaterThan(32);
  const send = page.getByRole("button",{name:"Send message"});
  await expect(send).toBeInViewport({ratio:1});
  for (const file of [files.at(-1)!,files[0]]) {
    const remove = chips.getByRole("button",{name:"Remove "+file.name,exact:true});
    await remove.focus();
    await expect(remove).toBeInViewport({ratio:1});
    expect(await titleTop()).toBe(0);
  }
  await draft.focus();
  await expect(draft).toHaveValue(reviewDraft);
  expect(await page.evaluate(() => document.scrollingElement!.scrollHeight-innerHeight)).toBe(0);
  await page.screenshot({path:info.outputPath("compact-review-draft.png")});
});
test("setup keeps drafts usable, saves progress, and can be finished from Settings", async ({page,workspace},info) => {
  await overlay(page, () => {});
  let listings = 0;
  let imported = false;
  let finishImport!: () => void;
  const runningImport = new Promise<void>(resolve => { finishImport = resolve; });
  await page.route("**/api/providers/*/sessions", route => {
    listings++;
    return route.fulfill({json:{supported:true,sessions:[{id:"previous",title:"Earlier work",cwd:null,
      imported_chat_id:imported ? "imported-chat" : null}],next_cursor:null}});
  });
  await page.route("**/api/providers/*/sessions/import", async route => {
    await runningImport;
    imported = true;
    await route.fulfill({json:{imported:true,chat_id:"imported-chat"}});
  });
  await page.goto(workspace.url);
  const draft = page.getByRole("textbox", {name:"Message",exact:true});
  await draft.fill("Keep this unsent draft");
  const start = page.getByRole("button", {name:"Set up Chaathans",exact:true});
  await start.click();
  const setup = page.getByRole("region", {name:"Workspace setup"});
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await setup.getByRole("combobox", {name:"Default agent",exact:true}).selectOption("claude");
  await expect(setup.getByRole("combobox", {name:"Default agent",exact:true})).toHaveValue("claude");
  await setup.getByText("Model and reasoning",{exact:true}).click();
  await setup.getByLabel("Model",{exact:true}).selectOption("fixture-opus");
  await setup.getByLabel("Reasoning effort",{exact:true}).selectOption("high");
  await page.screenshot({path:info.outputPath("setup-agent.png")});
  await setup.getByText("Color mode",{exact:true}).click();
  await setup.getByRole("combobox",{name:"Color mode"}).selectOption("dark");
  await expect(page.locator("html")).toHaveAttribute("data-theme","dark");
  await setup.getByText("Color mode",{exact:true}).click();
  await setup.getByRole("button", {name:"Continue"}).press("Enter");
  await expect(setup.getByRole("heading", {name:/How much should/})).toBeFocused();
  await setup.getByRole("radio",{name:/Off/}).check();
  await page.reload();
  await expect(setup.getByRole("heading",{name:/How much should/})).toBeVisible();
  await setup.getByRole("button", {name:"Finish later"}).click();
  await expect(draft).toHaveValue("Keep this unsent draft");
  await expect(start).toBeHidden();
  expect(listings).toBe(0);
  await page.getByRole("button", {name:/^Settings/}).click();
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button",{name:"Workspace"}).click();
  const roleInfo = page.getByRole("button",{name:"About project roles"});
  await roleInfo.click();
  await expect(page.locator("#workspace-role-help")).toContainText("your signed-in GitHub CLI account");
  await roleInfo.press("Escape");
  await expect(page.locator("#workspace-role-help")).toBeHidden();
  await page.getByRole("button", {name:/setup|set up chaathans/i}).click();
  await expect(setup.getByRole("heading",{name:/How much should/})).toBeVisible();
  await expect(setup.getByRole("radio",{name:/Off/})).toBeChecked();
  await setup.getByRole("combobox",{name:"Project",exact:true}).selectOption("new-folder");
  const folder = join(workspace.dir,"Parser workspace");
  await setup.getByLabel("Folder path").fill(folder+"-missing");
  await setup.getByRole("button",{name:"Open project and continue"}).click();
  await expect(setup.getByRole("alert")).toBeVisible();
  await mkdir(folder);
  await setup.getByLabel("Folder path").fill(folder);
  await expect(setup.getByRole("alert")).toHaveCount(0);
  await expect(setup.getByLabel("Project role")).toHaveValue("Contributor");
  await expect(setup.getByText(/Only pull requests you opened are watched/)).toBeVisible();
  await expect(setup.getByText(/You approve changes and GitHub replies in Needs you/)).toBeVisible();
  await page.screenshot({path:info.outputPath("setup-new-local-project.png")});
  await setup.getByRole("button",{name:"Open project and continue"}).click();
  await expect(setup.getByRole("heading", {name:"Bring in previous chats"})).toBeVisible();
  expect(listings).toBe(0);
  await setup.getByRole("button",{name:"Browse local chats"}).click();
  await expect(setup.getByRole("combobox", {name:"Agent", exact:true})).toHaveValue("claude");
  await expect.poll(() => listings).toBe(1);
  try {
    await setup.getByRole("checkbox", {name:"Earlier work"}).check();
    await setup.getByRole("button", {name:"Import 1 chat"}).click();
    await expect(setup.getByRole("button", {name:"Importing…"})).toBeDisabled();
    await setup.getByRole("button", {name:"Finish setup"}).click();
  } finally { finishImport(); }
  await expect(page.getByRole("heading", {name:"Settings",exact:true})).toBeVisible();
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button",{name:"Agents"}).click();
  await page.getByRole("button", {name:"Import chats"}).click();
  await expect(page.getByRole("dialog",{name:"Import chats"}).getByRole("button",{name:"Open chat"})).toBeVisible();
  const {preferences,projects,watches} = await (await page.request.get(origin(page) + "/api/state")).json();
  expect(preferences).toMatchObject({provider:"claude",model:"fixture-opus",effort:"high",onboarding_step:"done",onboarding_dismissed:true,theme:"dark",initiative:"no",onboarding_project_id:projects[0].id});
  expect(projects).toHaveLength(1);
  expect(projects[0]).toMatchObject({role:"Contributor",path:await realpath(folder)});
  expect(watches).toHaveLength(0);
});
test("importing from a project adapter requires an explicit launch and keeps the project scope", async ({page,workspace})=>{
  await overlay(page,state=>{
    state.providers = [{id:"custom-local",name:"Local agent",available:true,custom:true,project_id:"tools"}];
    state.projects.push({id:"tools",name:"Tools",path:"/checkout/tools"});
  });
  let launches = 0;
  await page.route("**/api/providers/custom-local/sessions",route=>route.fulfill({json:{
    supported:true,requires_launch_confirmation:true,sessions:[],detail:"This launches the registered adapter.",next_cursor:null}}));
  await page.route("**/api/providers/custom-local/sessions/list",route=>{
    expect(route.request().postDataJSON().confirm_launch).toBe(true);
    launches++;
    return route.fulfill({json:{supported:true,sessions:[{id:"old",title:"Imported notes",cwd:null}],next_cursor:null}});
  });
  await page.route("**/api/providers/custom-local/sessions/import",route=>{
    expect(route.request().postDataJSON()).toEqual({session_id:"old",project_id:"tools",confirm_launch:true});
    return route.fulfill({json:{imported:true,chat_id:"notes",can_resume:false}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Import chats"}).click();
  const dialog=page.getByRole("dialog",{name:"Import chats"});
  await expect(dialog.getByRole("combobox",{name:"Agent",exact:true})).toHaveValue("custom-local");
  const launch=dialog.getByRole("button",{name:"Launch adapter to list chats"});
  await expect(launch).toBeVisible();
  expect(launches).toBe(0);
  await launch.click();
  await dialog.getByRole("checkbox",{name:"Imported notes"}).check();
  const row = dialog.getByRole("listitem").filter({hasText:"Imported notes"});
  await expect(row.getByText("Tools",{exact:true})).toBeVisible();
  await expect(row.getByRole("button",{name:/change project/i})).toHaveCount(0);
  await dialog.getByRole("button",{name:"Import 1 chat"}).click();
  await expect(dialog.getByRole("button",{name:"Open chat"})).toBeVisible();
  expect(launches).toBe(1);
});
test("generated work folders preview as one-off chats and can be assigned to a project", async ({page,workspace})=>{
  await overlay(page,state=>state.projects.push({id:"tools",name:"Tools",path:"/checkout/tools"}));
  const cwd = "/Users/dev/Documents/Codex/2026-11-22/quick-check";
  const writes: Json[] = [];
  await page.route("**/api/providers/codex/sessions",route=>route.fulfill({json:{supported:true,next_cursor:null,sessions:[
    {id:"scratch",title:"Scratch session",cwd,project_path:null},
    {id:"move",title:"Move these notes",cwd,project_path:null},
    {id:"project",title:"Project session",cwd},
  ]}}));
  await page.route("**/api/providers/codex/sessions/import",route=>{
    const data=route.request().postDataJSON();
    writes.push(data);
    return route.fulfill({json:{chat_id:"chat-"+data.session_id,imported:true}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Import chats"}).click();
  const dialog=page.getByRole("dialog",{name:"Import chats"});
  await dialog.getByLabel("Original project").selectOption({label:"One-off chats"});
  await expect(dialog.getByRole("listitem")).toHaveCount(2);
  await expect(dialog.getByText("Project session")).toHaveCount(0);
  await expect(dialog.getByText("One-off chat",{exact:true})).toHaveCount(2);
  await dialog.getByRole("searchbox").fill("quick-check");
  await dialog.getByRole("button",{name:"Select visible"}).click();
  await dialog.getByRole("button",{name:"Change project for Move these notes"}).click();
  await dialog.getByLabel("Project for Move these notes").selectOption("tools");
  await dialog.getByRole("button",{name:"Import 2 chats"}).click();
  await expect(dialog.getByRole("button",{name:"Open chat"})).toHaveCount(2);
  expect(writes).toEqual(expect.arrayContaining([{session_id:"scratch"},{session_id:"move",project_id:"tools"}]));
});
test("native chat import maps projects, retries individual failures, and reopens from Settings", async ({page,workspace})=>{
  await overlay(page,state=>state.projects.push({id:"tools",name:"Tools",path:"/checkout/tools"}));
  const sessions = [
    {id:"one",title:"Original project",cwd:"/checkout/new",updated_at:stamp},
    {id:"two",title:"Move this chat",cwd:"/checkout/old",updated_at:stamp},
  ];
  const imported = new Map<string,string>();
  const writes: Json[] = [];
  await page.route("**/api/providers/codex/sessions*",route=>route.fulfill({json:{supported:true,detail:"",
    sessions:sessions.map(s=>({...s,imported_chat_id:imported.get(s.id) ?? null})),next_cursor:null}}));
  await page.route("**/api/providers/codex/sessions/import",route=>{
    const data=route.request().postDataJSON(); writes.push(data);
    if(data.session_id==="two" && writes.length===2) return route.fulfill({status:409,json:{detail:"The folder is unavailable."}});
    imported.set(data.session_id,"chat-"+data.session_id);
    return route.fulfill({json:{chat_id:imported.get(data.session_id),imported:true,can_resume:false,detail:""}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Import chats"}).click();
  const dialog=page.getByRole("dialog",{name:"Import chats"});
  await dialog.getByRole("button",{name:"Select visible"}).click();
  const available = dialog.getByRole("list",{name:"Available chats"});
  await expect(available.getByRole("combobox")).toHaveCount(0);
  await expect(available.getByRole("listitem").filter({hasText:"Original project"}).getByText("new",{exact:true})).toBeVisible();
  await dialog.getByRole("button",{name:"Change project for Original project"}).click();
  await expect(dialog.getByLabel("Project for Original project")).toHaveValue("@auto");
  await dialog.getByRole("button",{name:"Change project for Move this chat"}).click();
  await expect(available.getByRole("combobox")).toHaveCount(1);
  await dialog.getByLabel("Project for Move this chat").selectOption("tools");
  await dialog.getByRole("button",{name:"Import 2 chats"}).click();
  await expect(dialog.getByRole("alert")).toContainText("folder is unavailable");
  await expect(dialog.getByRole("button",{name:"Open chat"})).toHaveCount(1);
  await dialog.getByRole("button",{name:"Change project for Move this chat"}).click();
  await dialog.getByLabel("Project for Move this chat").selectOption("@standalone");
  await dialog.getByRole("button",{name:"Import 1 chat"}).click();
  await expect(dialog.getByRole("button",{name:"Open chat"})).toHaveCount(2);
  expect(writes).toEqual([{session_id:"one"},{session_id:"two",project_id:"tools"},{session_id:"two",project_id:null}]);
  await dialog.getByRole("button",{name:"Close",exact:true}).click();
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await page.getByRole("button",{name:"Import chats"}).click();
  await expect(dialog.getByRole("button",{name:"Open chat"})).toHaveCount(2);
  await expect(dialog.getByRole("button",{name:"Import selected"})).toBeDisabled();
});
test("daily CLI update banner opens the expanded release list and manual checks only run on request",async({page,workspace},info)=>{
  await page.setViewportSize({width:1060,height:640});
  const id="agent-updates-2026-11-22";
  let claimed=false, claims=0, reads=0, checks=0;
  await overlay(page,state=>{state.agent_update_notice=claimed ? null : {id,providers:["codex","copilot"]};});
  await page.route("**/api/agents/updates/notice/seen",route=>{
    expect(route.request().postDataJSON()).toEqual({id});
    const fresh=!claimed; claimed=true; claims++;
    return route.fulfill({json:{claimed:fresh}});
  });
  const report={checked_at:stamp,agents:[
    {provider:"claude",installed_version:null,latest_version:null,status:"unknown",channel:"latest",url:"https://code.claude.com/docs/en/setup"},
    {provider:"codex",installed_version:"1.2.0",latest_version:"1.3.0",status:"update_available",channel:"latest",url:"https://developers.openai.com/codex/cli/"},
    {provider:"copilot",installed_version:"1.0",latest_version:"2.0",status:"update_available",channel:"latest",url:"https://docs.github.com/en/copilot/",update_action:{id:"copilot.update",command:"brew upgrade --cask copilot-cli",runnable:true}},
  ]};
  await page.route("**/api/agents/updates",route=>{reads++;return route.fulfill({json:report});});
  await page.route("**/api/agents/updates/check",route=>{checks++;return route.fulfill({json:report});});
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"View updates"}).click();
  await expect(page).toHaveURL(/#\/settings\?id=agent-updates$/);
  await expect(page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Agents"})).toHaveAttribute("aria-current","page");
  const summary=page.locator("summary").filter({hasText:"CLI updates"});
  await expect(page.getByText("Installed version unavailable",{exact:true})).toBeVisible();
  await expect(page.getByRole("link",{name:"Update guide · 1.3.0"})).toHaveAttribute("href","https://developers.openai.com/codex/cli/");
  await page.screenshot({path:info.outputPath("updates.png")});
  await expect(summary).toBeInViewport({ratio:0.9,timeout:1500});
  await expect(page.getByRole("link",{name:"Update guide · 1.3.0"})).toBeInViewport({ratio:1,timeout:1500});
  await expect(page.getByText("brew upgrade --cask copilot-cli",{exact:true})).toBeInViewport({ratio:1,timeout:1500});
  await expect(summary).toBeFocused();
  expect({reads,checks,claims}).toEqual({reads:1,checks:0,claims:1});
  const button=page.getByRole("button",{name:"Check now",exact:true});
  await button.click();
  await expect.poll(()=>checks).toBe(1);
  await expect(button).toBeEnabled();
  await summary.click();
  await expect(button).toHaveCount(0);
  await expect(page).toHaveURL(/#\/settings$/);
  await summary.click();
  await expect(page.getByText("Installed version unavailable",{exact:true})).toBeVisible();
  expect(reads).toBe(2); expect(checks).toBe(1);
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  await expect(page.getByRole("link",{name:"Update guide · 1.3.0"})).toBeVisible();
  await page.reload();
  await expect(page.getByRole("link",{name:"Update guide · 1.3.0"})).toBeVisible();
  await expect(page.getByRole("button",{name:"View updates"})).toHaveCount(0);
  expect(claims).toBe(1); expect(checks).toBe(1);
});

test("the update notice text opens the right settings even in a narrow window",async({page,workspace},info)=>{
  await page.setViewportSize({width:390,height:680});
  await overlay(page,state=>{state.agent_update_notice={id:"daily",providers:["copilot"]};});
  await page.route("**/api/agents/updates/notice/seen",route=>route.fulfill({json:{claimed:true}}));
  await page.route("**/api/agents/updates",route=>route.fulfill({json:{checked_at:stamp,agents:[
    {provider:"codex",installed_version:"2.0",status:"current"},
    {provider:"copilot",installed_version:"1.0",latest_version:"2.0",status:"update_available",channel:"latest",
      url:"https://docs.github.com/en/copilot/",update_action:{id:"copilot.update",command:"brew upgrade --cask copilot-cli",runnable:true}},
  ]}}));
  await page.goto(workspace.url+"#/settings");
  await expect(page.getByRole("combobox",{name:"Settings section"})).toHaveValue("Appearance");
  await expect(page.getByRole("button",{name:"View updates"})).toBeVisible();
  await page.screenshot({path:info.outputPath("cli-banner.png")});
  await page.getByText("Updates available for GitHub Copilot").click();
  await expect(page.getByRole("combobox",{name:"Settings section"})).toHaveValue("Agents");
  const summary=page.locator("summary").filter({hasText:"CLI updates"});
  await expect(summary).toBeFocused();
  await expect(page.getByText("brew upgrade --cask copilot-cli",{exact:true})).toBeInViewport({ratio:1});
  await expect(summary).toBeInViewport({ratio:1});
  const nav=page.getByRole("navigation",{name:"Settings sections"});
  expect((await summary.boundingBox())!.y).toBeGreaterThanOrEqual(await nav.evaluate(el=>el.getBoundingClientRect().bottom));
  expect(await fits(page)).toBe(true);
  await page.screenshot({path:info.outputPath("cli-narrow.png")});
});

test("an alert on the same CLI updates link returns to the list and refreshes the local report",async({page,workspace})=>{
  await overlay(page,state=>{
    state.providers_pending=true;
    state.agent_update_notice={id:"daily",providers:["claude"]};
  });
  await page.route("**/api/agents/updates/notice/seen",route=>route.fulfill({json:{claimed:true}}));
  let reads=0;
  await page.route("**/api/agents/updates",route=>route.fulfill({json:{checked_at:stamp,agents:[
    {provider:"claude",installed_version:"1.0",latest_version:"1."+ ++reads,status:"update_available",url:"https://example.invalid"},
  ]}}));
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  const summary=page.locator("summary").filter({hasText:"CLI updates"});
  await expect(page.getByRole("link",{name:"Update guide · 1.1"})).toBeInViewport();
  await expect(summary).toBeFocused();
  await page.locator(".page-scroll").evaluate(el=>el.scrollTop=0);
  // A routine workspace refresh must not pull the reader back to the summary.
  await page.waitForResponse("**/api/state");
  await page.waitForResponse("**/api/state");
  await expect(summary).not.toBeInViewport();
  await page.getByRole("button",{name:"View updates"}).click();
  await expect(summary).toBeFocused();
  await expect(page.getByRole("link",{name:"Update guide · 1.2"})).toBeInViewport({ratio:1});
});

test("sleeping and already claimed CLI notices do not show a banner",async({page,workspace})=>{
  let sleeping=true, claims=0;
  await overlay(page,state=>{
    state.preferences.availability=sleeping ? "sleeping" : "available";
    state.agent_update_notice={id:"agent-updates-today",providers:["codex"]};
  });
  await page.route("**/api/agents/updates/notice/seen",route=>{claims++;return route.fulfill({json:{claimed:false}});});
  await page.goto(workspace.url);
  await expect(page.getByRole("button",{name:"Import chats"})).toBeVisible();
  await expect(page.getByRole("button",{name:"View updates"})).toHaveCount(0);
  expect(claims).toBe(0);
  sleeping=false;
  await page.reload();
  await expect.poll(()=>claims).toBe(1);
  await expect(page.getByRole("button",{name:"View updates"})).toHaveCount(0);
});

async function post(page: Page, path: string, data: Json) {
  const response = await page.request.post(origin(page) + path, { data });
  expect(response.ok()).toBeTruthy();
  return response.json();
}
const hostState = async (page: Page) =>
  (await page.request.get(origin(page) + "/api/state")).json();
const patched = (page: Page, path: string) =>
  page.waitForRequest(
    (r) => r.method() === "PATCH" && new URL(r.url()).pathname === path,
  );
const messagePosted = (page: Page) =>
  page.waitForRequest(
    (r) =>
      r.method() === "POST" &&
      /^\/api\/chats\/[^/]+\/messages$/.test(new URL(r.url()).pathname),
  );
const section = (page: Page, name: string) =>
  page
    .getByRole("navigation", { name: "Settings sections" })
    .getByRole("button", { name });
const fits = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

test("chat permissions require a grant per chat and agent, survive reload, and can be revoked", async ({page, workspace}) => {
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers[0].permission_modes = ["auto", "ask", "full"];
    state.providers[1].permission_modes = ["auto", "ask", "full"];
    state.providers[2].permission_modes = ["auto"];
  });
  const requests: Json[] = [];
  await page.route("**/api/chats/*/messages", route => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({json:{run:null}});
  });
  await page.goto(workspace.url);
  const picker = page.getByRole("button", {name:/^Chat permissions:/});
  const dialog = page.getByRole("dialog", {name:"Chat permissions"});
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await expect(page.locator(".composer .tools").getByRole("button", {name:"Chat permissions: Auto"})).toBeVisible();
  await expect(picker).toHaveText("");
  const glyph = () => picker.locator("svg").innerHTML();
  const autoGlyph = await glyph();
  await picker.click();
  await expect(dialog.getByRole("radio", {name:"Auto"})).toBeChecked();
  await dialog.getByRole("radio", {name:"Full access"}).check();
  await dialog.getByRole("button", {name:"Cancel"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await picker.click();
  await dialog.getByRole("radio", {name:"Full access"}).check();
  await dialog.getByRole("button", {name:"Allow full access"}).click();
  await page.getByRole("textbox", {name:"Message",exact:true}).fill("Summarize the draft.");
  await page.getByRole("button", {name:"Send message"}).click();
  await expect(page).toHaveURL(/#\/chat\?id=/);
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({provider:"codex", permission_mode:"full"});
  await page.reload();
  await expect(picker).toHaveAccessibleName("Chat permissions: Full access");
  const fullGlyph = await glyph();
  expect(fullGlyph).not.toBe(autoGlyph);
  async function useAgent(name: string, revokes = false) {
    await page.getByRole("button", {name:/^Coding agent:/}).click();
    const agents = page.getByRole("dialog", {name:"Choose agent and model"});
    await agents.getByRole("button", {name,exact:true}).click();
    if (revokes) await expect(agents.getByText(/Changing agents resets Full access/)).toBeVisible();
    await agents.getByRole("button", {name:"Use selection"}).click();
  }
  await useAgent("Claude", true);
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await useAgent("Fixture agent");
  await picker.click();
  await expect(dialog.getByRole("radio", {name:"Full access"})).toHaveCount(0);
  await expect(dialog.getByRole("radio", {name:"Ask"})).toHaveCount(0);
  await dialog.getByRole("button", {name:"Cancel"}).click();
  await useAgent("Codex");
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await page.reload();
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await useAgent("Claude");
  await picker.click();
  await dialog.getByRole("radio", {name:"Full access"}).check();
  await dialog.getByRole("button", {name:"Allow full access"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Full access");
  await page.reload();
  await expect(page.getByRole("button", {name:"Coding agent: Claude"})).toBeVisible();
  await useAgent("Codex", true);
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await useAgent("Claude");
  await picker.click();
  await dialog.getByRole("radio", {name:"Ask"}).check();
  await dialog.getByRole("button", {name:"Apply"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Ask");
  expect([autoGlyph, fullGlyph]).not.toContain(await glyph());
  await page.reload();
  await expect(picker).toHaveAccessibleName("Chat permissions: Ask");
  await page.goto(origin(page) + "/#/new");
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
});

test("chat permissions explain project review copies and queue changes during an active turn", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir, "Research");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder});
  const chat = await post(page,"/api/chats",{title:"Project research",project_id:project.id,provider:"codex"});
  const active = run({id:"current-permissions",chat_id:chat.id,project_id:project.id,status:"running",steering:true,provider:"codex"});
  await overlay(page, state => {
    state.providers[0].permission_modes = ["auto", "ask", "full"];
    state.projects.find((p:Json) => p.id === project.id).file_edits = "review";
    state.runs.unshift(active);
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await page.reload();
  await page.setViewportSize({width:360,height:740});
  await expect(page.getByLabel("Follow-up action")).toHaveValue("steer");
  const picker = page.getByRole("button", {name:/^Chat permissions:/});
  const dialog = page.getByRole("dialog", {name:"Chat permissions"});
  await picker.click();
  await expect(dialog.getByRole("radio", {name:"Full access"})).toBeDisabled();
  await expect(dialog.getByText(/Choose Native permissions under Project file edits/)).toBeVisible();
  await dialog.getByRole("radio", {name:"Ask"}).check();
  await dialog.getByRole("button", {name:"Apply"}).click();
  await expect(dialog).toHaveCount(0);
  await expect(picker).toHaveAccessibleName("Chat permissions: Ask");
  await expect(page.getByLabel("Follow-up action")).toHaveCount(0);
  await page.getByRole("textbox", {name:"Message",exact:true}).fill("Queue this with Ask.");
  await page.route("**/api/chats/*/messages", route => route.fulfill({json:{run:active}}));
  const sent = messagePosted(page);
  await page.getByRole("button", {name:"Queue follow-up"}).click();
  expect((await sent).postDataJSON()).toMatchObject({mode:"queue",permission_mode:"ask"});
  expect(await fits(page)).toBe(true);
});

test("chat permissions keep a saved Ask selection while agent discovery is pending", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Research",provider:"codex",permission_mode:"ask"});
  let pending = true;
  await overlay(page, state => {
    state.providers_pending = pending;
    if (pending) state.providers = [];
    else state.providers[0].permission_modes = ["auto", "ask", "full"];
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await page.reload();
  const picker = page.getByRole("button", {name:"Chat permissions: Ask"});
  const send = page.getByRole("button", {name:"Send message"});
  await expect(picker).toBeDisabled();
  await page.getByRole("textbox", {name:"Message",exact:true}).fill("Keep Ask for this turn.");
  await expect(send).toBeDisabled();
  pending = false;
  await expect(picker).toBeEnabled();
  await expect(send).toBeEnabled();
});

test("chat permissions check a project draft before enabling Full access", async ({page, workspace}) => {
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers[0].permission_modes = ["auto", "ask", "full"];
  });
  await page.goto(workspace.url);
  const folder = join(workspace.dir, "Configured SDK");
  await mkdir(join(folder,".codex"), {recursive:true});
  const config = join(folder,".codex","config.toml");
  await writeFile(config, "# Project settings\n");
  const project = await post(page,"/api/projects",{path:folder});
  await page.goto(origin(page) + "/#/new?project=" + project.id);
  await page.reload();
  const picker = page.getByRole("button", {name:/^Chat permissions:/});
  const dialog = page.getByRole("dialog", {name:"Chat permissions"});
  await picker.click();
  await dialog.getByRole("radio", {name:"Full access"}).check();
  await dialog.getByRole("button", {name:"Allow full access"}).click();
  await expect(dialog.getByRole("alert")).toContainText("Choose Auto or Ask");
  await dialog.getByRole("button", {name:"Cancel"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
  await rm(config);
  await picker.click();
  await dialog.getByRole("radio", {name:"Full access"}).check();
  await dialog.getByRole("button", {name:"Allow full access"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Full access");
});

test("SerpApi settings preserve the working connection after an invalid key and a failed toggle", async ({page, workspace}) => {
  let connected = false;
  let enabled = false;
  let refuseToggle = true;
  await page.route("**/api/builtins/serpapi*", async route => {
    const request = route.request();
    if (request.method() === "PUT") {
      if (request.postDataJSON().key !== "test-key-good") return route.fulfill({status:409, json:{detail:"Test search failed."}});
      connected = enabled = true;
    }
    if (request.method() === "PATCH") {
      if (refuseToggle) return route.fulfill({status:409, json:{detail:"Could not change the connection."}});
      enabled = new URL(request.url()).searchParams.get("enabled") === "true";
    }
    if (request.method() === "DELETE") connected = enabled = false;
    return route.fulfill({json:{enabled,connected,storage:connected ? "session" : null}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button", {name:/^Settings/}).click();
  await section(page, "Extensions").click();
  const card = page.getByRole("region", {name:"Built-in SerpApi search"});
  await card.getByRole("button", {name:"Connect SerpApi"}).click();
  const dialog = page.getByRole("dialog", {name:"Connect SerpApi"});
  await dialog.getByLabel("SerpApi API key").fill("test-key-good");
  await dialog.getByLabel("Keep key in").selectOption("session");
  await dialog.getByRole("button", {name:"Save and enable"}).click();
  const toggle = card.getByRole("switch");
  await expect(toggle).toBeChecked();
  await card.getByRole("button", {name:"Replace API key"}).click();
  await dialog.getByLabel("SerpApi API key").fill("test-key-invalid");
  await dialog.getByRole("button", {name:"Save and enable"}).click();
  await expect(dialog.getByRole("alert")).toHaveText("Test search failed.");
  await dialog.getByRole("button",{name:"Cancel"}).click();
  await toggle.click();
  await expect(card.getByRole("alert")).toHaveText("Could not change the connection.");
  await expect(toggle).toBeChecked();
  refuseToggle = false;
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await card.getByRole("button", {name:"Disconnect"}).click();
  await expect(card.getByRole("button", {name:"Connect SerpApi"})).toBeVisible();
});

test("automatic review revisions do not offer unsupported retry", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Review correction"});
  const runs = [run({id:"writer", chat_id:chat.id, provider:"codex"}),
    run({id:"revision", chat_id:chat.id, provider:"codex", status:"failed", auto_review:true,
      title:"Resolve independent review", review_parent_id:"writer", summary:"Writer stopped"})];
  await overlay(page, state => {state.runs = runs;});
  await page.route("**/api/chats/"+chat.id, route=>route.fulfill({json:{...chat, runs, messages:[]}}));
  await page.route("**/api/runs/*/events?*", route=>route.fulfill({json:[]}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const failed = page.locator('.run[data-run-state="failed"]');
  await failed.locator(".run-toggle").click();
  await expect(failed.getByText("Writer stopped",{exact:true})).toBeVisible();
  await expect(failed.getByRole("button",{name:"Retry turn"})).toHaveCount(0);
});

test("agent settings list the host's agents and save writer, reviewer and project choices", async ({
  page,
  workspace,
}) => {
  await overlay(page, () => {});
  await page.goto(workspace.url);
  await page.getByRole("button", { name: /^Settings/ }).click();
  await section(page, "Agents").click();

  const writer = page.getByLabel("Default agent");
  await expect(writer.locator("option")).toHaveText([
    "First signed-in agent",
    "Codex",
    "Claude",
    "Fixture agent (setup needed)",
  ]);
  await expect(
    page.getByRole("combobox", { name: "Preferred model" }).locator("option"),
  ).toHaveText(["Agent default", "Fixture GPT"]);
  let request = patched(page, "/api/preferences");
  await writer.selectOption("claude");
  expect((await request).postDataJSON()).toEqual({ provider: "claude", model: null, effort: null });

  // Claude reported its models and efforts, so both become real choices.
  const model = page.getByRole("combobox", { name: "Preferred model" });
  await expect(model.locator("option")).toHaveText([
    "Agent default",
    "Fixture Opus",
    "Fixture Sonnet",
  ]);
  request = patched(page, "/api/preferences");
  await model.selectOption("fixture-opus");
  expect((await request).postDataJSON()).toEqual({ model: "fixture-opus", effort: null });
  const effort = page.getByRole("combobox", { name: "Reasoning effort" });
  await expect(effort.locator("option")).toHaveText([
    "Agent default",
    "Medium",
    "High",
  ]);
  request = patched(page, "/api/preferences");
  await effort.selectOption("high");
  expect((await request).postDataJSON()).toEqual({ effort: "high" });

  // Changing the agent clears both native choices.
  request = patched(page, "/api/preferences");
  await writer.selectOption("codex");
  expect((await request).postDataJSON()).toEqual({
    provider: "codex",
    model: null,
    effort: null,
  });
  await expect(
    page.getByRole("combobox", { name: "Preferred model" }),
  ).toHaveValue("");

  await page.locator("summary", { hasText: "Independent reviewers" }).click();
  await page.getByRole("button",{name:"Add reviewer"}).click();
  await page.getByLabel("Reviewer name").fill("Quality");
  await page.getByLabel("Review agent").selectOption("claude");
  await page.getByRole("combobox",{name:"Reviewer model"}).selectOption("fixture-sonnet");
  await expect(page.getByLabel("Reviewer effort")).toBeDisabled();
  await page.getByLabel("Review complex work automatically").check();
  request=patched(page,"/api/preferences");
  await page.getByRole("button",{name:"Save reviewer"}).click();
  expect((await request).postDataJSON()).toMatchObject({reviewer_profiles:[
    {name:"Quality",provider:"claude",model:"fixture-sonnet",automatic:true}]});
  await expect(page.locator(".settings-row",{hasText:"Quality"})).toContainText("Automatic");
  await expect.poll(async()=>(await hostState(page)).preferences.reviewer_profiles[0].name).toBe("Quality");
  const feedback = page.getByLabel("Send feedback to the original writer");
  const rounds = page.getByLabel("Maximum review rounds");
  await expect(feedback).not.toBeChecked();
  await feedback.click();
  await expect(feedback).toBeChecked();
  await expect(rounds).toHaveValue("3");
  await rounds.selectOption("2");
  await expect.poll(async () => (await hostState(page)).preferences.review_loop).toEqual({enabled:true, limit:2});
  await mkdir(join(workspace.dir, "First project"));
  const project = await post(page, "/api/projects", {
    path: join(workspace.dir, "First project"),
  });
  await page.reload();
  await page
    .getByRole("button", { name: "First project", exact: true })
    .first()
    .click();
  const overrides = page.locator("summary", { hasText: "Agents" });
  await expect(overrides).toContainText(
    "Codex writes · Quality",
  );
  await overrides.click();
  const projectAgent = page.getByLabel("Project agent");
  await expect(projectAgent.locator("option").first()).toHaveText(
    "Workspace default · Codex",
  );
  await expect(page.getByLabel("Project reasoning effort")).toBeDisabled();
  request = patched(page, "/api/projects/" + project.id);
  await projectAgent.selectOption("claude");
  expect((await request).postDataJSON()).toEqual({ provider: "claude", model: null, effort: null });
  await expect(page.getByText("Using workspace reviewers",{exact:true})).toBeVisible();
  await expect(rounds).toHaveValue("2");
  await feedback.click();
  await expect(feedback).not.toBeChecked();
  await expect(rounds).toHaveCount(0);
  await page.getByRole("button", {name:"Use workspace feedback settings"}).click();
  await expect(rounds).toHaveValue("2");
  await page.getByRole("button",{name:"Add reviewer"}).click();
  await page.getByLabel("Reviewer name").fill("Second opinion");
  await page.getByLabel("Review agent").selectOption("codex");
  request=patched(page,"/api/projects/"+project.id);
  await page.getByRole("button",{name:"Save reviewer"}).click();
  expect((await request).postDataJSON().reviewer_profiles).toHaveLength(2);
  await expect(overrides).toContainText("Claude writes · Quality, Second opinion");
  expect((await hostState(page)).preferences.reviewer_profiles).toHaveLength(1);
  request=patched(page,"/api/projects/"+project.id);
  await page.getByRole("button",{name:"Use workspace reviewers"}).click();
  expect((await request).postDataJSON()).toEqual({reviewer_profiles:null});
  await expect(overrides).toContainText("Claude writes · Quality");
  // A new chat in the project starts with the project's writer.
  await page.getByRole("button", { name: "New chat in First project" }).click();
  await expect(page.getByRole("button",{name:"Coding agent: Claude"})).toBeVisible();
  await page.setViewportSize({ width: 420, height: 740 });
  await page.getByRole("button", { name: "Show navigation" }).click();
  await page.getByRole("button", { name: /^Settings/ }).click();
  await page.getByRole("combobox", { name: "Settings section" }).selectOption("Agents");
  await expect(page.getByRole("heading", { name: "Local coding clients" })).toBeVisible();
  expect(await fits(page)).toBeTruthy();
});

test("project personality can inherit, save a custom override, and return to workspace instructions", async ({page, workspace}, info) => {
  await overlay(page, () => {});
  await page.emulateMedia({colorScheme:"dark"});
  await page.goto(workspace.url);
  const inherited = "Lead with the result. Keep updates short.";
  const custom = "Explain each dependency change and how you tested it.";
  const preferences = await page.request.patch(origin(page) + "/api/preferences", {data:{personality:inherited}});
  expect(preferences.ok()).toBe(true);
  const path = join(workspace.dir,"Python SDK");
  await mkdir(path);
  const project = await post(page, "/api/projects", {path});
  await page.reload();
  await page.getByRole("button",{name:"Python SDK",exact:true}).first().click();
  const agentsGroup = page.locator("details.settings-group").filter({has:page.locator("summary",{hasText:"Agents"})});
  const disclosure = agentsGroup.locator("summary").first();
  const mode = agentsGroup.getByRole("combobox",{name:"Agent personality",exact:true});
  const editor = agentsGroup.getByRole("textbox",{name:"Project personality",exact:true});
  const save = agentsGroup.getByRole("button",{name:"Save personality",exact:true});
  const stored = async () => (await hostState(page)).projects.find((p:Json) => p.id === project.id).personality;
  const capture = async (name:string) => {
    for (const [size,width,height] of [["desktop",1180,800],["narrow",390,844]] as const) {
      await page.setViewportSize({width,height});
      await (name === "custom" ? save : mode).scrollIntoViewIfNeeded();
      expect(await fits(page)).toBe(true);
      await page.screenshot({path:info.outputPath("personality-"+name+"-"+size+".png")});
    }
    await page.setViewportSize({width:1180,height:800});
  };

  await disclosure.click();
  await expect(mode.locator("option")).toHaveText(["Use workspace","Custom"]);
  await expect(mode.locator("option:checked")).toHaveText("Use workspace");
  await expect(editor).toHaveCount(0);
  await expect(save).toHaveCount(0);
  await capture("workspace");
  await mode.selectOption({label:"Custom"});
  await expect(editor).toHaveValue("");
  await editor.fill("  ");
  await expect(save).toBeDisabled();
  expect(await stored()).toBeFalsy();
  await editor.fill(custom);
  await save.click();
  await expect.poll(stored).toBe(custom);
  await page.reload();
  await disclosure.click();
  await expect(mode.locator("option:checked")).toHaveText("Custom");
  await expect(editor).toHaveValue(custom);
  await capture("custom");
  await mode.selectOption({label:"Use workspace"});
  await expect(editor).toHaveCount(0);
  await expect(save).toHaveCount(0);
  await expect.poll(stored).toBeFalsy();
  expect((await hostState(page)).preferences.personality).toBe(inherited);
  await page.reload();
  await disclosure.click();
  await expect(mode.locator("option:checked")).toHaveText("Use workspace");
  await expect(editor).toHaveCount(0);
});

test("an unlisted saved model can be cleared without typing or changing it on view", async ({page, workspace}) => {
  await overlay(page, () => {});
  await page.goto(workspace.url);
  const preferences = origin(page) + "/api/preferences";
  await page.request.patch(preferences, {data: {provider: "codex", model: "retired-model", effort: "retired-level"}});
  await page.reload();
  await page.getByRole("button", {name: /^Settings/}).click();
  await section(page, "Agents").click();
  const selector = page.getByRole("combobox", {name: "Preferred model"});
  await expect(selector.locator("option:checked")).toHaveText("retired-model (saved, unlisted)");
  await expect(selector.locator("option:checked")).toBeDisabled();
  expect((await hostState(page)).preferences.model).toBe("retired-model");
  const cleared = patched(page, "/api/preferences");
  await selector.selectOption("");
  expect((await cleared).postDataJSON()).toEqual({model: null, effort: null});
  await expect.poll(async () => (await hostState(page)).preferences.model).toBeNull();
});

test("an existing PR edit shows its target and the checkout where Apply saved it", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Review feedback"});
  const writer = run({id:"pr-feedback",chat_id:chat.id,origin:"watch",github_work:"feedback_fix",status:"running"});
  const approval:Json = {id:"edit-pr",chat_id:chat.id,run_id:writer.id,kind:"file_edit",status:"pending",
    path:"tests/parser.py",title:"Edit tests/parser.py",description:"Open owner/parser on topic, then apply this draft.",
    feedback_target:{repository:"owner/parser",branch:"topic",revision:"a".repeat(40)},diff:"@@ -1 +1 @@\n-old\n+new",created_at:stamp};
  await overlay(page,state=>{state.approvals=[approval];state.runs=[writer];});
  await page.route("**/api/chats/"+chat.id,r=>r.fulfill({json:{...chat,runs:[writer],messages:[]}}));
  const checkout = join(workspace.dir,"PR checkouts","parser");
  await page.route("**/api/approvals/edit-pr/approve",r=>{
    Object.assign(approval,{status:"approved",applied_checkout:checkout});
    return r.fulfill({json:approval});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const card = page.getByRole("region",{name:approval.title,exact:true});
  await expect(card.getByText(/find or prepare a local checkout/)).toBeVisible();
  await expect(card.getByText("topic",{exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Chat settings",exact:true}).click();
  const settings = page.getByRole("dialog",{name:"Chat settings"});
  await expect(settings.getByRole("button",{name:"Archive chat"})).toBeDisabled();
  await expect(settings).toContainText("Finish or stop this chat’s active work");
  await expect(settings.getByRole("button",{name:"Review approval",exact:true})).toHaveCount(0);
  writer.status = "completed";
  approval.status = "preparing";
  await page.reload();
  await page.getByRole("button",{name:"Chat settings",exact:true}).click();
  await expect(settings.getByRole("button",{name:"Archive chat"})).toBeDisabled();
  await expect(settings).toContainText("Resolve the pending approval");
  approval.status = "pending";
  await page.reload();
  await page.getByRole("button",{name:"Chat settings",exact:true}).click();
  await expect(settings).toContainText("Resolve the pending approval");
  await settings.getByRole("button",{name:"Review approval",exact:true}).press("Enter");
  await expect(settings).toHaveCount(0);
  await expect(card).toBeFocused();
  await expect(card.getByText(/then apply this draft/)).toHaveCount(0);
  await card.getByRole("button",{name:"View diff"}).click();
  const panel = page.getByRole("complementary",{name:"Inspector"});
  await expect(panel.getByText("topic",{exact:true})).toBeVisible();
  await panel.getByRole("button",{name:"Apply to PR checkout"}).click();
  await expect(card.getByText(checkout,{exact:true})).toBeVisible();
  await card.getByRole("button",{name:"View diff"}).click();
  await expect(panel.getByText(checkout,{exact:true})).toBeVisible();
  await expect(panel.getByRole("button",{name:"Apply to PR checkout"})).toHaveCount(0);
});

test("GitHub drafts wait for review, expose failed reviewer recovery and become actionable in Needs you", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Widget SDK");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder,role:"Maintainer"});
  const chat = await post(page,"/api/chats",{title:"Fix the widget regression",project_id:project.id});
  const writer = run({id:"issue-writer",chat_id:chat.id,project_id:project.id,origin:"watch",github_work:"issue_fix",source_run_id:"sensor",
    status:"running",provider:"codex",title:"Validate issue 12"});
  const review = run({id:"peer",chat_id:chat.id,project_id:project.id,origin:"review",review_of:writer.id,auto_review:true,reviewer_name:"Claude",
    reviewer_key:"claude-peer",provider:"claude",title:"Claude review",status:"failed",summary:"Sign in expired."});
  const retry = {...review,id:"peer-retry",auto_review:false,status:"queued"};
  const approval = {id:"patch-12",title:"Fix widget",description:"Check empty input",path:"widget.py",kind:"file_edit",diff:"+return",
    chat_id:chat.id,run_id:writer.id,status:"preparing",created_at:stamp,project_id:project.id};
  const runs:Json[] = [writer];
  await overlay(page,state=>{state.runs=runs;state.approvals=[approval];});
  await page.route("**/api/chats/"+chat.id,r=>r.fulfill({json:{...chat,runs,messages:[]}}));
  await page.route("**/api/runs/issue-writer/events*",r=>r.fulfill({json:{events:[]}}));
  let retries = 0;
  await page.route("**/api/runs/peer/retry",r=>{retries++;runs.push(retry);return r.fulfill({json:retry});});
  const chatUrl = origin(page)+"/#/chat?id="+chat.id;
  const inboxUrl = origin(page)+"/#/approvals";
  await page.goto(chatUrl);
  const card = page.getByRole("region",{name:"Fix widget"});
  await expect(card.getByRole("status")).toHaveText("Preparing draft");
  await expect(card.getByRole("button",{name:"Apply to project"})).toHaveCount(0);
  writer.status="completed";runs.push(review);
  await page.goto(inboxUrl);
  const inbox = page.getByRole("main");
  const recovery = inbox.getByRole("button",{name:/Review stopped.*Claude review/});
  await recovery.click();
  await expect(inbox.getByText("Sign in expired.")).toBeVisible();
  await inbox.getByText("Drafts in progress (1)").click();
  await expect(inbox.getByText("Waiting for independent review",{exact:true})).toBeVisible();
  await expect(inbox.getByRole("button",{name:"Apply to project"})).toHaveCount(0);
  await inbox.screenshot({path:info.outputPath("held-github-review.png")});
  await inbox.getByRole("button",{name:"Retry review",exact:true}).click();
  await expect(recovery).toHaveCount(0);
  expect(retries).toBe(1);
  retry.status="completed";approval.status="pending";
  await page.goto(chatUrl);
  await expect(card.getByRole("status")).toHaveText("Ready to apply");
  await expect(card.getByRole("button",{name:"View diff"})).toBeVisible();
  await page.goto(inboxUrl);
  await inbox.getByRole("button",{name:/Approval.*Fix widget.*Ready to apply/}).click();
  await expect(inbox.getByRole("button",{name:"Apply to project"})).toBeEnabled();
  await expect(inbox.getByRole("button",{name:"Retry review"})).toHaveCount(0);
  await inbox.screenshot({path:info.outputPath("reviewed-github-draft.png")});
});

test("a completed turn can request one independent review, labelled by reviewer", async ({
  page,
  workspace,
}, info) => {
  await page.goto(workspace.url);
  await expect(
    page.getByRole("heading", { name: "What would you like to work on?" }),
  ).toBeVisible();
  const chat = await post(page, "/api/chats", { title: "Schema change" });
  const writer = run({
    id: "fixture-writer",
    chat_id: chat.id,
    title: "Schema change",
    provider: "codex",
    model: "fixture-alias",
    effort:"requested-effort",
    options: [{id:"model", category:"model", currentValue:"fixture-gpt",
      options:[{group:"GPT", options:[{value:"fixture-gpt", name:"Fixture GPT"}]}]},
      {id:"native-depth", category:"thought_level", currentValue:"v3-deep",
        options:[{group:"Thinking",options:[{value:"v3-deep",name:"Deep reasoning"}]}]}],
    session_id: "fixture-session",
    final_message_id: "m2",
  });
  const laterWriter = run({id:"later-writer", chat_id:chat.id, session_id:"another-session", provider:"codex", title:"Follow-up"});
  const runs: Json[] = [writer, laterWriter];
  const messages: Json[] = [
    { id: "historical", role: "assistant", content: "Earlier imported reply", imported: true, provider: "claude",
      model: "historical-model", created_at: stamp },
    { id: "m1", role: "user", content: "Summarize the schema change", run_id: writer.id, created_at: stamp },
    { id: "m2", role: "assistant", content: "The schema adds a version field.", run_id: writer.id, created_at: stamp },
    { id: "related-note", role: "assistant", content: "Run note", run_id: writer.id, created_at: stamp },
    { id: "later-reply", role:"assistant", content:"The follow-up is complete.", run_id:laterWriter.id, created_at:stamp },
  ];
  await overlay(page, (state) => state.runs.unshift(...[...runs].reverse()));
  await page.route("**/api/chats/" + chat.id, async (route) => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
    const detail = await response.json();
    detail.messages.push(...messages);
    detail.runs.push(...runs);
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json: detail });
  });
  const requests: Json[] = [];
  let review: Json | undefined;
  await page.route("**/api/runs/fixture-writer/review", async (route) => {
    const body = route.request().postDataJSON();
    requests.push(body);
    review = run({
      id: "fixture-review",
      chat_id: chat.id,
      origin: "review",
      review_of: writer.id,
      review_requester: "user",
      status: "queued",
      title: "Review: Schema change",
      provider: body.provider,
      model: body.model ?? null,
      effort: body.effort ?? null,
    });
    runs.push(review);
    await route.fulfill({ json: review });
  });

  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const historical = page.locator("[data-message-id=historical] .byline");
  await expect(historical.getByRole("img",{name:"Claude"})).toBeVisible();
  await expect(historical.locator("strong")).toHaveText("historical-model");
  await expect(historical).not.toContainText(/Deep reasoning|requested-effort|default effort/i);
  const reply = page.locator(".message.assistant", { hasText: "version field" });
  const writerRun = page.locator(".run").filter({has: page.getByRole("button", {name: /^Schema change Codex/})});
  const byline = reply.locator(".byline");
  await expect(byline.locator("strong")).toContainText("Fixture GPT");
  await expect(byline).toContainText("Deep reasoning");
  await expect(byline).not.toContainText("requested-effort");
  await expect(byline).not.toContainText(/Codex|Chaathans|fixture-alias/);
  const mark = byline.getByRole("img", {name:"Codex"});
  await expect(mark).toBeVisible();
  for (const theme of ["light","dark"] as const) {
    await page.emulateMedia({colorScheme:theme});
    expect(await mark.evaluate(el=>{const style=getComputedStyle(el);
      return style.maskImage!=="none" && style.backgroundColor===style.color;})).toBe(true);
  }
  await expect(writerRun.locator(".run-toggle")).toContainText("Fixture GPT");
  await expect(writerRun.locator(".run-toggle")).toContainText("Deep reasoning");
  const actions = reply.getByRole("group", { name: "Response actions" });
  const requestReview = actions.getByRole("button", { name: "Request independent review" });
  await expect(requestReview).toBeVisible();
  await expect(writerRun.getByRole("button", { name: "Request independent review" })).toHaveCount(0);
  const bodyBox = (await reply.locator(".markdown").boundingBox())!;
  const actionBox = (await actions.boundingBox())!;
  expect(actionBox.y).toBeGreaterThanOrEqual(bodyBox.y + bodyBox.height - 1);
  const copyButton = actions.getByRole("button", {name:"Copy response"});
  const quoteButton = actions.getByRole("button", {name:"Quote in reply"});
  const inspectButton = actions.getByRole("button", {name:"Inspect run"});
  await expect(page.locator('[data-message-id="related-note"]').getByRole("button", {name:"Inspect run"})).toHaveCount(0);
  await expect(writerRun.getByRole("button", {name:"Inspect run"})).toHaveCount(0);
  await copyButton.focus();
  await page.keyboard.press(tabKey(page));
  await expect(quoteButton).toBeFocused();
  await page.keyboard.press(tabKey(page));
  await expect(inspectButton).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("complementary", {name:"Inspector"})).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(inspectButton).toBeFocused();
  await page.keyboard.press(tabKey(page));
  await expect(requestReview).toBeFocused();
  await expect(requestReview.getByText("Request independent review", {exact:true})).toBeVisible();
  const copyBox = (await copyButton.boundingBox())!;
  const reviewBox = (await requestReview.boundingBox())!;
  expect(Math.abs(reviewBox.height - copyBox.height)).toBeLessThanOrEqual(1);
  expect(reviewBox.x).toBeGreaterThanOrEqual(copyBox.x + copyBox.width);
  expect(Math.abs(reviewBox.y - copyBox.y)).toBeLessThanOrEqual(1);
  await page.getByRole("region", {name:"Chat transcript"}).screenshot({path:info.outputPath("chat-run-actions.png")});
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Request independent review" });
  const reviewer = dialog.getByRole("combobox", { name: "Reviewer", exact: true });
  await expect(reviewer).toBeFocused();
  // Only signed-in agents are offered, and the default is not the writer.
  await expect(reviewer.locator("option")).toHaveText([
    "Codex · wrote this turn",
    "Claude",
  ]);
  await expect(reviewer).toHaveValue("claude");
  await dialog.getByLabel("Model (optional)").selectOption("fixture-opus");
  await dialog.getByLabel("Reasoning effort (optional)").selectOption("high");
  await dialog.getByRole("button", { name: "Request review" }).click();
  await expect(dialog).toHaveCount(0);
  expect(requests).toEqual([
    { provider: "claude", model: "fixture-opus", effort: "high" },
  ]);

  // A second independent profile may be requested while the writer's first reviewer runs.
  await expect(requestReview).toBeEnabled();
  const reviewRun = page.locator(".run", { hasText: "Review: Schema change" });
  await expect(reviewRun.locator(".run-toggle")).toContainText("Requested review");
  await expect(reviewRun.locator(".run-toggle")).toContainText("fixture-opus");
  await expect(reviewRun.getByRole("img", {name:"Claude"})).toBeVisible();
  await expect(reviewRun.locator(".run-toggle")).toContainText("Queued");
  await expect(reviewRun.getByRole("button", {name:"Request independent review"})).toHaveCount(0);

  Object.assign(review!, { status: "completed", session_id: "fixture-review-session" });
  messages.push({
    id: "m3",
    role: "assistant",
    content: "No unsupported claims found.",
    run_id: "fixture-review",
    created_at: stamp,
  });
  const verdict = page.locator(".review-report", { hasText: "No unsupported claims" });
  await expect(verdict.getByRole("button", {name:"View",exact:true})).toHaveAttribute("aria-expanded","false");
  await expect(verdict.getByRole("img",{name:"Claude"})).toBeVisible();
  await verdict.getByRole("button", {name:"View",exact:true}).click();
  await reviewRun.locator(".run-toggle").click();
  await expect(reviewRun.locator(".run-body")).toContainText(
    "Independent review of “Schema change”, written by Fixture GPT.",
  );
  // The writer can be reviewed again; the review never offers its own review.
  await expect(
    page.getByRole("button", { name: "Request independent review" }),
  ).toHaveCount(2);
  await expect(requestReview).toBeEnabled();
  expect(requests).toHaveLength(1);

  runs.push(run({id:"automatic-followup", chat_id:chat.id, title:"Quality: Follow-up",
    origin:"review", review_of:laterWriter.id, review_requester:"configuration",
    auto_review:true, provider:"codex", model:"fixture-gpt"}));
  messages.push({id:"automatic-verdict", role:"assistant", run_id:"automatic-followup",
    content:"The follow-up passes.", created_at:stamp});
  const automatic = page.locator('[data-message-id="automatic-verdict"]');
  await expect(automatic).toContainText("The follow-up passes.");
  await expect(automatic.getByRole("button",{name:"View",exact:true})).toHaveAttribute("aria-expanded","false");

});

test("response actions copy Markdown and code, and quote into the current draft", async ({page, workspace}, info) => {
  await page.setViewportSize({width:390, height:800});
  await page.addInitScript(() => Object.defineProperty(navigator, "clipboard", {value:{
    writeText: async (value:string) => {
      if (sessionStorage.getItem("test-copy-denied")) throw new DOMException("Denied", "NotAllowedError");
      sessionStorage.setItem("test-copy", value);
    },
  }}));
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Response actions"});
  const writer = run({id:"active-writer", chat_id:chat.id, provider:"codex", session_id:"writer-session", status:"running"});
  const original = "See **Usage**.\n\nUse `make test`.";
  const source = "SELECT id\nFROM widgets;";
  const markdown = "Example **query**\n\n```sql\n" + source + "\n```";
  const streaming = {id:"stream", role:"assistant", content:"Writing the example", run_id:writer.id, created_at:stamp};
  const messages = [
    {id:"imported", role:"assistant", content:original, imported:true, created_at:stamp},
    {id:"ask", role:"user", content:"Show me a query", run_id:writer.id, created_at:stamp}, streaming,
  ];
  await overlay(page, state => {state.runs = [writer];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, messages, runs:[writer]}}));
  const sends:string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/chats/" + chat.id + "/messages")
      sends.push(request.url());
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const response = page.locator("[data-message-id=stream]");
  const imported = page.locator("[data-message-id=imported]");
  const draft = page.getByRole("textbox", {name:"Message", exact:true});
  const copied = () => page.evaluate(() => sessionStorage.getItem("test-copy"));
  await expect(response).toContainText("Writing the example");
  await expect(response.getByRole("group", {name:"Response actions"})).toHaveCount(0);
  await expect(imported.getByRole("button", {name:"Request independent review"})).toHaveCount(0);
  await imported.getByRole("button", {name:"Copy response", exact:true}).click();
  await expect.poll(copied).toBe(original);

  await draft.fill("Check this too");
  await imported.getByRole("button", {name:"Quote in reply"}).click();
  await expect(draft).toHaveValue(/^Check this too[\s\S]*> See \*\*Usage\*\*\.[\s\S]*> Use `make test`\./);
  await expect(draft).toBeFocused();
  expect(sends).toEqual([]);

  writer.status = "completed";
  streaming.content = markdown;
  await expect(response.getByRole("button", {name:"Copy response", exact:true})).toBeVisible();
  await response.screenshot({path:info.outputPath("response-actions.png")});
  await page.evaluate(() => sessionStorage.setItem("test-copy-denied", "yes"));
  await response.getByRole("button", {name:"Copy response", exact:true}).click();
  await expect(response.getByRole("group", {name:"Response actions"}).getByRole("status")).toContainText("Clipboard unavailable");
  expect(await copied()).toBe(original);
  await page.evaluate(() => sessionStorage.removeItem("test-copy-denied"));
  await response.getByRole("button", {name:"Copy response", exact:true}).click();
  await expect.poll(copied).toBe(markdown);
  await response.getByRole("button", {name:"Copy code", exact:true}).click();
  await expect.poll(async () => (await copied())?.replace(/\n$/, "")).toBe(source);
  await expect(response.getByRole("button", {name:"Request independent review"})).toBeVisible();
});

test("large imported chats open at the latest turn and search can reveal earlier pages", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Long review"});
  const messages = Array.from({length:500}, (_, i) => ({
    id:"past-" + i, role:i % 2 ? "assistant" : "user", content:"Imported turn " + i, imported:true, created_at:stamp,
  }));
  const detail = {...chat, native_import:{provider:"codex", session_id:"previous", can_resume:true},
    messages:[...messages, {id:"local", role:"assistant", content:"Continued in the workspace", created_at:stamp}], runs:[]};
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:detail}));
  const url = origin(page) + "/#/chat?id=" + chat.id;
  await page.goto(url);
  const transcript = page.getByRole("region", {name:"Chat transcript"});
  await expect(transcript.locator('[data-message-id="local"]')).toBeInViewport();
  const entries = transcript.locator("[data-message-id]");
  expect(await entries.count()).toBeLessThan(151);
  await transcript.getByRole("button", {name:"Show earlier messages"}).click();
  await expect(transcript.locator('[data-message-id="past-340"]')).toBeFocused();
  await page.goto(url + "&message=past-44");
  await expect(transcript.locator('[data-message-id="past-44"]')).toBeFocused();
  await expect(transcript.locator('[data-message-id="past-44"]')).toBeInViewport();
  await transcript.getByRole("button", {name:"Show newer messages"}).click();
  await expect(transcript.locator('[data-message-id="past-84"]')).toBeFocused();
  await page.getByRole("button", {name:"Jump to latest"}).click();
  await expect(transcript.locator('[data-message-id="local"]')).toBeInViewport();
  await expect(transcript.getByRole("button", {name:"Show newer messages"})).toHaveCount(0);
});

test("the composer attaches up to eight related chats and sends them with the turn", async ({
  page,
  workspace,
}) => {
  await page.goto(workspace.url);
  await expect(
    page.getByRole("heading", { name: "What would you like to work on?" }),
  ).toBeVisible();
  // Nothing to reference yet, so the control stays out of the composer.
  await expect(
    page.getByRole("button", { name: "Add related chats" }),
  ).toHaveCount(0);

  for (const name of ["First project", "Second project"])
    await mkdir(join(workspace.dir, name));
  const first = await post(page, "/api/projects", { path: join(workspace.dir, "First project") });
  const second = await post(page, "/api/projects", { path: join(workspace.dir, "Second project") });
  const scratch = await post(page, "/api/chats", { title: "Scratch ideas" });
  const billing = await post(page, "/api/chats", { project_id: second.id, title: "Billing sync" });
  const topics: Json[] = [];
  for (let i = 1; i <= 7; i++)
    topics.push(await post(page, "/api/chats", { project_id: first.id, title: "Topic " + i }));
  const schema = await post(page, "/api/chats", { project_id: first.id, title: "Schema notes" });
  await page.reload();
  await page.getByRole("button", { name: "New chat in First project" }).click();

  await page.getByLabel("Attach", {exact:true}).click();
  await page.getByRole("button", { name: "Add related chats" }).click();
  const picker = page.getByRole("dialog", { name: "Add related chats" });
  await expect(picker.getByLabel("Find a chat")).toBeFocused();
  await expect(picker.getByRole("heading", { level: 3 })).toHaveText([
    "First project · this project",
    "Second project",
    "One-off chats",
  ]);
  for (const title of ["Schema notes", "Billing sync", "Scratch ideas"])
    await picker.getByRole("button", { name: new RegExp("^" + title) }).click();
  await expect(picker.getByRole("status")).toHaveText("3 of 8 selected");
  await picker.getByLabel("Find a chat").fill("billing");
  await expect(picker.getByRole("heading", { level: 3 })).toHaveText(["Second project"]);
  await expect(
    picker.getByRole("button", { name: /^Billing sync/ }),
  ).toHaveAttribute("aria-pressed", "true");
  await page.keyboard.press("Escape");
  const chips = page.getByRole("list", { name: "Related chats" }).getByRole("listitem");
  await expect(chips).toHaveText([
    /Schema notes\s*First project/,
    /Billing sync\s*Second project/,
    /Scratch ideas\s*Standalone/,
  ]);

  // Enter sends. The real host accepts the references and the chips clear.
  const message = page.getByLabel("Message", { exact: true });
  await message.fill("Use light mode");
  // A draft includes the references the writer reviewed. Visiting a different
  // chat must neither attach those to it nor lose them on return or reload.
  await page.goto(origin(page) + "/#/chat?id=" + scratch.id);
  await expect(message).toHaveValue("");
  await expect(chips).toHaveCount(0);
  await page.goBack();
  await page.reload();
  await expect(message).toHaveValue("Use light mode");
  await expect(chips).toHaveCount(3);
  let sent = messagePosted(page);
  await message.press("Enter");
  let request = await sent;
  expect(request.postDataJSON()).toMatchObject({
    content: "Use light mode",
    mode: "send",
    context_chat_ids: [schema.id, billing.id, scratch.id],
  });
  expect((await request.response())?.ok()).toBeTruthy();
  await expect(page.getByRole("button", { name: "Apply to workspace" })).toBeVisible();
  await expect(chips).toHaveCount(0);

  // In the open chat, a removed reference is not sent.
  await page.getByLabel("Attach", {exact:true}).click();
  await page.getByRole("button", { name: "Add related chats" }).click();
  await picker.getByRole("button", { name: /^Topic 1/ }).click();
  await picker.getByRole("button", { name: /^Topic 2/ }).click();
  await picker.getByRole("button", { name: "Done" }).click();
  await page.getByRole("button", { name: "Remove related chat Topic 2" }).click();
  await message.fill("Use dark mode");
  sent = messagePosted(page);
  await page.getByRole("button", { name: "Send message" }).click();
  request = await sent;
  expect(request.postDataJSON().context_chat_ids).toEqual([topics[0].id]);
  expect((await request.response())?.ok()).toBeTruthy();
  await expect(chips).toHaveCount(0);

  // Eight is the limit; the ninth stays unavailable until one is released.
  await page.getByLabel("Attach", {exact:true}).click();
  await page.getByRole("button", { name: "Add related chats" }).click();
  await picker.getByRole("button", { name: /^Schema notes/ }).click();
  for (let i = 1; i <= 7; i++)
    await picker.getByRole("button", { name: new RegExp("^Topic " + i) }).click();
  await expect(picker.getByRole("status")).toHaveText("8 of 8 selected");
  await expect(picker.getByRole("button", { name: /^Billing sync/ })).toBeDisabled();
  await picker.getByRole("button", { name: /^Topic 7/ }).click();
  await expect(picker.getByRole("button", { name: /^Billing sync/ })).toBeEnabled();
  await picker.getByRole("button", { name: /^Topic 7/ }).click();
  await picker.getByRole("button", { name: "Done" }).click();
  await expect(chips).toHaveCount(8);
  await page.setViewportSize({ width: 420, height: 740 });
  expect(await fits(page)).toBeTruthy();
  await expect(page.getByLabel("Attach",{exact:true})).toBeVisible();
  await page.setViewportSize({ width: 1180, height: 800 });

  // Related chats travel with a steer or an explicitly queued turn.
  const current = new URLSearchParams(page.url().split("?")[1]).get("id");
  await overlay(page, (state) =>
    state.runs.unshift(
      run({ id: "fixture-live", chat_id: current, status: "running", steering: true, title: "Live turn", provider: "codex" }),
    ),
  );
  await page.route("**/api/chats/*/messages", (route) => route.fulfill({ json: {} }));
  await expect(page.getByRole("button", { name: "Stop run" })).toBeVisible();
  await expect(page.getByLabel("Follow-up action")).toHaveValue("steer");
  await message.fill("Check the release notes");
  await expect(page.getByRole("button",{name:"Steer run"})).toBeEnabled();
  sent = messagePosted(page);
  await message.press("Enter");
  request = await sent;
  expect(request.postDataJSON()).toMatchObject({ mode: "steer" });
  expect(request.postDataJSON().context_chat_ids).toHaveLength(8);
  await expect(chips).toHaveCount(0);
  await expect(page.getByLabel("Follow-up action")).toHaveValue("steer");
  await message.fill("Focus on the tests");
  sent = messagePosted(page);
  await message.press("Enter");
  request = await sent;
  expect(request.postDataJSON()).toMatchObject({ mode: "steer" });
  expect(request.postDataJSON()).not.toHaveProperty("context_chat_ids");
});

test("a Python host checks PyPI, opens upgrade steps from the sidebar and handles offline retries", async ({page, workspace}) => {
  const host: Json = {version:"0.1.0", installation:"uv-tool", command:"chaathans upgrade",
    automatic:true, checked_at:null, latest:null, available:false};
  await overlay(page, state => { state.host_update = host; });
  await page.route("**/api/host/updates/automatic", route => {
    host.automatic = route.request().postDataJSON().enabled;
    return route.fulfill({json:host});
  });
  let attempts = 0;
  await page.route("**/api/host/updates/check", route => {
    host.checked_at = new Date().toISOString();
    host.latest = ++attempts === 1 ? null : attempts === 2 ? "0.1.1" : "0.1.0";
    host.available = attempts === 2;
    return route.fulfill({json:host});
  });
  await page.goto(workspace.url);
  await page.getByRole("button", {name:/^Settings/}).click();
  const search = page.getByRole("combobox",{name:"Find a setting"});
  await search.fill("Check automatically");
  await search.press("Enter");
  await expect(page.getByRole("switch",{name:"Check automatically"})).toBeFocused();
  await expect(page.getByText("Chaathans host")).toBeVisible();
  const automatic = page.getByRole("switch", {name:"Check automatically"});
  await automatic.uncheck();
  await expect(automatic).not.toBeChecked();
  const check = page.getByRole("button", {name:"Check for updates"});
  await check.click();
  await expect(page.getByRole("alert").filter({hasText:"PyPI"})).toBeVisible();
  await page.getByRole("button", {name:"Try again", exact:true}).click();
  const shortcut = page.getByRole("button", {name:"Update to 0.1.1"});
  await expect(shortcut).toBeVisible();
  await section(page, "Appearance").click();
  await shortcut.click();
  await expect(page.getByText("Version 0.1.1 is available on PyPI.")).toBeVisible();
  await expect(page.getByRole("link", {name:"View release"})).toHaveAttribute("href", "https://github.com/adarshdigievo/chaathans/releases/tag/v0.1.1");
  await expect(page.locator(".command-line code")).toHaveText("chaathans upgrade");
  await expect(page.getByRole("button", {name:"Copy command"})).toBeVisible();
  await expect(page.getByRole("button", {name:"Run in terminal"})).toHaveCount(0);
  await page.setViewportSize({width:390, height:750});
  expect(await fits(page)).toBeTruthy();
  host.installation = "uv-wheel";
  delete host.command;
  host.instructions = "Install the newer wheel with uv tool install --force.";
  await check.click();
  await expect(page.getByText(/uv tool install --force/)).toBeVisible();
  await expect(page.getByText("No newer stable release on PyPI.")).toBeVisible();
  await expect(shortcut).toHaveCount(0);
});

test("About shows and copies the running Python host version", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const health = await (await page.request.get(origin(page) + "/api/health")).json();
  await page.getByRole("button", {name:/^Settings/}).click();
  await section(page, "About").click();
  const version = "Chaathans host " + health.version;
  await expect(page.getByText(version, {exact:true})).toBeVisible();
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", {value:{
      writeText: async (text:string) => { document.body.dataset.copiedVersion = text; },
    }});
  });
  await page.getByRole("button", {name:"Copy version"}).click();
  await expect(page.locator("body")).toHaveAttribute("data-copied-version", version);
});

test("Settings search keeps focus when leaving the agent update shortcut", async ({page,workspace}) => {
  await page.goto(workspace.url+"#/settings?id=agent-updates");
  const search = page.getByRole("combobox",{name:"Find a setting"});
  await search.fill("daily cap");
  await search.press("Enter");
  await expect(page).toHaveURL(/#\/settings$/);
  await expect(page.getByRole("combobox",{name:"At once"})).toBeFocused();
});

test("Settings search waits for desktop update availability before opening the switch", async ({page,workspace}) => {
  await page.addInitScript(() => {
    Object.assign(window, {chaathansDesktop:{
      platform:"win32",
      getUpdateState:async()=>{
        await new Promise(resolve => setTimeout(resolve,300));
        return {status:"idle",automatic:true,version:"1.4.0",notes:"",message:"Ready"};
      },
    }});
  });
  await page.goto(workspace.url+"#/settings");
  const search = page.getByRole("combobox",{name:"Find a setting"});
  await search.fill("Check automatically");
  await search.press("Enter");
  await expect(page.getByRole("switch",{name:"Check automatically"})).toBeFocused();
});

test("a late desktop update result keeps the selected version search hit", async ({page,workspace}) => {
  await page.addInitScript(() => {
    const feed = new Promise(resolve => window.addEventListener("show-test-feed", () => resolve({status:"idle"}), {once:true}));
    Object.assign(window, {chaathansDesktop:{platform:"win32", getUpdateState:()=>feed}});
  });
  await page.goto(workspace.url+"#/settings");
  const search = page.getByRole("combobox",{name:"Find a setting"});
  await search.fill("version");
  const about = page.getByRole("option",{name:/Chaathans.*About/});
  await expect(about).toHaveAttribute("aria-selected","true");
  await page.evaluate(()=>window.dispatchEvent(new Event("show-test-feed")));
  const updates = page.getByRole("option",{name:/Check automatically/});
  await expect(updates).toBeVisible();
  await expect(about).toHaveAttribute("aria-selected","true");
  await search.press("ArrowDown");
  await expect(updates).toHaveAttribute("aria-selected","true");
  await search.blur();
  await page.evaluate(() => {
    Object.assign(window.chaathansDesktop!, {getUpdateState:() => new Promise(() => {})});
  });
  await search.focus();
  await expect(updates).toHaveCount(0);
  await expect(about).toHaveAttribute("aria-selected","true");
  await search.press("Enter");
  await expect(page.locator(".settings-main h2")).toHaveText("About");
});

test("Settings search omits controls unavailable on a managed desktop", async ({page,workspace}) => {
  await page.addInitScript(() => {
    Object.assign(window, {chaathansDesktop:{
      platform:"win32", getUpdateState:async()=>({status:"managed"}), setAppshotShortcut:async()=>{},
    }});
  });
  await page.goto(workspace.url+"#/settings");
  const search = page.getByRole("combobox",{name:"Find a setting"});
  await search.fill("Global shortcut");
  await expect(page.getByRole("option",{name:/Global shortcut/})).toBeVisible();
  for (const title of ["Screen Recording","Read visible text","Check automatically"]) {
    await search.fill(title);
    await expect(page.getByText("No matching settings")).toBeVisible();
  }
});

test("release notes keep linked screenshots actionable without a chat", async ({page,workspace}) => {
  await page.addInitScript(() => {
    const url = "https://example.org/screenshot.png";
    Object.assign(window, {chaathansDesktop: {
      platform:"linux", pickFolder:async () => null, openInEditor:async () => {},
      getUpdateState:async () => ({
        version:"1.4.0", availableVersion:"1.5.0", status:"available", automatic:true,
        lastChecked:null, message:"An update is available.", progress:null,
        notes:"[![Screenshot](" + url + ")](" + url + ")",
      }),
    }});
  });
  await page.goto(workspace.url);
  await page.getByRole("button", {name:/^Settings/}).click();
  await section(page, "Updates").click();
  const notes = page.locator(".record", {hasText:"Release notes"});
  await expect(notes.getByRole("button", {name:"Screenshot"})).toBeVisible();
  await expect(notes.locator("img")).toHaveCount(0);
});

test("the desktop updater shows controls for its state and is polled only while visible", async ({
  page,
  workspace,
}) => {
  // Stands in for the desktop preload bridge.
  await page.addInitScript(() => {
    const state: Record<string, unknown> = {
      version: "1.4.0",
      status: "idle",
      message: "Check for a stable release.",
      automatic: true,
      lastChecked: null,
      availableVersion: null,
      notes: "",
      progress: null,
    };
    const calls = { state: 0, install: [] as unknown[] };
    const now = () => ({ ...state });
    Object.assign(window, {
      updater: { state, calls },
      chaathansDesktop: {
        platform: "linux",
        pickFolder: async () => null,
        openInEditor: async () => {},
        getUpdateState: async () => {
          calls.state++;
          return now();
        },
        checkForUpdates: async () => {
          Object.assign(state, {
            status: "available",
            message: "An update is available.",
            availableVersion: "1.5.0",
            notes: "## Fixes\n\n- Faster reviews",
            lastChecked: new Date().toISOString(),
          });
          return now();
        },
        // Resolves only when the download ends, like the desktop.
        downloadUpdate: () => {
          Object.assign(state, {
            status: "downloading",
            message: "Downloading the update.",
            progress: 40,
          });
          return new Promise(() => {});
        },
        installUpdate: async (whenIdle?: boolean) => {
          calls.install.push(whenIdle === true);
          Object.assign(
            state,
            whenIdle
              ? { status: "waiting", message: "Waiting for local work to finish." }
              : { status: "installing", message: "Backing up the workspace and preparing the update." },
          );
          return now();
        },
        setAutomaticUpdates: async (enabled: boolean) => {
          state.automatic = enabled;
          return now();
        },
        cancelPendingUpdate: async () => {
          Object.assign(state, { status: "ready", message: "The update is ready to install." });
          return now();
        },
      },
    });
  });
  const updater = (change?: Json) =>
    page.evaluate((next) => {
      const fixture = (window as any).updater;
      if (next) Object.assign(fixture.state, next);
      return { ...fixture.calls, automatic: fixture.state.automatic };
    }, change);
  await page.goto(workspace.url);
  await page.getByRole("button", { name: /^Settings/ }).click();
  expect((await updater()).state).toBe(0);
  await section(page, "Updates").click();
  await expect(page.getByText("Version 1.4.0 · Not checked yet")).toBeVisible();
  await expect(page.locator(".settings-main").getByRole("status")).toHaveText("Check for a stable release.");

  // About one read a second here, none after leaving the section.
  const start = (await updater()).state;
  await page.waitForTimeout(2500);
  const polled = (await updater()).state - start;
  expect(polled).toBeGreaterThanOrEqual(2);
  expect(polled).toBeLessThanOrEqual(3);
  await section(page, "Appearance").click();
  const paused = (await updater()).state;
  await page.waitForTimeout(2200);
  expect((await updater()).state).toBe(paused);
  await section(page, "Updates").click();

  const automatic = page.getByLabel("Check automatically");
  await expect(automatic).toBeChecked();
  await automatic.uncheck();
  expect((await updater()).automatic).toBe(false);

  await page.getByRole("button", { name: "Check for updates" }).click();
  await expect(page.getByText("1.4.0 installed → 1.5.0 available · Checked just now")).toBeVisible();
  const offer = page.locator(".record", { hasText: "Release notes" });
  await expect(offer.locator(".tag")).toHaveCount(0);
  await expect(offer.getByRole("listitem")).toHaveText("Faster reviews");
  await expect(page.getByRole("button", { name: "Check for updates" })).toHaveCount(0);

  await page.getByRole("button", { name: "Download update" }).click();
  await expect(page.getByRole("progressbar", { name: "Download progress" })).toHaveAttribute("value", "40");
  await expect(page.getByText("40%")).toBeVisible();
  await expect(offer.locator(".tag")).toHaveText("Downloading");
  await expect(page.locator(".settings-main").getByRole("button")).toHaveCount(0);

  // The download call is still open; the polled state alone enables install.
  await updater({ status: "ready", message: "The update is ready to install.", progress: 100 });
  await expect(page.getByRole("progressbar")).toHaveCount(0);
  await page.getByRole("button", { name: "Update when work finishes" }).click();
  await expect(page.locator(".settings-main").getByRole("status")).toHaveText("Waiting for local work to finish.");
  await expect(offer.locator(".tag")).toHaveText("Scheduled");
  await expect(page.getByRole("button", { name: "Restart and update" })).toHaveCount(0);
  await page.getByRole("button", { name: "Cancel scheduled update" }).click();
  await page.getByRole("button", { name: "Restart and update" }).click();
  await expect(page.locator(".settings-main").getByRole("status")).toHaveText(
    "Backing up the workspace and preparing the update.",
  );
  await expect(page.locator(".settings-main").getByRole("button")).toHaveCount(0);
  expect((await updater()).install).toEqual([true, false]);

  // A failed download keeps the release on offer and adds a retry.
  await updater({ status: "error", message: "The update download failed." });
  await expect(page.locator(".settings-main").getByRole("alert")).toHaveText(
    "The update download failed.",
  );
  await expect(page.getByRole("button", { name: "Download update" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  await page.setViewportSize({ width: 420, height: 740 });
  expect(await fits(page)).toBeTruthy();

  // A build without a release feed offers nothing to press.
  await updater({
    status: "local",
    message: "This local build has no release feed.",
    availableVersion: null,
    notes: "",
  });
  await expect(page.locator(".settings-main").getByRole("status")).toHaveText("This local build has no release feed.");
  await expect(page.getByText("Version 1.4.0", { exact: true })).toBeVisible();
  await expect(page.locator(".settings-main").getByRole("button")).toHaveCount(0);
  await expect(automatic).toHaveCount(0);
});


test("GitHub updates save an installer or open the release page when no installer matches", async ({page, workspace}) => {
  await page.addInitScript(() => {
    const state = {
      updateMode: "github", githubReleasePageOnly: false,
      version: "0.1.0", availableVersion: "0.2.0", notes: "", status: "available",
      message: "An update is available.", progress: null as number | null, automatic: true, lastChecked: null,
    };
    Object.assign(window, { chaathansDesktop: {
      platform: "darwin",
      onUpdateAvailable: () => () => {},
      getUpdateState: async () => ({ ...state }),
      downloadUpdate: async () => {
        if (state.githubReleasePageOnly) {
          state.message = "Opened release on GitHub.";
        } else {
          Object.assign(state, { status: "downloading", progress: 40 });
          await new Promise(resolve => window.addEventListener("finish-test-download", resolve, { once: true }));
          Object.assign(state, { status: "available", progress: null, message: "Installer saved." });
        }
        return { ...state };
      },
    } });
    window.addEventListener("test-unmatched-platform", () => { state.githubReleasePageOnly = true; });
  });
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Update to 0.2.0"}).click();
  await expect(page.getByRole("switch", { name: "Check automatically" })).toBeChecked();
  const installer = page.getByRole("button", { name: "Download installer" });
  await installer.click();
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "40");
  await page.evaluate(() => window.dispatchEvent(new Event("finish-test-download")));
  await expect(page.locator(".settings-main").getByRole("status")).toHaveText("Installer saved.");
  await expect(installer).toBeEnabled();
  await expect(page.getByRole("button", { name: "Restart and update" })).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new Event("test-unmatched-platform")));
  await page.getByRole("button", { name: "View release on GitHub" }).click();
  await expect(page.locator(".settings-main").getByRole("status")).toHaveText("Opened release on GitHub.");
  await expect(installer).toHaveCount(0);
  const search = page.getByRole("combobox",{name:"Find a setting"});
  await search.fill("daily cap");
  await search.press("Enter");
  await expect(page.getByRole("combobox",{name:"At once"})).toBeFocused();
});

test("GitHub updates offer to open a verified Mac disk image and keep a save option on failure", async ({page, workspace}) => {
  await page.addInitScript(() => {
    const state = {
      updateMode:"github", githubDmgId:"dmg-2", automatic:true, lastChecked:null,
      version:"0.1.0", availableVersion:"0.2.0", status:"available", notes:"",
      message:"Chaathans will verify and open the disk image. Finish installing in Finder.",
    };
    Object.assign(window, {chaathansDesktop:{
      platform:"darwin",
      onUpdateAvailable: () => () => {},
      getUpdateState: async () => ({...state}),
      downloadUpdate: async (id?:string) => {
        if (id === state.githubDmgId) Object.assign(state,{status:"error",message:"Could not open the disk image."});
        else if (id === undefined) Object.assign(state,{status:"available",message:"Installer saved."});
        return {...state};
      },
    }});
  });
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Update to 0.2.0"}).click();
  await page.getByRole("button",{name:"Download and open DMG"}).click();
  await expect(page.getByText("Could not open the disk image.")).toBeVisible();
  await page.getByRole("button",{name:"Download installer"}).click();
  await expect(page.getByText("Installer saved.")).toBeVisible();
});

test("GitHub updates wait for an explicit restart request and keep wrapped release links aligned", async ({page, workspace}, info) => {
  const url = "https://github.com/adarshdigievo/chaathans/pull/2";
  await page.addInitScript(({url}) => {
    const state = {
      updateMode:"github", githubReleasePageOnly:false, githubUpdateId:"offer-2", automatic:true,
      version:"0.1.0", availableVersion:"0.2.0", status:"available", lastChecked:null,
      notes:"- Add optional interactive visuals to chat replies by @adarshdigievo in " + url,
      message:"Chaathans will verify the update, wait for active work and back up your workspace before restarting.",
    };
    Object.assign(window, {chaathansDesktop:{
      platform:"win32",
      onUpdateAvailable: () => () => {},
      getUpdateState: async () => ({...state}),
      updateAndRestart: async (id:string) => {
        if (id !== state.githubUpdateId) throw Error("Wrong release");
        Object.assign(state,{status:"waiting", message:"Waiting for local work to finish."});
        return {...state};
      },
      cancelPendingUpdate: async () => {
        Object.assign(state,{status:"available", message:"Scheduled update canceled."});
        return {...state};
      },
    }});
  }, {url});
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Update to 0.2.0"}).click();
  const apply = page.getByRole("button",{name:"Update and restart"});
  await expect(apply).toBeEnabled();
  const link = page.getByRole("button",{name:url, exact:true});
  await page.emulateMedia({colorScheme:"dark"});
  await expect(link).toBeVisible();
  // Exercise widths where the text alone fits, but the trailing icon would wrap.
  const orphaned = await link.evaluate(el => {
    const text = document.createRange();
    text.selectNodeContents(el.firstChild!);
    const start = Math.ceil(text.getBoundingClientRect().width);
    const icon = el.querySelector("svg")!;
    const failures = [];
    for (let width = start; width <= start + 20; width++) {
      el.style.width = width + "px";
      const last = Array.from(text.getClientRects()).at(-1)!;
      const rect = icon.getBoundingClientRect();
      if (rect.top > last.bottom || rect.right > el.getBoundingClientRect().right + 1) failures.push(width);
    }
    el.style.removeProperty("width");
    return failures;
  });
  expect(orphaned).toEqual([]);
  for (const width of [1180, 420, 340]) {
    await page.setViewportSize({width, height:800});
    await expect(link).toBeVisible();
    const {offset, lines} = await link.evaluate(el => {
      const text = document.createRange();
      text.selectNodeContents(el.firstChild!);
      const line = Array.from(text.getClientRects()).at(-1)!;
      const icon = el.querySelector("svg")!.getBoundingClientRect();
      return {offset:Math.abs((line.top + line.bottom - icon.top - icon.bottom) / 2), lines:text.getClientRects().length};
    });
    expect(offset).toBeLessThan(2);
    if (width === 340) expect(lines).toBeGreaterThan(1);
    expect(await fits(page)).toBeTruthy();
    await page.locator(".settings-main").screenshot({path:info.outputPath("updates-" + width + ".png")});
  }
  await apply.click();
  await page.getByRole("button",{name:"Cancel scheduled update"}).click();
  await expect(apply).toBeEnabled();
});

test("a watch can target the correct same-named project by folder using the keyboard", async ({page,workspace}) => {
  await overlay(page,state => {
    for (let i=0;i<16;i++) state.projects.push({id:"target-"+i,name:i<2 ? "Transport" : "Project "+i,path:"/checkout/"+i+"/src"});
  });
  await page.goto(workspace.url);
  await page.goto(origin(page)+"/#/watches");
  await page.getByRole("button",{name:"All watches",exact:true}).click();
  await page.getByRole("button",{name:"New watch",exact:true}).click();
  const dialog=page.getByRole("dialog",{name:"New watch",exact:true});
  const start=dialog.getByRole("button",{name:"Start watching",exact:true});
  await expect(start).toBeDisabled();
  await dialog.getByRole("button",{name:/^Project /}).click();
  const search=dialog.getByRole("combobox",{name:"Search destinations"});
  await search.fill("transport");
  await expect(dialog.getByRole("listbox",{name:"Destinations"}).getByRole("option")).toHaveCount(2);
  await search.press("ArrowDown");
  await search.press("Enter");
  await expect(dialog.getByRole("button",{name:/Transport.*checkout\/1\/src/})).toBeFocused();
  await dialog.getByLabel("Watch source").selectOption("file");
  await dialog.getByLabel("Specification file").fill("schema.json");
  await expect(start).toBeEnabled();
});

test("organization watches send only the chosen organization scope", async ({page,workspace}) => {
  await page.goto(workspace.url);
  await expect(page.getByRole("heading",{name:"What would you like to work on?"})).toBeVisible();
  const folder=join(workspace.dir,"Scoped project");
  await mkdir(folder);
  const project=await post(page,"/api/projects",{path:folder});
  await page.goto(origin(page)+"/#/watches");
  await page.reload();
  await page.getByRole("button",{name:"All watches",exact:true}).click();
  await page.getByRole("button",{name:"New watch"}).click();
  const dialog=page.getByRole("dialog",{name:"New watch"});
  await dialog.getByRole("combobox",{name:"Watch source",exact:true}).selectOption("github_notifications");
  await dialog.getByLabel("GitHub repository").fill("different/repo");
  await dialog.getByLabel("Notification scope").selectOption("organization");
  await dialog.getByLabel("GitHub organization").fill("example");
  await dialog.getByLabel("Watch for").selectOption("maintainer");
  await dialog.getByLabel("Include earlier activity").selectOption("1");
  await expect(dialog.getByLabel("GitHub repository")).toHaveCount(0);
  let payload: Json | undefined;
  await page.route("**/api/watches",async route=>{
    payload=route.request().postDataJSON();
    await route.fulfill({json:{id:"org-watch",...payload}});
  });
  await dialog.getByRole("button",{name:"Start watching"}).click();
  await expect(dialog).toHaveCount(0);
  expect(payload).toEqual({project_id:project.id,kind:"github_notifications",inbox_mode:"maintainer",backfill_days:1,organization:"example",interval_seconds:300});
});

test("appearance proposals preview the requested changes in chat and preserve their exact data", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  const chat = await post(page, "/api/chats", { title: "Reading size" });
  const value = {
    kind: "settings", scope: "global",
    config: { typography: { chat_size: 19, code_size: 17 }, show_top_tabs: false,
      custom_theme: {name: "Office", mode: "dark", background: "#172228", accent: "#36bada"} },
    based_on: { "typography.chat_size": 14, "typography.code_size": 17, show_top_tabs: true,
      "custom_theme.name": "Office", "custom_theme.mode": "dark", "custom_theme.background": "#172228", "custom_theme.accent": "#347aa7" },
  };
  const legacy = { kind: "settings", scope: "global", config: { typography: { chat_size: 16 } } };
  const proposal = (id: string, title: string, settings: Json, tool = "customize_interface") => ({
    id, title, tool, kind: "workspace_change", status: "pending", project_id: null,
    run_id: "fixture-run", chat_id: chat.id, description: "Apply the selected workspace appearance settings.",
    value: settings, content: JSON.stringify(settings, null, 2),
  });
  await overlay(page, state => state.approvals.push(
    proposal("appearance-now", "Adjust reading size", value), proposal("appearance-older", "Earlier font draft", legacy),
    proposal("palette-old", "Early palette", value.config.custom_theme, "propose_theme"),
    proposal("editor-old", "Early editor shortcut", {enabled: true, editor: "zed"}, "propose_ide_shortcut"),
    proposal("palette-new", "Revised palette", {kind: "settings", config: {theme: "custom"}, based_on: {theme: "light"}}, "propose_theme"),
    proposal("editor-new", "Revised editor", {kind: "settings", config: {editor: "cursor"}, based_on: {editor: "code"}}, "propose_ide_shortcut"),
  ));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const card = page.getByRole("region", { name: "Adjust reading size" });
  const preview = card.getByLabel("Appearance settings");
  await expect(preview.locator("dt")).toHaveText(["Chat font size", "Top tabs", "Accent"]);
  await expect(preview.locator("dd")).toHaveText(["Previously 14 px→Requested 19 px", "Previously Shown→Requested Hidden", "Previously #347aa7→Requested #36bada"]);
  await expect(preview.locator(".proposal-color").last()).toHaveCSS("background-color", "rgb(54, 186, 218)");
  await expect(card.getByRole("button", {name: "Approve local action"})).toBeVisible();
  await expect(card.getByRole("button", {name: "Decline"})).toBeVisible();
  const old = page.getByRole("region", {name: "Earlier font draft"});
  await expect(old.locator("dd")).toHaveText("Requested 16 px");
  await expect(old.getByText("Previously")).toHaveCount(0);
  await expect(page.getByRole("region", {name: "Early palette"}).locator("dd")).toHaveText(["Requested Custom", "Requested Office", "Requested Dark", "Requested #172228", "Requested #36bada"]);
  await expect(page.getByRole("region", {name: "Early editor shortcut"}).locator("dd")).toHaveText(["Requested Shown", "Requested Zed"]);
  await expect(page.getByRole("region", {name: "Revised palette"}).locator("dd")).toHaveText("Previously Light→Requested Custom");
  await expect(page.getByRole("region", {name: "Revised editor"}).locator("dd")).toHaveText("Previously VS Code→Requested Cursor");
  await card.getByRole("button", {name: "Review details"}).click();
  const inspector = page.getByRole("complementary", {name: "Inspector"});
  await expect(inspector.getByLabel("Appearance settings").locator("dt")).toHaveText(["Chat font size", "Top tabs", "Accent"]);
  await inspector.getByText("Exact proposal", {exact: true}).click();
  expect(JSON.parse(await inspector.locator("details pre").innerText())).toEqual(value);
});

test("dragging either sidebar preserves both widths across a reload and a narrow window", async ({page, workspace}) => {
  await page.setViewportSize({width:1520, height:850});
  await page.goto(workspace.url);
  const navigation = page.getByRole("complementary", {name:"Workspace navigation"});
  const inspector = page.getByRole("complementary", {name:"Inspector"});
  const left = page.getByRole("separator", {name:"Sidebar width"});
  const right = page.getByRole("separator", {name:"Inspector width"});
  const width = (pane:Locator) => pane.evaluate(el => Math.round(el.getBoundingClientRect().width));
  const openInspector = async () => {
    await page.getByRole("button", {name:"Open a surface"}).click();
    await page.getByRole("menuitem", {name:"Activity", exact:true}).click();
    await expect(inspector).toBeVisible();
  };
  async function drag(handle:Locator, delta:number) {
    await expect(handle).toBeVisible();
    const box = await handle.boundingBox();
    if (!box) throw Error("Resize handle has no pointer target");
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + delta, y, {steps:5});
    await page.mouse.up();
  }
  await openInspector();
  const initialLeft = await width(navigation), initialRight = await width(inspector);
  await drag(left, 72);
  await expect.poll(() => width(navigation)).toBeGreaterThan(initialLeft + 65);
  const savedLeft = await width(navigation);
  await expect.poll(() => width(inspector)).toBe(initialRight);
  await drag(right, -80);
  await expect.poll(() => width(inspector)).toBeGreaterThan(initialRight + 72);
  const savedRight = await width(inspector);
  await expect.poll(() => width(navigation)).toBe(savedLeft);
  const storedWidths = async () => {
    const {preferences} = await hostState(page);
    return [preferences.sidebar_width, preferences.inspector_width];
  };
  await expect.poll(storedWidths).toEqual([savedLeft, savedRight]);
  await page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });
  await page.reload();
  await expect.poll(() => width(navigation)).toBe(savedLeft);
  if (!await inspector.isVisible()) await openInspector();
  await expect.poll(() => width(inspector)).toBe(savedRight);
  for (const viewportWidth of [1000, 880]) {
    await page.setViewportSize({width:viewportWidth, height:800});
    await expect.poll(() => width(page.locator("main.work"))).toBeGreaterThanOrEqual(360);
    await expect(left).toBeVisible();
    await expect(right).toBeVisible();
    const composer = page.locator(".composer");
    await expect(composer.getByLabel("Message", {exact:true})).toBeVisible();
    await expect.poll(() => composer.locator(".tools").evaluate(row => row.scrollWidth - row.clientWidth)).toBeLessThanOrEqual(1);
    expect(await fits(page)).toBe(true);
  }
  await page.setViewportSize({width:390, height:800});
  await expect(page.getByRole("dialog", {name:"Inspector"})).toBeVisible();
  await expect(right).toBeHidden();
  await expect(left).toBeHidden();
  expect(await fits(page)).toBe(true);
  expect(await storedWidths()).toEqual([savedLeft, savedRight]);
  await page.setViewportSize({width:1520, height:850});
  await expect.poll(() => width(navigation)).toBe(savedLeft);
  await expect.poll(() => width(inspector)).toBe(savedRight);
});

test("the navigation resize handle supports keyboard limits and restores its width after collapse", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const handle = page.getByRole("separator", {name:"Sidebar width"});
  const navigation = page.getByRole("complementary", {name:"Workspace navigation"});
  await expect(handle).toBeVisible();
  const min = Number(await handle.getAttribute("aria-valuemin"));
  const max = Number(await handle.getAttribute("aria-valuemax"));
  expect(max).toBeGreaterThan(min);
  const actualWidth = () => navigation.evaluate(el => Math.round(el.getBoundingClientRect().width));
  await handle.press("Home");
  await expect.poll(actualWidth).toBe(min);
  await handle.press("ArrowRight");
  await expect.poll(actualWidth).toBeGreaterThan(min);
  await handle.press("ArrowLeft");
  await expect.poll(actualWidth).toBe(min);
  await handle.press("End");
  await expect.poll(actualWidth).toBe(max);
  await handle.press("ArrowRight");
  await expect(handle).toHaveAttribute("aria-valuenow", String(max));
  await page.getByRole("button", {name:"Hide sidebar"}).click();
  await expect(handle).toBeHidden();
  await page.getByRole("button", {name:"Show navigation"}).click();
  await expect.poll(actualWidth).toBe(max);
});

test("cancelling a sidebar drag restores the embedded website and skips the preference write", async ({page, workspace, browserName}) => {
  test.skip(browserName !== "chromium", "Touch cancellation uses Chromium's input driver");
  await page.setViewportSize({width:1440, height:840});
  await page.addInitScript(() => {
    const website = async (request:{action:string; bounds?:{width:number} | null}) => {
      if (request.action === "bounds") (window as any).websiteBounds = request.bounds;
    };
    Object.assign(window, {chaathansDesktop:{platform:"linux", website}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Open a surface"}).click();
  await page.getByRole("menuitem", {name:"Browser", exact:true}).click();
  const address = page.getByLabel("Preview URL");
  await address.fill("https://example.org/docs");
  await address.press("Enter");
  const nativeWidth = () => page.evaluate(() => (window as any).websiteBounds?.width ?? 0);
  await expect.poll(nativeWidth).toBeGreaterThan(100);
  const originalNative = await nativeWidth();
  const handle = page.getByRole("separator", {name:"Inspector width"});
  const box = (await handle.boundingBox())!;
  const x = box.x + box.width / 2, y = box.y + box.height / 2;
  const width = () => handle.getAttribute("aria-valuenow").then(Number);
  const original = await width();
  const savedWidth = async () => (await hostState(page)).preferences.inspector_width;
  const originalPreference = await savedWidth();
  let writes = 0;
  page.on("request", request => {
    if (request.method() === "PATCH" && new URL(request.url()).pathname === "/api/preferences"
      && "inspector_width" in (request.postDataJSON() ?? {})) writes++;
  });

  const driver = await page.context().newCDPSession(page);
  await driver.send("Input.dispatchTouchEvent", {type:"touchStart", touchPoints:[{x,y}]});
  await expect.poll(nativeWidth).toBe(0);
  await driver.send("Input.dispatchTouchEvent", {type:"touchMove", touchPoints:[{x:x-65,y}]});
  await expect.poll(width).toBeGreaterThan(original + 50);
  await driver.send("Input.dispatchTouchEvent", {type:"touchCancel", touchPoints:[]});
  await driver.detach();
  await expect.poll(width).toBe(original);
  await expect.poll(nativeWidth).toBe(originalNative);
  expect(await savedWidth()).toBe(originalPreference);
  expect(writes).toBe(0);

  await page.mouse.move(x, y);
  await page.mouse.down();
  await expect.poll(nativeWidth).toBe(0);
  await page.mouse.move(x - 40, y);
  await page.mouse.up();
  await expect.poll(nativeWidth).toBe(originalNative + 40);
  await expect.poll(savedWidth).toBe(original + 40);
  expect(writes).toBe(1);
});

test("a push preview shows the target and patch before the exact payload", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  const chat = await post(page, "/api/chats", { title: "Release preview" });
  const patch = "--- a/version.txt\n+++ b/version.txt\n@@ -1 +1 @@\n-1\n+2\n";
  const value = {
    action: "push", branch: "main", destination: "git@example.invalid:team/sample.git", target_ref: "refs/heads/main",
    revision: "a".repeat(40), remote_revision: "b".repeat(40), commits: "aaaaaaa Bump version", diff: patch,
  };
  await overlay(page, state => state.approvals.push({
    id: "fixture-push", tool: "draft_git_action", kind: "workspace_change", status: "pending", title: "Push the reviewed revision",
    project_id: null, run_id: "fixture-run", chat_id: chat.id, description: "Review this sample push.", value, content: JSON.stringify(value, null, 2),
  }));
  let decisions = 0;
  await page.route("**/api/approvals/fixture-push/*", route => { decisions++; return route.abort(); });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const card = page.locator(".action-card");
  const opener = card.getByRole("button", { name: "Review details" });
  await expect(card.getByText("git push origin main",{exact:true})).toBeVisible();
  await expect(card.getByRole("button", { name: "Approve and push to origin" })).toBeVisible();
  await expect(card.getByRole("button", { name: "Decline" })).toBeVisible();
  await opener.press("Enter");
  const inspector = page.getByRole("complementary", { name: "Inspector" });
  await expect(inspector.locator("dd")).toHaveText([value.branch, value.destination, value.target_ref, value.revision]);
  const divider = page.getByRole("separator", {name:"Inspector width"});
  const initial = Number(await divider.getAttribute("aria-valuenow"));
  await divider.press("ArrowLeft");
  await expect(divider).toHaveAttribute("aria-valuenow", String(initial + 24));
  const bounds = await divider.boundingBox();
  if (!bounds) throw Error("Missing inspector divider");
  await page.mouse.move(bounds.x + 4, bounds.y + 24);
  await page.mouse.down();
  await page.mouse.move(bounds.x - 50, bounds.y + 24);
  await page.mouse.up();
  expect(Number(await divider.getAttribute("aria-valuenow"))).toBeGreaterThan(initial + 24);
  await divider.press("Home");
  await expect(divider).toHaveAttribute("aria-valuenow", (await divider.getAttribute("aria-valuemin"))!);
  await divider.press("End");
  await expect(divider).toHaveAttribute("aria-valuenow", (await divider.getAttribute("aria-valuemax"))!);
  await expect(inspector.getByText(value.commits, { exact: true })).toBeVisible();
  expect(await inspector.getByLabel("Unified diff").textContent()).toBe(patch);
  expect(await inspector.locator("details").evaluate(d => d.open)).toBe(false);
  await inspector.getByText("Exact proposal", { exact: true }).click();
  expect(JSON.parse(await inspector.locator("details pre").innerText())).toEqual(value);
  await expect(page.getByRole("button", { name: "Approve and push to origin" })).toHaveCount(1);
  await page.keyboard.press("Escape");
  await expect(opener).toBeFocused();
  await page.setViewportSize({width:390, height:800});
  await opener.click();
  const sheet = page.getByRole("dialog", {name:"Inspector"});
  await expect(sheet).toBeVisible();
  await expect(sheet.getByRole("button", {name:"Decline"})).toBeVisible();
  await sheet.getByRole("tab", {name:"Changes"}).focus();
  await page.keyboard.press("ArrowRight");
  await expect(sheet.getByRole("tab", {name:"Changes"})).toBeFocused();
  await expect(sheet.getByRole("tab", {name:"Previews"})).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(opener).toBeFocused();
  expect(decisions).toBe(0);
});

test("the run inspector reads recorded plans, terminal output and file patches", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  const chat = await post(page, "/api/chats", { title: "Verify retry handling" });
  const patch1 = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-1\n+2\n";
  const patch2 = "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-3\n+4\n";
  const rename = "diff --git a/old.py b/a/new name.py\nsimilarity index 100%\nrename from old.py\nrename to a/new name.py\n";
  const binary = "diff --git a/tiles b/grid.png b/tiles b/grid.png\nindex ad46e3..1c4f8a 100644\nBinary files a/tiles b/grid.png and b/tiles b/grid.png differ\n";
  const mode = 'diff --git "a/clip\\tname" "b/clip\\tname"\nold mode 100644\nnew mode 100755\n';
  const allPatches = patch1 + patch2 + rename + binary + mode;
  const writer = run({ id: "fixture-run", chat_id: chat.id, title: "Verify retry handling", evidence: [
    { kind: "check", title: "pytest", content: "Exit code 0.\nThree checks passed." },
    { kind: "diff", title: "Updated limits", content: allPatches, path: "a.py" },
  ] });
  await overlay(page, state => state.runs.push(writer));
  await page.route("**/api/chats/" + chat.id, async route => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}}); const detail = await response.json(); detail.runs = [writer];
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json: detail });
  });
  await page.route("**/api/runs/fixture-run/events?*", route => route.fulfill({ json: [
    { seq: 1, type: "plan", entries: [{ content: "Check retries on the final attempt", status: "completed" }] },
    { seq: 2, type: "tool", id: "test-run", kind: "execute", status:"in_progress", session_id:"worker-a", title: "Run tests" },
    { seq: 3, type: "tool", id: "test-run", kind: "read", status:"in_progress", session_id:"worker-b", title: "Read retry policy", input:{path:"retry.md"} },
    { seq: 4, type: "tool", id: "test-run", status:"completed", session_id:"worker-a", result: "3 passed" },
  ] }));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const toggle = page.getByRole("button", {name: /Verify retry handling.*Completed/});
  const inspect = page.getByRole("button", {name:"Inspect run", exact:true});
  const inspector = page.getByRole("complementary", { name: "Inspector" });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  const hint = inspect.getByText("Inspect run", {exact:true});
  await inspect.hover();
  await expect(hint).toBeVisible();
  await page.mouse.move(0, 0);
  await expect(hint).toBeHidden();
  await toggle.focus();
  await page.keyboard.press(tabKey(page));
  await expect(inspect).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(inspect).toHaveAttribute("aria-expanded", "true");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(inspector.getByRole("tabpanel", { name: "Output" })).toContainText("Three checks passed.");
  await page.keyboard.press("Escape");
  await expect(inspect).toBeFocused();
  await expect(inspect).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(inspector).toHaveCount(0);
  await inspect.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(inspector.getByRole("tabpanel", { name: "Output" })).toContainText("Three checks passed.");
  await inspector.getByRole("tab", { name:"Activity" }).click();
  const calls = inspector.getByRole("region", {name:"Tool calls"});
  await expect(calls.getByRole("button")).toHaveCount(2);
  await expect(calls.getByRole("button", {name:/Run tests/})).toContainText(/completed|done/i);
  await expect(calls.getByRole("button", {name:/Read retry policy/})).toBeVisible();
  await expect(inspector.getByRole("list", {name:"Plan steps"})).toContainText("Check retries on the final attempt");
  await expect(inspector.getByRole("tabpanel", {name:"Activity"})).not.toContainText('"entries"');
  await inspector.getByRole("tab", { name:"Plan" }).click();
  await expect(inspector.getByRole("listitem")).toContainText("Check retries on the final attempt");
  await inspector.getByRole("tab", {name:"Changes"}).click();
  expect(await inspector.getByLabel("Unified diff").textContent()).toBe(allPatches);
  for (const [label, patch] of [["b.py", patch2], ["a/new name.py", rename], ["tiles b/grid.png", binary], ["clip\\tname", mode]]) {
    await inspector.getByLabel("Changed file").selectOption({ label });
    expect(await inspector.getByLabel("Unified diff").textContent()).toBe(patch);
  }
});

test("run usage shows the latest context window, reported turn tokens and partial saved reports", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Usage reports"});
  const live = run({id:"meter", chat_id:chat.id, title:"Live usage", status:"running"});
  const saved = run({id:"partial", chat_id:chat.id, title:"Saved usage", usage:{inputTokens:25, used:100}});
  const runs = [live, saved];
  await overlay(page, state => {state.runs = runs;});
  await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat, messages:[], runs}}));
  const context = {used:14029, size:475000};
  const events: Json[] = [
    {seq:1, type:"reasoning", text:"Check both token counts."},
    {seq:2, type:"usage", ...context},
    {seq:3, type:"usage", ...context, totalTokens:14029, inputTokens:14017, outputTokens:12,
      cachedReadTokens:0, cachedWriteTokens:0, thoughtTokens:0},
  ];
  await page.route("**/api/runs/meter/events?*", route => {
    const after = Number(new URL(route.request().url()).searchParams.get("after"));
    return route.fulfill({json:events.filter(event=>event.seq>after)});
  });
  await page.route("**/api/runs/partial/events?*", route => route.fulfill({json:[]}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  async function inspect(title: string) {
    const row = page.locator(".run").filter({has:page.locator(".run-name", {hasText:title})});
    await row.locator(".run-toggle").click();
    await row.getByRole("button",{name:"Inspect run"}).click();
  }
  await inspect("Live usage");
  const usage = page.getByRole("region",{name:"Usage",exact:true});
  const meter = usage.getByRole("meter",{name:"Context window"});
  await expect(meter).toHaveAttribute("aria-valuetext","14,029 of 475,000 tokens");
  await expect(usage.locator("xpath=following-sibling::details").filter({hasText:"Thinking"})).toHaveCount(1);
  await expect(usage.locator("dd")).toHaveText(["14,029","14,017","12","0","0","0"]);
  await expect(usage.getByText("Session cost")).toHaveCount(0);
  events.push({seq:4, type:"usage", used:2000, size:475000, cost:{amount:0.025, currency:"credits"}});
  await expect(meter).toHaveAttribute("aria-valuenow","2000");
  await expect(usage.locator("dd")).toHaveText(["14,029","14,017","12","0","0","0"]);
  await expect(usage).toContainText("0.025 credits");
  await page.getByRole("button",{name:"Close inspector"}).click();
  await inspect("Saved usage");
  await expect(usage.locator("dt")).toHaveText(["Input"]);
  await expect(usage.locator("dd")).toHaveText(["25"]);
  await expect(usage).toContainText("100 tokens used");
  await expect(meter).toHaveCount(0);
});

test("Browser opens the live workspace browser from a command-only run without sending the workspace cookie", async ({ page, workspace }, info) => {
  const requests: { path: string; host: string; cookie: boolean; referrerOrigin: string | null }[] = [];
  const fixture = createServer((req,res) => {
    requests.push({ path: req.url || "", host: req.headers.host || "", cookie: !!req.headers.cookie,
      referrerOrigin: req.headers.referer ? new URL(req.headers.referer).origin : null });
    res.writeHead(200, {"Content-Type":"text/html; charset=utf-8"});
    res.end(`<!doctype html><html lang="en"><meta charset="utf-8"><title>Catalog response format</title>
      <style>
      :root { color-scheme: light dark; font: 14px/1.55 system-ui,sans-serif; }
      body { max-width: 40rem; margin: 0 auto; padding: 1.5rem; }
      header { font-size: .85rem; color: GrayText; }
      h1 { font-size: 1.65rem; line-height: 1.2; margin: 1.6rem 0 .7rem; }
      h2 { font-size: 1rem; margin-top: 1.6rem; }
      pre { border: 1px solid color-mix(in srgb, CanvasText 20%, Canvas); border-radius: .4rem; padding: .85rem; overflow: auto; }
      </style><header>Juniper SDK / Reference</header><main><h1>Catalog response format</h1>
      <p>Each page contains a list of items and a cursor for the next page.</p>
      <h2>Last page</h2><pre>{\n  "items": [],\n  "next_cursor": null\n}</pre></main></html>`);
  });
  await new Promise<void>(resolve => fixture.listen(0,"127.0.0.1",resolve));
  try {
    const address = fixture.address();
    if (!address || typeof address === "string") throw Error("Preview server has no port");
    await page.goto(workspace.url);
    const chat = await post(page, "/api/chats", {title:"Check local tools"});
    const turn = run({id:"command-only", chat_id:chat.id, title:"Check local tools", evidence:[
      {kind:"check",title:"python -c 'import sys; print(sys.executable)'",content:"/usr/bin/python"},
      {kind:"test",title:"pytest -q",content:"4 tests passed\nTest fixture: https://example.org/fixture.json"},
    ]});
    await overlay(page,state=>{state.runs=[turn];});
    await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,runs:[turn],messages:[]}}));
    await page.route("**/api/runs/command-only/events?*",route=>route.fulfill({json:[]}));
    await page.goto(origin(page)+"/#/chat?id="+chat.id);
    const inspect = page.getByRole("button",{name:"Inspect run",exact:true});
    await inspect.click();
    const panel = page.getByRole("complementary", {name:"Inspector"});
    const output = panel.getByRole("tabpanel",{name:"Output"});
    await expect(output).toContainText("/usr/bin/python");
    await expect(output).toContainText("4 tests passed");
    await expect(panel.getByRole("tab",{name:"Browser",exact:true})).toHaveCount(0);
    await expect(panel.getByRole("tab",{name:"Previews",exact:true})).toHaveCount(0);
    await panel.getByRole("button",{name:"Open a surface"}).click();
    await panel.getByRole("menuitem",{name:"Browser"}).click();
    await expect(panel.getByRole("heading",{name:"Browser",exact:true})).toBeFocused();
    const field = panel.getByLabel("Preview URL");
    await expect(field).toBeVisible();
    await expect(panel.getByText("Recorded checks",{exact:true})).toHaveCount(0);
    await expect(output).toHaveCount(0);
    await expect(field).toHaveCSS("border-top-width","0px");
    expect(await field.evaluate(input => input.clientHeight <= input.parentElement!.clientHeight)).toBe(true);
    await page.screenshot({path:info.outputPath("browser-empty.png")});
    await field.fill(origin(page) + "/api/state");
    await panel.getByRole("button",{name:"Preview",exact:true}).click();
    await expect(panel.getByRole("alert")).toContainText("outside the Chaathans host");
    await field.fill("https://example.org/docs");
    await panel.getByRole("button",{name:"Preview",exact:true}).click();
    await expect(panel.getByRole("link",{name:"Open in browser"})).toHaveAttribute("rel","noopener noreferrer");
    await expect(panel.locator("iframe")).toHaveCount(0);
    const url = "http://127.0.0.1:" + address.port + "/demo";
    await field.fill(url);
    expect(requests).toEqual([]);
    await panel.getByRole("button",{name:"Preview",exact:true}).click();
    const frame = panel.locator("iframe");
    if (await page.evaluate(() => "credentialless" in HTMLIFrameElement.prototype)) {
      await expect(frame).toHaveAttribute("sandbox","allow-scripts");
      const heading = frame.contentFrame().getByRole("heading",{name:"Catalog response format"});
      await expect(heading).toBeVisible();
      await heading.click();
      await page.screenshot({path:info.outputPath("browser-local-document.png")});
      await expect.poll(() => requests.length).toBeGreaterThan(0);
      expect(requests.every(r => !r.cookie && r.referrerOrigin !== origin(page))).toBeTruthy();
    } else {
      await expect(frame).toHaveCount(0);
      await expect(panel.getByText("Use Open in browser to visit this page.")).toBeVisible();
      expect(requests).toHaveLength(0);
    }
    const external = panel.getByRole("link",{name:"Open in browser"});
    await expect(external).toHaveAttribute("href", url.replace("127.0.0.1","localhost"));
    const opened = page.waitForEvent("popup");
    await external.click();
    const browser = await opened;
    await expect(browser.getByRole("heading",{name:"Catalog response format"})).toBeVisible();
    expect(requests.every(r => !r.cookie && r.referrerOrigin !== origin(page))).toBeTruthy();
    const initial = requests.find(r => r.host.startsWith("localhost:") && r.path === "/demo");
    expect(initial).toMatchObject({cookie:false, referrerOrigin:null});
    await browser.close();
    await inspect.click();
    await expect(output).toContainText("pytest -q");
    await panel.getByRole("button",{name:"Close inspector",exact:true}).click();
    await expect(field).toHaveValue(url);
  } finally {
    fixture.closeAllConnections();
    await new Promise<void>(resolve => fixture.close(() => resolve()));
  }
});

test("a chat opened ahead of the workspace snapshot waits for its project inspector", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const launcher = page.getByRole("button", {name:"Workspace inspector"});
  await expect(launcher).toBeVisible();
  let resume!: () => void;
  const held = new Promise<void>(resolve => { resume = resolve; });
  await page.route("**/api/state", async route => {
    await held;
    await route.continue();
  });
  try {
    const folder = join(workspace.dir, "New project");
    await mkdir(folder);
    const project = await post(page, "/api/projects", {path:folder});
    const chat = await post(page, "/api/chats", {title:"Inspect this", project_id:project.id});
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    await expect(page.locator(".chat-view:not(.fresh)")).toBeVisible();
    expect(await launcher.isVisible()).toBe(false);
  } finally {
    resume();
  }
  await launcher.click();
  const tools = page.getByRole("group", {name:"Workspace tools"});
  await expect(tools.getByRole("button", {name:"Files", exact:true})).toBeEnabled();
  await tools.getByRole("button", {name:"Terminal", exact:true}).click();
  await expect(tools.getByRole("button", {name:"Terminal", exact:true})).toHaveAttribute("aria-pressed", "true");
});

test("the surface menu opens scoped tools, preserves files under reviews and across a resize", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const globalMenu = page.getByRole("button", {name:"Open a surface"});
  await globalMenu.click();
  await expect(page.getByRole("menuitem", {name:"Files"})).toBeDisabled();
  await expect(page.getByRole("menuitem", {name:"Diff"})).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(globalMenu).toBeFocused();

  const folder = join(workspace.dir, "Sidebar project");
  await mkdir(folder);
  const project = await post(page, "/api/projects", {path:folder});
  const chat = await post(page, "/api/chats", {project_id:project.id, title:"Inspect changes"});
  await overlay(page, state => state.approvals.push({
    id:"inspect-doc", title:"Edit guide", status:"pending", kind:"file_edit", tool:"draft_file_edit",
    diff:"--- a/guide.txt\n+++ b/guide.txt\n@@ -1 +1 @@\n-Old text.\n+One small edit.",
    path:"guide.txt", content:"One small edit.", description:"Update guide.", project_id:project.id, chat_id:chat.id,
  }));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await page.getByRole("button", {name:"Open project diff"}).click();
  const dock = page.getByRole("complementary", {name:"Inspector"});
  await expect(dock.getByRole("heading", {name:"Diff",exact:true})).toBeFocused();
  await expect(dock.getByText("This project does not use Git.")).toBeVisible();

  const tools = dock.getByRole("group",{name:"Workspace tools"});
  const files = tools.getByRole("button",{name:"Files",exact:true});
  await files.click();
  await expect(dock.getByRole("heading", {name:"Files",exact:true})).toBeVisible();
  await page.getByRole("button", {name:"Review details"}).click();
  await expect(dock.getByRole("heading", {name:"Edit guide",exact:true})).toBeVisible();
  await expect(dock.getByRole("tab", {name:"Changes"})).toHaveAttribute("aria-selected","true");
  await expect(tools).toBeHidden();
  const menu = dock.getByRole("button", {name:"Open a surface"});
  await menu.press("Enter");
  await expect(dock.getByRole("menuitem", {name:"Files"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await dock.getByRole("button", {name:"Close inspector"}).click();
  await expect(dock.getByRole("heading", {name:"Files",exact:true})).toBeVisible();
  await expect(files).toHaveAttribute("aria-pressed","true");

  await page.setViewportSize({width:390,height:760});
  const sheet = page.getByRole("dialog", {name:"Inspector"});
  await expect(sheet.getByRole("heading", {name:"Files",exact:true})).toBeVisible();
  await sheet.getByRole("group",{name:"Workspace tools"}).getByRole("button",{name:"Terminal",exact:true}).click();
  await expect(sheet.getByText("This chat has no runs yet.")).toBeVisible();
  await sheet.getByRole("button", {name:"Project shell"}).click();
  await expect(sheet.getByText(/desktop app to use an interactive shell/)).toBeVisible();
  expect(await fits(page)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  await expect(page.getByRole("button", {name:"Open project diff"})).toBeFocused();
});


test("workspace surfaces follow paginated native tools and listen for late terminal output", async ({page, workspace}, info) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title: "Observe agent tools"});
  const observed = run({id:"observe-run", chat_id:chat.id, title:"Observe tools", provider:"codex", status:"running",
    usage:{used:1600,size:12000},summary:"Read tests and run the retry suite."});
  await overlay(page, state => state.runs.unshift(observed));
  await page.route("**/api/chats/" + chat.id, async route => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
    const detail = await response.json();
    detail.runs.push(observed);
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json: detail});
  });
  const stream: Json[] = Array.from({length:499}, (_, i) => ({seq:i+1, type:"delta", text:"."}));
  stream.push({seq:500,type:"tool",id:"exec",session_id:"a",kind:"execute",title:"Test retry",status:"in_progress",
    terminal:{command:"npm test -- retries\nnpm run lint",cwd:"/project",display:true}});
  stream.push({seq:501,type:"tool",id:"read",session_id:"a",kind:"read",title:"Read tests",status:"completed",result:"read evidence"});
  stream.push({seq:502,type:"tool",id:"exec",session_id:"a",terminal:{output_delta:"running…\n"}});
  const reads: number[] = [];
  await page.route("**/api/runs/observe-run/events?*", route => {
    expect(route.request().method()).toBe("GET");
    const params = new URL(route.request().url()).searchParams;
    const after = Number(params.get("after"));
    if (params.get("view") === "tools") reads.push(after);
    const matches = stream.filter(e => e.seq > after && e.type !== "delta");
    const events = matches.slice(0, 1);
    const more = matches.length > events.length;
    return route.fulfill({json:{events, has_more:more, next:more ? events[0].seq : stream.at(-1)!.seq}});
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await page.getByRole("button", {name:"Workspace inspector"}).click();
  const tools = page.getByRole("group",{name:"Workspace tools"});
  await expect(tools.getByRole("button",{name:"Activity",exact:true})).toHaveAttribute("aria-pressed","true");
  const activitySurface = page.getByRole("region",{name:"Agent activity"});
  await expect(activitySurface.getByRole("meter",{name:"Context window"})).toHaveAttribute("aria-valuenow","1600");
  await expect(activitySurface.locator(".run-usage + .surface-run-summary")).toHaveText(observed.summary);
  await tools.getByRole("button",{name:"Terminal",exact:true}).click();
  const terminal = page.getByRole("region", {name:"Agent terminal"});
  const command = terminal.getByRole("button",{name:/npm test -- retries/}).locator("code");
  await expect(command).toHaveCSS("font-family",/mono/i);
  await expect(command).toHaveCSS("white-space","pre-wrap");
  expect(await command.textContent()).toBe("npm test -- retries\nnpm run lint");
  await command.click({button:"right"});
  await expect(page.getByRole("menu",{name:"Workspace header"})).toHaveCount(0);
  await expect(terminal.getByLabel("Command output")).toHaveText("running…");
  await expect(terminal).not.toContainText("Read tests");
  stream.push({seq:503,type:"tool",id:"exec",session_id:"a",status:"unresolved"});
  await expect(terminal).toContainText("No final status");
  stream.push({seq:504,type:"tool",id:"exec",session_id:"a",status:"completed",terminal:{output_delta:"six passed",exit_code:0,exited:true}});
  await expect(terminal.getByLabel("Command output")).toHaveText("running… six passed");
  await expect(terminal).toContainText("Exit 0");
  await page.screenshot({path:info.outputPath("terminal-commands.png")});
  expect(reads).toContain(500);
  await page.getByRole("button",{name:"Close inspector"}).click();
  await page.getByRole("button",{name:"Workspace inspector"}).click();
  await expect(tools.getByRole("button",{name:"Terminal",exact:true})).toHaveAttribute("aria-pressed","true");
  await tools.getByRole("button",{name:"Activity",exact:true}).click();
  const activity = page.getByRole("region",{name:"Agent actions"});
  await activity.getByRole("button",{name:/Read tests/}).click();
  await expect(activity.getByLabel("Tool result")).toHaveText("read evidence");
});

for (const scope of ["desktop project","web project","one-off chat"] as const) {
  test("failed command recovery in a "+scope, async ({page,workspace})=>{
    const desktop=scope!=="web project";
    await page.addInitScript(desktop=>{
      const calls:string[]=[];
      Object.assign(window,{recoveryCalls:calls});
      Object.defineProperty(navigator,"clipboard",{configurable:true,value:{writeText:async(text:string)=>{calls.push(text);}}});
      if(desktop) Object.assign(window,{chaathansDesktop:{
        startShell:async()=>{calls.push("start");return {id:"test-shell"};},
        readShell:async()=>({data:"",exited:true}),writeShell:async()=>{calls.push("input");},closeShell:async()=>{},
      }});
    },desktop);
    await page.goto(workspace.url);
    const folder=join(workspace.dir,"checkout");
    await mkdir(folder);
    const project=scope==="one-off chat" ? null : await post(page,"/api/projects",{path:folder});
    const chat=await post(page,"/api/chats",{title:"SDK fixture",project_id:project?.id});
    const record=run({id:"sdk-run",project_id:project?.id,chat_id:chat.id,title:"Check tests",status:"completed"});
    await overlay(page,state=>state.runs.push(record));
    await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,messages:[],runs:[record]}}));
    const command="git status --short\npytest -q 'tests/git fixtures'";
    const events=[
      {seq:1,type:"tool",id:"git-test",kind:"execute",title:"Test Git",status:"completed",terminal:{command,exit_code:128,output:"Permission denied"}},
      {seq:2,type:"tool",id:"ok",kind:"execute",title:"Read version",status:"completed",terminal:{command:"git --version",exit_code:0}},
      {seq:3,type:"tool",id:"unknown",kind:"execute",title:"Test without command details",status:"failed"},
    ];
    await page.route("**/api/runs/sdk-run/events?*",route=>{
      const after=Number(new URL(route.request().url()).searchParams.get("after"));
      return route.fulfill({json:{events:events.filter(e=>e.seq>after),next:3,has_more:false}});
    });
    await page.goto(origin(page)+"/#/chat?id="+chat.id);
    await page.getByRole("button",{name:"Workspace inspector"}).click();
    await page.getByRole("group",{name:"Workspace tools"}).getByRole("button",{name:"Terminal",exact:true}).click();
    const recovery=page.getByRole("group",{name:"Failed command actions"});
    await expect(recovery).toHaveCount(1);
    await recovery.getByRole("button",{name:"Copy command"}).click();
    const calls=()=>page.evaluate(()=>(window as any).recoveryCalls);
    expect(await calls()).toEqual([command]);
    const open=recovery.getByRole("button",{name:"Open project terminal"});
    if(scope==="desktop project") {
      await open.click();
      await expect(page.getByRole("button",{name:"Start shell"})).toBeVisible();
      expect(await calls()).toEqual([command]);
    } else {
      await expect(open).toHaveCount(0);
    }
  });
}

for (const surface of ["project","one-off chat","narrow chat"]) {
  test("agent starts the sidebar terminal in a "+surface, async ({page,workspace})=>{
    await page.addInitScript(()=>{
      let listener: ((request:unknown)=>void)|undefined;
      let finish: (()=>void)|undefined;
      let delivered = false;
      const fixture = {
        chat:null as string|null, starts:[] as string[], closes:[] as string[], detached:[] as string[], inputCount:0,
        request:(chat_id:string, action="save_credential")=>listener?.({id:action,chat_id,action,
          label:action==="save_credential" ? "Save a credential (SDK_TEST_KEY)" : "Show working directory",private_input:action==="save_credential"}),
        finish:()=>finish?.(),
      };
      Object.assign(window,{terminalFixture:fixture,chaathansDesktop:{
        platform:"darwin",
        setTerminalChat:async(id:string|null)=>{fixture.chat=id;},
        onTerminalRequest:(receive:typeof listener)=>{listener=receive;return ()=>{listener=undefined;};},
        startAgentTerminal:async(id:string,chatId:string)=>{fixture.starts.push(id+"/"+chatId);return {id:"private-pty"};},
        readShell:async()=>{
          if (!delivered) {delivered=true; return {data:btoa("Password: "),ended:false};}
          await new Promise<void>(resolve=>{finish=resolve;});
          return {data:"",ended:true,exitCode:0};
        },
        writeShell:async(_id:string,frame:{type:string;data?:string})=>{if (frame.type==="input") fixture.inputCount+=frame.data?.length || 0;},
        closeShell:async(id:string)=>{fixture.closes.push(id);finish?.();},
        detachAgentTerminal:async(id:string)=>{fixture.detached.push(id);finish?.();},
      }});
    });
    await page.setViewportSize({width:surface==="narrow chat" ? 740 : 1280,height:800});
    await page.goto(workspace.url);
    const path=join(workspace.dir,"checkout");
    await mkdir(path);
    const project=surface==="project" ? await post(page,"/api/projects",{path}) : null;
    const chat=await post(page,"/api/chats",{title:"Terminal handoff",project_id:project?.id});
    const other=await post(page,"/api/chats",{title:"Separate chat",project_id:project?.id});
    await page.goto(origin(page)+"/#/chat?id="+chat.id);
    await expect.poll(()=>page.evaluate(()=>(window as any).terminalFixture.chat)).toBe(chat.id);
    await page.evaluate((other:string)=>(window as any).terminalFixture.request(other),other.id);
    await expect(page.getByRole("complementary",{name:"Inspector"})).toHaveCount(0);
    const editor=page.getByRole("textbox",{name:"Message",exact:true});
    await editor.fill("Unsent draft");
    await editor.focus();
    await page.evaluate((id:string)=>(window as any).terminalFixture.request(id),chat.id);
    const terminal=page.getByRole("region",{name:"System terminal",exact:true});
    if (surface==="narrow chat") {
      await expect(page.getByRole("dialog",{name:"Inspector"})).toHaveCount(0);
      await expect(editor).toBeFocused();
      await page.getByRole("button",{name:"Enter credential in terminal"}).click();
    }
    await expect(terminal).toBeVisible();
    await expect(terminal.getByRole("button",{name:"Stop command"})).toBeVisible();
    if (surface!=="narrow chat") await expect(editor).toBeFocused();
    await page.evaluate((id:string)=>(window as any).terminalFixture.request(id),chat.id);
    await page.getByRole("button",{name:"Close inspector"}).click();
    await page.getByRole("button",{name:"Open system terminal"}).click();
    await expect(terminal.getByRole("button",{name:"Stop command"})).toBeVisible();
    expect(await page.evaluate(()=>(window as any).terminalFixture.starts)).toEqual(["save_credential/"+chat.id]);
    expect(await page.evaluate(()=>(window as any).terminalFixture.closes)).toEqual([]);
    await terminal.locator("textarea.xterm-helper-textarea").focus();
    await page.keyboard.type("fixture-value");
    await expect.poll(()=>page.evaluate(()=>(window as any).terminalFixture.inputCount)).toBe("fixture-value".length);
    await page.evaluate(()=>(window as any).terminalFixture.finish());
    await expect(terminal.getByRole("status")).toHaveText("Command completed.");
    if (surface==="narrow chat") await page.getByRole("button",{name:"Close inspector"}).click();
    await expect(editor).toHaveValue("Unsent draft");
    await expect(page.locator("body")).not.toContainText("fixture-value");
    await page.evaluate((id:string)=>(window as any).terminalFixture.request(id,"pwd"),chat.id);
    await expect(terminal).toContainText("Show working directory");
    await expect(terminal.getByRole("button",{name:"Stop command"})).toBeVisible();
    await expect(terminal).not.toContainText("enter the value privately");
    await page.evaluate((id:string)=>{location.hash="/chat?id="+id;},other.id);
    await expect.poll(()=>page.evaluate(()=>(window as any).terminalFixture.chat)).toBe(other.id);
    await expect(page.getByText("Show working directory")).toHaveCount(0);
    expect(await page.evaluate(()=>(window as any).terminalFixture.detached)).toEqual(["private-pty"]);
  });
}

async function quotaFixture(page: Page, degraded = false) {
  const now = Math.floor(Date.now() / 1000);
  const codex = {
    provider: "codex", source: "Codex account/rateLimits/read", observed_at: now - (degraded ? 540 : 60),
    windows: [
      {name: "codex/primary", remaining_percent: 24, resets_at: now + 7200, duration_minutes: 300, status: "allowed"},
      {name: "codex/secondary", remaining_percent: 68, resets_at: now + 259200, duration_minutes: 10080, status: "allowed"},
    ],
  };
  const claude = {
    provider: "claude", source: "Claude Code /usage", observed_at: now - 60,
    windows: [{name: "five_hour", remaining_percent: 81, resets_at: now + 10800, duration_minutes: 300, status: "allowed"}],
  };
  await overlay(page, state => {
    state.providers = agents.slice(0, 2).map(agent => ({...agent, installed:true, allowance_supported:true}));
    state.preferences.provider = "codex";
    state.allowances = degraded ? {codex} : {codex, claude};
  });
  await page.route("**/api/allowances/*", route => {
    const provider = new URL(route.request().url()).pathname.split("/").at(-1);
    const report = provider === "codex" ? codex : degraded ? null : claude;
    return route.fulfill({json: {provider, checked_at: now, retry_after_seconds: 300, report,
      status: degraded ? report ? "stale" : "unavailable" : "fresh",
      detail: degraded ? "Provider quota check is unavailable." : ""}});
  });
}

test("usage footer previews subscription windows and pins or dismisses without losing keyboard focus", async ({page, workspace}) => {
  await quotaFixture(page);
  await page.goto(workspace.url);
  const trigger = page.getByRole("button", {name:"Usage limits", exact:true});
  const panel = page.getByRole("region", {name:"Provider quotas"});
  await expect(trigger).toContainText(/Codex.*24%/);
  await expect(panel).toBeHidden();
  await trigger.hover();
  await expect(panel).toBeVisible();
  for (const value of ["24%", "68%", "81%"]) await expect(panel).toContainText(value);
  await trigger.click();
  await page.mouse.move(900, 150);
  await expect(panel).toBeVisible();
  await page.getByRole("textbox", {name:"Message", exact:true}).click();
  await expect(panel).toBeHidden();
  await trigger.focus();
  await expect(panel).toBeVisible();
  await page.keyboard.press(tabKey(page,true));
  await expect(panel).toBeHidden();
  await page.keyboard.press(tabKey(page));
  await expect(trigger).toBeFocused();
  await expect(panel).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await expect(trigger).toBeFocused();
});

test("six-digit Copilot usage fits a narrow sidebar and opens the full quota report", async ({page, workspace},info) => {
  const now = Date.now() / 1000;
  await overlay(page, state => {
    state.providers = [{ id: "copilot", name: "GitHub Copilot", available: true, status: "installed", allowance_supported: true }];
    state.preferences.provider = "copilot";
  });
  await page.route("**/api/allowances/copilot", route => route.fulfill({json: {
    provider: "copilot", status: "fresh", checked_at: now, retry_after_seconds: 180, detail: "",
    report: {observed_at: now, windows: [{name: "ai_credits", credits_used: 138435,
      status: "unlimited", resets_at: now + 86400}]},
  }}));
  await page.goto(workspace.url);
  const trigger = page.getByRole("button", {name: "Usage limits"});
  await expect(trigger).toContainText("138,435 credits used");
  await page.locator(".sidebar").evaluate(el => {el.style.width="216px";});
  const fits = await trigger.evaluate(button=>{
    const label=button.querySelector("span")!.getBoundingClientRect();
    const outer=button.getBoundingClientRect();
    return [".quota-provider",".quota-value"].every(selector=>{
      const text=button.querySelector(selector)!.getBoundingClientRect();
      return text.width > 0 && (text.left >= label.right || text.top >= label.bottom - 1) && text.right <= outer.right;
    });
  });
  expect(fits).toBe(true);
  await page.locator(".side-footer").screenshot({path:info.outputPath("usage-detail.png")});
  await trigger.hover();
  const panel = page.getByRole("region", {name: "Provider quotas"});
  await expect(panel).toContainText("138,435 credits used this period");
  await expect(panel).toContainText("Resets in");
});

test("Antigravity quotas show independent model limits and keep count-only buckets in their own units", async ({page, workspace}) => {
  const now = Math.floor(Date.now() / 1000);
  let revision = 1;
  await overlay(page, state => {
    state.providers = [
      {id:"antigravity", name:"Google Antigravity", available:true, status:"installed",
        allowance_supported:true, catalog_revision:"live:" + revision},
      {id:"custom-agent", name:"Custom ACP", available:true, status:"installed"},
    ];
    state.preferences.provider = "antigravity";
  });
  await page.route("**/api/providers/refresh", route => {
    revision++;
    return route.fulfill({json:{}});
  });
  const requests: string[] = [];
  await page.route("**/api/allowances/*", route => {
    const provider = new URL(route.request().url()).pathname.split("/").at(-1)!;
    requests.push(provider);
    if (revision === 3) return route.fulfill({json:{provider, status:"unavailable", checked_at:now,
      retry_after_seconds:180, detail:"Sign in to Antigravity CLI to see quotas.", report:null}});
    const windows = revision === 1
      ? [{name:"Gemini · weekly", remaining_percent:86}, {name:"Third-party models · weekly", remaining_percent:0}]
      : [{name:"Model requests", remaining_amount:17}];
    return route.fulfill({json:{provider, status:"fresh", checked_at:now, retry_after_seconds:180,
      detail:"", report:{observed_at:now, windows:windows.map(w => ({...w, resets_at:now+3600}))}}});
  });
  await page.goto(workspace.url);
  const trigger = page.getByRole("button", {name:"Usage limits"});
  await expect(trigger).toContainText("0–86% left");
  await trigger.hover();
  const report = page.getByRole("region", {name:"Antigravity", exact:true});
  await expect(report.getByRole("listitem").filter({hasText:"Gemini · weekly"})).toContainText("86% left");
  await expect(report.getByRole("listitem").filter({hasText:"Third-party models · weekly"})).toContainText("0% left");
  await expect(report.getByRole("listitem").first()).toContainText("Resets in");
  await expect(page.getByRole("region", {name:"Custom ACP"})).toHaveCount(0);
  await page.keyboard.press("Escape");
  await page.getByRole("button", {name:/^Settings/}).click();
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button",{name:"Agents"}).click();
  const refresh = page.getByRole("button", {name:"Refresh clients"});
  await refresh.click();
  await expect(trigger).toContainText("17 left");
  await trigger.hover();
  await expect(report.getByRole("listitem")).toHaveCount(1);
  await expect(report.getByRole("listitem")).toContainText("17 left");
  await page.keyboard.press("Escape");
  await refresh.click();
  await expect(trigger).not.toContainText("17 left");
  await trigger.hover();
  await expect(report).toContainText("Sign in to Antigravity CLI");
  await expect(report.getByRole("listitem")).toHaveCount(0);
  expect(requests).toEqual(["antigravity", "antigravity", "antigravity"]);
});

test.describe("touch usage footer", () => {
  test.use({hasTouch: true, isMobile: true, viewport: {width:390, height:800}});
  test("one tap pins quota details in a chat and stale or unavailable providers retain their status", async ({page, workspace}) => {
    await quotaFixture(page, true);
    await page.goto(workspace.url);
    const chat = await post(page, "/api/chats", {title: "Quota fixture"});
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    const main = page.getByRole("main");
    const trigger = main.getByRole("button", {name:"Usage limits"});
    const panel = page.getByRole("region", {name:"Provider quotas"});
    await expect(trigger).toBeVisible();
    await trigger.tap();
    await expect(panel).toBeVisible();
    await expect(panel).toContainText(/stale|last (?:reported|checked|known)|outdated/i);
    await expect(panel).toContainText(/unavailable|couldn.t check/i);
    await trigger.tap();
    await expect(panel).toBeHidden();
    await main.getByRole("button", {name:"Show navigation"}).tap();
    const nav = page.getByRole("dialog", {name:"Workspace navigation"});
    await nav.getByRole("button", {name:"Usage limits"}).tap();
    await expect(panel).toBeVisible();
  });
});

test("changing the signed-in account drops its cached quota even when the provider stays selected", async ({page, workspace}) => {
  let account = "first";
  let requests = 0;
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers = [{...agents[0], allowance_account:account, allowance_supported:true}];
  });
  await page.route("**/api/allowances/codex", route => {
    requests++;
    const now = Date.now() / 1000;
    return route.fulfill({json:{provider:"codex", status:"fresh", checked_at:now, retry_after_seconds:180,
      detail:"", report:{observed_at:now, windows:[{name:"codex/primary", remaining_percent:account === "first" ? 13 : 86}]}}});
  });
  await page.goto(workspace.url);
  const footer = page.getByRole("button", {name:"Usage limits"});
  await expect(footer).toContainText("13% left");
  account = "second";
  await page.getByRole("button", {name:/^Settings/}).click();
  await expect(footer).toContainText("86% left");
  expect(requests).toBe(2);
});

test("long file links in answered questions wrap without horizontal scrolling", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Review the written spec"});
  const turn = run({id:"design-review", chat_id:chat.id});
  const path = "file:///Users/example/Library/Application%20Support/Chaathans/sessions/"
    + "0123456789abcdef".repeat(2) + "/" + "fedcba9876543210".repeat(2)
    + "/state/01234567-89ab-cdef-0123-456789abcdef/files/juniper-design.md";
  const question = `The [written spec](<${path}>) is ready for review.\nApprove this spec?`;
  const answer = {id:"answer", role:"user", mode:"answer", run_id:turn.id, created_at:stamp,
    question, content:"Approved — implement and test the local draft"};
  await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat, runs:[turn], messages:[answer]}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const quote = page.locator('[data-message-id="answer"] blockquote');
  await expect(quote).toHaveText(question, {useInnerText:false});
  for (const width of [1440, 830, 390]) {
    await page.setViewportSize({width, height:820});
    const overflow = await quote.evaluate(el => {
      const bubble = el.closest<HTMLElement>(".message")!;
      const transcript = el.closest<HTMLElement>(".transcript-scroll")!;
      const doc = document.scrollingElement!;
      const range = document.createRange();
      range.selectNodeContents(el);
      const bounds = bubble.getBoundingClientRect();
      return {
        bubble:bubble.scrollWidth-bubble.clientWidth,
        transcript:transcript.scrollWidth-transcript.clientWidth,
        window:doc.scrollWidth-doc.clientWidth,
        textOutsideBubble:Array.from(range.getClientRects()).some(r => r.left < bounds.left-1 || r.right > bounds.right+1),
      };
    });
    expect(overflow, `viewport ${width}px`).toEqual({bubble:0, transcript:0, window:0, textOutsideBubble:false});
  }
});

test("native question radios and checkboxes submit provider IDs, scalar types and the current question ID", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Permission fixture"});
  const pending = run({id:"fixture-question", chat_id:chat.id, status:"waiting", question:{
    id:"q-42", kind:"permission", message:"Allow this one-time operation?",
    requestedSchema:{type:"object", required:["checks", "followup"], properties:{
      option:{type:"string", title:"Decision", enum:["reject-302", "allow-815"], default:"allow-815",
        oneOf:[{const:"reject-302", title:"Decline once"}, {const:"allow-815", title:"Allow once"}]},
      checks:{type:"array", title:"Checks", items:{type:"integer", anyOf:[{const:0, title:"Lint"}, {const:2, title:"Types"}]}, minItems:1},
      followup:{type:"boolean", title:"Ask again"}, note:{type:"string", title:"Note"},
      fallback:{type:["string","null"], title:"Fallback", oneOf:[{const:"skip", title:"Skip"}, {const:null,title:"No fallback"}]},
      filter:{type:"string", title:"Filter", enum:["docs","tests"]},
    }},
  }});
  await overlay(page, state => state.runs.push(pending));
  await page.route("**/api/chats/" + chat.id, async route => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
    const data = await response.json(); data.runs = [pending]; await route.fulfill({response, headers:{...response.headers(), etag:""}, json:data});
  });
  const answers: Json[] = [];
  await page.route("**/api/runs/fixture-question/answer", route => {
    answers.push(route.request().postDataJSON());
    return route.fulfill({json:{ok:true}});
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const decision = page.getByRole("group", {name:"Decision"});
  const allow = decision.getByRole("radio", {name:"Allow once"});
  await expect(allow).not.toBeChecked();
  await expect(allow).toHaveJSProperty("required", true);
  await expect(decision.getByRole("radio", {name:"No answer"})).toHaveCount(0);
  await page.getByRole("radio", {name:"No", exact:true}).check();
  await page.getByRole("checkbox", {name:"Types"}).check();
  await page.getByRole("button", {name:"Send answer"}).click();
  expect(answers).toHaveLength(0);
  await decision.getByRole("radio", {name:"Decline once"}).focus();
  await page.keyboard.press("ArrowRight");
  await expect(allow).toBeChecked();
  await page.getByRole("checkbox", {name:"Types"}).uncheck();
  await page.getByRole("button", {name:"Send answer"}).click();
  await expect(page.getByRole("alert")).toContainText("at least 1");
  await page.getByRole("radio", {name:"No fallback", exact:true}).check();
  await page.getByRole("checkbox", {name:"Types"}).check();
  await page.getByRole("checkbox", {name:"Lint"}).check();
  await page.getByRole("button", {name:"Send answer"}).click();
  await expect.poll(() => answers).toEqual([{question_id:"q-42", values:{option:"allow-815", checks:[0,2], followup:false, fallback:null}}]);
  delete pending.question.requestedSchema.properties.option;
  await page.reload();
  await expect(page.getByRole("button", {name:"Send answer"})).toBeDisabled();
  expect(answers).toHaveLength(1);
});

test("a Copilot follow-up appears once and moves from the queue to the transcript on dispatch", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Copilot follow-up delivery"});
  const detail = await (await page.request.get(origin(page) + "/api/chats/" + chat.id)).json();
  const active = run({id:"copilot-current", chat_id:chat.id, provider:"copilot", status:"waiting", steering:false,
    question:{id:"permission", kind:"permission", message:"Allow this local change?"}});
  const content = "Use the revised specification";
  const queued = run({id:"copilot-next", chat_id:chat.id, provider:"copilot", title:content, status:"queued"});
  const message = {id:"next-message", run_id:queued.id, role:"user", mode:"queue", content, created_at:stamp};
  const reply = {id:"previous-reply", run_id:active.id, role:"assistant", content:"Finished the previous turn.",
    created_at:new Date(Date.parse(stamp) + 1000).toISOString()};
  const started = new Date(Date.parse(stamp) + 2000).toISOString();
  let dispatched = false;
  // The workspace and chat are polled independently. Keep the workspace a poll behind.
  await overlay(page, state => {state.runs = [queued, active];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...detail, messages:dispatched ? [message, reply] : [message],
    runs:dispatched ? [{...active, status:"completed", question:null}, {...queued, status:"running", started_at:started}] : [active, queued]}}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const queue = page.getByRole("complementary", {name:"Queued follow-ups"});
  const transcript = page.getByRole("region", {name:"Chat transcript"});
  await expect(queue.getByText(content, {exact:true})).toBeVisible();
  await expect(transcript.locator(".message.user").getByText(content, {exact:true})).toHaveCount(0);
  await expect(queue).toContainText("waiting for permission");
  await expect(queue.getByRole("button", {name:"Edit queued message: " + content})).toBeEnabled();
  await expect(queue.getByRole("button", {name:"Remove queued message: " + content})).toBeEnabled();
  dispatched = true;
  await expect(queue).toHaveCount(0);
  await expect(transcript.locator(".message.user").getByText(content, {exact:true})).toHaveCount(1);
  await expect(transcript.locator("article.message").last()).toHaveAttribute("data-message-id", message.id);
  await expect(transcript.locator(".message.user time")).toHaveAttribute("datetime", started);
  await expect(transcript.getByText("Queued", {exact:true})).toHaveCount(0);
});

test("the queue reveals the blocking native permission ahead of unrelated approvals", async ({page,workspace}) => {
  await page.setViewportSize({width:390,height:760});
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Blocked follow-up"});
  const file = "/work/integration/.github/workflows/test.yml";
  const input = JSON.stringify({fileName:file, diff:"+scheduled test\n".repeat(90)});
  const question = {id:"native-write", kind:"permission", message:"Allow Update file once?\n" + input,
    tool:{title:"Update file", kind:"edit", input}, requestedSchema:{type:"object", properties:{
      option:{type:"string", enum:["allow_once","reject_once"], enumNames:["Allow once","Deny"]}}, required:["option"]}};
  const writer = run({id:"writer", chat_id:chat.id, status:"waiting", provider:"copilot", steering:false, question});
  const next = run({id:"queued", chat_id:chat.id, status:"queued", provider:"copilot"});
  const message = {id:"followup", role:"user", mode:"queue", run_id:next.id, created_at:stamp, content:"Next task"};
  const watch = {id:"watch", status:"pending", title:"Start an optional watch", run_id:writer.id, chat_id:chat.id,
    created_at:stamp, description:"Optional watch", content:"Watch progress"};
  let answered = false;
  const runs = () => [answered ? {...writer,status:"running",question:null} : writer, next];
  await overlay(page, state => {state.runs = runs(); state.approvals = [watch];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat,runs:runs(),messages:[message]}}));
  await page.route("**/api/runs/writer/answer", route => {
    expect(route.request().postDataJSON()).toEqual({question_id:"native-write",values:{option:"reject_once"}});
    answered = true;
    return route.fulfill({json:{}});
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id + "&decision=approval%3Awatch");
  const tray = page.getByRole("group", {name:"Pending approvals"});
  const form = tray.getByRole("form", {name:"Allow Update file once?"});
  await expect(tray.locator("[data-decision-key]").first()).toHaveAttribute("data-decision-key","question:writer:native-write");
  await page.getByRole("complementary", {name:"Queued follow-ups"}).getByRole("button",{name:"Review permission"}).click();
  await expect(form).toBeFocused();
  await expect(form.getByText(file,{exact:true})).toBeVisible();
  await expect(form.getByRole("button",{name:"Deny"})).toBeInViewport();
  await expect(page.getByRole("region",{name:"Chat transcript"}).getByRole("form",{name:"Allow Update file once?"})).toHaveCount(1);
  await form.getByText("Review file change",{exact:true}).click();
  await expect(form.locator("pre")).toContainText("scheduled test");
  await form.getByRole("button",{name:"Deny"}).click();
  await expect(form).toHaveCount(0);
  await expect(tray.getByText(watch.title,{exact:true})).toBeVisible();
  await expect(page.getByRole("complementary",{name:"Queued follow-ups"})).toContainText("Waiting for the current turn to finish");
});

test("queued edits take keyboard input and return focus even when the queued turn is dispatched", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Queued edit focus"});
  const detail=await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json();
  const queued=run({id:"edit-me",chat_id:chat.id,status:"queued",title:"Review the request",provider:"codex"});
  let content="Original instructions", present=true;
  const edits:Json[]=[];
  await overlay(page,state=>{state.runs=present?[queued]:[];});
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...detail,runs:present?[queued]:[],
    messages:[{id:"queued-message",run_id:"edit-me",role:"user",content,created_at:stamp}]}}));
  await page.route("**/api/runs/edit-me/queue",route=>{
    const body=route.request().postDataJSON();edits.push(body);content=body.content;
    if(edits.length===2) present=false;
    return route.fulfill({json:{}});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  const edit=page.getByRole("button",{name:"Edit queued message: Review the request"});
  const dialog=page.getByRole("dialog",{name:"Edit queued message"});
  const field=dialog.getByRole("textbox",{name:"Follow-up"});
  await edit.focus();await page.keyboard.press("Enter");
  await expect(field).toBeFocused();
  await page.keyboard.press("ControlOrMeta+a");await page.keyboard.type("Updated instructions");
  await dialog.getByRole("button",{name:"Save follow-up"}).click();
  await expect(edit).toBeFocused();
  expect(edits).toEqual([{previous:"Original instructions",content:"Updated instructions"}]);
  await edit.press("Enter");await expect(field).toHaveValue("Updated instructions");
  await page.keyboard.press("Escape");await expect(edit).toBeFocused();
  await edit.press("Enter");await field.fill("Last revision");
  await dialog.getByRole("button",{name:"Save follow-up"}).click();
  await expect(edit).toHaveCount(0);
  await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeFocused();
});

test("sending in an idle chat switches to active polling and settles back to a single idle timer", async ({page,workspace},info)=>{
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Poll cadence"});
  const detail=await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json();
  let phase="idle", reads=0;
  const earlier=run({id:"earlier-turn",chat_id:chat.id,title:"Earlier run",provider:"copilot",summary:"Earlier answer"});
  const current=()=>run({id:"poll-turn",chat_id:chat.id,title:"Current run",provider:"codex",status:phase,summary:phase==="completed"?"Turn is completed":""});
  await overlay(page,state=>{
    state.providers_pending=false;
    if(phase!=="idle"){reads++;state.runs=[current()];}
  });
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...detail,
    messages:[{id:"earlier-response",run_id:earlier.id,role:"assistant",created_at:stamp,content:"Earlier answer"},
      ...(phase==="idle"?[]:[
        {id:"poll-request",run_id:"poll-turn",role:"user",created_at:stamp,content:"Run the fixture"},
        {id:"poll-response",run_id:"poll-turn",role:"assistant",created_at:stamp,content:"Turn is "+phase},
      ])],
    runs:phase==="idle"?[earlier]:[earlier,current()]}}));
  await page.route("**/api/chats/"+chat.id+"/messages",route=>{phase="running";return route.fulfill({json:{run:current()}});});
  await page.clock.install({time:new Date("2026-07-01T12:00:00Z")});
  await page.clock.pauseAt(new Date("2026-07-01T12:00:01Z"));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  const field=page.getByRole("textbox",{name:"Message",exact:true});
  await field.fill("Run the fixture");await field.press("Enter");
  await expect(page.getByText("Turn is running",{exact:true})).toBeVisible();
  const timeline = page.getByRole("region",{name:"Chat transcript"});
  const turns = timeline.locator(".run-toggle");
  const currentToggle = turns.filter({hasText:"Current run"});
  await expect(turns).toHaveCount(2);
  await expect(turns.first()).toContainText("Earlier run");
  await expect(timeline.locator("article").filter({hasText:"Earlier answer"}).locator(".byline strong")).toHaveText("GitHub Copilot");
  await expect(turns.first().locator(".run-agent")).toHaveCount(0);
  await expect(turns.first().locator(".run-metadata")).toHaveText("Completed");
  await expect(currentToggle.locator(".run-agent")).toHaveCount(0);
  await expect(currentToggle.locator(".run-metadata")).toHaveText("Running");
  await expect(timeline.locator("article").filter({hasText:"Turn is running"}).locator(".byline strong")).toHaveText("Codex");
  await page.screenshot({path:info.outputPath("chat-agent-fallbacks.png")});
  await expect(timeline.getByRole("img",{name:/copilot/i})).toBeVisible();
  await expect(timeline.getByText("Run the fixture",{exact:true})).toBeVisible();
  await currentToggle.click();
  // Sending clears the draft after the chat and workspace reads both finish.
  // The route counter alone advances before the browser receives its response.
  await expect(field).toHaveValue("");
  await expect.poll(()=>reads).toBe(1);
  phase="completed";
  await page.clock.runFor(900);
  await expect(page.getByText("Turn is completed",{exact:true})).toBeVisible();
  await expect(turns).toHaveCount(2);
  await expect(currentToggle).toHaveAttribute("aria-expanded","true");
  await expect(timeline.locator("article").filter({hasText:"Turn is completed"})).toHaveCount(1);
  await expect(page.getByRole("button",{name:"Stop run",exact:true})).toHaveCount(0);
  await expect.poll(()=>reads).toBe(2);
  await page.clock.runFor(4100); // the original idle timer would have fired now
  expect(reads).toBe(2);
  await page.clock.runFor(500);
  await expect.poll(()=>reads).toBe(3);
});

// A fixed catalog lets the host answer every turn without discovering local CLIs.
const testWithFixtureCatalog = test.extend({copilotHost:true});
testWithFixtureCatalog("agent availability survives reload and controls the default picker", async ({page, workspace}, info) => {
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Settings", exact:true}).click();
  await section(page, "Agents").click();
  const toggle = page.getByRole("switch", {name:"Enable GitHub Copilot"});
  const writer = page.getByRole("combobox", {name:"Default agent", exact:true});
  await expect(toggle).toBeChecked();
  await writer.selectOption("copilot");
  await expect(writer).toHaveValue("copilot");
  await toggle.uncheck();
  await expect(writer.locator('option[value="copilot"]')).toHaveCount(0);
  await page.reload();
  await section(page, "Agents").click();
  await expect(toggle).not.toBeChecked();
  await expect(writer).toHaveValue("");
  await toggle.check();
  await expect(writer.locator('option[value="copilot"]')).toHaveCount(1);
  await page.emulateMedia({colorScheme:"dark"});
  for (const width of [1100,390]) {
    await page.setViewportSize({width,height:820});
    await expect(page.getByRole("heading",{name:"Chat defaults"})).toBeVisible();
    await page.getByRole("heading",{name:"Agents",exact:true}).scrollIntoViewIfNeeded();
    expect(await fits(page)).toBeTruthy();
    await page.screenshot({path: info.outputPath("agents-settings-" + width + ".png")});
  }
});
testWithFixtureCatalog("a Copilot reviewer keeps its connector and draft through a failed save", async ({page, workspace}) => {
  const profile = {name:"Independent", provider:"copilot", model:"shared-sonnet", automatic:true};
  await page.route("**/api/providers/copilot/options?review=true*", route => route.fulfill({json:{
    source:"live", detail:"", options:[{id:"model", category:"model", currentValue:"shared-sonnet",
      options:[{value:"shared-sonnet", name:"Sonnet"}]}],
  }}));
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Settings", exact:true}).click();
  await section(page, "Agents").click();
  await page.locator("summary", {hasText:"Independent reviewers"}).click();
  await page.getByRole("button", {name:"Add reviewer"}).click();
  await page.getByLabel("Reviewer name").fill(profile.name);
  const agent = page.getByRole("combobox", {name:"Review agent", exact:true});
  await expect(agent).toHaveValue("copilot");
  await page.getByRole("combobox", {name:"Reviewer model", exact:true}).selectOption("shared-sonnet");
  await page.getByLabel("Review complex work automatically").check();
  let fail = true;
  await page.route("**/api/preferences", async route => {
    if (fail && route.request().method() === "PATCH") {
      fail = false;
      return route.fulfill({status:409, json:{detail:"Workspace changed. Retry saving."}});
    }
    return route.continue();
  });
  const save = page.getByRole("button", {name:"Save reviewer"});
  await save.click();
  await expect(page.getByRole("alert")).toContainText("Retry saving");
  await expect(page.getByLabel("Reviewer name")).toHaveValue(profile.name);
  await save.click();
  await expect.poll(async () => (await hostState(page)).preferences.reviewer_profiles).toEqual([
    expect.objectContaining(profile),
  ]);
  const row = page.locator(".settings-row", {has:page.getByText(profile.name,{exact:true})});
  await expect(row).toContainText("GitHub Copilot");
  await row.getByRole("button", {name:"Edit"}).click();
  await expect(agent).toHaveValue("copilot");
  await expect(page.getByRole("combobox", {name:"Reviewer model", exact:true})).toHaveValue("shared-sonnet");
  await page.getByRole("button", {name:"Cancel", exact:true}).click();
  await row.getByRole("button", {name:"Remove Independent"}).click();
  await expect.poll(async () => (await hostState(page)).preferences.reviewer_profiles).toEqual([]);
});

testWithFixtureCatalog("a resizing composer stays at the latest reply across consecutive sends", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Follow after send", provider:"fixture-unavailable"});
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const input = page.getByRole("textbox", {name:"Message"});
  const transcript = page.getByRole("region", {name:"Chat transcript"});
  const gap = () => transcript.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop);
  const jump = page.getByRole("button", {name:"Jump to latest"});
  const send = page.getByRole("button", {name:"Send message", exact:true});
  await expect(transcript).toBeVisible();
  for (let i = 0; i < 7; i++) {
    // Wrapping the draft resizes the viewport; clearing it and adding the run
    // can land before the browser delivers its previous automatic scroll.
    const prompt = "Review the ledger rounding and list each conversion before release. ".repeat(5) + i;
    await input.fill(prompt);
    await expect(send).toBeEnabled();
    await input.press("Enter");
    await expect(transcript.locator(".message.assistant")).toHaveCount(i + 1);
    await expect.poll(gap).toBeLessThanOrEqual(8);
    await expect(jump).toBeHidden();
  }
  expect(await transcript.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
  await transcript.press("Home");
  await expect.poll(() => transcript.evaluate(el => el.scrollTop)).toBe(0);
  await expect(jump).toBeVisible();
  // Anchor an earlier reply at a nonzero position so jumping to either end fails.
  await transcript.locator(".message.assistant").nth(3).evaluate(el => {
    el.scrollIntoView({block:"center", behavior:"instant"});
  });
  const readingPosition = await transcript.evaluate(el => el.scrollTop);
  expect(readingPosition).toBeGreaterThan(0);
  expect(await gap()).toBeGreaterThan(8);
  await input.fill("A follow-up while reading an earlier reply");
  await expect(send).toBeEnabled();
  await input.press("Enter");
  await expect(transcript.locator(".message.assistant")).toHaveCount(8);
  await expect(jump).toBeVisible();
  expect(await transcript.evaluate(el => el.scrollTop)).toBe(readingPosition);
  await jump.click();
  await expect.poll(gap).toBeLessThanOrEqual(8);
});

test("the Stop icon stays centered in the running composer toolbar", async ({page, workspace}, info) => {
  await page.emulateMedia({colorScheme:"dark"});
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Active chat", provider:"codex", model:"gpt-6.2-astra"});
  const active = run({id:"composing", chat_id:chat.id, provider:"codex", model:"gpt-6.2-astra", status:"running", steering:true});
  await overlay(page, state => {state.runs = [active];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, messages:[], runs:[active]}}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const composer = page.locator(".composer");
  const stop = composer.getByRole("button", {name:"Stop run"});
  await expect(stop).toBeVisible();
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height:800});
    const centers = await composer.evaluate(el => {
      function center(selector: string) {
        const box = el.querySelector(selector)!.getBoundingClientRect();
        return {x:box.x + box.width / 2, y:box.y + box.height / 2};
      }
      return {glyph:center(".stop-run svg"), button:center(".stop-run"), mode:center("select[aria-label='Follow-up action']"), model:center(".compose-agent-trigger")};
    });
    await info.attach("toolbar-centers-" + width, {body:JSON.stringify(centers), contentType:"application/json"});
    await composer.screenshot({path:info.outputPath("composer-" + width + ".png")});
    const tolerance = 1; // Fractional pixels are possible at different viewport sizes.
    expect.soft(Math.abs(centers.glyph.x - centers.button.x), "Stop icon horizontally centered at " + width).toBeLessThanOrEqual(tolerance);
    for (const [name, center] of Object.entries(centers))
      expect.soft(Math.abs(centers.glyph.y - center.y), "Stop icon aligned with " + name + " at " + width).toBeLessThanOrEqual(tolerance);
  }
});

test("a long streaming chat keeps the reader in place and can jump to the latest message", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title: "Long session"});
  const active = run({id:"reading", chat_id:chat.id, status:"running", steering:true});
  const queued = run({id:"later", chat_id:chat.id, status:"queued"});
  await overlay(page, state => { state.runs = [queued,active]; });
  const messages = Array.from({length:45}, (_,i) => ({
    id: "msg-" + i, role: "assistant", created_at: stamp, content: "Observation " + i,
  }));
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, messages, runs:[active]}}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const log = page.getByRole("region", {name:"Chat transcript"});
  const jump = page.getByRole("button", {name:"Jump to latest"});
  const distance = () => log.evaluate(e => e.scrollHeight - e.clientHeight - e.scrollTop);
  await expect(log.getByText("Observation 44")).toBeAttached();
  await expect.poll(distance).toBeLessThanOrEqual(8);
  await log.evaluate(e => {e.scrollTop = 180;});
  await expect(jump).toBeVisible();
  messages[44].content += "\n\nA new streamed paragraph.";
  await expect(log.getByText("A new streamed paragraph.")).toBeAttached();
  expect(await log.evaluate(e => e.scrollTop)).toBe(180);
  await jump.focus();
  await page.keyboard.press("Enter");
  await expect(jump).toBeHidden();
  await expect(log).toBeFocused();
  await expect.poll(distance).toBeLessThanOrEqual(8);
  messages[44].content += "\n\nAnother streamed paragraph.";
  await expect(log.getByText("Another streamed paragraph.")).toBeVisible();
  await expect.poll(distance).toBeLessThanOrEqual(8);
  const message = page.getByRole("textbox", {name:"Message"});
  await message.fill("Keep this draft");
  for (const width of [320,390]) {
    await page.setViewportSize({width,height:680});
    const mode=page.getByLabel("Follow-up action");
    await mode.selectOption("queue");
    await expect(page.getByRole("button", {name:"Queue follow-up"})).toBeVisible();
    await mode.selectOption("steer");
    for (const name of ["Steer run","Stop run"]) {
      const bounds = await page.getByRole("button",{name}).boundingBox();
      expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(width);
    }
    await expect(message).toHaveValue("Keep this draft");
    expect(await fits(page)).toBeTruthy();
  }
  active.steering = false;
  await expect(page.getByRole("button", {name:"Steer run"})).toHaveCount(0);
  await expect(page.getByRole("button", {name:"Queue follow-up"})).toBeEnabled();
  let acknowledge!: () => void;
  const receipt = new Promise<void>(resolve => {acknowledge = resolve;});
  await page.route("**/api/chats/" + chat.id + "/messages", async route => {
    await receipt;
    await route.fulfill({json:{}});
  });
  const queuedRequest = messagePosted(page);
  await message.press("Enter");
  expect((await queuedRequest).postDataJSON().mode).toBe("queue");
  await expect(page.getByRole("button",{name:"Queue follow-up"})).toBeDisabled();
  await message.fill("My next draft");
  acknowledge();
  await expect(page.getByRole("button",{name:"Queue follow-up"})).toBeEnabled();
  await expect(message).toHaveValue("My next draft");
  await page.route("**/api/runs/reading/cancel", route => route.fulfill({json:{}}));
  const cancellation = page.waitForRequest(r => r.url().endsWith("/api/runs/reading/cancel"));
  await page.getByRole("button",{name:"Stop run"}).click();
  expect((await cancellation).method()).toBe("POST");
});

test("dismissing an older digest refreshes the new results in place", async ({page, workspace}) => {
  let revision = "older";
  const requested: string[] = [];
  await overlay(page, state => {
    state.preferences.morning_digest_enabled = true;
    state.digest = revision ? {revision, since:stamp, until:stamp, count:1, projects:[{project_id:null,
      name:"One-off chats", items:[{kind:"result", id:"result", title:"Report " + revision, status:"completed"}]}]} : null;
  });
  await page.route("**/api/digest?*", async route => {
    const supplied = new URL(route.request().url()).searchParams.get("revision");
    requested.push(supplied || "");
    const dismissed = supplied === "newer";
    revision = dismissed ? "" : "newer";
    await route.fulfill({json:{dismissed}});
  });
  await page.goto(workspace.url + "#/digest");
  await page.getByRole("button", {name:"Dismiss digest"}).click();
  await expect(page.getByText("Report newer", {exact:true})).toBeVisible();
  await page.getByRole("button", {name:"Dismiss digest"}).click();
  await expect(page.getByRole("button", {name:"Dismiss digest"})).toHaveCount(0);
  expect(requested).toEqual(["older", "newer"]);
});

for (const width of [1180, 390]) {
  test(`attention inbox reviews distinct native requests and digest snapshots at ${width}px`, async ({ page, workspace }) => {
    await page.setViewportSize({ width, height: 830 });
    const answered: Json[] = [], decisions: string[] = [];
    await overlay(page, state => {
      state.chats = [{id:"archived", title:"Migration rollout", project_id:null, archived:true, updated_at:stamp}];
      state.projects = [{id:"juniper", name:"Juniper SDK", path:workspace.dir, created_at:stamp}];
      const question = { id:"retry-target", message:"Which release should we check?", requestedSchema:{
        properties:{target:{type:"string",enum:["Stable","Next"]}}, required:["target"]} };
      state.runs = [
        run({id:"waiting", chat_id:"archived", status:answered.length ? "running" : "waiting", question}),
        run({id:"permission", project_id:"juniper", chat_id:"missing", status:"waiting",
          question:{ id:"native-2", kind:"permission", message:"May I inspect the report?", tool:{input:"Read report.md"},
            requestedSchema:{properties:{option:{type:"string",enum:["allow_once","reject_once"]}}} }}),
        run({id:"finished", chat_id:"missing", status:"completed", question}),
      ];
      state.approvals=[{id:"fix",chat_id:"missing",project_id:"juniper",run_id:"finished",title:"Apply the retry edit",
        description:"Change the retry default in the example.",content:"- retries: 2\n+ retries: 3",status:decisions.length ? "rejected" : "pending"}];
      state.preferences.morning_digest_enabled=true;
      state.digest={count:5, since:stamp, until:stamp, projects:[{project_id:"juniper",name:"Juniper SDK",items:[
        {kind:"question", id:"permission", question_id:"native-2", question_kind:"permission", chat_id:"missing", title:"May I inspect the report?"},
        {kind:"question", id:"permission", question_id:"native-1", question_kind:"permission", chat_id:"missing", title:"May I inspect the earlier draft?"},
        {kind:"approval",id:"fix",title:"Apply the retry edit"},
        {kind:"result",id:"finished",status:"completed",outcome:"failed",title:"Retry tests",summary:"Two assertions failed."}]},
        {project_id:null,name:"One-off chats",items:[{kind:"question",id:"waiting",chat_id:"archived",title:question.message}]}]};
    });
    await page.route("**/api/runs/waiting/answer", async route => {
      answered.push(route.request().postDataJSON());
      await route.fulfill({json:{ok:true}});
    });
    await page.route("**/api/approvals/fix/*", async route => {
      decisions.push(new URL(route.request().url()).pathname.split("/").at(-1)!);
      await route.fulfill({json:{ok:true}});
    });
    const showNav = async () => {
      const toggle = page.getByRole("button", {name:"Show navigation"});
      if (await toggle.isVisible()) await toggle.click();
    };
    await page.goto(workspace.url);
    const inbox = page.locator(".attention-page");
    await expect(inbox.getByRole("heading", {name:"Needs you"})).toBeVisible();
    await expect(inbox.getByRole("status",{name:"Inbox scope and count"})).toHaveText("3 open requests · All projects and one-off chats");
    await expect(inbox.getByRole("button", {name:/Permission.*May I inspect.*Juniper SDK · Chat unavailable/})).toBeVisible();
    await expect(inbox.getByRole("button", {name:/Approval.*Apply the retry edit/})).toBeVisible();
    await showNav();
    const nav = page.locator("#workspace-navigation");
    await expect(nav.getByRole("button",{name:/Needs you\s*3/})).toHaveAttribute("aria-current","page");
    const open = nav.getByRole("button",{name:/^Question · Which release.*One-off chats · Migration rollout \(archived\)/});
    await open.focus();
    await open.press("Enter");
    await expect(inbox.getByRole("button", {expanded:true})).toBeFocused();
    await expect(inbox.getByRole("radio",{name:"Stable"})).not.toBeChecked();
    await expect(inbox.getByRole("button",{name:"Open chat"})).toHaveCount(0);
    expect(answered).toEqual([]);
    await inbox.getByRole("radio",{name:"Next"}).check();
    await inbox.getByRole("button",{name:"Send answer"}).press("Enter");
    await expect(inbox.getByRole("status",{name:"Inbox scope and count"})).toContainText("2 open requests");
    expect(answered).toEqual([{question_id:"retry-target",values:{target:"Next"}}]);
    await expect(inbox.getByRole("heading")).toBeFocused();

    await showNav();
    await nav.getByRole("button",{name:"Morning digest"}).click();
    const digest = page.locator(".digest-group");
    await expect(digest.getByRole("button",{name:/Retry tests.*Result · failed/})).toBeVisible();
    await expect(digest.getByRole("button",{name:/earlier draft.*Permission · no longer waiting.*Open activity/})).toBeVisible();
    await expect(digest.getByRole("button",{name:/Which release.*Question · no longer waiting/})).toBeVisible();
    await digest.getByRole("button",{name:/May I inspect the report.*Permission.*Review permission/}).press("Enter");
    await expect(inbox.getByRole("status",{name:"Inbox scope and count"})).toContainText("2 open requests · Juniper SDK");
    await expect(inbox.getByText("Read report.md")).toBeVisible();
    await expect(inbox.getByRole("button",{name:"allow_once",exact:true})).toBeVisible();
    await expect(inbox.getByRole("button",{name:"Open chat"})).toHaveCount(0);
    await inbox.getByRole("button",{name:/Approval.*Apply the retry edit/}).click();
    await page.reload();
    const group = inbox.getByRole("group",{name:"Apply the retry edit"});
    await expect(group).toBeFocused();
    await expect(group).toHaveCSS("outline-style","none");
    await page.keyboard.press(tabKey(page));
    await expect(group.getByRole("button",{name:"Decline"})).toBeFocused();
    await expect(group.getByRole("button",{name:"Decline"})).toHaveCSS("outline-style","solid");
    expect(decisions).toEqual([]);
    await inbox.getByRole("button",{name:"Decline",exact:true}).press("Enter");
    await expect(inbox.getByRole("status",{name:"Inbox scope and count"})).toContainText("1 open request · Juniper SDK");
    expect(decisions).toEqual(["reject"]);
    await expect(inbox.getByRole("heading")).toBeFocused();
    await inbox.getByRole("button",{name:"View all"}).click();
    await expect(inbox.getByRole("status",{name:"Inbox scope and count"})).toContainText("All projects and one-off chats");
    expect(await fits(page)).toBeTruthy();
  });
}

test("an approval decision updates the final reply and survives reopening the chat", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Sidebar organization"});
  const reply = "The sidebar proposal is awaiting your approval.";
  const turn = run({id:"sidebar-turn", chat_id:chat.id, final_message_id:"answer"});
  const messages = [{id:"answer", run_id:"sidebar-turn", role:"assistant", content:reply, created_at:"2026-01-01T12:00:00Z"}];
  const approvals = ["Hide archived projects", "Pin the SDK"].map((title, i) => ({
    id:"sidebar-" + i, title, run_id:"sidebar-turn", chat_id:chat.id, content:"", description:"",
    status:"pending", decided_at:"",
  }));
  await overlay(page, state => { state.runs = [turn]; state.approvals = approvals; });
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, runs:[turn], messages}}));
  for (const [i, verb] of ["approve","reject"].entries()) {
    await page.route("**/api/approvals/sidebar-" + i + "/" + verb, route => {
      Object.assign(approvals[i], {status:i === 0 ? "approved" : "rejected", decided_at:"2026-01-01T12:01:00Z"});
      return route.fulfill({json:approvals[i]});
    });
  }
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const answer = page.locator('[data-message-id="answer"]');
  await expect(answer.getByText(reply)).toBeVisible();
  await page.getByRole("region", {name:"Hide archived projects"}).getByRole("button", {name:"Approve local action"}).click();
  const outcome = answer.getByRole("status", {name:"Decision update"});
  await expect(outcome).toContainText("Applied · Hide archived projects");
  await expect(outcome).toContainText("Awaiting approval · Pin the SDK");
  await expect(answer.getByText(reply)).toBeHidden();
  await page.getByRole("region", {name:"Pin the SDK"}).getByRole("button", {name:"Decline"}).click();
  await page.reload();
  await expect(outcome).toContainText("Declined · Pin the SDK");
  await expect(outcome).not.toContainText("Awaiting approval");
  await answer.getByText("Original reply", {exact:true}).click();
  await expect(answer.getByText(reply)).toBeVisible();
});

test("pending approvals scroll with the conversation, return to their turn, and hand focus to the next decision", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Decision history"});
  const first = run({id:"earlier",chat_id:chat.id,title:"Earlier change",status:"completed"});
  const second = run({id:"waiting",chat_id:chat.id,title:"Another change",status:"waiting",
    question:{id:"question-v1",message:"Which branch?",requestedSchema:{type:"object",properties:{answer:{type:"string",title:"Branch"}},required:["answer"]}}});
  const epoch = Date.now() - 86400000;
  const at = (n: number) => new Date(epoch+n*1000).toISOString();
  const approvals = [
    {id:"legacy",title:"Old applied action",status:"approved",run_id:"missing",created_at:at(7)},
    {id:"pending",title:"Update README",status:"pending",run_id:"earlier",created_at:at(4)},
  ].map(value => ({...value,chat_id:chat.id,project_id:null,content:"test",description:"Review local fixture."}));
  const messages = Array.from({length:50},(_,i) => ({
    id: "msg-" + i, role:"assistant", created_at:at(i), content:"History entry " + i,
    run_id:i===3 ? first.id : i===12 ? second.id : undefined,
  }));
  await overlay(page,state => {state.approvals=approvals; state.runs=[first,second];});
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,runs:[first,second],messages}}));
  await page.route("**/api/approvals/pending/approve",route=>{
    approvals[1].status="approved";
    return route.fulfill({json:{}});
  });
  await page.route("**/api/runs/waiting/answer",route=>{
    second.status="completed"; second.question=null; return route.fulfill({json:{}});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const transcript=page.getByRole("region",{name:"Chat transcript"});
  await expect(transcript.getByText("History entry 49")).toBeVisible();
  const order = await page.locator(".transcript-frame").innerText();
  expect(order).toContain("Update README");
  expect(order.indexOf("Update README")).toBeGreaterThan(order.indexOf("History entry 49"));
  expect(order.indexOf("Old applied action")).toBeLessThan(order.indexOf("History entry 8\n"));
  const waiting=page.locator(".run").filter({hasText:"Another change"});
  await expect(waiting.locator(".run-toggle .spin")).toHaveCount(0);
  const tray=page.getByRole("group",{name:"Pending approvals"});
  const card=tray.getByRole("region",{name:"Update README"});
  const composer=page.getByRole("textbox",{name:"Message"});
  await expect(card).toBeInViewport();
  await transcript.evaluate(el => { el.scrollTop=0; });
  await expect(card).not.toBeInViewport();
  await expect(composer).toBeInViewport();
  await page.getByRole("button",{name:"Needs you · Update README"}).click();
  await expect(card).toBeFocused();
  await expect(card.getByRole("button",{name:"Decline"})).toBeInViewport();
  await page.goto(origin(page)+"/#/chat?id="+chat.id+"&decision=approval:pending");
  await expect(card).toBeFocused();
  await expect(card).toHaveCSS("outline-style","none");
  await page.keyboard.press(tabKey(page));
  const decline = card.getByRole("button",{name:"Decline"});
  await expect(decline).toBeFocused();
  await expect(decline).toHaveCSS("outline-style","solid");
  const earlierReply = transcript.locator('[data-message-id="msg-3"]');
  await earlierReply.getByRole("button",{name:"Inspect run",exact:true}).click();
  await page.getByRole("button",{name:"Review approval · Update README"}).click();
  await expect(card).toBeFocused();
  await card.getByRole("button",{name:"Approve local action"}).click();
  await expect(tray).toHaveCount(0);
  const decidedOrder = await transcript.innerText();
  expect(decidedOrder.indexOf("Update README")).toBeLessThan(decidedOrder.indexOf("History entry 3\n"));
  const question=transcript.getByRole("form",{name:"Which branch?"});
  await expect(question).toBeFocused();
  await question.getByRole("textbox",{name:"Branch"}).fill("main");
  await question.getByRole("button",{name:"Send answer"}).click();
  await expect(page.getByRole("textbox",{name:"Message"})).toBeFocused();
});

for (const width of [1180, 390]) {
  test(`Kanban and chat navigation focus the exact pending decision at ${width}px`, async ({ page, workspace }) => {
    await page.setViewportSize({width, height:830});
    await page.goto(workspace.url);
    const projectDir = join(workspace.dir, "Juniper SDK");
    await mkdir(projectDir);
    const project = await post(page, "/api/projects", {path:projectDir});
    const source = await post(page, "/api/chats", {project_id:project.id,title:"Review the transport"});
    const active = await post(page, "/api/chats", {project_id:project.id,title:"Run transport tests"});
    await post(page, "/api/chats", {project_id:project.id,title:"Release notes"});
    const waiting = run({id:"wait", chat_id:source.id, project_id:project.id, status:"waiting",
      question:{id:"release", message:"Choose a release target", requestedSchema:{properties:{target:{type:"string"}},required:["target"]}}});
    const completed = run({id:"done", chat_id:source.id, project_id:project.id, status:"completed"});
    const previous = run({id:"earlier", chat_id:active.id, project_id:project.id, title:"Check dependencies"});
    const working = run({id:"tests", chat_id:active.id, project_id:project.id, status:"running", title:"Package tests"});
    await overlay(page, state => {
      state.runs = [waiting, completed, previous, working];
      state.approvals = [{id:"edit", chat_id:source.id, project_id:project.id, run_id:"done", title:"Update support policy",
        status:"pending", description:"Review the support window.", content:"- 3.11\n+ 3.12"}];
      state.extensions = [{id:"board",kind:"kanban",name:"Kanban",enabled:true,project_id:null}];
    });
    await page.route("**/api/chats/" + source.id, async route => {
      const res = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}}), detail = await res.json();
      await route.fulfill({response:res,json:{...detail,runs:[completed,waiting]}});
    });
    await page.route("**/api/chats/" + active.id, route => route.fulfill({json:{
      ...active, runs:[previous,working], messages:[],
    }}));
    await page.goto(origin(page) + "/#/board");
    const board = page.locator(".board");
    await expect(board.getByRole("region").first()).toHaveAccessibleName("Needs you");
    await expect(board.getByRole("heading",{name:/Needs you\s*2/})).toBeVisible();
    const lane = board.getByRole("region",{name:"Needs you"});
    await expect(lane.getByRole("button")).toHaveCount(2);
    const showNav = async () => {
      const toggle=page.getByRole("button",{name:"Show navigation"});
      if (await toggle.isVisible()) await toggle.click();
    };
    await showNav();
    const nav = page.locator("#workspace-navigation");
    await expect(nav.getByRole("button",{name:"Kanban",exact:true})).toHaveAttribute("aria-current","page");
    await expect(nav.getByRole("button",{name:"Review the transport",exact:true})).toHaveAccessibleDescription("Waiting · 2 requests");
    await expect(nav.getByRole("button",{name:"Run transport tests",exact:true})).toHaveAccessibleDescription("In progress");
    await expect(nav.getByRole("button",{name:"Release notes",exact:true})).toHaveAccessibleDescription("Idle");
    const fold = nav.getByRole("button",{name:"Toggle Juniper SDK"});
    await fold.click();
    await expect(nav.getByRole("button",{name:"Review 2 open requests in Juniper SDK"})).toBeVisible();
    await expect(nav.getByRole("img",{name:"1 active chat"})).toBeVisible();
    await fold.click();
    if (width === 390) await page.keyboard.press("Escape");
    for (const card of [previous,working]) {
      await board.getByRole("button",{name:new RegExp(card.title)}).press("Enter");
      const selected = page.locator(".run-toggle").filter({hasText:card.title});
      await expect(selected).toBeFocused();
      await expect(selected).toHaveAttribute("aria-expanded","true");
      await page.goBack();
    }
    await lane.getByRole("button",{name:/Choose a release target.*Question.*Juniper SDK.*Review the transport/}).press("Enter");
    const question = page.locator('[data-decision-key="question:wait:release"]');
    await expect(question).toBeFocused();
    await expect(question).toBeInViewport();
    await showNav();
    let approvalEntry = nav.getByRole("button",{name:/^Approval · Update support policy/});
    await approvalEntry.press("Enter");
    const approval = page.locator('[data-decision-key="approval:edit"]');
    await expect(approval).toBeFocused();
    await showNav();
    approvalEntry = nav.getByRole("button",{name:/^Approval · Update support policy/});
    await approvalEntry.press("Enter");
    await expect(approval).toBeFocused();
    await expect(approval).toBeInViewport();
    expect(await fits(page)).toBeTruthy();
  });
}

test("a pending remote confirmation opens by its exact decision link and returns focus after checking", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Push recovery"});
  const writer = run({id:"git-turn",chat_id:chat.id,status:"completed"});
  const approval = {id:"unknown-push",run_id:writer.id,chat_id:chat.id,status:"unconfirmed",title:"Confirm push",
    description:"Check origin for the approved revision",content:"",tool:"draft_git_action",
    value:{action:"push",branch:"main",destination:"origin"}};
  await overlay(page,state=>{state.approvals=[approval]; state.runs=[writer];});
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,runs:[writer],messages:[]}}));
  await page.route("**/api/approvals/unknown-push/approve",route=>{approval.status="approved";return route.fulfill({json:{}});});
  await page.goto(origin(page)+"/#/chat?id="+chat.id+"&decision=approval%3Aunknown-push");
  const card = page.getByRole("region",{name:"Confirm push"});
  await expect(card).toBeFocused();
  await card.getByRole("button",{name:"Check remote status"}).click();
  await expect(page.getByRole("textbox",{name:"Message"})).toBeFocused();
});

test("preview evidence shows original stack locations and clears repaired diagnostics", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Checkout diagnostics"});
  const writer = run({id:"checkout-errors",chat_id:chat.id,title:"Inspect checkout"});
  await overlay(page,state=>state.runs.push(writer));
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,runs:[writer],messages:[]}}));
  const frames = [
    {source:"src/Checkout.ts",line:3,column:24,mapped:true,function:"calculateTotal"},
    {source:"assets/checkout.js",line:1,column:130,mapped:false},
  ];
  const event = {type:"evidence",kind:"page",title:"Inspected page",error_traces:[{frames}]};
  await page.route("**/api/runs/checkout-errors/events?*",route=>route.fulfill({json:[
    {...event,seq:1,url:"http://localhost:4444/checkout"},
    {...event,seq:2,url:"http://localhost:4444/repaired"},
    {...event,seq:3,url:"http://localhost:4444/repaired",error_traces:[]},
  ]}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.getByRole("button",{name:/Inspect checkout.*Completed/}).click();
  await page.getByRole("button",{name:"Inspect run"}).click();
  const panel = page.getByRole("complementary",{name:"Inspector"});
  await panel.getByRole("tab",{name:"Previews"}).click();
  const summary = panel.getByText("Error at src/Checkout.ts:3:24");
  await expect(summary).toHaveCount(1);
  await summary.click();
  await expect(panel.getByText("calculateTotal · src/Checkout.ts:3:24")).toBeVisible();
  await expect(panel.getByText("assets/checkout.js:1:130")).toBeVisible();
  await expect(panel.getByText("· Generated")).toBeVisible();
});

test("reviewed project pixels are redacted before upload and can be removed from the source chat draft", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const directory=join(workspace.dir,"screens");
  await mkdir(directory);
  const source=await page.evaluate(()=>{
    const canvas=document.createElement("canvas");canvas.width=160;canvas.height=100;
    const ctx=canvas.getContext("2d")!;ctx.fillStyle="#ff0000";ctx.fillRect(0,0,160,100);
    return canvas.toDataURL().split(",")[1];
  });
  await writeFile(join(directory,"sample.png"),Buffer.from(source,"base64"));
  const project=await post(page,"/api/projects",{path:directory});
  const chat=await post(page,"/api/chats",{project_id:project.id,title:"Review image"});
  const writer=run({id:"project-image",chat_id:chat.id,project_id:project.id,title:"Inspect screenshot",
    summary:"Preview: https://example.org/review",evidence:[
    {kind:"screenshot",title:"Sample capture",content:"Project image",path:"sample.png"},
    {kind:"check",title:"Inspect package version",content:"1.0.0"},
  ]});
  await overlay(page,state=>state.runs.push(writer));
  await page.route("**/api/chats/"+chat.id,async route=>{
    const response=await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});const detail=await response.json();detail.runs=[writer];
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json:detail});
  });
  await page.route("**/api/runs/project-image/events?*",route=>route.fulfill({json:[]}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const draft=page.getByRole("textbox",{name:"Message",exact:true});
  await draft.fill("Keep my notes.");
  await page.getByRole("button",{name:/Inspect screenshot.*Completed/}).click();
  await page.getByRole("button",{name:"Inspect run"}).click();
  const panel=page.getByRole("complementary",{name:"Inspector"});
  const previews = panel.getByRole("tab",{name:"Previews"});
  await expect(previews).toHaveAttribute("aria-selected","true");
  await expect(panel.getByRole("heading",{name:"Reported pages"})).toBeVisible();
  await expect(panel.getByRole("heading",{name:"Reported screenshots"})).toBeVisible();
  await expect(panel.getByRole("tabpanel",{name:"Previews"}).getByText("Inspect package version")).toHaveCount(0);
  await panel.getByRole("button",{name:"Point and ask"}).click();
  await panel.getByRole("button",{name:"Redact",exact:true}).click();
  const corners=panel.getByRole("button",{name:"Select two corners on the preview"});
  const box=(await corners.boundingBox())!;
  await corners.click({position:{x:box.width*.2,y:box.height*.2}});
  await corners.click({position:{x:box.width*.6,y:box.height*.6}});
  await expect(panel.getByLabel("Captured text")).toHaveValue("");
  await panel.getByLabel("Captured text").fill("Old text must disappear after redaction.");
  await corners.click({position:{x:box.width*.05,y:box.height*.05}});
  await corners.click({position:{x:box.width*.12,y:box.height*.12}});
  await expect(panel.getByLabel("Captured text")).toHaveValue("");
  await panel.getByLabel("Captured text").fill("Type only reviewed words");
  await panel.getByRole("button",{name:"Region",exact:true}).click();
  await corners.focus();await corners.press("Enter");await corners.press("ArrowRight");await corners.press("ArrowDown");await corners.press("Enter");
  await panel.getByLabel("What should change?").fill("Review this spacing.");
  await panel.getByLabel("Remind me to follow up").check();
  const localFuture=await page.evaluate(()=>{
    const date=new Date(Date.now()+3600000);return new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
  });
  await panel.getByLabel("Follow up at (local time)").fill(localFuture);
  const upload=page.waitForResponse(r=>r.url().endsWith("/attachments") && r.request().method()==="POST");
  await panel.getByRole("button",{name:"Add to chat draft"}).click();
  const {digest,marker}=await (await upload).json();
  await expect(draft).toBeFocused();
  await expect(draft).toHaveValue("Keep my notes.");
  const staged=page.getByLabel("Reviewed attachments");
  await staged.getByText("Details",{exact:true}).click();
  for(const text of ["Review this spacing.","Region:","Type only reviewed words"]) await expect(staged).toContainText(text);
  expect(await staged.innerText()).not.toContain(marker);
  const path="/api/chats/"+chat.id+"/attachments/"+digest;
  const samples=await page.evaluate(async url=>{
    const bitmap=await createImageBitmap(await (await fetch(url)).blob());
    const canvas=document.createElement("canvas");canvas.width=bitmap.width;canvas.height=bitmap.height;
    const ctx=canvas.getContext("2d")!;ctx.drawImage(bitmap,0,0);bitmap.close();
    return [ctx.getImageData(60,40,1,1),ctx.getImageData(145,85,1,1)].map(pixel=>[...pixel.data]);
  },path);
  expect(samples).toEqual([[0,0,0,255],[255,0,0,255]]);
  expect(await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json()).toMatchObject({messages:[]});
  await page.reload();
  const reviewedPreview = page.getByRole("button",{name:"Preview Sample capture", exact:true});
  await reviewedPreview.click();
  const imageDialog = page.getByRole("dialog",{name:"Sample capture", exact:true});
  await expect(imageDialog.getByRole("img")).toHaveAttribute("src",path);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button",{name:"Remove attachment Sample capture"})).toBeVisible();
  await page.getByRole("button",{name:"Remove attachment Sample capture"}).click();
  await expect(draft).toHaveValue("Keep my notes.");
  await expect(page.getByText("Scheduled follow-ups (1)",{exact:true})).toBeVisible();
  await page.getByText("Scheduled follow-ups (1)",{exact:true}).click();
  expect((await page.request.get(origin(page)+path)).status()).toBe(200);
  await page.getByRole("button",{name:"Cancel follow-up Sample capture"}).click();
  await expect(page.getByText("Scheduled follow-ups (1)",{exact:true})).toHaveCount(0);
  // Canceling the last reminder now releases the pixel data removed from the draft.
  await expect.poll(async()=>(await page.request.get(origin(page)+path)).status()).toBe(404);
});

test("testing a client connection shows the negotiated protocol and model count", async ({page,workspace}) => {
  let calls = 0;
  await overlay(page, state => {
    state.providers = [{id:"antigravity", name:"Google Antigravity", available:true, connection_test:true}];
  });
  await page.route("**/api/providers/antigravity/test-connection", async route => {
    expect(route.request().method()).toBe("POST");
    calls++;
    if (calls === 1) await route.fulfill({status:409, json:{detail:"The agent requires sign-in."}});
    else await route.fulfill({json:{protocol:1, models:4}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  const client = page.getByRole("list",{name:"Local coding clients"}).getByRole("listitem");
  const testConnection = client.getByRole("button",{name:"Test connection",exact:true});
  await expect(testConnection).toBeVisible();
  expect(calls).toBe(0);
  await testConnection.click();
  await expect(client.getByRole("alert")).toHaveText("The agent requires sign-in.");
  await client.getByRole("button",{name:"Retry connection"}).click();
  await expect(client.getByRole("status")).toHaveText("Connected · ACP v1 · 4 models");
  expect(calls).toBe(2);
});

test("browse the ACP registry, connect, sign in, select a reported model, and disconnect", async ({page,workspace}) => {
  const name="Cloud Example", id="registry-example";
  let connected=false, signedIn=false, refreshes=0, tests=0, signInAttempts=0, optionReads=0, quotaReads=0;
  await overlay(page,state=>{
    if (connected) state.providers.push({id,registry_id:"example",name,available:true,connection_test:true,
      review:false,background:false,catalog_revision:signedIn ? "signed-in" : "initial"});
  });
  const row={id:"example",name,version:"2.0.1",description:"Cloud coding agent",
    distribution:"npx",source:"@example/agent@2.0.1",available:true};
  await page.route("**/api/acp-registry{,?*}",route=>{
    const refresh=new URL(route.request().url()).searchParams.get("refresh");
    if (refresh==="true") refreshes++;
    if (!refreshes) return route.fulfill({status:502,json:{detail:"Registry is offline."}});
    return route.fulfill({json:{stale:false,detail:"",agents:[
      {...row,provider_id:connected ? id : null},
      {...row,id:"builtin",name:"Codex",builtin:true,provider_id:"codex"},
      {...row,id:"unsupported",name:"GPU Example",description:"Linux GPU agent",available:false,detail:"Linux only."}
    ]}});
  });
  await page.route("**/api/acp-registry/example/connect",route=>{
    expect(route.request().postDataJSON()).toEqual({version:"2.0.1"});
    connected=true;
    return route.fulfill({json:{provider_id:id,name,version:"2.0.1"}});
  });
  await page.route("**/api/acp-registry/example/connection",route=>{
    expect(route.request().method()).toBe("DELETE");
    connected=false;
    return route.fulfill({json:{removed:true}});
  });
  await page.route("**/api/providers/"+id+"/test-connection",route=>{
    tests++;
    return route.fulfill({json:{protocol:1,models:0,requires_auth:true,auth_methods:[
      {id:"cloud-login",type:"agent",name:"Sign in to Cloud Example",description:"Use your cloud account."}]}});
  });
  await page.route("**/api/providers/"+id+"/authenticate",route=>{
    expect(route.request().postDataJSON()).toEqual({method_id:"cloud-login"});
    if (++signInAttempts === 1) return route.fulfill({status:504,json:{detail:"Sign-in timed out. Start sign-in again from Settings."}});
    signedIn=true;
    return route.fulfill({json:{protocol:1,models:1,requires_auth:false}});
  });
  await page.route("**/api/providers/"+id+"/options*",route=>{
    optionReads++;
    return route.fulfill({json:{source:"live",detail:"",options:[{id:"model",category:"model",
      options:[{value:"sample-2",name:"Example Model 2"}]}]}});
  });
  await page.route("**/api/allowances/"+id,route=>{quotaReads++;return route.fulfill({status:404});});
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await page.getByRole("button",{name:"Browse ACP registry"}).click();
  const dialog=page.getByRole("dialog",{name:"ACP agent registry"});
  await expect(dialog.getByRole("alert")).toHaveText("Registry is offline.");
  await dialog.getByRole("button",{name:"Refresh",exact:true}).click();
  await expect(dialog.getByRole("button",{name:"Connect GPU Example"})).toBeDisabled();
  await expect(dialog.getByText("Built in",{exact:true})).toBeVisible();
  const search=dialog.getByRole("searchbox",{name:"Search agents"});
  await search.fill("missing");
  await expect(dialog.getByText("No matching agents.")).toBeVisible();
  await search.fill("cloud example");
  await expect(dialog.getByRole("listitem")).toHaveCount(1);
  await expect(dialog.getByText("npx · @example/agent@2.0.1")).toBeVisible();
  await dialog.getByRole("button",{name:"Connect Cloud Example"}).click();
  const client=page.getByRole("list",{name:"Local coding clients"}).getByRole("listitem").filter({hasText:name});
  await expect(client.getByRole("status")).toHaveText("Sign-in required");
  expect(tests).toBe(1);
  expect(optionReads).toBe(0);
  await client.getByRole("button",{name:"Sign in to Cloud Example"}).click();
  await expect(client.getByRole("alert")).toContainText("Sign-in timed out");
  await client.getByRole("button",{name:"Sign in to Cloud Example"}).click();
  await expect(client.getByRole("status")).toHaveText("Connected · ACP v1 · 1 model");
  await page.goto(origin(page)+"/#/new");
  await page.getByRole("button",{name:/^Coding agent:/}).click();
  const picker=page.getByRole("dialog",{name:"Choose agent and model"});
  await picker.getByRole("button",{name,exact:true}).click();
  await picker.getByRole("button",{name:"Example Model 2",exact:true}).click();
  await picker.getByRole("button",{name:"Use selection"}).click();
  await expect(page.getByRole("button",{name:"Coding agent: "+name})).toContainText("Example Model 2");
  await page.getByRole("button",{name:"Chat permissions: Agent default"}).click();
  const access=page.getByRole("dialog",{name:"Chat permissions"});
  await expect(access).toContainText(name+" uses its own permissions");
  await access.getByRole("button",{name:"Done"}).click();
  expect(quotaReads).toBe(0);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await client.getByRole("button",{name:"Disconnect"}).click();
  await expect(client).toHaveCount(0);
  expect(connected).toBe(false);
});

test("registry chat modes keep the agent's labels, bind to the chat, and recover from a removed mode", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Mode test"});
  const provider = "registry-modes";
  const saved = {config_id:"execution-style",value:"hands-off"};
  let value: typeof saved | null = null;
  let removed = false;
  let failSave = false;
  let latest: Json | null = null;
  let posted: Json | null = null;
  await overlay(page, state => {
    state.preferences.provider = provider;
    state.providers.push({id:provider, registry_id:"modes", available:true, name:"Example agent"});
    Object.assign(state.chats.find((row: Json) => row.id === chat.id), {
      provider, permission_provider:value ? provider : null, registry_mode:value,
    });
  });
  await page.route("**/api/providers/"+provider+"/options*", route=>route.fulfill({json:{source:"live",detail:"",options:[
    {id:"execution-style",type:"select",category:"permissions",name:"Execution policy",currentValue:"confirm",options:[
      {group:"policy",name:"Organization policy",options:[
        {value:"confirm",name:"Confirm changes"},
        ...(removed ? [] : [{value:"hands-off",name:"Assisted tools",description:"Review commands before execution."}]),
      ]},
    ]},
    {id:"model",type:"select",category:"model",options:[{value:"private-model",name:"Private model"}]},
  ]}}));
  await page.route("**/api/chats", async route=>{
    if (route.request().method()!=="POST") return route.fallback();
    latest=route.request().postDataJSON();
    value=latest!.registry_mode;
    await route.fulfill({json:{...chat,provider,registry_mode:value}});
  });
  await page.route("**/api/chats/"+chat.id, async route=>{
    if (route.request().method()!=="PATCH") return route.fallback();
    latest=route.request().postDataJSON();
    if (failSave) return route.fulfill({status:409,json:{detail:"The connection changed."}});
    value=latest!.registry_mode;
    await route.fulfill({json:{...chat,provider,registry_mode:value}});
  });
  await page.route("**/api/chats/*/messages",route=>{
    posted=route.request().postDataJSON();
    return route.fulfill({json:{run:null}});
  });
  await page.reload();
  const picker=page.getByRole("button",{name:/^Chat permissions:/});
  const dialog=page.getByRole("dialog",{name:"Chat permissions"});
  await picker.click();
  await expect(dialog.getByRole("group",{name:"Execution policy"})).toBeVisible();
  await expect(dialog.getByRole("radio",{name:"Private model"})).toHaveCount(0);
  await expect(dialog.getByRole("radio",{name:"Auto",exact:true})).toHaveCount(0);
  await dialog.getByRole("radio",{name:"Assisted tools"}).check();
  await dialog.getByRole("button",{name:"Apply"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Assisted tools");
  await page.getByRole("textbox",{name:"Message",exact:true}).fill("Inspect this checkout.");
  await page.getByRole("button",{name:"Send message"}).click();
  await expect(page).toHaveURL(new RegExp(chat.id));
  expect(latest).toMatchObject({permission_provider:provider,provider,registry_mode:saved});
  expect(posted).toMatchObject({provider, registry_mode:saved});
  await page.reload();
  await picker.click();
  await expect(dialog.getByRole("radio",{name:"Assisted tools"})).toBeChecked();
  await dialog.getByRole("button",{name:"Cancel"}).click();
  removed=true;
  await page.reload();
  await picker.click();
  await expect(dialog.getByRole("status")).toContainText("no longer offers");
  await expect(dialog.getByRole("button",{name:"Apply"})).toBeDisabled();
  await dialog.getByRole("radio",{name:"Agent default"}).check();
  failSave=true;
  await dialog.getByRole("button",{name:"Apply"}).click();
  await expect(dialog.getByRole("alert")).toHaveText("The connection changed.");
  expect(value).toEqual(saved);
  failSave=false;
  await dialog.getByRole("button",{name:"Apply"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Agent default");
  expect(latest).toMatchObject({permission_provider:provider,registry_mode:null});
  await page.getByRole("textbox",{name:"Message",exact:true}).fill("Use the agent default.");
  const sent=messagePosted(page);
  await page.getByRole("button",{name:"Send message"}).click();
  expect((await sent).postDataJSON()).toMatchObject({provider, registry_mode:null});
});

test("legacy ACP modes keep their workflow labels and apply to the next turn", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Legacy client"});
  const provider="registry-legacy", former={config_id:"_legacy_mode", value:"plan"};
  let saved=former;
  const active=run({id:"active-legacy",chat_id:chat.id,status:"running",provider,steering:true,registry_mode:former});
  await overlay(page,state=>{
    state.providers.push({id:provider,registry_id:"legacy",available:true,name:"Legacy agent"});
    Object.assign(state.chats.find((row: Json) => row.id===chat.id),{provider,permission_provider:provider,registry_mode:saved});
    state.runs.unshift(active);
  });
  await page.route("**/api/providers/"+provider+"/options*",r=>r.fulfill({json:{source:"live",options:[
    {category:"mode",type:"legacy_mode",id:"_legacy_mode",name:"Session mode",currentValue:"plan",
      options:[{value:"plan",name:"Plan changes"},{value:"build",name:"Implement changes"}]},
  ]}}));
  await page.route("**/api/chats/"+chat.id,r=>{
    if(r.request().method()!=="PATCH")return r.fallback();
    saved=r.request().postDataJSON().registry_mode; return r.fulfill({json:{...chat,registry_mode:saved}});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  const picker=page.getByRole("button",{name:/^Chat permissions:/});
  await picker.click();
  const dialog=page.getByRole("dialog",{name:"Chat permissions"});
  await expect(dialog.getByRole("radio",{name:"Plan changes",exact:true})).toBeChecked();
  await expect(dialog.getByText("The current turn uses Plan changes. Changes apply to the next turn.")).toBeVisible();
  await dialog.getByRole("radio",{name:"Implement changes"}).check();
  await dialog.getByRole("button",{name:"Apply"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Implement changes");
  await expect(page.getByLabel("Follow-up action")).toHaveCount(0);
  await page.route("**/api/chats/*/messages",r=>r.fulfill({json:{run:active}}));
  await page.getByRole("textbox",{name:"Message",exact:true}).fill("Apply the plan.");
  const sent=messagePosted(page);
  await page.getByRole("button",{name:"Queue follow-up"}).click();
  expect((await sent).postDataJSON()).toMatchObject({mode:"queue",registry_mode:{config_id:"_legacy_mode",value:"build"}});
});

test("Antigravity chat permissions explain its single native default", async ({page,workspace}) => {
  await overlay(page,state=>{
    state.preferences.provider="antigravity";
    state.providers.push({id:"antigravity",name:"Google Antigravity",available:true,permission_modes:["auto"]});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Chat permissions: Agent default"}).click();
  const dialog=page.getByRole("dialog",{name:"Chat permissions"});
  await expect(dialog.getByText(/Google Antigravity uses its native default/)).toBeVisible();
  await expect(dialog.getByRole("radio")).toHaveCount(0);
  await dialog.getByRole("button",{name:"Done"}).click();
  await expect(dialog).toHaveCount(0);
});

for (const redacted of [false, true]) test("Claude chat permissions show the confirmed fallback for an active Auto turn" +
  (redacted ? " with a redacted mode" : ""), async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Claude Auto",provider:"claude"});
  await overlay(page,state=>{
    state.providers[1].permission_modes=["auto","ask","full"];
    const permission = redacted ? {native_permission:"[redacted]", native_manual:true} : {native_permission:"default"};
    state.runs.unshift(run({id:"claude-active",chat_id:chat.id,status:"running",provider:"claude",permission_mode:"auto",...permission}));
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  await page.getByRole("button",{name:"Chat permissions: Auto"}).click();
  const dialog=page.getByRole("dialog",{name:"Chat permissions"});
  await expect(dialog.getByText(/current turn uses Claude Code’s default permissions/)).toBeVisible();
  await expect(dialog.getByRole("radio",{name:"Auto"})).toHaveAccessibleDescription(/Claude Code reviews tool calls when native Auto is available/);
});

test("registry first-connection failure stays with the client and its actions can recover", async ({page, workspace}, info) => {
  let added = false;
  let checks = 0;
  let disconnects = 0;
  let finishCheck: (()=>void) | undefined;
  const observed: string[] = [];
  await page.emulateMedia({colorScheme:"dark"});
  page.on("pageerror", error => observed.push(error.message));
  await overlay(page, state => {
    if (added) state.providers.push({id:"registry-cursor", name:"Cursor", registry_id:"cursor",
      version:"1.2.3", available:true, connection_test:true});
  });
  await page.route("**/api/acp-registry{,?*}", route => route.fulfill({json:{agents:[{
    id:"cursor",name:"Cursor",version:"1.2.3",available:true,distribution:"npx",source:"example-cursor",
  }]}}));
  await page.route("**/api/acp-registry/cursor/connect", route => {
    added=true;
    return route.fulfill({json:{provider_id:"registry-cursor"}});
  });
  await page.route("**/api/providers/registry-cursor/test-connection", async route => {
    if (++checks === 1) return route.abort("connectionreset");
    await new Promise<void>(resolve => {finishCheck=resolve;});
    return route.fulfill({json:{protocol:1,models:49}});
  });
  await page.route("**/api/acp-registry/cursor/connection", route => {
    if (++disconnects === 1) return route.fulfill({status:409,json:{detail:"Finish the active chat, then disconnect Cursor."}});
    added=false;
    return route.fulfill({json:{removed:true}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await page.getByRole("button",{name:"Browse ACP registry"}).click();
  await page.getByRole("button",{name:"Connect Cursor"}).click();
  const client = page.getByRole("list",{name:"Local coding clients"}).getByRole("listitem").filter({hasText:"Cursor"});
  await expect(client.getByRole("alert")).toContainText("Retry the connection");
  await expect(page.getByRole("alert")).toHaveCount(1);
  await client.screenshot({path:info.outputPath("connection-error.png")});
  const disconnect = client.getByRole("button",{name:"Disconnect",exact:true});
  await client.getByRole("button",{name:"Retry connection"}).click();
  await expect(disconnect).toBeDisabled();
  await expect.poll(()=>Boolean(finishCheck)).toBe(true);
  finishCheck!();
  await expect(client.getByRole("status")).toHaveText("Connected · ACP v1 · 49 models");
  await expect(client.getByRole("alert")).toHaveCount(0);
  const check = client.getByRole("button",{name:"Test connection"});
  for (const width of [1180, 390]) {
    await page.setViewportSize({width,height:800});
    const a=await check.boundingBox(), b=await disconnect.boundingBox();
    expect(a && b).toBeTruthy();
    expect(Math.abs(a!.y-b!.y)).toBeLessThan(2);
    expect(a!.x + a!.width).toBeLessThan(b!.x);
    await client.screenshot({path:info.outputPath("connection-" + width + ".png")});
  }
  await disconnect.click();
  await expect(client.getByRole("alert")).toHaveText("Finish the active chat, then disconnect Cursor.");
  await disconnect.click();
  await expect(client).toHaveCount(0);
  expect(checks).toBe(2);
  expect(observed).toEqual([]);
});

test("registry refresh reconciles an installation whose reply was lost", async ({page,workspace}) => {
  let catalogReads=0, installs=0;
  await page.route("**/api/acp-registry{,?*}", route=>{
    if (++catalogReads === 1) return route.abort("connectionreset");
    return route.fulfill({json:{agents:[{id:"fixture",name:"Fixture",
      version:"1",available:true,source:"example",distribution:"npx",
      provider_id:installs ? "registry-fixture" : null, connected_version:installs ? "1" : null}]}});
  });
  await page.route("**/api/acp-registry/fixture/connect", route=>{
    installs++;
    return route.abort("connectionreset");
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await page.getByRole("button",{name:"Browse ACP registry"}).click();
  const dialog=page.getByRole("dialog",{name:"ACP agent registry"});
  await expect(dialog.getByRole("alert")).toContainText("Choose Refresh");
  await dialog.getByRole("button",{name:"Refresh",exact:true}).click();
  const agent=dialog.getByRole("listitem",{name:"Fixture"});
  await agent.getByRole("button",{name:"Connect Fixture"}).click();
  await expect(agent.getByRole("alert")).toContainText("Installation could not be confirmed.");
  await dialog.getByRole("button",{name:"Refresh",exact:true}).click();
  await expect(agent.getByText("Added",{exact:true})).toBeVisible();
  await expect(dialog.getByRole("alert")).toHaveCount(0);
  expect(installs).toBe(1);
});

test("the picker searches advertised model groups and disambiguates duplicate labels", async ({page, workspace}) => {
  const id="registry-quasar";
  await overlay(page, state=>{
    state.providers.push({id,name:"Quasar",registry_id:"quasar",available:true});
    state.providers.push({id:"registry-sierra",name:"Sierra",registry_id:"sierra",available:true});
  });
  let sierraReads=0;
  await page.route("**/api/providers/registry-sierra/options*",route=>{
    sierraReads++;
    return route.fulfill({json:{source:"live",options:[]}});
  });
  let selected="";
  await page.route("**/api/providers/registry-quasar/options*", route=>{
    selected=new URL(route.request().url()).searchParams.get("model") || "";
    const options=["Canada","Japan"].map((name,index)=>({group:"region"+index,name,
      options:[{value:"edge-"+index,name:"Edge",description:index ? "Tokyo region" : "Toronto region"}]}));
    return route.fulfill({json:{source:"live",options:[{id:"engine",category:"model",type:"select",options,
      currentValue:selected || "edge-0"}]}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Coding agent:/}).click();
  const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
  await dialog.getByRole("button",{name:"Quasar",exact:true}).click();
  await expect(dialog.getByRole("button",{name:"Edge",exact:true})).toHaveCount(2);
  const search=dialog.getByRole("searchbox",{name:"Find model"});
  await search.fill("Canada");
  await expect(dialog.getByRole("heading",{name:"Canada"})).toBeVisible();
  await expect(dialog.getByRole("button",{name:"Edge",exact:true})).toHaveCount(1);
  await search.fill("Tokyo");
  const edge=dialog.getByRole("button",{name:"Edge",exact:true});
  await expect(edge).toHaveAccessibleDescription("Japan · Tokyo region");
  await edge.click();
  await dialog.getByRole("button",{name:"Use selection"}).click();
  await expect.poll(()=>selected).toBe("edge-1");
  expect(sierraReads).toBe(0);
  await expect(page.getByRole("button",{name:"Coding agent: Quasar"})).toContainText("Edge");
});

test("registered adapter stays inert and migration imports reviewed definitions disabled",async({page,workspace})=>{
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"foreign-plugin");
  await mkdir(join(folder,"skills","tidy"),{recursive:true});
  await writeFile(join(folder,"skills","tidy","SKILL.md"),"---\nname: tidy\ndescription: Format lists\n---\nSort lines.");
  await writeFile(join(folder,"openclaw.plugin.json"),'{"hooks":["init"]}');
  await writeFile(join(folder,".mcp.json"),'{"mcpServers":{"docs":{"command":"unused"}}}');
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await page.getByText("Registered ACP adapters",{exact:true}).click();
  await page.getByLabel("Adapter name").fill("Test local adapter");
  await page.getByLabel("Installed executable").fill(process.platform==="win32"?process.execPath:"/usr/bin/true");
  await page.getByLabel("Arguments (one literal per line)").fill("--acp");
  await page.getByLabel("Trusted scope").selectOption("workspace");
  const register=page.getByRole("button",{name:"Register adapter",exact:true});
  await expect(register).toBeDisabled();
  await page.getByLabel("I trust this executable and its arguments in this scope.").check();
  await register.click();
  await expect(page.getByText("Test the connection to see which features this adapter supports.")).toBeVisible();
  await page.getByRole("button",{name:"Remove Test local adapter",exact:true}).click();
  await expect(page.getByRole("button",{name:"Remove Test local adapter",exact:true})).toHaveCount(0);
  await page.getByRole("button",{name:"Extensions",exact:true}).click();
  await page.getByText("Import from another agent",{exact:true}).click();
  await page.getByLabel("Local plugin folder").fill(folder);
  await page.getByRole("button",{name:"Inspect portable files"}).click();
  await expect(page.getByText("2 of 3 inspected entries can be imported.")).toBeVisible();
  await page.getByRole("button",{name:"Import reviewed entries"}).click();
  await expect(page.getByText("Imported 2 portable entries. Manage them in Extensions.")).toBeVisible();
  const extensions=(await hostState(page)).extensions;
  expect(extensions.filter((r:Json)=>["tidy","docs"].includes(r.name)).map((r:Json)=>r.enabled)).toEqual([false,false]);
});

test("a keyboard user can recover project context in an empty chat and skip its transcript after the first turn", async ({page,workspace}) => {
  await overlay(page, () => {});
  await page.goto(workspace.url);
  const dir = join(workspace.dir, "Juniper SDK");
  await mkdir(dir);
  const project = await post(page, "/api/projects", {path: dir});
  const chat = await post(page, "/api/chats", {project_id: project.id, title: "Review retry behavior"});
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const transcript = page.getByRole("region", {name:"Chat transcript"});
  await expect(transcript.getByRole("heading", {name:chat.title})).toBeVisible();
  await expect(transcript.getByText("Juniper SDK", {exact:true})).toBeVisible();
  const message = page.getByRole("textbox", {name:"Message",exact:true});
  await expect(message).toBeFocused();
  await expect(message).toHaveAccessibleDescription(/Enter sends/);
  await message.fill("Use light mode");
  await message.press("Shift+Enter");
  await expect(message).toHaveValue("Use light mode\n");
  await message.dispatchEvent("keydown", {key:"Enter", isComposing:true, bubbles:true});
  await expect(message).toHaveValue("Use light mode\n");
  const sent = messagePosted(page);
  await message.press("Enter");
  expect((await sent).postDataJSON().content).toBe("Use light mode");
  await expect(transcript.getByRole("heading", {name:chat.title})).toHaveCount(0);
  const skip = page.getByRole("button", {name:"Skip to message field"});
  await transcript.focus();
  await page.keyboard.press(tabKey(page,true));
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(message).toBeFocused();
});

test.describe("touch chat", () => {
  test.use({hasTouch:true, isMobile:true, viewport:{width:320,height:520}});
  test("Return composes a multiline turn and the explicit send action submits it once", async ({page,workspace}) => {
    await overlay(page, () => {});
    await page.goto(workspace.url);
    const fresh = page.getByRole("textbox", {name:"Message",exact:true});
    await fresh.fill("Describe the reproduction steps.\n".repeat(16));
    await page.setViewportSize({width:320,height:390});
    const initialSend = page.getByRole("button", {name:"Send message"});
    await initialSend.scrollIntoViewIfNeeded();
    await expect(initialSend).toBeInViewport();
    expect(await fresh.evaluate(n => n.scrollHeight > n.clientHeight)).toBe(true);
    await fresh.fill("");
    const chat = await post(page, "/api/chats", {title: "Review retry behavior"});
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    await expect(page.getByRole("heading",{name:chat.title})).toBeVisible();
    const message = page.getByRole("textbox",{name:"Message",exact:true});
    await expect(message).not.toBeFocused();
    await expect(message).toHaveAttribute("enterkeyhint", "enter");
    await expect(message).toHaveAccessibleDescription(/Return adds a new line/);
    let deliveries = 0;
    await page.route("**/api/chats/*/messages", route => {
      deliveries++;
      return route.fulfill({json:{}});
    });
    await message.tap();
    await message.fill("Reproduce the timeout.");
    await message.press("Enter");
    await page.keyboard.insertText("Report which retry succeeds.");
    await expect(message).toHaveValue("Reproduce the timeout.\nReport which retry succeeds.");
    expect(deliveries).toBe(0);
    const send = page.getByRole("button",{name:"Send message"});
    await expect(send).toBeInViewport();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await send.tap();
    await expect(message).toHaveValue("");
    expect(deliveries).toBe(1);
  });
});

test("file-only chat draft survives reload and send failure, then delivers both files in order", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const file=(name:string,body:string)=>({name,mimeType:"text/plain",buffer:Buffer.from(body)});
  const select=page.getByLabel("Choose files to attach");
  await expect(page.getByRole("heading",{name:"What would you like to work on?"})).toBeVisible();
  await page.getByLabel("Attach",{exact:true}).click();
  await expect(page.getByRole("button",{name:"Attach files…"})).toBeEnabled();
  await page.keyboard.press("Escape");
  await select.setInputFiles([file("first.txt","first"),file("discard.txt","discard"),file("second.txt","second")]);
  const chips=page.getByRole("list",{name:"Files to send"});
  await expect(chips.getByRole("listitem")).toHaveCount(3);
  await page.getByRole("button",{name:"Remove discard.txt"}).click();
  await page.reload();
  await expect(chips.getByRole("listitem")).toHaveCount(2);
  await select.setInputFiles([file("too-large.txt","z".repeat(3*1024*1024+1))]);
  await expect(page.getByRole("alert")).toContainText("3 MB");
  await expect(chips.getByRole("listitem")).toHaveCount(2);
  let fail=true;
  const turns:Record<string,unknown>[]=[];
  await page.route("**/api/chats/*/messages",async route=>{
    const req=route.request(),body=req.postDataJSON();turns.push(body);
    if(fail){fail=false;await route.fulfill({status:422,json:{detail:"Fixture interrupted send. Try again."}});return;}
    // Prevent an authenticated provider launch while exercising the real file/message database.
    const result=await route.fetch({postData:{...body,provider:"unavailable-fixture"}});
    await route.fulfill({response:result});
  });
  await page.getByRole("button",{name:"Send message"}).click();
  await expect(page).toHaveURL(/#\/chat\?id=/);
  await expect(chips.getByRole("listitem")).toHaveCount(2);
  await page.reload();
  await expect(chips.getByRole("listitem")).toHaveCount(2);
  await page.getByRole("button",{name:"Send message"}).click();
  const submitted=page.getByRole("list",{name:"Attached files"});
  await expect(submitted.getByRole("link")).toHaveCount(2);
  await expect(chips).toHaveCount(0);
  expect(turns.map(b=>[b.content,b.mode,(b.attachment_ids as string[]).length])).toEqual([["","send",2],["","send",2]]);
  const links=submitted.getByRole("link");
  await expect(links.nth(0)).toContainText("first.txt");
  await expect(links.nth(1)).toContainText("second.txt");
  const download=await page.request.get((await links.nth(1).getAttribute("href"))!.replace(/^\//,new URL(page.url()).origin+"/"));
  expect(await download.text()).toBe("second");
});

test("Appshots stay paired with their notes when same-named images are removed and the draft is sent", async ({page,workspace},info)=>{
  await page.addInitScript(()=>{
    (window as any).chaathansDesktop={platform:"darwin",captureWindow:async (withText:boolean)=>{
      if(withText) throw Error("OCR should be opt-in");
      const canvas=document.createElement("canvas");canvas.width=640;canvas.height=300;
      const ctx=canvas.getContext("2d")!;
      ctx.fillStyle="#18252e";ctx.fillRect(0,0,640,300);ctx.font="17px monospace";
      ctx.fillStyle="#8dd8bc";ctx.fillText("Library / allocator",32,46);
      ctx.fillStyle="#fff";ctx.font="bold 36px system-ui";ctx.fillText("Allocation checks",32,118);
      ctx.fillStyle="#b6c4d0";ctx.font="20px system-ui";ctx.fillText("Duplicate reservations",32,176);
      ctx.fillText("Empty intervals",32,215);ctx.fillText("Large allocations",32,254);
      ctx.fillStyle="#8dd8bc";for(const y of [176,215,254]) ctx.fillText("Passed",505,y);
      return {src:canvas.toDataURL(),title:"Allocation checks",source:"Fixture window"};
    }};
  });
  await page.goto(workspace.url);
  const message=page.getByRole("textbox",{name:"Message",exact:true});
  const capture=async(note?:string, pixels=true)=>{
    await page.getByLabel("Attach",{exact:true}).click();
    await page.getByRole("button",{name:"Capture a window…"}).click();
    const dialog=page.getByRole("dialog",{name:"Appshot",exact:true});
    await expect(dialog.getByLabel("What should change?")).toHaveCount(0);
    if(note){await dialog.getByRole("button",{name:"Edit details"}).click();await dialog.getByLabel("What should change?").fill(note);}
    if(!pixels) await dialog.getByRole("checkbox",{name:"Include reviewed image"}).uncheck();
    await dialog.getByRole("button",{name:"Attach",exact:true}).click();
    await expect(dialog).toBeHidden();
  };
  await message.fill("Please review the allocation checks.");
  await capture("Only the note was selected.",false);
  await capture("Discard this earlier sample.");await capture("Verify zero-length intervals.");
  const chips=page.getByLabel("Files to send");
  await expect(chips.getByRole("listitem")).toHaveCount(2);
  const noteOnly=page.getByLabel("Reviewed attachments");
  await expect(noteOnly.getByRole("listitem")).toHaveCount(1);
  await noteOnly.getByRole("button",{name:"Remove attachment Allocation checks"}).click();
  await expect(page.getByLabel("Reviewed attachments")).toHaveCount(0);
  await chips.getByRole("button",{name:"Remove Allocation checks.png"}).first().click();
  await message.fill("Please review the allocation checks and the boundary case.");
  await page.reload();await expect(chips.getByRole("listitem")).toHaveCount(1);
  await expect(message).toHaveValue("Please review the allocation checks and the boundary case.");
  await chips.getByText("Details",{exact:true}).click();await expect(chips).toContainText("Verify zero-length intervals.");
  await expect(chips).not.toContainText("Discard this earlier sample.");
  await chips.getByText("Details",{exact:true}).click();
  await page.screenshot({path:info.outputPath("appshot-draft.png")});
  let holdMessage: (() => Promise<void>) | undefined;
  await page.route("**/api/chats/*/messages",async route=>{
    if (holdMessage) await holdMessage();
    await route.fulfill({response:await route.fetch({postData:{...route.request().postDataJSON(),provider:"unavailable-fixture"}})});
  });
  await page.getByRole("button",{name:"Send message"}).click();
  const sent=page.locator(".message.user").first();
  await expect(sent.getByRole("button",{name:"Preview Allocation checks",exact:true})).toBeVisible();
  await expect(sent.locator("img")).toHaveCount(1);
  await expect(sent.getByText(/\[Reviewed attachment\]|\[Chaathans image:/)).toHaveCount(0);
  const chat=(await hostState(page)).chats[0];
  const detail=await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json();
  expect(detail.messages[0].image_refs).toHaveLength(1);
  expect(detail.messages[0].content).toContain("Verify zero-length intervals.");
  expect(detail.messages[0].content).not.toMatch(/Chaathans draft file|Discard this earlier sample/);
  expect(chat.title).not.toMatch(/Reviewed attachment|Chaathans image/);
  await page.setViewportSize({width:390,height:844});
  await capture();
  await expect(message).toHaveValue("");
  const current=page.getByLabel("Reviewed attachments");await expect(current.getByRole("listitem")).toHaveCount(1);
  await expect(current.getByText("Details",{exact:true})).toHaveCount(0);
  await current.getByRole("button",{name:"Preview Allocation checks"}).click();
  const full=page.getByRole("dialog",{name:"Allocation checks",exact:true});
  await expect(full.getByRole("img")).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.keyboard.press("Escape");
  await current.getByRole("button",{name:"Remove attachment Allocation checks"}).click();
  await expect(current).toHaveCount(0);
  await page.reload();await expect(message).toHaveValue("");
  await expect(page.getByLabel("Reviewed attachments")).toHaveCount(0);
  await expect(sent.getByRole("button",{name:"Preview Allocation checks"})).toBeVisible();
  await page.setViewportSize({width:1100,height:760});
  await sent.getByRole("button",{name:"Preview Allocation checks"}).click();
  await expect.poll(()=>full.getByRole("img").evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBe(640);
  await page.screenshot({path:info.outputPath("appshot-preview.png")});
  await page.keyboard.press("Escape");
  await capture();
  await expect(current.getByRole("button",{name:"Preview Allocation checks"})).toBeVisible();
  let received = false;
  let allowPost!:()=>void;
  const waiting=new Promise<void>(resolve=>{allowPost=resolve;});
  holdMessage = () => { received = true; return waiting; };
  try {
    await page.getByRole("button",{name:"Send message"}).click();
    await expect.poll(() => received).toBe(true);
    await message.fill("Keep this as my next draft.");
  } finally { allowPost(); holdMessage = undefined; }
  await expect(page.locator(".message.user")).toHaveCount(2);
  await expect(current).toHaveCount(0);
  await expect(message).toHaveValue("Keep this as my next draft.");
  const second=page.locator(".message.user").nth(1);
  await expect(second.getByRole("button",{name:"Preview Allocation checks",exact:true})).toBeVisible();
  const delivered=await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json();
  const users=delivered.messages.filter((item:{role:string})=>item.role==="user");
  expect(users[1].image_refs).toHaveLength(1);
  const [scope, digest] = users[1].image_refs[0];
  expect(scope).toBe("chat-" + chat.id);
  const image = await page.request.get(origin(page) + "/api/chats/" + chat.id + "/attachments/" + digest);
  expect(image.ok()).toBe(true);
  const bytes = await image.body();
  expect(bytes.subarray(0,8).toString("hex")).toBe("89504e470d0a1a0a");
  expect([bytes.readUInt32BE(16), bytes.readUInt32BE(20)]).toEqual([640,300]);
  expect(createHash("sha256").update(bytes).digest("hex")).toBe(digest);
  expect(users[1].content).not.toContain("Keep this as my next draft.");
  expect(users[1].content).not.toContain("Captured text:");
  await page.getByRole("button",{name:/^New chat/}).first().click();
  await capture();
  await expect(message).toHaveValue("");
  await page.getByRole("button",{name:"Send message"}).click();
  await expect(page.locator(".message.user").getByRole("button",{name:"Preview Allocation checks",exact:true})).toBeVisible();
  const created=(await hostState(page)).chats.find((item:{id:string})=>item.id!==chat.id);
  expect(created.title).toBe("Allocation checks");
  const plain=await (await page.request.get(origin(page)+"/api/chats/"+created.id)).json();
  expect(plain.messages[0].image_refs).toHaveLength(1);
  expect(plain.messages[0].content).not.toMatch(/Captured text:|Chaathans draft file/);
});

test("a new-project link keeps its draft, attachments and submitted chat scoped during a stale project list", async ({page,workspace}) => {
  // Another client creates a project before this window's next workspace refresh.
  await overlay(page, state => { state.projects = []; });
  await page.goto(workspace.url);
  const message = page.getByRole("textbox", {name:"Message", exact:true});
  await message.fill("Private one-off draft");
  const folder = join(workspace.dir,"Linked project");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder});
  await page.goto(origin(page) + "/#/new?project=" + project.id);
  await page.reload();
  await expect(message).toBeEditable();
  await expect(message).toHaveValue("");
  await message.fill("Read the linked project notes");
  await page.getByLabel("Choose files to attach").setInputFiles({
    name:"project-notes.txt",mimeType:"text/plain",buffer:Buffer.from("Linked project only"),
  });
  await expect(page.getByLabel("Files to send")).toContainText("project-notes.txt");
  await page.route("**/api/chats/*/messages", async route => {
    const response = await route.fetch({postData:{...route.request().postDataJSON(),provider:"unavailable-fixture"}});
    await route.fulfill({response});
  });
  await page.getByRole("button",{name:"Send message",exact:true}).click();
  await expect(page).toHaveURL(/#\/chat\?id=/);
  const id = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id");
  const detail = await (await page.request.get(origin(page)+"/api/chats/"+id)).json();
  expect(detail.project_id).toBe(project.id);
  expect(detail.messages[0].attachments[0].name).toBe("project-notes.txt");
  await page.goto(origin(page)+"/#/new");
  await page.reload();
  await expect(message).toHaveValue("Private one-off draft");
  await expect(page.getByLabel("Files to send")).toHaveCount(0);
});

for (const outcome of ["sent","failed"]) test("two delayed file uploads stay in the sending project when the user opens another chat: "+outcome, async ({page,workspace})=>{
  await page.goto(workspace.url);
  const sourcePath=join(workspace.dir,"Allocator"), otherPath=join(workspace.dir,"Reader");
  await Promise.all([mkdir(sourcePath),mkdir(otherPath)]);
  const source=await post(page,"/api/projects",{path:sourcePath});
  const other=await post(page,"/api/projects",{path:otherPath});
  const destination=await post(page,"/api/chats",{project_id:other.id,title:"Reading notes"});
  const message=page.getByRole("textbox",{name:"Message",exact:true});
  await page.goto(origin(page)+"/#/chat?id="+destination.id);
  await message.fill("Private reading notes");
  await page.goto(origin(page)+"/#/new?project="+source.id);
  await message.fill("Read both allocator traces.");
  await page.getByLabel("Choose files to attach").setInputFiles([
    {name:"trace-one.txt",mimeType:"text/plain",buffer:Buffer.from("first sample")},
    {name:"trace-two.txt",mimeType:"text/plain",buffer:Buffer.from("second sample")},
  ]);
  await expect(page.getByLabel("Files to send").getByRole("listitem")).toHaveCount(2);
  const release: (()=>void)[]=[];
  const uploadedTo:string[]=[];
  await page.route("**/api/chats/*/files?*", async route=>{
    uploadedTo.push(new URL(route.request().url()).pathname.split("/")[3]);
    await new Promise<void>(resolve=>release.push(resolve));
    await route.continue();
  });
  await page.route("**/api/chats/*/messages",async route=>{
    if (outcome==="failed") {await route.fulfill({status:503,json:{detail:"An upload test interrupted delivery."}});return;}
    await route.fulfill({response:await route.fetch({postData:{...route.request().postDataJSON(),provider:"unavailable-fixture"}})});
  });
  await page.getByRole("button",{name:"Send message"}).click();
  await expect.poll(()=>release.length).toBe(1);
  await page.evaluate(id=>{location.hash="/chat?id="+id;},destination.id);
  await expect(message).toHaveValue("Private reading notes");
  release[0]();await expect.poll(()=>release.length).toBe(2);
  await message.fill("Keep this draft in Reader.");
  release[1]();
  if (outcome==="failed") await expect(page.getByText("An upload test interrupted delivery.",{exact:true})).toBeVisible();
  else await expect.poll(async()=>(await (await page.request.get(origin(page)+"/api/chats/"+uploadedTo[0])).json()).messages.length).toBeGreaterThan(0);
  const stored=await (await page.request.get(origin(page)+"/api/chats/"+uploadedTo[0])).json();
  expect(uploadedTo[0]).toBe(uploadedTo[1]);
  expect(stored.project_id).toBe(source.id);
  if (outcome==="failed") expect(stored.messages).toEqual([]);
  else expect(stored.messages.find((entry:{role:string})=>entry.role==="user").attachments.map((file:{name:string})=>file.name)).toEqual(["trace-one.txt","trace-two.txt"]);
  await expect(page).toHaveURL(new RegExp(destination.id+"$"));
  await expect(message).toHaveValue("Keep this draft in Reader.");
  await page.reload();await expect(message).toHaveValue("Keep this draft in Reader.");
  const untouched=await (await page.request.get(origin(page)+"/api/chats/"+destination.id)).json();
  expect(untouched.messages).toEqual([]);
  if(outcome==="failed"){
    await page.goto(origin(page)+"/#/chat?id="+stored.id);
    await expect(message).toHaveValue("Read both allocator traces.");
    await expect(page.getByLabel("Files to send").getByRole("listitem")).toHaveCount(2);
  }
});

test("image previews survive a draft reload and open the delivered attachment from chat history", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const bytes = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 240;
    canvas.height = 150;
    canvas.getContext("2d")!.fillRect(20, 20, 90, 50);
    return canvas.toDataURL("image/png").split(",")[1];
  });
  await page.getByLabel("Attach",{exact:true}).click();
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button",{name:"Attach files…",exact:true}).click();
  await (await chooser).setFiles({
    name:"Test window.png", mimeType:"image/png", buffer:Buffer.from(bytes,"base64"),
  });
  const preview = page.getByRole("button",{name:"Preview Test window.png",exact:true});
  await expect(preview).toBeVisible();
  await page.reload();
  await preview.click();
  const dialog = page.getByRole("dialog",{name:"Test window.png",exact:true});
  await expect.poll(()=>dialog.getByRole("img").evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBe(240);
  await page.keyboard.press("Escape");
  await expect(preview).toBeFocused();
  await page.route("**/api/chats/*/messages",async route=>{
    const body = route.request().postDataJSON();
    await route.fulfill({response:await route.fetch({postData:{...body,provider:"unavailable-fixture"}})});
  });
  await page.getByRole("button",{name:"Send message"}).click();
  const sent = page.getByRole("list",{name:"Attached files"});
  await expect(sent.getByRole("link")).toHaveAttribute("download","Test window.png");
  await page.reload();
  await sent.getByRole("button",{name:"Preview Test window.png"}).click();
  await expect.poll(()=>dialog.getByRole("img").evaluate(el=>(el as HTMLImageElement).naturalHeight)).toBe(150);
  await expect(dialog.getByRole("img")).toHaveAttribute("src",/\/api\/chats\/[^/]+\/files\/[^/]+$/);
  await page.keyboard.press("Escape");
  const chatUrl = page.url();
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser"}).click();
  const setting = page.getByRole("switch",{name:"Show image previews in chat"});
  await expect(setting).toBeChecked();
  await setting.click();
  await expect(setting).not.toBeChecked();
  await expect.poll(async ()=>(await (await page.request.get(origin(page)+"/api/state")).json()).preferences.chat_image_previews).toBe(false);
  await page.goto(chatUrl);
  await expect(preview).toBeVisible();
  await expect(preview.locator("img")).toHaveCount(0);
  await preview.click();
  await expect.poll(()=>dialog.getByRole("img").evaluate(el=>(el as HTMLImageElement).naturalWidth)).toBe(240);
});

test("composer shows the configured model and clears it when the writer changes", async ({page,workspace})=>{
  await page.goto(workspace.url);
  await overlay(page,state=>{Object.assign(state.preferences,{provider:"codex",model:"workspace-model"});});
  await page.reload();
  const trigger=page.getByRole("button",{name:/^Coding agent:/});
  await expect(trigger).toHaveAccessibleDescription("workspace-model");
  await trigger.click();
  const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
  await dialog.getByRole("button",{name:"Claude",exact:true}).click();
  await dialog.getByRole("button",{name:"Use selection"}).click();
  await expect(trigger).not.toContainText("workspace-model");
  await expect(trigger).toHaveAccessibleName("Coding agent: Claude");
});

test("the picker describes the defaults that remain after clearing chat overrides", async ({page,workspace})=>{
  await overlay(page,state=>Object.assign(state.preferences,{provider:"claude",model:"fixture-opus",effort:"medium"}));
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Override",provider:"claude",model:"fixture-sonnet",effort:"high"});
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const trigger=page.getByRole("button",{name:"Coding agent: Claude"});
  await expect(trigger).toContainText("Fixture Sonnet");
  await trigger.click();
  const picker=page.getByRole("dialog",{name:"Choose agent and model"});
  const configured=picker.getByRole("button",{name:"Use configured model"});
  await expect(configured).toHaveAccessibleDescription("Fixture Opus");
  await configured.click();
  const effort=picker.getByRole("radio",{name:"Default"});
  await expect(effort).toHaveAccessibleDescription("Medium");
  await effort.check();
  await picker.getByRole("button",{name:"Use selection"}).click();
  await expect(trigger).toHaveAccessibleDescription("Fixture Opus · Medium");
  const saved=await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json();
  expect(saved.model).toBeFalsy();
  expect(saved.effort).toBeFalsy();

  const override=await post(page,"/api/chats",{title:"Effort override",provider:"claude",model:"fixture-opus",effort:"high"});
  await page.goto(origin(page)+"/#/chat?id="+override.id);
  await expect(trigger).toHaveAccessibleDescription("Fixture Opus · High");
  await trigger.click();
  await expect(picker.getByRole("radio",{name:"High"})).toBeChecked();
  await expect(effort).toHaveAccessibleDescription("Medium");
});

test("switching back to the workspace provider shows its inherited chat defaults", async ({page,workspace})=>{
  await overlay(page,state=>Object.assign(state.preferences,{provider:"claude",model:"fixture-opus",effort:"medium"}));
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Changed agent",provider:"codex",model:"fixture-gpt"});
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const trigger=page.getByRole("button",{name:/^Coding agent:/});
  await expect(trigger).toContainText("Fixture GPT");
  await trigger.click();
  const picker=page.getByRole("dialog",{name:"Choose agent and model"});
  await picker.getByRole("button",{name:"Claude",exact:true}).click();
  const configured=picker.getByRole("button",{name:"Use configured model"});
  await expect(configured).toHaveAccessibleDescription("Fixture Opus");
  await configured.click();
  const effort=picker.getByRole("radio",{name:"Default"});
  await expect(effort).toHaveAccessibleDescription("Medium");
  await effort.check();
  await picker.getByRole("button",{name:"Use selection"}).click();
  await expect(trigger).toHaveAccessibleDescription("Fixture Opus · Medium");
});

test("a project draft shows its inherited model and project reasoning effort", async ({page,workspace})=>{
  await overlay(page,state=>{
    Object.assign(state.preferences,{provider:"claude",model:"fixture-opus",effort:"high"});
    for(const project of state.projects) project.effort="medium";
  });
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"SDK");
  await mkdir(folder);
  const project=await post(page,"/api/projects",{path:folder});
  await page.goto(origin(page)+"/#/new?project="+project.id);
  await page.reload();
  const trigger=page.getByRole("button",{name:"Coding agent: Claude"});
  await expect(trigger).toContainText(/fixture[ -]opus/i);
  await expect(trigger).toContainText(/medium/i);
  await expect(trigger).not.toContainText(/high/i);
});

test("a verified agent alias preserves a pinned model when changing effort", async ({page,workspace})=>{
  const pinned="claude-sonnet-5.5";
  await overlay(page,()=>{});
  await page.route("**/api/providers/claude/options*",route=>{
    const requested=new URL(route.request().url()).searchParams.get("model");
    return route.fulfill({json:{
      source:"live", ...(requested===pinned ? {resolvedModel:"sonnet"} : {}),
      options:[{id:"model",category:"model",currentValue:"sonnet",options:[{value:"sonnet",name:"Sonnet 5.5"}]},
        {id:"effort",category:"thought_level",options:[{value:"medium",name:"Medium"},{value:"high",name:"High"}]}],
    }});
  });
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Pinned Sonnet",provider:"claude",model:pinned,effort:"high"});
  const chatUrl=origin(page)+"/#/chat?id="+chat.id;
  await page.goto(chatUrl);
  const trigger=page.getByRole("button",{name:"Coding agent: Claude"});
  await expect(trigger).toContainText("Sonnet 5.5");
  await expect(trigger).toContainText("High");
  await trigger.click();
  const picker=page.getByRole("dialog",{name:"Choose agent and model"});
  await expect(picker.getByRole("button",{name:"Sonnet 5.5 (pinned)",exact:true})).toHaveAttribute("aria-pressed","true");
  await picker.getByRole("radio",{name:"Medium",exact:true}).check();
  await picker.getByRole("button",{name:"Use selection"}).click();
  await expect.poll(async()=>(await (await page.request.get(origin(page)+"/api/chats/"+chat.id)).json()))
    .toMatchObject({provider:"claude",model:pinned,effort:"medium"});
  expect((await page.request.patch(origin(page)+"/api/chats/"+chat.id,{data:{model:"claude-sonnet-5.4"}})).ok()).toBeTruthy();
  await page.reload();
  await trigger.click();
  await expect(picker.getByText("This model is unavailable. Choose another model.")).toBeVisible();
  await expect(picker.getByRole("button",{name:"Use selection"})).toBeDisabled();
});

test("a stale saved effort is hidden once the selected model reports fixed reasoning", async ({page,workspace})=>{
  await overlay(page,state=>Object.assign(state.preferences,{provider:"claude",model:"fixture-sonnet",effort:"high"}));
  await page.goto(workspace.url);
  const trigger=page.getByRole("button",{name:"Coding agent: Claude"});
  await expect(trigger).toContainText("Fixture Sonnet");
  await expect(trigger).not.toContainText(/high/i);
  await expect(trigger).toHaveAttribute("title",/default reasoning effort/);
  await trigger.click();
  await expect(page.getByRole("dialog").getByRole("group",{name:"Reasoning effort"}).getByRole("radio")).toHaveCount(0);
});

test("choosing a model from the first signed-in agent binds workspace and project overrides to that connector", async ({page,workspace})=>{
  await overlay(page,()=>{});
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await section(page,"Agents").click();
  await expect(page.getByLabel("Default agent")).toHaveValue("");
  const model=page.getByRole("combobox",{name:"Preferred model"});
  await model.selectOption("fixture-gpt");
  await expect(page.getByLabel("Default agent")).toHaveValue("codex");
  await expect.poll(async()=>(await hostState(page)).preferences).toMatchObject({provider:"codex",model:"fixture-gpt"});

  const folder=join(workspace.dir,"Connector inheritance");
  await mkdir(folder);
  const project=await post(page,"/api/projects",{path:folder});
  await page.goto(origin(page)+"/#/project?project="+project.id);
  await page.locator("summary",{hasText:"Agents"}).click();
  await expect(page.getByLabel("Project agent")).toHaveValue("");
  await page.getByLabel("Project model",{exact:true}).selectOption("fixture-gpt");
  await expect(page.getByLabel("Project agent")).toHaveValue("codex");
  await expect.poll(async()=>(await hostState(page)).projects.find((p:Json)=>p.id===project.id)).toMatchObject({provider:"codex",model:"fixture-gpt"});
});

test("the composer offers queue next until steering is ready", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Starting", provider:"codex"});
  const active: Json = run({id:"starting", chat_id:chat.id, status:"running", provider:"codex"});
  await overlay(page, state => state.runs.unshift(active));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const message = page.getByRole("textbox", {name:"Message", exact:true});
  await message.fill("Next steps");
  await expect(page.getByRole("button", {name:"Queue follow-up"})).toBeEnabled();
  await expect(page.getByLabel("Follow-up action")).toHaveCount(0);
  await page.route("**/api/chats/*/messages", route => route.fulfill({json:{}}));
  const sent = messagePosted(page);
  await message.press("Enter");
  expect((await sent).postDataJSON()).toMatchObject({mode:"queue", content:"Next steps"});
  await expect(message).toHaveValue("");
  active.steering = true;
  await expect(page.getByLabel("Follow-up action")).toHaveValue("steer");
});

test("a rejected steer explains queue next even after an in-flight edit", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Live", provider:"codex"});
  const active = run({id:"live", chat_id:chat.id, status:"running", provider:"codex", steering:true});
  await overlay(page, state => state.runs.unshift(active));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const message = page.getByRole("textbox", {name:"Message", exact:true});
  const action = page.getByLabel("Follow-up action");
  await expect(action).toHaveValue("steer");
  let attempts = 0;
  await page.route("**/api/chats/*/messages", async route => {
    attempts++;
    await message.fill("Edited while waiting");
    await route.fulfill({status:409, json:{code:"steering_unavailable", detail:"Steering unavailable"}});
  });
  await message.fill("Original instruction");
  await message.press("Enter");
  await expect(action).toHaveValue("queue");
  await expect(page.getByText(/Your draft is unsent/)).toBeVisible();
  await expect(message).toHaveValue("Edited while waiting");
  active.status = "completed";
  await expect(action).toHaveCount(0);
  await expect(page.getByText(/Your draft is unsent/)).toBeVisible();
  await expect(page.getByText(/Send again to queue it/)).toHaveCount(0);
  await expect(message).toHaveValue("Edited while waiting");
  expect(attempts).toBe(1);
});

test("a rejected steer keeps the draft and offers queue next without resending", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Live", provider:"codex"});
  const active = run({id:"live", chat_id:chat.id, status:"running", provider:"codex", steering:true});
  await overlay(page, state => state.runs.unshift(active));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const requests: Json[] = [];
  await page.route("**/api/chats/*/messages", route => {
    const body = route.request().postDataJSON();
    requests.push(body);
    if (body.mode === "queue") return route.fulfill({json:{}});
    return route.fulfill({status:409, json:requests.length === 1
      ? {detail:"Other conflict"}
      : {code:"steering_unavailable", detail:"This run cannot accept a correction right now. Queue the message to send it next."}});
  });
  const message = page.getByRole("textbox", {name:"Message", exact:true});
  const action = page.getByLabel("Follow-up action");
  await expect(action).toHaveValue("steer");
  await message.fill("Create a PR for it");
  await message.press("Enter");
  await expect(page.getByRole("alert")).toHaveText("Other conflict");
  await expect(action).toHaveValue("steer");
  await message.press("Enter");
  await expect(action).toHaveValue("queue");
  await expect(page.getByText(/Your draft is unsent/)).toBeVisible();
  await expect(message).toHaveValue("Create a PR for it");
  expect(requests.map(r => r.mode)).toEqual(["steer", "steer"]);
  await message.press("Enter");
  await expect(message).toHaveValue("");
  await expect(page.getByText(/Your draft is unsent/)).toHaveCount(0);
  expect(requests).toEqual([requests[0], requests[0], {...requests[0], mode:"queue"}]);
  await message.fill("One more follow-up");
  await expect(action).toHaveValue("queue");
  await message.press("Enter");
  await expect(message).toHaveValue("");
  expect(requests.map(r => r.mode)).toEqual(["steer", "steer", "queue", "queue"]);
});

test("an agent falling back to its own effort can still receive steering",async({page,workspace})=>{
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Fixed reasoning",provider:"claude",model:"fixture-sonnet",effort:"high"});
  const current=run({id:"fixed-reasoning",chat_id:chat.id,status:"running",steering:true,
    provider:"claude",model:"fixture-sonnet",effort:null,requested_effort:"high"});
  await overlay(page,state=>state.runs.unshift(current));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await expect(page.getByLabel("Follow-up action")).toHaveValue("steer");
  await expect(page.locator(".compose-agent-trigger")).not.toContainText(/high/i);
});

test("shared model IDs keep their connector in drafts, saved chats and sent turns", async ({page,workspace})=>{
  const shared = "claude-sonnet-shared";
  await overlay(page,state=>{
    Object.assign(state.preferences,{provider:"claude",model:shared,effort:"high"});
    state.providers.push({id:"copilot",name:"GitHub Copilot",available:true});
  });
  await page.route("**/api/providers/*/options*", r=>r.fulfill({json:{source:"live",options:[
    {id:"model",category:"model",currentValue:shared,options:[{value:shared,name:"Sonnet"}]},
    {id:"effort",category:"thought_level",options:[{value:"high",name:"High"}]},
  ]}}));
  await page.goto(workspace.url);
  const trigger=page.locator(".compose-agent-trigger");
  const input=page.getByRole("textbox",{name:"Message",exact:true});
  const sent:Json[]=[];
  await page.route("**/api/chats/*/messages",r=>{
    sent.push(r.request().postDataJSON());
    return r.fulfill({json:{run:null}});
  });
  async function submit(text:string){
    await input.fill(text);
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    await expect.poll(()=>sent.at(-1)?.content).toBe(text);
  }
  await expect(trigger.locator(".agent-mark-claude")).toBeVisible();
  await submit("Use my workspace writer");
  expect(sent.at(-1)).toMatchObject({provider:"claude",model:shared,effort:"high"});

  const folder=join(workspace.dir,"Routing");
  await mkdir(folder);
  const project=await post(page,"/api/projects",{path:folder});
  const base=origin(page);
  expect((await page.request.patch(base+"/api/projects/"+project.id,{data:{provider:"copilot",model:shared}})).ok()).toBeTruthy();
  await page.goto(base+"/#/new?project="+project.id);
  await expect(trigger.locator(".agent-mark-copilot")).toBeVisible();
  await expect(trigger).not.toContainText(/high/i);
  await input.fill("Remember my draft writer");
  await trigger.click();
  const picker=page.getByRole("dialog",{name:"Choose agent and model"});
  await picker.getByRole("button",{name:"Claude",exact:true}).click();
  await picker.getByRole("button",{name:"Sonnet",exact:true}).click();
  await picker.getByRole("radio",{name:"High",exact:true}).check();
  await picker.getByRole("button",{name:"Use selection"}).click();
  await page.reload();
  await expect(input).toHaveValue("Remember my draft writer");
  await expect(trigger.locator(".agent-mark-claude")).toBeVisible();
  await submit("Send this through Claude");
  expect(sent.at(-1)).toMatchObject({provider:"claude",model:shared,effort:"high"});
  await expect(page).toHaveURL(/#\/chat\?/);
  const current=(await hostState(page)).chats.find((c:Json)=>c.project_id===project.id);
  expect(current).toMatchObject({provider:"claude",model:shared,effort:"high"});
  // A different window saves an override, leaving a stale renderer draft behind.
  await page.evaluate(id=>localStorage.setItem("chaathans.draft-model."+id,JSON.stringify({copilot:{model:"old",effort:"high"}})),current.id);
  expect((await page.request.patch(base+"/api/chats/"+current.id,{data:{provider:"copilot",model:shared,effort:null}})).ok()).toBeTruthy();
  await page.reload();
  await expect(trigger.locator(".agent-mark-copilot")).toBeVisible();
  await expect(trigger).toContainText("Sonnet");
  await submit("Use the saved chat writer");
  expect(sent.at(-1)).toMatchObject({provider:"copilot",model:shared});
  expect(sent.at(-1)).not.toHaveProperty("effort");
  await page.goto(base+"/#/new?project="+project.id);
  await expect(trigger.locator(".agent-mark-copilot")).toBeVisible();
});

test("the narrow composer attaches a file to both native steering and the next queued turn", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"File context"});
  const active=run({id:"current-file-turn",chat_id:chat.id,status:"running",steering:true,provider:"codex",
    model:"fixture-gpt",effort:"requested", options:[{id:"thought", category:"thought_level",currentValue:"deep",
      options:[{value:"deep",name:"Careful"}]}]});
  await overlay(page,state=>{state.runs.unshift(active);});
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  await page.setViewportSize({width:360,height:740});
  await expect(page.getByLabel("Follow-up action")).toHaveValue("steer");
  await expect(page.getByRole("button",{name:/^Coding agent:/})).toContainText("Careful");
  const requests:Json[]=[];
  await page.route("**/api/chats/*/messages",async r=>{requests.push(r.request().postDataJSON());await r.fulfill({json:{run:active}});});
  for(const [mode,action] of [["steer","Steer run"],["queue","Queue follow-up"]]){
    if(mode==="queue"){
      const picker=page.getByRole("button",{name:/^Coding agent:/});
      await picker.click();
      const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
      await dialog.getByRole("button",{name:"Claude",exact:true}).click();
      await dialog.getByLabel("Find model").fill("Opus");
      await dialog.getByRole("button",{name:"Fixture Opus"}).click();
      await dialog.getByRole("group",{name:"Reasoning effort"}).getByRole("radio",{name:/high/i}).check();
      await dialog.getByRole("button",{name:"Use selection"}).click();
      await expect(picker).toContainText(/high/i);
      await expect(picker).not.toContainText("Careful");
      await expect(page.getByRole("button",{name:"Steer run",exact:true})).toHaveCount(0);
    }
    await page.getByLabel("Attach",{exact:true}).click();
    const chooser = page.waitForEvent("filechooser");
    await page.getByRole("button",{name:"Attach files…",exact:true}).click();
    await (await chooser).setFiles({name:mode+".txt",buffer:Buffer.from(mode),mimeType:"text/plain"});
    await expect(page.getByRole("button",{name:action,exact:true})).toBeEnabled();
    await page.getByRole("button",{name:action,exact:true}).click();
    await expect(page.getByRole("list",{name:"Files to send"})).toHaveCount(0);
  }
  expect(requests.map(r=>[r.mode,r.content,r.attachment_ids.length])).toEqual([["steer","",1],["queue","",1]]);
  expect(requests[1]).toMatchObject({provider:"claude",model:"fixture-opus",effort:"high"});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});

for (const width of [1180, 320]) {
  test(`suggestions open an editable draft and preserve edits, clearance and scope at ${width}px`, async ({page,workspace}) => {
    await page.setViewportSize({width,height:780});
    await page.goto(workspace.url);
    const folder = join(workspace.dir,"Suggestion project");
    await mkdir(folder);
    const project = await post(page,"/api/projects",{path:folder});
    const source = await post(page,"/api/chats",{title:"Regression coverage",project_id:project.id});
    const newChat = await post(page,"/api/chats",{title:"Test a retry limit",project_id:project.id});
    const prompt = "Compare the retry limit against its transport tests.";
    const otherSource = await post(page,"/api/chats",{title:"Standalone historical source"});
    const sources = [{kind:"chat",id:source.id,title:source.title},{kind:"chat",id:otherSource.id,title:otherSource.title}];
    const shared = {kind:"research",project_id:project.id,chat_id:null,sources,status:"pending",created_at:stamp,reason:"The last coverage check found a missing assertion."};
    let started=false, dismissed=false, sends=0, feedback="";
    await overlay(page,state => {
      state.suggestions = [
        ...(!started ? [{...shared,id:"idea",title:newChat.title,prompt}] : []),
        ...(!dismissed ? [{...shared,id:"later",title:"Check next release",prompt:"Check next release."}] : []),
      ];
    });
    await page.route("**/api/suggestions/idea/start",route => {
      started=true; return route.fulfill({json:{chat:newChat,prompt}});
    });
    await page.route("**/api/suggestions/later/dismiss",route => {
      feedback = route.request().postDataJSON().feedback || "";
      dismissed=true; return route.fulfill({json:{}});
    });
    await page.route("**/api/chats/"+newChat.id,route => route.fulfill({json:{...newChat, initial_draft:prompt,
      suggestion_id:"idea",suggestion_sources:sources,runs:[],messages:[]}}));
    await page.route("**/api/chats/*/messages",route => { sends++; return route.abort(); });
    await page.goto(origin(page)+"/#/project?project="+project.id);
    await page.getByRole("button",{name:"Suggestions for this project"}).click();
    const list=page.locator(".suggestion-list");
    await expect(list.getByRole("heading")).toHaveCount(2);
    await list.getByRole("link",{name:"Chat · "+source.title}).first().click();
    if (width === 320) await page.getByRole("button",{name:"More toolbar actions"}).click();
    await page.getByRole("button",{name:"Suggestions for this chat"}).click();
    await expect(list.getByRole("heading")).toHaveCount(2);
    await list.locator("details").first().locator("summary").press("Enter");
    await expect(list.getByText(prompt,{exact:true})).toBeVisible();
    await list.getByRole("button",{name:"Open draft"}).first().press("Enter");
    const message=page.getByRole("textbox",{name:"Message",exact:true});
    await expect(message).toHaveValue(prompt);
    await expect(page.getByRole("link",{name:"Chat · "+source.title})).toBeVisible();
    const remove = page.getByRole("button",{name:"Remove related chat "+source.title});
    await expect(remove).toBeVisible();
    await expect(page.getByRole("button",{name:"Remove related chat "+otherSource.title})).toHaveCount(0);
    await remove.click();
    await message.fill("Keep my shorter prompt.");
    await page.reload();
    await expect(message).toHaveValue("Keep my shorter prompt.");
    await expect(remove).toHaveCount(0);
    await message.fill("");
    await page.reload();
    await expect(page.getByText("Review the suggested draft below before sending.")).toBeVisible();
    await expect(message).toHaveValue("");
    expect(sends).toBe(0);
    await page.goto(origin(page)+"/#/suggestions");
    await list.getByRole("button",{name:"Dismiss"}).press("Enter");
    await expect(page.getByRole("heading",{name:"No suggestions here"})).toBeVisible();
    await expect(page.getByRole("heading",{name:"Suggestions",exact:true})).toBeFocused();
    await page.getByRole("button",{name:"Give feedback"}).click();
    await page.getByLabel("What should Chaathans take into account next time?").fill("Our CI already runs this check.");
    await page.getByRole("button",{name:"Save feedback"}).click();
    await expect(page.getByRole("status").filter({hasText:"Feedback saved for future suggestions."})).toBeVisible();
    expect(feedback).toBe("Our CI already runs this check.");
    expect(await fits(page)).toBe(true);
  });
}

test("an open Suggestions page picks up a background idea and focuses its cited watch", async ({page,workspace}) => {
  let discovered = false;
  await overlay(page,state => {
    state.watches = [{id:"g",name:"Guide updates",kind:"local_file",path:"guide.md",enabled:false,interval_seconds:900}];
    state.suggestions = discovered ? [{
      id:"g-review",kind:"task",title:"Review guide edits",reason:"The guide watch recorded an edit.",prompt:"Review the guide change.",
      project_id:null,chat_id:null,sources:[{kind:"watch",id:"g",title:"Guide updates"}],status:"pending",created_at:stamp,
    }] : [];
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Suggestions",exact:true}).click();
  await expect(page.getByRole("heading",{name:"No suggestions here"})).toBeVisible();
  discovered = true;
  const row = page.getByRole("button",{name:/^Suggestions\s*1$/});
  await expect(row).toBeVisible({timeout:9500});
  await page.getByRole("link",{name:"Watch · Guide updates"}).press("Enter");
  await expect(page.getByRole("heading",{name:"Guide updates"})).toBeFocused();
});

test("approval filenames stay literal in their description and ambiguous short names stay separate", async ({page,workspace}) => {
  await page.goto(workspace.url);
  await page.getByLabel("Message",{exact:true}).waitFor();
  const chat=await post(page,"/api/chats",{title:"Check local drafts"});
  const paths=["sample[2]+$.json","line\nbreak.md","a","log"];
  const descriptions=[...paths.slice(0,2).map(path=>"Create "+path+" in the example project."),"Read a file and report.","Open dialog or catalog metadata."];
  await overlay(page,state=>paths.forEach((path,i)=>state.approvals.push({
    id:"literal-"+i,title:"Review file "+i,path,description:descriptions[i],content:"",status:"pending",
    chat_id:chat.id,project_id:null,run_id:"local-"+i,
  })));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  for (const [i,path] of paths.entries()) {
    const card=page.getByRole("region",{name:"Review file "+i});
    await expect(card.locator("code")).toHaveCount(1);
    expect(await card.locator("code").textContent()).toBe(path);
    await expect(card.locator(".approval-review-description code")).toHaveCount(i<2?1:0);
  }
});

test("approval controls follow the workspace appearance in chat, Needs you, and review details", async ({page,workspace}, info) => {
  await page.emulateMedia({colorScheme:"dark"});
  await page.goto(workspace.url);
  await page.getByLabel("Message",{exact:true}).waitFor();
  const chat = await post(page, "/api/chats", {title:"Workspace appearance"});
  const title = "Use Blue Accent";
  await overlay(page, state => state.approvals.push({
    id:"blue-accent", title, status:"pending", description:"Apply this workspace palette.",
    content:"Blue accent · #3B82F6", chat_id:chat.id, project_id:null,
  }));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const card = page.getByRole("region",{name:title,exact:true});
  const approve = page.getByRole("button",{name:"Approve local action"});
  async function checkColors(dark: boolean) {
    await expect(approve).toBeVisible();
    const {fill, labelContrast, edgeContrast} = await approve.evaluate(button => {
      // Canvas resolves light-dark(), color-mix(), and custom palette colors to sRGB.
      const context = document.createElement("canvas").getContext("2d")!;
      function luminance(color: string) {
        context.fillStyle = color;
        context.fillRect(0,0,1,1);
        const pixel = context.getImageData(0,0,1,1).data;
        return [0.2126,0.7152,0.0722].reduce((sum,weight,i) => {
          const value = pixel[i] / 255;
          return sum + weight * (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
        },0);
      }
      const style = getComputedStyle(button);
      const fill = luminance(style.backgroundColor);
      const contrastWithFill = (color: string) => {
        const value = luminance(color);
        return (Math.max(fill,value) + 0.05) / (Math.min(fill,value) + 0.05);
      };
      return {fill, labelContrast:contrastWithFill(style.color), edgeContrast:contrastWithFill(style.borderTopColor)};
    });
    expect(labelContrast).toBeGreaterThanOrEqual(4.5);
    if (dark) {
      expect(fill).toBeLessThan(0.18);
      expect(edgeContrast).toBeGreaterThanOrEqual(3);
    }
  }
  for (const mode of ["dark","light"] as const) {
    await page.emulateMedia({colorScheme:mode});
    await expect(page.locator("html")).toHaveAttribute("data-theme",mode);
    await checkColors(mode === "dark");
    await card.screenshot({path:info.outputPath("approval-chat-" + mode + ".png")});
  }

  const response = await page.request.patch(origin(page) + "/api/preferences", {data:{
    theme:"custom", custom_theme:{name:"Deep blue", mode:"dark", background:"#101827", accent:"#3B82F6"},
  }});
  expect(response.ok()).toBeTruthy();
  await page.goto(origin(page) + "/#/approvals?id=approval-blue-accent");
  await page.reload();
  await expect(page.locator("html")).toHaveCSS("--bg","#101827");
  const inbox = page.getByRole("listitem").filter({has:card});
  await checkColors(true);
  await inbox.screenshot({path:info.outputPath("approval-inbox-custom.png")});
  await card.getByRole("button",{name:"Review details"}).click();
  const inspector = page.getByRole("complementary",{name:"Inspector"});
  await expect(inspector.getByRole("button",{name:"Approve local action"})).toBeVisible();
  await checkColors(true);
  await inspector.screenshot({path:info.outputPath("approval-inspector-custom.png")});
});

test("the desktop diff keeps one visible decision group when the transcript reflows", async ({page,workspace},info) => {
  await page.setViewportSize({width:1280,height:800});
  await page.goto(workspace.url);
  await page.getByLabel("Message",{exact:true}).waitFor();
  const chat=await post(page,"/api/chats",{title:"Inspect the release notes"});
  let status="pending";
  const patch="--- a/notes.md\n+++ b/notes.md\n@@ -1 +1,121 @@\n Keep this heading.\n"+
    Array.from({length:120},(_,i)=>"+Document release observation "+(i+1)).join("\n")+"\n";
  await overlay(page,state=>state.approvals.push({id:"long-review",status,title:"Update notes.md",path:"notes.md",description:"Append the reviewed observations.",
    chat_id:chat.id,project_id:null,run_id:"unlinked-run",content:"fixture text",diff:patch}));
  await page.route("**/api/chats/"+chat.id,async route=>{
    const response=await route.fetch({headers:{...route.request().headers(),"if-none-match":""}});
    const detail=await response.json();
    detail.messages=[{id:"long-response",role:"assistant",created_at:stamp,
      content:Array.from({length:28},(_,i)=>"Observation "+(i+1)+". The release notes include a change in default behavior. Compare that change with the recorded result before applying the draft.").join("\n\n")}];
    await route.fulfill({response,headers:{...response.headers(),etag:""},json:detail});
  });
  const decisions:string[]=[];
  await page.route("**/api/approvals/long-review/*",async route=>{
    decisions.push(new URL(route.request().url()).pathname.split("/").at(-1)!);
    status="rejected";await route.fulfill({json:{status}});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const card=page.getByRole("region",{name:"Update notes.md"});
  const review=card.getByRole("button",{name:"Review details"});
  const inline=card.getByRole("button",{name:"Approve local action"});
  await inline.scrollIntoViewIfNeeded();
  await expect(inline).toBeInViewport({ratio:1});
  await review.press("Enter");
  const pane=page.getByRole("complementary",{name:"Inspector"});
  await expect(pane.getByRole("heading",{name:"Update notes.md"})).toBeFocused();
  const approve=pane.getByRole("button",{name:"Approve local action"});
  const decline=pane.getByRole("button",{name:"Decline"});
  await expect(approve).toBeInViewport({ratio:1,timeout:2500});
  await expect(decline).toBeInViewport({ratio:1});
  await expect(page.getByRole("button",{name:"Approve local action"})).toHaveCount(1);
  await pane.getByRole("tabpanel").evaluate(el=>{el.scrollTop=el.scrollHeight;});
  await expect(decline).toBeInViewport({ratio:1});
  await page.screenshot({path:info.outputPath("desktop-approval-footer.png")});
  await page.keyboard.press("Escape");
  await expect(review).toBeFocused();
  await expect(inline).toBeInViewport({ratio:1});
  await review.press("Enter");
  await decline.press("Enter");
  await expect(card.getByText("Declined",{exact:true})).toBeVisible();
  expect(decisions).toEqual(["reject"]);
});

for (const [scope,width,height,placement] of [
  ["new one-off",1180,800,"below"],
  ["new project",1180,800,"below"],
  ["new one-off",1024,600,"below"],
  ["new one-off",360,800,"below"],
  ["new one-off",375,560,"sheet"],
  ["new one-off",760,320,"centered"],
  ["existing",1180,800,"above"],
] as const) test(`Antigravity discovery keeps the ${scope} chat picker ${placement} at ${width}×${height}`, async ({page,workspace}) => {
  await page.setViewportSize({width,height});
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers.push({id:"antigravity",name:"Google Antigravity",available:true,status:"ready"});
  });
  let release!: () => void;
  const loading = new Promise<void>(resolve => {release=resolve;});
  const models = Array.from({length:18}, (_, i) => ({value:"model-"+i, name:"Antigravity model "+i}));
  await page.route("**/api/providers/antigravity/options*", async route => {
    await loading;
    const model=new URL(route.request().url()).searchParams.get("model");
    return route.fulfill({json:{source:"live",options:[{category:"model",id:"model",options:models},
      ...(model ? [{category:"thought_level",id:"effort",options:[
        {value:"low",name:"Low"},{value:"medium",name:"Medium"},{value:"high",name:"High"},
      ]}] : [])]}});
  });
  try {
    await page.goto(workspace.url);
    if (scope === "new project") {
      const folder=join(workspace.dir,"Picker project");
      await mkdir(folder);
      const project=await post(page,"/api/projects",{path:folder});
      await page.goto(origin(page)+"/#/new?project="+project.id);
      await page.reload();
    } else if (scope === "existing") {
      const chat=await post(page,"/api/chats",{title:"Existing conversation"});
      await page.goto(origin(page)+"/#/chat?id="+chat.id);
      await expect(page.getByRole("heading",{name:chat.title})).toBeVisible();
    }
    const draft=page.getByRole("textbox",{name:"Message",exact:true});
    await draft.fill("Keep my draft here.");
    const composer=page.locator(".composer");
    const composerY=await composer.evaluate(el=>el.getBoundingClientRect().y);
    const trigger=page.getByRole("button",{name:/^Coding agent:/});
    const button=await trigger.evaluate(el=>el.getBoundingClientRect().toJSON());
    await trigger.click();
    const picker=page.getByRole("dialog",{name:"Choose agent and model"});
    await expect(picker).toBeInViewport({ratio:1});
    const bounds=await picker.evaluate(el=>el.getBoundingClientRect().toJSON());
    if (placement==="below") {
      // The desktop new-chat button has more room above, but the list fits below.
      if (width===1180) expect(button.top).toBeGreaterThan(height-button.bottom);
      expect(bounds.top-button.bottom).toBeGreaterThanOrEqual(0);
      expect(bounds.top-button.bottom).toBeLessThanOrEqual(12);
    } else if (placement==="sheet") {
      expect(bounds.height).toBeGreaterThanOrEqual(360);
      expect(height-bounds.bottom).toBeLessThanOrEqual(12);
    } else if (placement==="above") {
      expect(button.top-bounds.bottom).toBeGreaterThanOrEqual(0);
      expect(button.top-bounds.bottom).toBeLessThanOrEqual(12);
    } else {
      expect(Math.abs(bounds.top*2+bounds.height-height)).toBeLessThanOrEqual(1);
    }
    const search=picker.getByRole("searchbox",{name:"Find model"});
    const antigravity=picker.getByRole("button",{name:"Google Antigravity",exact:true});
    const position=() => search.evaluate(el=>Math.round(el.getBoundingClientRect().top));
    const originalTop=await position();
    await antigravity.click();
    release();
    const last=picker.getByRole("button",{name:"Antigravity model 17",exact:true});
    await last.click();
    await picker.getByRole("radio",{name:"High",exact:true}).check();
    if (width===375 || width===360) {
      // Additional effort controls must leave at least one full model row usable.
      const list=picker.locator(".model-results");
      const rowHeight=await last.evaluate(el=>el.getBoundingClientRect().height);
      expect(await list.evaluate(el=>el.clientHeight)).toBeGreaterThanOrEqual(rowHeight);
      await last.scrollIntoViewIfNeeded();
      // Chromium rounds the scroll offset to a pixel at the end of the list.
      await expect(last).toBeInViewport({ratio:1-1/rowHeight});
    }
    expect(Math.abs(await position()-originalTop)).toBeLessThanOrEqual(1);
    await search.fill("model 17");
    await expect(picker.getByRole("button",{name:"Antigravity model 0",exact:true})).toHaveCount(0);
    expect(Math.abs(await position()-originalTop)).toBeLessThanOrEqual(1);
    const apply=picker.getByRole("button",{name:"Use selection"});
    await expect(apply).toBeInViewport({ratio:1});
    await apply.click();
    await expect(trigger).toContainText("Antigravity model 17");
    await expect(trigger).toBeFocused();
    expect(Math.abs(await composer.evaluate(el=>el.getBoundingClientRect().y)-composerY)).toBeLessThanOrEqual(1);
    await expect(draft).toHaveValue("Keep my draft here.");
  } finally {release();}
});

for (const [width, height] of [[1180, 890], [1024, 600], [390, 844], [375, 560]]) {
  test(`Copilot context size and effort keep the model list usable at ${width}×${height}`, async ({page, workspace}, info) => {
    await page.setViewportSize({width, height});
    await overlay(page, state => {
      state.preferences.theme = "dark";
      state.preferences.provider = "copilot";
      state.preferences.model = "astra";
      state.providers.push({id:"copilot", name:"GitHub Copilot", available:true, status:"ready"});
    });
    await page.route("**/api/providers/copilot/options*", route => {
      const model = new URL(route.request().url()).searchParams.get("model") || "astra";
      return route.fulfill({json:{source:"live", options:[
        {id:"model", category:"model", currentValue:model, options:[
          {value:"astra", name:"Astra"}, {value:"fixed", name:"Fixed"},
          ...Array.from({length:20}, (_, i) => ({value:"other-"+i, name:"Model "+i})),
        ]},
        {id:"context_size", type:"select", name:"Context Size", options:[
          {value:"large", name:"Large"}, {value:"extra", name:"Extended context with a very long display name"},
        ]},
        ...(model === "fixed" ? [] : [{id:"effort", category:"thought_level",
          options:["low","medium","high","xhigh","max"].map(value => ({value, name:value}))}]),
      ]}});
    });
    await page.goto(workspace.url);
    const trigger = page.getByRole("button", {name:/^Coding agent: .*Copilot/});
    await trigger.click();
    const dialog = page.getByRole("dialog", {name:"Choose agent and model"});
    const context = dialog.getByRole("combobox", {name:"Context Size"});
    const effort = dialog.getByRole("radio", {name:"xhigh"});
    const first = dialog.getByRole("button", {name:"Astra", exact:true});
    await expect(dialog.getByRole("button", {name:"GitHub Copilot", exact:true})).toBeInViewport({ratio:1});
    await expect(first).toBeInViewport({ratio:1});
    await expect(context).toBeInViewport({ratio:1});
    await expect(effort).toBeInViewport({ratio:1});
    await expect(dialog).toBeInViewport({ratio:1});
    expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
    await dialog.screenshot({path:info.outputPath("copilot-picker.png")});
    await context.selectOption("large");
    await dialog.getByRole("button", {name:"Fixed", exact:true}).click();
    await expect(effort).toHaveCount(0);
    await expect(context).toHaveValue("large");
    await dialog.getByRole("searchbox").fill("Astra");
    await expect(first).toBeInViewport({ratio:1});
    await first.click();
    await effort.check();
    await expect(dialog.getByRole("button", {name:"Use selection"})).toBeInViewport({ratio:1});
    await dialog.getByRole("button", {name:"Use selection"}).click();
    await expect(trigger).toBeFocused();
    await trigger.click();
    await expect(context).toHaveValue("large");
    await expect(effort).toBeChecked();
  });
}

test("a live inventory refresh preserves the picker draft and an account change clears the old model", async ({page,workspace}) => {
  let revision = 0;
  let account: string | undefined;
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers_pending = true;
    state.providers.push({id:"registry-cloud", name:"Cloud Example", registry_id:"cloud", available:true,
      catalog_revision:String(revision), allowance_account:account});
  });
  await page.route("**/api/providers/registry-cloud/options*", route => route.fulfill({json:{source:"live", detail:"",
    options:[{category:"model", id:"model", options:[
      {value:"shared", name:"Cloud Shared"}, {value:"revision-"+revision, name:"Cloud release "+revision}
    ]}]}}));
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Coding agent: Codex"}).click();
  const picker = page.getByRole("dialog",{name:"Choose agent and model"});
  const cloud = picker.getByRole("button",{name:"Cloud Example",exact:true});
  const search = picker.getByRole("searchbox");
  const shared = picker.getByRole("button",{name:"Cloud Shared"});
  await cloud.click();
  await search.fill("cloud");
  await shared.click();
  await expect(shared).toHaveAttribute("aria-pressed","true");
  account = "first";
  revision++;
  await expect(picker.getByRole("button",{name:"Cloud release 1"})).toBeVisible();
  await expect(shared).toHaveAttribute("aria-pressed","true");
  await expect(search).toHaveValue("cloud");
  account = "second";
  revision++;
  await expect(picker.getByRole("button",{name:"Cloud release 2"})).toBeVisible();
  await expect(cloud).toHaveAttribute("aria-pressed","true");
  await expect(shared).toHaveAttribute("aria-pressed","false");
  await expect(search).toHaveValue("cloud");
});

test("the model picker stays interactive during cold discovery and reopens from cache", async ({page,workspace}) => {
  const models = [{value:"a",name:"Model A"},{value:"b",name:"Model B"}];
  const options = (current:string, effort:string) => [
    {id:"model",category:"model",currentValue:current,options:models},
    {id:"effort",category:"thought_level",options:[{value:effort,name:effort}]},
  ];
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.runs.unshift(run({id:"past-catalog",provider:"codex",options:options("a","Medium")}));
  });
  const requests: string[] = [];
  let releaseDefault!: () => void, releaseB!: () => void;
  const holdDefault = new Promise<void>(r => { releaseDefault = r; });
  const holdB = new Promise<void>(r => { releaseB = r; });
  await page.route("**/api/providers/codex/options*", async route => {
    const model = new URL(route.request().url()).searchParams.get("model") || "";
    requests.push(model);
    await (model === "b" ? holdB : holdDefault);
    await route.fulfill({json:{source:"live",detail:"",options:model === "b" ? options("b","Extra") : options("a","Medium")}});
  });
  try {
    await page.goto(workspace.url);
    const trigger=page.getByRole("button",{name:"Coding agent: Codex"});
    const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
    await expect(trigger).toBeVisible();
    const start=Date.now();
    await trigger.click();
    await expect(dialog.getByRole("button",{name:"Model A"})).toBeVisible();
    const cold=Date.now()-start;
    await dialog.getByRole("button",{name:"Model B"}).click();
    await expect(dialog.getByRole("button",{name:"Model B"})).toHaveAttribute("aria-pressed","true");
    await expect(dialog.getByRole("button",{name:"Model A"})).toBeVisible();
    await expect(dialog.getByRole("radio",{name:"Medium"})).toHaveCount(0);
    await expect(dialog.getByRole("status")).toHaveText("Loading…");
    const apply=Date.now();
    await dialog.getByRole("button",{name:"Use selection"}).click();
    await expect(trigger).toHaveText("Model B");
    const applied=Date.now()-apply;
    releaseDefault();
    await trigger.click();
    await expect(dialog.getByRole("button",{name:"Model B"})).toHaveAttribute("aria-pressed","true");
    await expect(dialog.getByRole("radio",{name:"Medium"})).toHaveCount(0);
    releaseB();
    await dialog.getByRole("radio",{name:"Extra"}).check();
    await dialog.getByRole("button",{name:"Use selection"}).click();
    const warmed=Date.now();
    await trigger.click();
    await expect(dialog.getByRole("radio",{name:"Extra"})).toBeChecked();
    console.info("Picker interaction (ms, including Playwright click):", {cold,apply:applied,warm:Date.now()-warmed});
    expect(requests.sort()).toEqual(["","b"]);
  } finally { releaseDefault(); releaseB(); }
});

for (const legacy of [false, true]) test("the cold Codex picker uses one fast catalog before ACP" + (legacy ? " with a partial saved catalog" : ""), async ({page,workspace}) => {
  const models = [{value:"sol",name:"Sol"},{value:"astra",name:"Astra"}];
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers = state.providers.map((p:Json) => p.id === "codex" ? {...p, catalog_revision:"current-codex",
      model_catalogs: legacy ? {writer:{models, efforts:{sol:[]}}} : undefined} : p);
  });
  let release!:()=>void, previews=0;
  const discovery = new Promise<void>(r=>{release=r;});
  await page.route("**/api/providers/codex/options*", async route=>{
    const params=new URL(route.request().url()).searchParams;
    if (params.has("preview")) {
      ++previews;
      return route.fulfill({json:{source:"catalog",options:[{id:"model",category:"model",options:models}],
        effortsByModel:{astra:[{value:"extra",name:"Extra effort"}],sol:[]}}});
    }
    await discovery;
    return route.fulfill({json:{source:"live",options:[
      {id:"model",category:"model",currentValue:params.get("model") || "sol",options:models},
      {id:"effort",category:"thought_level",currentValue:"native",options:[{value:"native",name:"Verified effort"}]},
    ]}});
  });
  try {
    await page.goto(workspace.url);
    const trigger=page.getByRole("button",{name:"Coding agent: Codex"});
    await expect(trigger).toHaveText("Default model");
    await trigger.click();
    const picker=page.getByRole("dialog",{name:"Choose agent and model"});
    await picker.getByRole("button",{name:"Astra",exact:true}).click();
    await picker.getByRole("radio",{name:"Extra effort"}).check();
    await picker.getByRole("button",{name:"Use selection"}).click();
    await expect(trigger).toHaveText(/Astra.*Extra effort/);
    await trigger.click();
    await expect(picker.getByRole("radio",{name:"Extra effort"})).toBeChecked();
    release();
    await expect(picker.getByRole("radio",{name:"Verified effort"})).toBeVisible();
    await expect(picker.getByRole("radio",{name:"Extra effort"})).toHaveCount(0);
    expect(previews).toBe(1);
  } finally { release(); }
});

test("a late Codex preview leaves the active ACP model and its effort intact", async ({page,workspace}) => {
  await overlay(page, state => {
    state.preferences.provider = "codex";
    state.providers = state.providers.map((p:Json)=>p.id === "codex" ? {...p,catalog_revision:"current-codex"} : p);
  });
  let release!:()=>void;
  const gate=new Promise<void>(r=>{release=r;});
  await page.route("**/api/providers/codex/options*", async route=>{
    const preview=new URL(route.request().url()).searchParams.has("preview");
    if (preview) await gate;
    return route.fulfill({json:preview ? {source:"catalog",options:[
      {id:"model",category:"model",options:[{value:"only-preview",name:"Preview-only model"}]},
    ],effortsByModel:{astra:[{value:"stale",name:"Preview effort"}]}} : {source:"live",options:[
      {id:"model",category:"model",currentValue:"astra",options:[{value:"astra",name:"Astra"}]},
      {id:"effort",category:"thought_level",currentValue:"high",options:[{value:"high",name:"High"}]},
    ]}});
  });
  try {
    await page.goto(workspace.url);
    const trigger=page.getByRole("button",{name:"Coding agent: Codex"});
    await expect(trigger).toHaveText(/Astra.*High/);
    await trigger.click();
    const picker=page.getByRole("dialog",{name:"Choose agent and model"});
    await picker.getByRole("button",{name:"Astra",exact:true}).click();
    const finished=page.waitForResponse(r=>r.url().includes("preview=true"));
    release();
    await (await finished).finished();
    await expect(trigger).toHaveText(/Astra.*High/);
    await expect(picker.getByRole("radio",{name:"High"})).toBeVisible();
    await expect(picker.getByRole("button",{name:"Preview-only model"})).toHaveCount(0);
    await expect(picker.getByRole("radio",{name:"Preview effort"})).toHaveCount(0);
  } finally { release(); }
});

test("Astra offers its own advertised efforts on the first frame while selected-model verification is pending", async ({page,workspace}) => {
  await overlay(page, state => {state.preferences.provider="codex";});
  const models=[{value:"sol",name:"Sol"},{value:"astra",name:"Astra"},{value:"fixed",name:"Fixed effort"},
    {value:"unnamed",name:"Missing confirmation"}];
  const levels=(...names: string[])=>names.map(name=>({value:name.toLowerCase(),name}));
  let finish!:()=>void;
  const pending=new Promise<void>(resolve=>{finish=resolve;});
  await page.route("**/api/providers/codex/options*", async route=>{
    const model=new URL(route.request().url()).searchParams.get("model");
    if (model) {
      await pending;
      if (model === "fixed") return route.fulfill({json:{source:"live",detail:"",options:[
        {id:"model",category:"model",currentValue:"sol",options:[...models,{value:"new",name:"Newly reported model"}]},
        {id:"effort",category:"thought_level",currentValue:"low",options:levels("Low")},
      ]}});
      if (model === "unnamed") return route.fulfill({json:{source:"live",detail:"",options:[
        {id:"model",category:"model",options:[...models,{value:"last",name:"Last reported model"}]},
        {id:"effort",category:"thought_level",currentValue:"low",options:levels("Low")},
      ]}});
      return route.fulfill({json:{source:"unavailable",detail:"Adapter unavailable",options:[]}});
    }
    return route.fulfill({json:{source:"live",detail:"",options:[
      {id:"model",category:"model",currentValue:"sol",options:models},
      {id:"effort",category:"thought_level",currentValue:"low",options:levels("Low")},
    ],effortsByModel:{sol:levels("Low"),astra:levels("High","Extra high"),fixed:[],unnamed:levels("High")}}});
  });
  try {
    await page.goto(workspace.url);
    const trigger=page.getByRole("button",{name:"Coding agent: Codex"});
    await trigger.click();
    const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
    const firstFrame=await dialog.getByRole("button",{name:"Astra",exact:true}).evaluate(async button=>{
      const start=performance.now();
      (button as HTMLButtonElement).click();
      await new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()));
      const choices=Array.from(button.closest("dialog")!.querySelectorAll(".picker-efforts label"), label=>label.textContent);
      return {choices, milliseconds: Math.round(performance.now()-start)};
    });
    expect(firstFrame.choices).toEqual(["Default","High","Extra high"]);
    console.info("Astra effort controls visible on first frame (ms):", firstFrame.milliseconds);
    await dialog.getByRole("radio",{name:"High",exact:true}).check();
    await dialog.getByRole("button",{name:"Fixed effort",exact:true}).click();
    await expect(dialog.getByRole("group",{name:"Reasoning effort"}).getByRole("radio")).toHaveCount(0);
    await dialog.getByRole("button",{name:"Astra",exact:true}).click();
    await expect(dialog.getByRole("radio",{name:"High",exact:true})).toBeChecked();
    await dialog.getByRole("radio",{name:"Extra high"}).check();
    finish();
    await dialog.getByRole("button",{name:"Use selection"}).click();
    await expect(trigger).toHaveText(/Astra.*Extra high/);
    await trigger.click();
    await expect(dialog.getByRole("radio",{name:"Extra high"})).toBeChecked();
    await dialog.getByRole("button",{name:"Fixed effort",exact:true}).click();
    await expect(dialog.getByRole("button",{name:"Newly reported model"})).toBeVisible();
    await expect(dialog.getByRole("group",{name:"Reasoning effort"}).getByRole("radio")).toHaveCount(0);
    await dialog.getByRole("button",{name:"Missing confirmation"}).click();
    await expect(dialog.getByRole("button",{name:"Last reported model"})).toBeVisible();
    await expect(dialog.getByRole("radio",{name:"High",exact:true})).toBeVisible();
    await expect(dialog.getByRole("radio",{name:"Low",exact:true})).toHaveCount(0);
  } finally { finish(); }
});

test("a saved model and effort are usable on the first open before the provider responds", async ({page,workspace}) => {
  await page.addInitScript(() => localStorage.setItem("chaathans.draft-model.new-general",
    JSON.stringify({codex:{model:"saved-model",effort:"extra"}})));
  await overlay(page, state => { state.preferences.provider="codex"; });
  let allow!: () => void;
  const gate=new Promise<void>(r=>{allow=r;});
  const requests:string[]=[];
  await page.route("**/api/providers/codex/options*", async route => {
    requests.push(new URL(route.request().url()).searchParams.get("model")||"");
    await gate;
    await route.fulfill({json:{source:"live", detail:"", options:[]}});
  });
  try {
    await page.goto(workspace.url);
    const trigger=page.getByRole("button",{name:"Coding agent: Codex"});
    await expect(trigger).toContainText(/saved-model.*extra/i);
    await trigger.click();
    const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
    await expect(dialog.getByRole("button",{name:"saved-model"})).toHaveAttribute("aria-pressed","true");
    await expect(dialog.getByRole("radio",{name:"extra"})).toBeChecked();
    await dialog.getByRole("button",{name:"Claude",exact:true}).click();
    await dialog.getByRole("button",{name:"Codex",exact:true}).click();
    await expect(dialog.getByRole("radio",{name:"extra"})).toBeChecked();
    await dialog.getByRole("button",{name:"saved-model"}).click();
    await expect(dialog.getByRole("radio",{name:"extra"})).toBeChecked();
    await dialog.getByRole("button",{name:"Use selection"}).click();
    await expect(trigger).toContainText(/saved-model.*extra/i);
    expect(requests).toEqual(["saved-model"]);
  } finally { allow(); }
});

test("a saved native catalog paints before discovery and drops a model the agent removes", async ({page,workspace}) => {
  const before = [{value:"gone",name:"Old choice"},{value:"kept",name:"Still available"}];
  await overlay(page, state => {
    state.preferences.provider="codex";
    state.providers=state.providers.map((p:Json)=>p.id==="codex" ? {...p,catalog_revision:"account-adapter",model_catalogs:{writer:{
      models:before,default_model:"gone",efforts:{"":[],gone:[{name:"Earlier effort",value:"older"}],kept:[]},
    }}} : p);
  });
  let allow!:()=>void, previews=0;
  const gate=new Promise<void>(r=>{allow=r;});
  await page.route("**/api/providers/codex/options*", async route => {
    if (new URL(route.request().url()).searchParams.has("preview")) ++previews;
    await gate;
    await route.fulfill({json:{source:"live",detail:"",options:[
      {category:"model",id:"model",currentValue:"kept",options:before.slice(1)},
    ]}});
  });
  try {
    await page.goto(workspace.url);
    const trigger=page.getByRole("button",{name:"Coding agent: Codex"});
    await expect(trigger).toHaveText("Old choice");
    await trigger.click();
    const dialog=page.getByRole("dialog",{name:"Choose agent and model"});
    await dialog.getByRole("button",{name:"Old choice"}).click();
    await expect(dialog.getByRole("radio",{name:"Earlier effort"})).toBeVisible();
    await expect(dialog.getByRole("button",{name:"Use selection"})).toBeEnabled();
    allow();
    await expect(dialog.getByRole("button",{name:"Old choice"})).toHaveCount(0);
    await expect(dialog.getByRole("button",{name:"Use selection"})).toBeDisabled();
    await dialog.getByRole("button",{name:"Still available"}).click();
    await dialog.getByRole("button",{name:"Use selection"}).click();
    await expect(trigger).toHaveText("Still available");
    expect(previews).toBe(0);
  } finally {allow();}
});

test("catalogs preload before a picker opens and share results with an automatically selected agent", async ({page,workspace}) => {
  const requests: string[] = [];
  await overlay(page, state => {
    state.providers.push({id:"registered",name:"Custom adapter",available:true,custom:true});
  });
  await page.route("**/api/providers/*/options*", route => {
    const id = new URL(route.request().url()).pathname.split("/").at(-2)!;
    requests.push(id);
    return route.fulfill({json:{source:"live",detail:"",options:[{category:"model",id:"model",options:[{name:id+" model",value:"test"}]}]}});
  });
  await page.goto(workspace.url + "#/settings");
  await expect(page.getByRole("heading",{name:"Appearance"})).toBeVisible();
  await expect.poll(() => [...requests].sort()).toEqual(["claude","codex"]);
  await section(page,"Agents").click();
  await expect(page.getByRole("combobox",{name:"Preferred model"}).locator("option")).toContainText(["codex model"]);
  expect(requests.sort()).toEqual(["claude","codex"]);
});

test("slow catalog warmups leave room for a chat and a selected agent's model and effort", async ({page,workspace}) => {
  const calls: string[] = [];
  let release!: () => void;
  const gate = new Promise<void>(resolve => {release = resolve;});
  await overlay(page, state => {
    state.providers = ["codex", "claude", "copilot", "antigravity"].map(id => ({id, name:id, available:true, status:"ready"}));
  });
  await page.route("**/api/providers/*/options*", async route => {
    const url = new URL(route.request().url());
    const id = url.pathname.split("/").at(-2)!;
    const model = url.searchParams.get("model") || "";
    calls.push(id + "/" + model);
    if (id === "codex" || id === "claude") await gate;
    await route.fulfill({json:{source:"live", options:[
      {category:"model", id:"model", options:[{name:"Test model", value:"test-model"}]},
      ...(model ? [{category:"thought_level", id:"effort", options:[{name:"High effort", value:"high"}]}] : []),
    ]}});
  });
  try {
    await page.goto(workspace.url + "#/settings");
    await expect.poll(() => calls.includes("claude/")).toBe(true);
    const chat = await post(page, "/api/chats", {title:"Open during catalog discovery", provider:"codex"});
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    await expect(page.getByRole("heading", {name:chat.title})).toBeVisible();
    await page.getByRole("button", {name:/Coding agent: codex/i}).click();
    const picker = page.getByRole("dialog", {name:"Choose agent and model"});
    expect(calls.slice().sort()).toEqual(["claude/", "codex/"]);
    await picker.getByRole("button", {name:/^antigravity/i}).click();
    await picker.getByRole("button", {name:"Test model"}).click();
    await expect(picker.getByRole("radio", {name:"High effort"})).toBeVisible();
    expect(calls).toContain("antigravity/test-model");
    expect(calls).not.toContain("copilot/");
    release();
    await expect.poll(() => calls.includes("copilot/")).toBe(true);
    expect(calls.filter(id => id === "antigravity/")).toHaveLength(1);
  } finally { release(); }
});

test("resizing a busy chat preserves the draft, files and a pending decision", async ({page,workspace},info) => {
  await overlay(page, () => {});
  await page.emulateMedia({colorScheme:"dark"});
  await page.setViewportSize({width:1380,height:870});
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Catalog");
  await mkdir(folder);
  await writeFile(join(folder,"schema.json"), JSON.stringify({version: 2, fields: ["engine", "query"]}, null, 2));
  const project = await post(page,"/api/projects",{path:folder});
  const chat = await post(page,"/api/chats",{title:"Review the schema update",project_id:project.id});
  const example = run({id:"validation",chat_id:chat.id,project_id:project.id,status:"running",title:"Validate the new schema",provider:"codex",model:"gpt-6.2-sol"});
  let decisionStatus = "pending";
  const decision = {id:"decision",title:"Update schema.json",description:"Replace the deprecated field in schema.json.",
    path:"schema.json",content:"{}",diff:"--- a/schema.json\n+++ b/schema.json\n@@ -1 +1 @@\n-old\n+new",chat_id:chat.id,project_id:project.id,run_id:"proposed-edit"};
  const messages = [
    {id:"user",role:"user",content:"Check the schema update against our existing fixtures.",created_at:stamp},
    {id:"agent",role:"assistant",provider:"codex",model:"gpt-6.2-sol",content:"The parser accepts the new field. One fixture still uses the old name.",created_at:stamp},
  ];
  await post(page,"/api/chats",{title:"Watch upstream releases",project_id:project.id});
  await post(page,"/api/chats",{title:"Compare parser benchmarks",project_id:project.id});
  await overlay(page,state => {state.approvals.push({...decision,status:decisionStatus}); state.runs.unshift(example);});
  await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat,messages,runs:[example]}}));
  const decisions: string[] = [];
  await page.route("**/api/approvals/decision/*", route => {
    decisions.push(route.request().url().split("/").at(-1)!);
    decisionStatus = "rejected";
    return route.fulfill({json:{status:decisionStatus}});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const draft = page.getByRole("textbox",{name:"Message",exact:true});
  const card = page.getByRole("region",{name:"Update schema.json"});
  await draft.fill("Run the parser tests before applying this change.");
  await page.getByRole("button",{name:"Open a surface"}).click();
  await page.getByRole("menuitem",{name:"Files"}).click();
  const files = page.getByRole("region",{name:"Project files"});
  await files.getByRole("button",{name:/schema.json/}).click();
  const opened = files.getByLabel("File contents");
  await expect(opened).toContainText("engine");
  const originalFile = await opened.elementHandle();
  const original = await draft.elementHandle();
  for (const width of [1380, 1024]) {
    await page.setViewportSize({width,height:870});
    await expect(card).toHaveCount(1);
    await expect(draft).toHaveValue("Run the parser tests before applying this change.");
    expect(await original!.evaluate(el => el.isConnected)).toBe(true);
    expect(await originalFile!.evaluate(el => el.isConnected)).toBe(true);
    await expect(page.getByRole("button",{name:"Stop run"})).toBeVisible();
    await page.screenshot({path:info.outputPath("busy-chat-"+width+".png")});
  }
  await card.getByRole("button",{name:/decline/i}).click();
  await expect.poll(()=>decisions).toEqual(["reject"]);
  await page.goto(origin(page)+"/#/project?project="+project.id);
  await expect(page.getByText("Review the schema update",{exact:true}).last()).toBeVisible();
  await page.goto(origin(page)+"/#/settings");
  await section(page,"About").click();
  await page.getByText("Web client dependencies",{exact:true}).click();
  await expect(page.locator(".license-notice[open] pre")).toContainText(/react/i);
});

test("filtering by original folder imports in parallel and stopping keeps unstarted chats selected", async ({page,workspace})=>{
  await overlay(page,()=>{});
  const started = new Set<string>();
  let release!: () => void;
  const pending = new Promise<void>(resolve=>{release=resolve;});
  await page.route("**/api/providers/codex/sessions",route=>route.fulfill({json:{
    supported:true,next_cursor:null,account:"a".repeat(64),sessions:Array.from({length:6},(_,i)=>({
      id:String(i),title:"Chat "+i,
      cwd:i===5?"/different":i===4?"/copilot-worktrees/same/example-branch":"/same",
      ...(i===4?{project_path:"/same"}:{}),imported_chat_id:null,
    })),
  }}));
  await page.route("**/api/providers/codex/sessions/import", async route=>{
    const request=route.request().postDataJSON();
    expect(request.account).toBe("a".repeat(64));
    const id=request.session_id;
    started.add(id); await pending;
    await route.fulfill({json:{chat_id:"saved-"+id,imported:true}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Import chats"}).click();
  const dialog=page.getByRole("dialog",{name:"Import chats"});
  const folderPicker=dialog.getByRole("combobox",{name:"Original project"});
  await expect(folderPicker.getByRole("option")).toHaveCount(3);
  await folderPicker.selectOption("/same");
  await expect(dialog.getByRole("checkbox")).toHaveCount(5);
  await dialog.getByRole("searchbox",{name:"Filter loaded chats"}).fill("example-branch");
  await expect(dialog.getByRole("checkbox")).toHaveCount(1);
  await expect(dialog.getByTitle("/copilot-worktrees/same/example-branch")).toHaveText("/same");
  await dialog.getByRole("searchbox",{name:"Filter loaded chats"}).clear();
  await dialog.getByRole("button",{name:"Select visible"}).click();
  await dialog.getByRole("button",{name:"Import 5 chats"}).click();
  try {
    await expect.poll(()=>started.size).toBe(3);
    await dialog.getByRole("button",{name:"Close",exact:true}).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button",{name:"Import chats"}).click();
    await expect(dialog.getByRole("checkbox",{checked:true})).toHaveCount(5);
    await dialog.getByRole("button",{name:"Stop remaining"}).click();
  } finally { release(); }
  await expect(dialog.getByRole("button",{name:"Open chat"})).toHaveCount(3);
  await expect(dialog.getByRole("button",{name:"Import 2 chats"})).toBeEnabled();
  expect(started.has("5")).toBe(false);
});

test("a running chat shows elapsed time, reasoning and distinct tool calls before opening details", async ({page, workspace}, info) => {
  await page.emulateMedia({colorScheme:"dark"});
  await page.goto(workspace.url);
  const prompt = "Which test covers the retry policy?";
  const chat = await post(page, "/api/chats", {title:"Retry policy"});
  const started = new Date(Date.now() - 12_000).toISOString();
  const active = run({id:"live-progress", chat_id:chat.id, title:prompt, status:"running", provider:"claude",
    created_at:started, started_at:started});
  const runs = [active];
  const messages: Json[] = [{id:"question", run_id:active.id, role:"user", content:prompt, created_at:started}];
  const events: Json[] = [
    {seq:1, type:"reasoning", text:"I’ll check the project notes "},
    {seq:2, type:"reasoning", text:"for the retry policy."},
    {seq:3, type:"tool", id:"recall", session_id:"writer", kind:"other", title:"Recall (memory read)", status:"in_progress", at:started},
  ];
  await overlay(page, state => {
    state.runs = runs;
    state.chats.find((c: Json) => c.id === chat.id).sidebar_pinned = true;
  });
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, messages, runs}}));
  await page.route("**/api/runs/live-progress/events?*", route => {
    const after = Number(new URL(route.request().url()).searchParams.get("after"));
    return route.fulfill({json:events.filter(event => event.seq > after)});
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const timeline = page.getByRole("region", {name:"Chat transcript"});
  const progress = timeline.getByRole("list", {name:"Run progress"});
  const working = timeline.getByText(/Working for .*s/);
  const header = page.locator(".workspace-heading");
  const pin = page.getByRole("region", {name:"Pinned", exact:true}).getByRole("button", {name:chat.title, exact:true});
  await expect(pin).toHaveAccessibleDescription("In progress");
  await expect(pin.locator(".live-run-mark")).toBeVisible();
  await expect(header.getByRole("status").filter({hasText:"Working"})).toBeVisible();
  await page.emulateMedia({reducedMotion:"reduce", colorScheme:"dark"});
  await expect(pin.locator(".live-run-mark")).toHaveCSS("animation-name", "none");
  await expect(working).toBeVisible();
  const firstElapsed = await working.innerText();
  const reasoning = progress.getByRole("listitem").filter({hasText:"I’ll check the project notes for the retry policy."});
  await expect(reasoning).toBeVisible();
  await expect(reasoning.locator("svg.lucide-brain")).toBeVisible();
  const recall = progress.getByRole("listitem").filter({hasText:"Recall (memory read)"});
  await expect(recall).toBeVisible();
  events.push({seq:4, type:"tool", id:"recall", session_id:"writer", status:"completed", at:new Date(Date.parse(started)+1250).toISOString(), result:"Raw tool output"},
    {seq:5, type:"tool", id:"check", session_id:"writer", kind:"execute", title:"Run retry tests", status:"in_progress"});
  await expect(progress.getByRole("listitem").filter({hasText:"Run retry tests"}).locator("svg.lucide-terminal")).toBeVisible();
  await expect(recall).toHaveCount(1);
  await expect(recall).toContainText("1.3 s");
  await expect(progress.getByRole("listitem")).toHaveCount(3);
  await expect(recall.locator("svg.lucide-wrench")).toBeVisible();
  await expect(working).not.toHaveText(firstElapsed);
  await expect(timeline).not.toContainText("Raw tool output");
  await timeline.locator(".transcript").screenshot({path:info.outputPath("live-progress.png")});

  events.push({seq:6, type:"tool", id:"recall", session_id:"reviewer", title:"Read expected behavior", kind:"read"},
    {seq:7, type:"reasoning", text:"I found the test that covers the last retry."});
  await expect(progress.getByRole("listitem").last()).toContainText("I found the test");
  await expect(progress.getByRole("listitem")).toHaveCount(4);
  await timeline.getByRole("button", {name:"Show 1 earlier step"}).click();
  await expect(progress.getByRole("listitem")).toHaveCount(5);
  await expect(progress.getByRole("listitem").first()).toContainText("I’ll check the project notes");
  await expect(progress.getByText("Read expected behavior")).toBeVisible();

  active.status = "completed";
  messages.push({id:"answer", run_id:active.id, role:"assistant", content:"The retry policy has a focused test.", created_at:new Date().toISOString()});
  await expect(timeline.getByText("The retry policy has a focused test.", {exact:true})).toBeVisible();
  await expect(timeline.getByText(/Working for .*s/)).toHaveCount(0);
  await expect(pin.locator(".live-run-mark")).toHaveCount(0);
  await expect(header.getByText("Working", {exact:true})).toHaveCount(0);
  const review = run({id:"followup-review", chat_id:chat.id, origin:"review", review_of:active.id, status:"running", started_at:started});
  runs.push(review);
  await expect(pin).toHaveAccessibleDescription("Reviewing", {timeout:10000});
  await expect(header.getByText("Reviewing", {exact:true})).toBeVisible();
  review.status = "completed";
  await expect(pin.locator(".live-run-mark")).toHaveCount(0, {timeout:10000});
});

for (const width of [1280, 390]) test(`trace disclosures stay with their first line and reveal the issue subject at ${width}px`, async ({page, workspace}, info) => {
  await page.setViewportSize({width, height:850});
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Issue assessment"});
  const subject = "Render <date> returned by `next_page()` when the response spans multiple pages";
  const title = "New issue · example/search#57: " + subject;
  const receipt = run({id:"receipt", origin:"watch", chat_id:chat.id, title, summary:title,
    provider:"github-inbox", github_work:"issue_fix", started_at:stamp, finished_at:stamp});
  const assessment = run({id:"assessment", origin:"watch", chat_id:chat.id, title:"Assess " + title,
    summary:"The configured agent needs a connection.", provider:"codex", model:"fixture-gpt", status:"blocked",
    github_work:"issue_fix", source_run_id:receipt.id});
  const longTitle = "Check the search provider's handling of empty pages across multiple result formats ".repeat(3).trim();
  const other = run({id:"long", origin:"watch", chat_id:chat.id, title:longTitle, started_at:stamp, finished_at:stamp});
  const runs = [receipt, assessment, other];
  await overlay(page, state => {state.runs = runs;});
  await page.route("**/api/chats/"+chat.id, route=>route.fulfill({json:{...chat, runs, messages:[]}}));
  await page.route("**/api/runs/*/events?*", route=>route.fulfill({json:[]}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const transcript = page.getByRole("region",{name:"Chat transcript"});
  for (const label of ["New issue · example/search#57", "Assess issue · example/search#57", longTitle]) {
    const row = transcript.locator(".run").filter({has:page.getByText(label,{exact:true})});
    const toggle = row.locator(".run-toggle");
    await expect(toggle).toBeVisible();
    const aligned = await toggle.evaluate(button => {
      const arrow = button.querySelector(".disclosure-mark")!.getBoundingClientRect();
      const title = button.querySelector(".run-name")!;
      const start = document.createRange();
      start.setStart(title.firstChild!, 0);
      start.setEnd(title.firstChild!, 1);
      const first = start.getBoundingClientRect();
      return arrow.right <= first.left && arrow.top < first.bottom && first.top < arrow.bottom;
    });
    expect(aligned).toBe(true);
    if (label === longTitle) continue;
    await expect(toggle).toHaveAttribute("aria-expanded","false");
    await toggle.press("Enter");
    await expect(toggle).toHaveAttribute("aria-expanded","true");
    await expect(row.locator(".run-body code")).toHaveText("next_page()");
    await expect(row.locator(".run-subject")).toHaveText(subject.replaceAll("`",""));
    await expect(row.locator(".run-body")).toBeVisible();
    await expect(row.locator(".run-body")).not.toContainText("New issue ·");
    expect(await row.evaluate(el=>el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await toggle.press("Space");
    await expect(row.locator(".run-body")).toHaveCount(0);
  }
  await expect(transcript.getByText("Received",{exact:true})).toBeVisible();
  const blocked = transcript.locator('.run[data-run-state="blocked"]');
  await blocked.locator(".run-toggle").click();
  await expect(blocked.getByText(assessment.summary,{exact:true})).toBeVisible();
  await expect(blocked.getByRole("button",{name:"Retry turn"})).toBeEnabled();
  await blocked.screenshot({path:info.outputPath("expanded-trace.png")});
});

for (const saved of [false, true]) test(`${saved ? "saved" : "new"} failures stay with the retry action instead of a reply`, async ({page, workspace}) => {
  await page.setViewportSize({width:saved ? 1280 : 390, height:850});
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Check the report"});
  const summary = "Copilot could not get a model response (HTTP 502) after 5 retries. Retry this turn.";
  const failed = run({id:"failed-turn", chat_id:chat.id, status:"failed", provider:"copilot", summary,
    origin:saved ? "watch" : "user", started_at:stamp, finished_at:stamp,
    ...(saved ? {github_work:"feedback_fix", source_run_id:"feedback", final_message_id:"failure"} : {})});
  const messages = [{id:"failure", role:"assistant", mode:"run_failure", content:summary, run_id:failed.id, created_at:stamp}];
  await overlay(page, state => {state.runs = [failed];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, runs:[failed], messages}}));
  await page.route("**/api/runs/failed-turn/events?*", route => route.fulfill({json:[]}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id + "&message=failure");
  const row = page.locator('[data-message-id="failure"]');
  await expect(row.getByRole("status")).toHaveText(summary);
  await expect(row.getByRole("button", {name:"Retry turn"})).toBeEnabled();
  await expect(row.getByRole("button", {name:"Inspect run"})).toBeVisible();
  await expect(page.locator("article.message.assistant")).toHaveCount(0);
  await row.locator(".run-toggle").click();
  await expect(row.getByText(summary, {exact:true})).toHaveCount(1);
  expect(await row.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
});

for (const reason of ["current", "newer", "disabled", "missing", "requested", "generated", "moved", "archived", "replaced", "legacy", "edited"]) {
  test("failed schedule can retry in place with the original run ID: " + reason, async ({page, workspace}) => {
    await page.goto(workspace.url);
    const chat = await post(page, "/api/chats", {title:"Daily report"});
    const generated = ["generated", "moved", "archived", "replaced", "legacy"].includes(reason);
    if (generated) Object.assign(chat, {origin:"watch", archived:reason === "archived",
      project_id:reason === "moved" ? "other" : null});
    const failed = run({id:"daily-failure", chat_id:chat.id, origin:"watch", watch_kind:"schedule",
      watch_id:"daily", schedule_owner_chat_id:generated ? null : chat.id, source_run_id:"trigger", requested_schedule:reason === "requested", provider:"copilot", status:"failed",
      started_at:stamp, finished_at:stamp, summary:"Retry this turn.", final_message_id:"failure"});
    const messages = [{id:"failure", role:"assistant", mode:"run_failure", content:failed.summary,
      run_id:failed.id, created_at:stamp}];
    await overlay(page, state => {
      state.chats = [chat];
      state.runs = [run({id:"trigger", origin:"watch", watch_id:"daily", chat_id:chat.id}), failed];
      state.watches = reason === "missing" ? [] : [{id:"daily", name:"Daily", kind:"schedule", chat_id:generated ? null : chat.id,
        watch_chat_id:reason === "legacy" ? null : reason === "replaced" ? "new-chat" : chat.id,
        retryable_report_ids:reason === "edited" ? [] : [failed.id],
        enabled:reason !== "disabled" && reason !== "requested", last_run_id:reason === "newer" ? "next" : "trigger"}];
    });
    await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, runs:[failed], messages}}));
    await page.route("**/api/runs/daily-failure/events?*", route => route.fulfill({json:[]}));
    const requests: string[] = [];
    await page.route("**/api/runs/daily-failure/retry", route => {
      requests.push(route.request().method());
      return route.fulfill({json:{run:{...failed, status:"queued"}}});
    });
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    const row = page.locator('[data-message-id="failure"]');
    await expect(row).toBeVisible();
    const retry = row.getByRole("button", {name:"Retry turn"});
    if (!["current", "requested", "generated", "legacy"].includes(reason)) {
      await expect(retry).toHaveCount(0);
      return;
    }
    await expect(retry).toBeEnabled();
    await retry.press("Enter");
    await expect.poll(() => requests).toEqual(["POST"]);
  });
}

for (const reason of ["current", "newer", "disabled", "missing", "failed parent", "edited"]) {
  test("failed scheduled revision can only retry the current report: " + reason, async ({page, workspace}) => {
    await page.goto(workspace.url);
    const chat = await post(page, "/api/chats", {title:"Report revision"});
    const common = {chat_id:chat.id, origin:"watch", watch_kind:"schedule", watch_id:"daily",
      source_run_id:"trigger", schedule_owner_chat_id:chat.id, provider:"copilot", started_at:stamp, finished_at:stamp};
    const writer = run({...common, id:"report", status:reason === "failed parent" ? "failed" : "completed",
      final_message_id:"original", revision_run_id:"revision", summary:"Original report"});
    const failed = run({...common, id:"revision", revision_of:writer.id, status:"failed",
      summary:"Try again.", final_message_id:"failure"});
    const messages = [{id:"original", role:"assistant", content:writer.summary, run_id:writer.id, created_at:stamp},
      {id:"failure", role:"assistant", mode:"run_failure", content:failed.summary, run_id:failed.id, created_at:stamp}];
    await overlay(page, state => {
      state.runs = [writer, failed];
      state.watches = reason === "missing" ? [] : [{id:"daily", name:"Daily", kind:"schedule", chat_id:chat.id,
        retryable_report_ids:reason === "edited" ? [] : [failed.id],
        enabled:reason !== "disabled", last_run_id:reason === "newer" ? "next" : "trigger"}];
    });
    await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, runs:[writer,failed], messages}}));
    await page.route("**/api/runs/*/events?*", route => route.fulfill({json:[]}));
    const requests: string[] = [];
    await page.route("**/api/runs/revision/retry", route => {
      requests.push(route.request().method());
      return route.fulfill({json:{run:{...failed, status:"queued"}}});
    });
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    const row = page.locator('[data-message-id="failure"]');
    await expect(row).toBeVisible();
    const retry = row.getByRole("button", {name:"Retry turn"});
    if (reason !== "current") {
      await expect(retry).toHaveCount(0);
      return;
    }
    await expect(retry).toBeEnabled();
    await retry.click();
    await expect.poll(() => requests).toEqual(["POST"]);
  });
}

test("retrying a schedule on the same run only gives the recovered answer reply actions", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Daily report"});
  const result = run({id:"retried", chat_id:chat.id, origin:"watch", watch_kind:"schedule", provider:"copilot",
    final_message_id:"report", started_at:stamp, finished_at:stamp, summary:"All checks passed."});
  const messages = [
    {id:"earlier", role:"assistant", mode:"run_failure", content:"The request failed.", run_id:result.id, created_at:stamp},
    {id:"report", role:"assistant", content:result.summary, run_id:result.id, created_at:stamp},
  ];
  await overlay(page, state => {state.runs = [result];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, runs:[result], messages}}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await expect(page.locator('[data-message-id="earlier"]')).toHaveText("The request failed.");
  await expect(page.locator("article.message.assistant")).toHaveCount(1);
  await expect(page.locator('[data-message-id="report"]').getByRole("button",{name:"Quote in reply"})).toBeVisible();
});

for (const width of [1280, 390]) test(`a historical empty scheduled reply shows its outcome and keeps review in the inspector at ${width}px`, async ({page, workspace}) => {
  await page.setViewportSize({width, height:850});
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Daily integration"});
  const worker = run({id:"no-report", chat_id:chat.id, origin:"watch", title:"Draft an integration", watch_kind:"schedule",
    provider:"codex", model:"fixture-gpt", session_id:"session", final_message_id:"blank", started_at:stamp, finished_at:stamp});
  await overlay(page, state => {state.runs = [worker];});
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, runs:[worker],
    messages:[{id:"blank", role:"assistant", content:"", run_id:worker.id, created_at:stamp}]}}));
  await page.route("**/api/runs/no-report/events?*", route => route.fulfill({json:[]}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await page.reload();
  const row = page.locator('[data-message-id="blank"]');
  await expect(row).toContainText("No report returned");
  await expect(page.locator("article.message.assistant")).toHaveCount(0);
  await row.getByRole("button", {name:/No report returned/}).click();
  await expect(row.getByText(/^Started /)).toBeVisible();
  expect(await row.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await expect(row.getByRole("button", {name:"Request independent review"})).toHaveCount(0);
  await row.getByRole("button", {name:"Inspect run"}).click();
  await page.getByRole("button", {name:"Request independent review"}).click();
  await expect(page.getByRole("dialog", {name:"Request independent review"})).toBeVisible();
});

test("a legacy anonymous response keeps verified text boundaries after its activity closes", async ({page,workspace}) => {
  await page.addInitScript(() => Object.defineProperty(navigator, "clipboard", {value:{
    writeText: async (value: string) => sessionStorage.setItem("test-copied", value),
  }}));
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Legacy provider"});
  const first = "Checking 🧪…", second = "Found two cases.", final = "Both cases pass.";
  const turn = run({id:"legacy-timeline",chat_id:chat.id,started_at:"2026-01-07T09:00:00Z",
    finished_at:"2026-01-07T09:00:35Z",final_message_id:"answer"});
  const messages = [
    {id:"ask",role:"user",created_at:turn.started_at,run_id:turn.id,content:"Run both checks"},
    {id:"answer",role:"assistant",created_at:turn.started_at,run_id:turn.id,content:first+second+final},
  ];
  await overlay(page, state=>{state.runs=[turn];});
  await page.route("**/api/chats/"+chat.id, route=>route.fulfill({json:{...chat,messages,runs:[turn]}}));
  let loads = 0;
  await page.route("**/api/runs/"+turn.id+"/events?*",route=>{
    loads++;
    return route.fulfill({json:{
      message_parts:{answer:[{seq:1,offset:0},{seq:3,offset:first.length},{seq:5,offset:first.length+second.length}]},
      events:[{seq:2,type:"tool",id:"find",title:"Discover cases"},{seq:4,type:"tool",id:"test",title:"Run tests"}],
      next:5,has_more:false,
    }});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const transcript = page.getByRole("region",{name:"Chat transcript"});
  const worked = transcript.getByText("Worked for 35s",{exact:true});
  const reply = transcript.locator('[data-message-id="answer"]');
  await expect(worked).toBeVisible();
  expect(loads).toBe(0);
  for (let i=0;i<2;i++) {
    await worked.click();
    await expect(transcript.getByText("Discover cases",{exact:true})).toBeVisible();
    const ordered = [first,"Discover cases",second,"Run tests","Worked for 35s",final];
    const rendered = await transcript.innerText();
    const positions = ordered.map(text=>rendered.indexOf(text));
    expect(positions.every((n,i)=>n >= 0 && (!i || n>positions[i-1]))).toBe(true);
    await worked.click();
    await expect(transcript.getByText("Discover cases",{exact:true})).toHaveCount(0);
    for (const text of [first,second,final]) await expect(transcript.getByText(text,{exact:true})).toHaveCount(1);
    await expect(reply).toContainText(final);
  }
  const copy = transcript.getByRole("button",{name:"Copy response",exact:true});
  await expect(copy).toHaveCount(1);
  await reply.hover();
  await copy.click();
  expect(await page.evaluate(()=>sessionStorage.getItem("test-copied"))).toBe(final);
});

test("a turn that ends on a tool keeps its earlier commentary above the elapsed time", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"No closing response"});
  const turn = run({id:"tool-end",chat_id:chat.id,started_at:"2026-01-07T09:00:00Z",
    finished_at:"2026-01-07T09:00:10Z",final_message_id:"opening",ended_with_activity:true});
  await overlay(page,state=>{state.runs=[turn];});
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,runs:[turn],messages:[
    {id:"ask",run_id:turn.id,role:"user",content:"Run it",created_at:turn.started_at},
    {id:"opening",run_id:turn.id,role:"assistant",content:"I'll run the checks.",first_event_seq:1,created_at:turn.started_at},
  ]}}));
  await page.route("**/api/runs/tool-end/events?*",route=>route.fulfill({json:{
    events:[{seq:2,type:"tool",id:"check",title:"Run suite"}],next:2,has_more:false,
  }}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const transcript=page.getByRole("region",{name:"Chat transcript"});
  await transcript.getByText("Worked for 10s",{exact:true}).click();
  await expect(transcript.getByText("Run suite",{exact:true})).toBeVisible();
  const text=await transcript.innerText();
  expect(text.indexOf("I'll run the checks.")).toBeLessThan(text.indexOf("Run suite"));
  expect(text.indexOf("Run suite")).toBeLessThan(text.indexOf("Worked for 10s"));
});

test("the run inspector groups agent-reported reasoning and reuses one event log for calls, plan and output", async ({page, workspace}, info) => {
    await page.setViewportSize({width:1440,height:950});
    await page.goto(workspace.url);
    const chat = await post(page, "/api/chats", {title:"Check parser changes"});
    const turn = run({id:"variant-turn", chat_id:chat.id, title:"Check parser changes", provider:"codex", model:"test-model",
      evidence:[{kind:"screenshot",title:"Sample capture",content:"Project image",path:"sample.png"},
        {kind:"check",title:"Parser tests",content:"7 passing"},
        {kind:"diff",title:"Parser changes",content:"--- a/parser.ts\n+++ b/parser.ts\n@@ -1 +1 @@\n-const count = 1;\n+const count = 2;"},
        {kind:"note",title:"Input cases",content:"The empty string and an empty list were tested."}]});
    const messages = [
      {id:"initial",role:"user",created_at:stamp,content:"Check whether the parser handles empty inputs."},
      {id:"reply",role:"assistant",created_at:stamp,run_id:turn.id,content:"The empty-input test passes."},
    ];
    const approval = {id:"variant-draft",status:"pending",title:"Apply parser patch",description:"Handle empty inputs.",path:"src/parser.ts",content:"fixture patch",chat_id:chat.id,run_id:turn.id};
    await overlay(page, state => {
      state.runs = [turn];
      state.approvals = [approval];
    });
    await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, messages, runs:[turn]}}));
    let loads = 0;
    await page.route("**/api/runs/variant-turn/events?*", route => {
      loads++;
      return route.fulfill({json:[
        {seq:1,type:"reasoning",text:"Check the "},
        {seq:2,type:"reasoning",text:"empty-input branch."},
        {seq:3,type:"tool",id:"read",kind:"read",title:"Read parser.ts",input:{path:"src/parser.ts"}},
        {seq:4,type:"plan",entries:[{content:"Run parser tests",status:"completed"}]},
        {seq:5,type:"tool",id:"read",status:"completed",result:"export function parse"},
      ]});
    });
    await page.goto(origin(page) + "/#/chat?id=" + chat.id);
    await page.reload();
    const timeline = page.getByRole("region", {name:"Chat transcript"});
    expect(loads).toBe(0);
    await timeline.getByRole("button",{name:/Check parser changes.*Completed/}).click();
    await timeline.getByRole("button",{name:"Inspect run"}).click();
    const panel = page.getByRole("complementary",{name:"Inspector"});
    await panel.getByRole("tab",{name:"Activity"}).click();
    const reasoning=panel.locator("details.work-reasoning");
    await expect(reasoning).toHaveCount(1);
    await expect(reasoning.getByText("Check the empty-input branch.")).toBeHidden();
    await reasoning.getByText("Thinking",{exact:true}).click();
    await expect(reasoning.getByText("Check the empty-input branch.")).toBeVisible();
    const tool=panel.getByRole("button",{name:/Read parser.ts/});
    await expect(tool).toContainText("Completed");
    await tool.click();
    await expect(panel.getByLabel("Tool result")).toHaveText("export function parse");
    await panel.getByRole("tab",{name:"Plan"}).click();
    await expect(panel.getByText("Run parser tests")).toBeVisible();
    await panel.getByRole("tab",{name:"Output"}).click();
    await expect(panel.getByRole("tabpanel",{name:"Output"})).toContainText("7 passing");
    expect(loads).toBe(1);
    await expect(page.getByRole("group",{name:"Pending approvals"}).getByRole("button",{name:"Approve local action"})).toHaveCount(1);
    await expect(timeline.getByRole("button",{name:"Approve local action"})).toHaveCount(1);
    await page.screenshot({path:info.outputPath("inspected-transcript.png")});
    const tabs = page.getByRole("tablist", {name:"Inspector sections"});
    const lastTab = tabs.getByRole("tab",{name:"Previews"});
    await expect(tabs.getByRole("tab")).toHaveCount(7);
    const tabsFit = () => tabs.getByRole("tab").evaluateAll(buttons => buttons.length === 7 && buttons.every(tab => {
      const strip = tab.parentElement!.getBoundingClientRect();
      const item = tab.getBoundingClientRect();
      const target = tab.closest("dialog") ? 44 : 32;
      return item.top === buttons[0].getBoundingClientRect().top && item.left >= strip.left &&
        item.right <= strip.right && item.width >= target && item.height >= target &&
        !!tab.getAttribute("aria-label") && !tab.textContent;
    }));
    await expect(page.getByRole("separator", {name:"Inspector width"})).toHaveAttribute("aria-valuenow","420");
    await tabs.getByRole("tab",{name:"Output"}).focus();
    await page.keyboard.press("Home");
    await expect.poll(tabsFit).toBe(true);
    await expect(tabs.getByRole("tab",{name:"Changes"})).toHaveAttribute("aria-selected","true");
    await lastTab.click();
    await lastTab.press("Home");
    await tabs.getByRole("tab",{name:"Changes"}).press("End");
    await expect(lastTab).toBeFocused();
    await expect.poll(tabsFit).toBe(true);
    await page.screenshot({path:info.outputPath("inspector-tabs-420.png")});
    for (const width of [375, 320, 360]) {
      await page.setViewportSize({width,height:740});
      await expect(page.getByRole("dialog",{name:"Inspector"})).toBeVisible();
      await expect.poll(tabsFit).toBe(true);
    }
    // At narrower widths, keyboard navigation must reveal off-screen tabs.
    await page.setViewportSize({width:280,height:740});
    await lastTab.focus();
    await page.keyboard.press("Home");
    await expect(tabs.getByRole("tab",{name:"Changes"})).toBeInViewport({ratio:1});
    await page.keyboard.press("End");
    await expect(lastTab).toBeInViewport({ratio:1});
    await page.setViewportSize({width:360,height:740});
    await page.keyboard.press("Home");
    await expect(tabs.getByRole("tab",{name:"Changes"})).toBeFocused();
    await page.keyboard.press("ArrowLeft");
    await expect(lastTab).toBeFocused();
    await expect.poll(tabsFit).toBe(true);
    await page.screenshot({path:info.outputPath("inspector-tabs-360.png")});
    await page.setViewportSize({width:1440,height:950});
    await page.getByRole("separator",{name:"Inspector width"}).press("End");
    await expect(lastTab).toHaveAttribute("aria-selected","true");
});

test("single-choice permissions send the selected ID in one click while forms remain editable", async ({page,workspace},info) => {
    await page.setViewportSize({width:1280,height:920});
    await page.goto(workspace.url);
    const chat = await post(page, "/api/chats", {title:"Confirm test scope"});
    const question = run({id:"choice", chat_id:chat.id, status:"waiting_user", question:{
      id:"q1", kind:"elicitation", message:"Which tests should I run?", requestedSchema:{properties:{suite:{
        title:"Test suite", type:"string", enum:["parser","all"], enumNames:["Parser only","All tests"]}}, required:["suite"]},
    }});
    const permission = run({id:"permission", chat_id:chat.id, provider:"fixture", status:"waiting_user", question:{
      id:"q2", kind:"permission", message:"May I read the test report?", requestedSchema:{properties:{option:{
        title:"Decision", type:"string", enum:["read-91","stop-42"],
        enumNames:["Yes, proceed","No, use another approach"], default:"read-91"}}, required:["option"]},
    }});
    await overlay(page, state => {state.runs=[question,permission];});
    await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat,messages:[],runs:[question,permission]}}));
    const sent: unknown[] = [];
    await page.route("**/api/runs/*/answer",route=>{sent.push(route.request().postDataJSON());return route.fulfill({json:{ok:true}});});
    await page.goto(origin(page)+"/#/chat?id="+chat.id);
    await page.reload();
    const request = page.getByRole("form",{name:"Which tests should I run?"});
    const permit = page.getByRole("form",{name:"May I read the test report?"});
    const allow = permit.getByRole("button",{name:"Yes, proceed",exact:true});
    const deny = permit.getByRole("button",{name:"No, use another approach",exact:true});
    await expect(permit.getByRole("button",{name:"Send answer"})).toHaveCount(0);
    await expect(permit.getByRole("textbox")).toHaveCount(0);
    await allow.focus();
    await page.keyboard.press("ArrowDown");
    expect(sent).toEqual([]);
    await request.getByRole("radio",{name:"Parser only"}).focus();
    await page.keyboard.press("2");
    await expect(request.getByRole("radio",{name:"All tests"})).toBeChecked();
    await page.goto(origin(page)+"/#/chat?id="+chat.id+"&decision="+encodeURIComponent("question:permission:q2"));
    await expect(permit).toBeFocused();
    expect(sent).toEqual([]);
    await expect(request.getByRole("radio",{name:"All tests"})).toBeChecked();
    await page.screenshot({path:info.outputPath("chat-requests.png")});
    await request.getByRole("button",{name:"Send answer"}).click();
    await deny.click();
    await expect.poll(()=>sent).toEqual([{question_id:"q1",values:{suite:"all"}},
      {question_id:"q2",values:{option:"stop-42"}}]);
    await page.reload();
    await allow.press("Enter");
    await expect.poll(()=>sent.at(-1)).toEqual({question_id:"q2",values:{option:"read-91"}});
    expect(sent).toHaveLength(3);
});

test("Needs you keeps every async prompt visible with a JSON answer", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Test configuration"});
  const first = "Which suite?";
  const second = "How should it run?";
  const question = {id:"async-json", kind:"elicitation", message:first+"\n"+second,
    delivery_note:"Codex keeps working while you answer.", requestedSchema:{
      type:"object", properties:{
        suite:{type:"string", title:first},
        options:{type:"object", title:second},
      },
    }};
  const pending = run({id:"input", chat_id:chat.id, provider:"codex", status:"waiting", question});
  await overlay(page, state => {state.runs=[pending];});
  await page.goto(origin(page)+"/#/approvals");
  await page.locator(".attention-page").getByRole("button",{name:/Question .*Which suite/}).click();
  const form = page.getByRole("form",{name:first});
  await expect(form.getByLabel("Response JSON")).toBeVisible();
  await expect(form.locator(".question-prompt")).toContainText(second);
  await expect(form.locator("details")).not.toHaveAttribute("open");
});

test("Codex delivery guidance follows the answer controls in chat and Needs you", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Choose a test suite"});
  const prompt = "Which tests should I run?";
  const note = "Codex keeps working while you answer. An answer sent after it finishes is not delivered.";
  const question = {id:"async", kind:"elicitation", message:prompt, delivery_note:note, requestedSchema:{
    type:"object", properties:{
      question_0:{type:"string", title:prompt, oneOf:[{const:"Unit tests"},{const:"All tests"}]},
      question_0_note:{type:"string", title:"Additional answer or note"},
    },
  }};
  const pending = run({id:"input", chat_id:chat.id, provider:"codex", status:"waiting", question});
  await overlay(page, state => {state.runs=[pending];});
  await page.route("**/api/chats/"+chat.id, route=>route.fulfill({json:{...chat,messages:[],runs:[pending]}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const form = page.getByRole("form",{name:prompt});
  const guidance = form.getByRole("note");
  await expect(guidance).toHaveText(note);
  await expect(form).toHaveAccessibleDescription(note);
  await expect(form.getByRole("group",{name:prompt})).toBeVisible();
  await expect(form.getByText(prompt)).toHaveCount(1);
  const actions = await form.getByRole("button",{name:"Send answer"}).boundingBox();
  expect((await guidance.boundingBox())!.y).toBeGreaterThanOrEqual(actions!.y + actions!.height);
  const emphasis = await form.evaluate(el => {
    const title = getComputedStyle(el.querySelector("legend")!);
    const hint = getComputedStyle(el.querySelector('[role="note"]')!);
    return Number(hint.fontWeight) < Number(title.fontWeight) && hint.color !== title.color;
  });
  expect(emphasis).toBe(true);
  await form.screenshot({path:info.outputPath("codex-question.png")});
  await page.setViewportSize({width:360,height:740});
  await page.emulateMedia({colorScheme:"dark"});
  await expect(guidance).toBeVisible();
  expect(await form.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await form.screenshot({path:info.outputPath("codex-question-narrow.png")});
  await page.goto(origin(page)+"/#/approvals");
  await page.locator(".attention-page").getByRole("button",{name:/Question .*Which tests/}).click();
  await expect(guidance).toHaveText(note);
  await expect(form.getByRole("group",{name:prompt})).toBeVisible();
  await page.locator(".attention-list li").filter({has:form}).screenshot({path:info.outputPath("codex-question-inbox.png")});
});

test("elicitation renders declared text fields and sends decline or cancel without content", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Plan a test run"});
  const question: Json = {id:"q-custom", kind:"elicitation", message:"Which test suite should run?", requestedSchema:{
    type:"object", required:["suite"], properties:{
      suite:{title:"Suite",type:"string",oneOf:[
        {const:"unit",title:"Unit tests"},{const:"custom",title:"Another suite"},
      ]},
      instructions:{title:"Additional answer or note",type:"string"},
    },
  }};
  const pending = run({id:"input", chat_id:chat.id, provider:"fixture", status:"waiting", question});
  await overlay(page, state => {state.runs=[pending];});
  await page.route("**/api/chats/"+chat.id, route=>route.fulfill({json:{...chat,messages:[],runs:[pending]}}));
  const answers: Json[] = [];
  await page.route("**/api/runs/input/answer",route=>{
    answers.push(route.request().postDataJSON());
    return route.fulfill({json:{resumed:true}});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const form = page.getByRole("form",{name:question.message});
  const note = form.getByRole("textbox",{name:"Additional answer or note"});
  await expect(note).toBeVisible();
  await form.getByRole("radio",{name:"Another suite"}).check();
  await note.fill("Run the integration suite on SQLite.");
  await form.screenshot({path:info.outputPath("elicitation-other.png")});
  expect(answers).toEqual([]);
  await form.getByRole("button",{name:"Send answer"}).click();
  await expect.poll(()=>answers).toEqual([{question_id:question.id,values:{suite:"custom",
    instructions:"Run the integration suite on SQLite."}}]);
  await page.reload();
  await form.getByRole("radio",{name:"Unit tests"}).check();
  await note.fill("Skip slow tests.");
  await form.getByRole("button",{name:"Send answer"}).click();
  await expect.poll(()=>answers.at(-1)).toEqual({question_id:question.id,values:{suite:"unit",instructions:"Skip slow tests."}});
  for (const action of ["decline","cancel"]) {
    await page.reload();
    await form.getByRole("button",{name:action === "decline" ? "Decline request" : "Cancel request"}).click();
    await expect.poll(()=>answers.at(-1)).toEqual({question_id:question.id,action});
  }
  expect(answers).toHaveLength(4);
  question.requestedSchema = {type:"object"};
  await page.reload();
  await expect(form.getByRole("textbox")).toHaveCount(0);
  await form.getByRole("button",{name:"Send answer"}).click();
  await expect.poll(()=>answers.at(-1)).toEqual({question_id:question.id, values:{}});
  question.form_restriction = "Write-only fields cannot be collected in chat.";
  delete question.requestedSchema;
  await page.reload();
  await expect(form.getByRole("alert")).toHaveText(question.form_restriction);
  await expect(form.getByRole("textbox")).toHaveCount(0);
  await expect(form.getByRole("button",{name:"Send answer"})).toHaveCount(0);
  await form.getByRole("button",{name:"Decline request"}).click();
  await expect.poll(()=>answers.at(-1)).toEqual({question_id:question.id, action:"decline"});
});

test("keyboard model search can change the writer, keeps the draft and sends the selected effort",async ({page,workspace})=>{
  await overlay(page,()=>{});
  await page.goto(workspace.url);
  const draft=page.getByRole("textbox",{name:"Message",exact:true});
  await draft.fill("What changed in the new release?");
  const trigger=page.getByRole("button",{name:/^Coding agent:/});
  await trigger.click();
  const picker=page.getByRole("dialog",{name:"Choose agent and model"});
  const search=picker.getByRole("searchbox",{name:"Find model"});
  await search.fill("Opus");
  const opus=picker.getByRole("button",{name:"Fixture Opus Claude"});
  await expect(opus).toBeVisible();
  await search.press("ArrowDown");
  await expect(opus).toBeFocused();
  await opus.press("Enter");
  await expect(picker.getByRole("button",{name:"Claude",exact:true})).toHaveAttribute("aria-pressed","true");
  await picker.getByRole("radio",{name:"High",exact:true}).check();
  await picker.getByRole("button",{name:"Use selection"}).click();
  await expect(trigger).toBeFocused();
  await expect(trigger).toContainText("Fixture Opus");
  await expect(trigger).toContainText(/high/i);
  await expect(draft).toHaveValue("What changed in the new release?");
  const sent:Json[]=[];
  await page.route("**/api/chats/*/messages",async route=>{
    sent.push(route.request().postDataJSON());
    await route.fulfill({json:{run:run({id:"new",provider:"claude"})}});
  });
  await page.getByRole("button",{name:"Send message",exact:true}).click();
  await expect.poll(()=>sent.length).toBe(1);
  expect(sent[0]).toMatchObject({provider:"claude",model:"fixture-opus",effort:"high"});
});

test("setup reuses a registered project, explains idle work, and can skip imports",async({page,workspace},info)=>{
  await overlay(page,state=>{state.providers=[];});
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Existing project");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder,role:"Contributor"});
  const load = async ()=>(await page.request.get(origin(page)+"/api/state")).json();
  const previous = await load();
  let imports = 0;
  await page.route("**/api/providers/*/sessions",route=>{imports++;return route.fulfill({json:{supported:true,sessions:[]}});});
  await page.goto(origin(page)+"/#/setup");
  await page.reload();
  const setup = page.getByRole("region",{name:"Workspace setup"});
  await expect(setup.getByText(/Set up Claude Code, Codex, or Copilot/)).toBeVisible();
  await expect(setup.getByLabel("Default agent")).toHaveValue("");
  await setup.getByRole("button",{name:"Continue"}).press("Enter");
  const heading = setup.getByRole("heading",{name:/How much should/});
  await expect(heading).toBeFocused();
  await expect(heading).toHaveCSS("outline-style","none");
  await page.keyboard.press(tabKey(page));
  const initiative = setup.getByRole("radio",{name:/Medium/});
  await expect(initiative).toBeFocused();
  await expect(initiative).toHaveCSS("outline-style","solid");
  await setup.getByLabel("Project",{exact:true}).selectOption(project.id);
  await expect(setup.getByLabel("Project role")).toHaveValue("Contributor");
  await setup.getByLabel("Project role").selectOption("Maintainer");
  await expect(setup.getByText(/Each new issue or incoming pull request starts a project chat/)).toBeVisible();
  await setup.getByRole("radio",{name:/High/}).check();
  await expect.poll(async()=>(await load()).projects.find((p:Json)=>p.id===project.id))
    .toMatchObject({role:"Maintainer",initiative:"high"});
  await expect(setup.getByRole("button",{name:"Continue"})).toBeEnabled();
  const limits = setup.locator(".setup-limits");
  await expect(limits).toContainText("100 at once");
  await expect(limits).toContainText("No daily limit");
  await limits.locator("summary").press("Enter");
  const perDay = limits.getByRole("combobox",{name:"Per day"});
  await expect(perDay).toHaveValue("0");
  const headingLeft = await setup.getByText("High",{exact:true}).evaluate(e=>e.getBoundingClientRect().left);
  const summaryLeft = await limits.locator("summary span").first().evaluate(e=>e.getBoundingClientRect().left);
  expect(Math.abs(headingLeft-summaryLeft)).toBeLessThanOrEqual(1);
  await perDay.selectOption("custom");
  const cap = limits.getByRole("spinbutton");
  await cap.fill("6");
  await cap.press("Enter");
  await expect(perDay).toHaveValue("6");
  await perDay.selectOption("0");
  await expect.poll(async()=>(await load()).preferences.background_daily_limit).toBe(0);
  // The API can report the saved limit before setup finishes refreshing.
  await expect(perDay).toHaveValue("0");
  const next = setup.getByRole("button",{name:"Continue"});
  await expect(next).toBeEnabled();
  await page.screenshot({path:info.outputPath("setup-maintainer.png")});
  await next.press("Enter");
  await expect(setup.getByRole("heading",{name:"Bring in previous chats"})).toBeFocused();
  await page.screenshot({path:info.outputPath("setup-optional-import.png")});
  await setup.getByRole("button",{name:"Finish setup"}).press("Enter");
  await expect(setup).toHaveCount(0);
  const after = await load();
  expect(after.preferences).toMatchObject({provider:null,initiative:"high",onboarding_step:"done",onboarding_project_id:project.id,file_edits:previous.preferences.file_edits});
  expect(after.watches.filter((w:Json) => w.kind !== "initiative")).toEqual(previous.watches);
  await expect.poll(async () => (await load()).watches.filter((w:Json) => w.kind === "initiative"))
    .toEqual([expect.objectContaining({project_id:project.id,enabled:true})]);
  expect(imports).toBe(0);
});

test("legacy appearance setup opens appearance choices and dismissal leaves a new workspace untouched",async({page,workspace})=>{
  await page.goto(workspace.url);
  const base = origin(page);
  const old = await page.request.patch(base+"/api/preferences",{data:{onboarding_step:"appearance"}});
  expect(old.ok()).toBeTruthy();
  await page.goto(base+"/#/setup");
  await page.reload();
  const setup = page.getByRole("region",{name:"Workspace setup"});
  await expect(setup.getByRole("heading",{name:"Choose your coding agent"})).toBeFocused();
  await expect(setup.getByRole("combobox",{name:"Color mode"})).toBeVisible();
  await setup.getByRole("button",{name:"Finish later"}).press("Enter");
  await expect(setup).toHaveCount(0);
  const state = await (await page.request.get(base+"/api/state")).json();
  expect(state.preferences).toMatchObject({onboarding_dismissed:true,onboarding_step:"appearance",provider:null,initiative:"medium"});
  expect(state.projects).toHaveLength(0);
  expect(state.watches).toHaveLength(0);
});

for (const [name, uiSize, chatSize, codeSize] of [["small",12,12,10],["large",20,28,24]] as const) {
  test("chat typography at "+name+" sizes fits an empty and populated workspace", async ({page,workspace},info)=>{
    await overlay(page,state=>{
      state.preferences.typography={ui_font:"",chat_font:"Georgia",code_font:"Menlo",ui_size:uiSize,chat_size:chatSize,code_size:codeSize};
    });
    await page.setViewportSize({width:1280,height:860});
    await page.emulateMedia({colorScheme:name==="large" ? "dark" : "light"});
    await page.goto(workspace.url);
    const draft=page.getByRole("textbox",{name:"Message",exact:true});
    await expect(draft).toBeVisible();
    await expect(draft).toHaveCSS("font-size",chatSize+"px");
    await expect(draft).toHaveCSS("font-family",/Georgia/);
    await page.screenshot({path:info.outputPath(name+"-empty.png")});
    const folder=join(workspace.dir,"Catalog service");
    await mkdir(folder);
    const project=await post(page,"/api/projects",{path:folder});
    const chat=await post(page,"/api/chats",{project_id:project.id,title:"Check the parser before release"});
    const turn=run({id:"parser-run",title:"Verify the parser",provider:"codex",model:"fixture-model",chat_id:chat.id,status:"completed"});
    const messages=[
      {id:"u",role:"user",content:"Does the parser accept an empty list?",created_at:stamp,run_id:turn.id},
      {id:"a",role:"assistant",content:"Yes. The empty-list case passes.\n\n```ts\nexpect(parse([])).toEqual([]);\n```",created_at:stamp,run_id:turn.id}
    ];
    await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,messages,runs:[turn]}}));
    await page.goto(origin(page)+"/#/chat?id="+chat.id);
    const timeline=page.getByRole("region",{name:"Chat transcript"});
    const reply=timeline.getByText("Yes. The empty-list case passes.");
    await expect(reply).toHaveCSS("font-size",chatSize+"px");
    await expect(reply).toHaveCSS("font-family",/Georgia/);
    await expect(timeline.locator("pre code")).toHaveCSS("font-size",codeSize+"px");
    await expect(timeline.locator("pre code")).toHaveCSS("font-family",/Menlo/);
    await draft.fill("Please add this case to the release notes.");
    await page.screenshot({path:info.outputPath(name+"-chat.png")});
    await page.setViewportSize({width:360,height:740});
    await expect(draft).toBeInViewport();
    await expect(page.getByRole("button",{name:"Send message"})).toBeInViewport();
    expect(await timeline.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    await page.screenshot({path:info.outputPath(name+"-narrow.png")});
    await page.getByRole("button",{name:/^Coding agent:/}).click();
    const picker=page.getByRole("dialog",{name:"Choose agent and model"});
    await expect(picker.getByRole("searchbox",{name:"Find model"})).toBeFocused();
    await expect(picker.getByRole("button",{name:"Use selection"})).toBeInViewport();
    expect(await picker.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
    const providerName=picker.getByRole("button",{name:"Codex",exact:true}).locator("span:not(.agent-mark)").first();
    expect(await providerName.evaluate(el=>{
      const range=document.createRange();
      range.selectNodeContents(el.firstChild!);
      return range.getClientRects().length;
    })).toBe(1);
    await page.screenshot({path:info.outputPath(name+"-picker.png")});
  });
}

for (const theme of ["light","dark"] as const) {
  test("setup at maximum type sizes fits desktop and phone in "+theme+" mode",async({page,workspace},info)=>{
    await overlay(page,()=>{});
    await page.route("**/api/providers/*/sessions",route=>route.fulfill({json:{supported:true,next_cursor:null,sessions:[
      {id:"parser-fixture",title:"Check parser compatibility across SDKs",cwd:"/workspace/parser",imported_chat_id:null},
      {id:"docs-fixture",title:"Review contribution examples",cwd:"/workspace/docs",imported_chat_id:null},
    ]}}));
    await page.goto(workspace.url);
    const base = origin(page);
    const typography = {ui_size:20,chat_size:28,code_size:24,ui_font:"",chat_font:"",code_font:""};
    expect((await page.request.patch(base+"/api/preferences",{data:{theme,typography}})).ok()).toBeTruthy();
    const projectFlow = theme === "dark";
    let project:Json | undefined;
    if (projectFlow) {
      const folder = join(workspace.dir,"API compatibility review");
      await mkdir(folder);
      project = await post(page,"/api/projects",{path:folder,role:"Contributor"});
    }
    await page.goto(base+"/#/setup");
    await page.reload();
    const setup = page.getByRole("region",{name:"Workspace setup"});
    await expect(page.locator("html")).toHaveAttribute("data-theme",theme);
    const dimensions = await setup.evaluate(el=>{
      const style = getComputedStyle(el);
      return ["--text-ui","--chat-size","--code-size"].map(key=>style.getPropertyValue(key).trim());
    });
    expect(dimensions).toEqual(["20px","28px","24px"]);
    async function capture(name:string) {
      for (const width of [1280,390]) {
        await page.setViewportSize({width,height:width===390?844:850});
        await setup.locator("h1").scrollIntoViewIfNeeded();
        const overflow = await setup.evaluate(el => {
          const frame = el.closest(".page-scroll")!;
          const bounds = frame.getBoundingClientRect();
          return [...el.querySelectorAll<HTMLElement>("h1,h2,button,input,select,label,legend,p,summary")].filter(n=>{
            const rect = n.getBoundingClientRect();
            return rect.width > 0 && (rect.left < bounds.left - 1 || rect.right > bounds.right + 1);
          }).map(n=>n.getAttribute("aria-label") || n.textContent?.trim().slice(0,60));
        });
        expect(overflow).toEqual([]);
        if (width === 390) {
          const tabs = await setup.getByRole("navigation",{name:"Setup steps"}).getByRole("button").evaluateAll(buttons =>
            buttons.map(button => ({top:button.getBoundingClientRect().top, height:button.getBoundingClientRect().height})));
          expect(new Set(tabs.map(tab=>tab.top)).size).toBe(1);
          expect(tabs.every(tab=>tab.height >= 44)).toBe(true);
          const shortTargets = await setup.locator('button,select,input:not([type="checkbox"]):not([type="radio"])').evaluateAll(nodes =>
            nodes.filter(n => n.getBoundingClientRect().height > 0 && n.getBoundingClientRect().height < 44).map(n=>n.getAttribute("aria-label") || n.textContent));
          expect(shortTargets).toEqual([]);
        }
        await page.screenshot({path:info.outputPath(theme+"-"+name+"-"+width+".png")});
        const footer = setup.locator("footer button.primary");
        const first = await footer.boundingBox();
        await footer.scrollIntoViewIfNeeded();
        await expect(footer).toBeInViewport({ratio:1});
        if (first && first.y+first.height > (width === 390 ? 844 : 850)) {
          await page.screenshot({path:info.outputPath(theme+"-"+name+"-"+width+"-footer.png")});
        }
      }
    }
    await capture("agent");
    await setup.getByRole("button",{name:"Continue"}).click();
    if (project) {
      await setup.getByRole("combobox",{name:"Project",exact:true}).selectOption(project.id);
      await expect(setup.getByLabel("Project role")).toHaveValue("Contributor");
    }
    await capture("initiative");
    await setup.getByRole("button",{name:"Continue"}).click();
    await capture("history");
    await setup.getByRole("button",{name:"Browse local chats"}).click();
    await expect(setup.getByRole("checkbox",{name:"Check parser compatibility across SDKs"})).toBeVisible();
    await capture("import-choices");
    await setup.getByRole("button",{name:"Finish setup"}).click();
    await expect(setup).toBeHidden();

    // Measure control interactions on the rendered first step, without screenshot overhead.
    await page.request.patch(base+"/api/preferences",{data:{onboarding_step:"agents",onboarding_project_id:null}});
    await page.goto(base+"/#/setup");await page.reload();
    await expect(setup.getByRole("button",{name:"Continue"})).toBeEnabled();
    const started = performance.now();
    let interactions=0;
    await setup.getByRole("button",{name:"Continue"}).click(); interactions++;
    if (project) {
      await setup.getByRole("combobox",{name:"Project",exact:true}).selectOption(project.id); interactions++;
      await setup.getByLabel("Project role").selectOption("Maintainer"); interactions++;
      await setup.getByRole("radio",{name:/High/}).check(); interactions++;
    }
    await setup.getByRole("button",{name:"Continue"}).click(); interactions++;
    await setup.getByRole("button",{name:"Finish setup"}).click(); interactions++;
    await expect(setup).toBeHidden();
    const ms = Math.round(performance.now() - started);
    const state = await (await page.request.get(base+"/api/state")).json();
    expect(state.preferences.onboarding_step).toBe("done");
    if (project) expect(state.projects.find((p:Json)=>p.id===project.id)).toMatchObject({role:"Maintainer",initiative:"high"});
    const timing = {flow:project ? "existing-project-maintainer-high" : "defaults-no-import",interactions,ms,viewport:390,typography};
    await writeFile(info.outputPath("onboarding-timing.json"),JSON.stringify(timing,null,2));
    console.log("Measured setup controls",JSON.stringify(timing));
  });
}

test("agent inspection reuses a redirected document and retries a failed page", async ({page,workspace}) => {
  await page.addInitScript(() => {
    const opens:string[]=[], ready:string[]=[];
    let request:(value:unknown)=>void, state:(value:unknown)=>void;
    Object.assign(window,{browserFixture:{
      opens,ready,
      inspect:(id:string, chat_id:string, url:string, action="inspect", preserve=false)=>request({id,chat_id,url,action,preserve}),
      commit:(url:string,status:number)=>state({url,status,back:false,forward:false,loading:false,error:""}),
    },chaathansDesktop:{
      platform:"linux",
      onBrowserRequest:(listener:typeof request)=>{request=listener;return ()=>{};},
      onWebsiteState:(listener:typeof state)=>{state=listener;return ()=>{};},
      onPreviewState:()=>()=>{},
      acceptBrowserRequest:async()=>true,
      browserRequestReady:async(id:string)=>{ready.push(id);},
      website:async(value:{action:string;url:string})=>{if(value.action==="open") opens.push(value.url);},
    }});
  });
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Export queue"});
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeVisible();
  const source="https://reports.example.org/start", destination="https://reports.example.org/reports";
  async function inspect(id:string,url:string) {
    await page.evaluate(([request,chatId,site])=>(window as any).browserFixture.inspect(request,chatId,site),[id,chat.id,url]);
    await expect.poll(()=>page.evaluate(()=>(window as any).browserFixture.ready.at(-1))).toBe(id);
  }
  async function commit(status:number) {
    await page.evaluate(([url,code])=>(window as any).browserFixture.commit(url,code),[destination,status]);
    await expect(page.getByLabel("Preview URL")).toHaveValue(destination);
  }
  await inspect("first",source);
  await commit(200);
  await inspect("redirect",source);
  await inspect("current",destination);
  expect(await page.evaluate(()=>(window as any).browserFixture.opens)).toEqual([source]);
  await commit(404);
  await inspect("retry",destination);
  expect(await page.evaluate(()=>(window as any).browserFixture.opens)).toEqual([source,destination]);
  // The main process has already bound these requests to a specific local guest.
  // The renderer's last URL can be stale while that page is handling a redirect.
  for (const action of ["click","fill","inspect"]) {
    await page.evaluate(([action,chatId])=>(window as any).browserFixture.inspect(
      "bound-"+action,chatId,"http://127.0.0.1:8080/form",action,action==="inspect"),[action,chat.id]);
    await expect.poll(()=>page.evaluate(()=>(window as any).browserFixture.ready.at(-1))).toBe("bound-"+action);
    await expect(page.getByLabel("Preview URL")).toHaveValue(destination);
  }
});

test("closing the browser inspector while its saved profile clears cannot reopen a website", async ({page,workspace}) => {
  await page.addInitScript(() => {
    const calls:string[]=[];
    let finish:()=>void;
    Object.assign(window,{browserCalls:calls,finishClear:()=>finish(),chaathansDesktop:{
      platform:"linux",
      website:async (request:{action:string;profile?:string})=>{
        calls.push(request.action+":"+(request.profile||""));
        if(request.action==="clear-profile") await new Promise<void>(resolve=>{finish=resolve;});
      },
    }});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Open a surface",exact:true}).click();
  await page.getByRole("menuitem",{name:"Browser",exact:true}).click();
  const panel=page.getByRole("complementary",{name:"Inspector"});
  const options=panel.getByRole("button",{name:"Browser options"});
  await options.click();
  await panel.getByRole("menuitemradio",{name:"Dedicated sign-in profile"}).click();
  await panel.getByLabel("Preview URL").fill("https://example.org/docs");
  await panel.getByLabel("Preview URL").press("Enter");
  await options.click();
  await panel.getByRole("menuitem",{name:"Clear saved profile…"}).click();
  await panel.getByRole("button",{name:"Clear saved sign-ins and site data"}).click();
  await expect(panel.getByRole("button",{name:"Clearing saved data…"})).toBeDisabled();
  await panel.getByRole("button",{name:"Close inspector"}).click();
  await page.evaluate(()=>(window as any).finishClear());
  await expect(panel).toHaveCount(0);
  const calls=await page.evaluate(()=>(window as any).browserCalls as string[]);
  expect(calls.filter(call=>call.startsWith("open:"))).toEqual(["open:saved"]);
  expect(calls.filter(call=>call==="clear-profile:")).toHaveLength(1);
});

test("browser setup prepares tab sharing, changes the website profile and confirms clearing saved data", async ({page,workspace}) => {
  await page.addInitScript(() => {
    const calls:string[] = [];
    Object.defineProperty(navigator,"clipboard",{value:{writeText:async(value:string)=>{calls.push("copy:"+value);}}});
    Object.assign(window,{setupCalls:calls,chaathansDesktop:{
      platform:"linux",
      prepareTabExtension:async()=>{calls.push("prepare");return "/fixtures/Share tab to Chaathans";},
      showTabExtensionFolder:async()=>{calls.push("show");},
      openSetupBrowser:async(browser:string)=>{calls.push("open:"+browser);},
      website:async(request:{action:string;profile?:string})=>{calls.push(request.action+":"+String(request.profile??""));return {url:"",back:false,forward:false,loading:false,error:""};},
    }});
  });
  await page.goto(workspace.url);
  await page.evaluate(()=>{ location.hash="#/settings"; });
  await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser"}).click();
  const browser = page.getByRole("region",{name:"Browser setup"});
  await browser.getByLabel("Website sessions").selectOption("saved");
  await expect.poll(async()=>(await (await page.request.get(origin(page)+"/api/state")).json()).preferences.browser_profile).toBe("saved");
  await browser.getByRole("button",{name:"Set up extension"}).click();
  await expect(browser.getByLabel("Extension folder path")).toHaveValue("/fixtures/Share tab to Chaathans");
  await browser.getByLabel("Browser for tab sharing").selectOption("brave");
  await browser.getByRole("button",{name:"Copy address and open Brave"}).click();
  await browser.getByRole("button",{name:"Show folder"}).click();
  await browser.getByRole("button",{name:"Clear site data…"}).click();
  await page.getByRole("dialog",{name:"Clear saved site data?"}).getByRole("button",{name:"Cancel"}).click();
  expect(await page.evaluate(()=>(window as any).setupCalls)).not.toContain("clear-profile:");
  await browser.getByRole("button",{name:"Clear site data…"}).click();
  await page.getByRole("dialog",{name:"Clear saved site data?"}).getByRole("button",{name:"Clear site data",exact:true}).click();
  await expect(browser.getByRole("status")).toHaveText("Saved site data cleared.");
  expect(await page.evaluate(()=>(window as any).setupCalls)).toEqual(expect.arrayContaining(["prepare","copy:brave://extensions/","open:brave","show","clear-profile:"]));
  await page.reload();
  await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser"}).click();
  await expect(browser.getByLabel("Website sessions")).toHaveValue("saved");
});

test("web setup downloads the unpacked tab extension without a desktop bridge", async ({page,workspace}) => {
  await page.goto(workspace.url);
  await page.evaluate(()=>{location.hash="#/settings";});
  await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser"}).click();
  const browser = page.getByRole("region",{name:"Browser setup"});
  await browser.getByRole("button",{name:"Set up extension"}).click();
  const download = page.waitForEvent("download");
  await browser.getByRole("link",{name:"Download extension"}).click();
  expect((await download).suggestedFilename()).toBe("chaathans-tab-share.zip");
  await expect(browser.getByLabel("Website sessions")).toHaveCount(0);
  await browser.getByLabel("Browser for tab sharing").selectOption("edge");
  await expect(browser.locator("code").first()).toHaveText("edge://extensions/");
});

test("the run inspector follows incoming work until a section is selected explicitly", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Exercise planner"});
  const active=run({id:"changing-sections",chat_id:chat.id,title:"Exercise planner",status:"running"});
  const stream:Json[]=[];
  await overlay(page,state=>{state.runs=[active];});
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,messages:[],runs:[active]}}));
  await page.route("**/api/runs/changing-sections/events?*",route=>{
    const cursor=Number(new URL(route.request().url()).searchParams.get("after"));
    return route.fulfill({json:stream.filter(event=>event.seq>cursor)});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.locator(".run-toggle").click();
  await page.getByRole("button",{name:"Inspect run"}).click();
  const tabs=page.getByRole("tablist",{name:"Inspector sections"});
  await expect(tabs.getByRole("tab",{name:"Activity"})).toHaveAttribute("aria-selected","true");
  stream.push({seq:1,type:"plan",entries:[{content:"Run focused checks",status:"in_progress"}]});
  await expect(tabs.getByRole("tab",{name:"Plan"})).toHaveAttribute("aria-selected","true");
  await tabs.getByRole("tab",{name:"Activity"}).click();
  stream.push({seq:2,type:"tool",kind:"execute",id:"test",status:"in_progress",terminal:{command:"pytest",display:true}});
  await expect(tabs.getByRole("tab",{name:"Output"})).toBeVisible();
  await expect(tabs.getByRole("tab",{name:"Activity"})).toHaveAttribute("aria-selected","true");
  await tabs.getByRole("tab",{name:"Memory"}).click();
  await expect(page.getByRole("tabpanel",{name:"Memory"})).toHaveText("No memory record is available for this run.");
});

async function installNotebook(page: Page, name: string, project_id?: string) {
  return post(page, "/api/extensions", {
    kind:"view", name, scope:project_id ? "project" : "global", project_id,
    config:{layout:"document",template:"notebook",pages:true,placements:["sidebar"],
      html:"<style>.page-title{font-family:Georgia,serif}.notebook{--paper-accent:#3686b7}</style>"},
  });
}
const notebookPath = (id:string) => "/api/extensions/" + id + "/pages";

test("notebook pages can be authored, nested, searched, previewed and reopened on desktop and mobile", async ({page,workspace}, info) => {
  await page.goto(workspace.url);
  const book = await installNotebook(page,"Field notes");
  await page.reload();
  await page.getByRole("region",{name:"Views"}).getByRole("button",{name:"Field notes"}).click();
  const frame=page.frameLocator('iframe[title="Field notes"]');
  await expect(frame.getByRole("heading",{name:"No pages yet"})).toBeVisible();
  await page.screenshot({path:info.outputPath("notebook-empty.png")});
  await frame.getByRole("button",{name:"Create first page"}).click();
  const title=frame.getByRole("textbox",{name:"Page title"});
  const editor=frame.getByRole("textbox",{name:"Page Markdown"});
  await expect(title).toBeFocused();
  const markdown = "# Results\n\n[Protocol notes](https://example.org/notes?item=12)\n\n- [x] Verified\n- [ ] Follow up\n\n| Provider | Passed |\n| --- | --- |\n| Astra | 12 |\n\n```py\nprint(12)\n```";
  await title.fill("Weekly results"); await editor.fill(markdown); await editor.press("Control+s");
  await expect(frame.getByText("Saved",{exact:true})).toBeVisible();
  await frame.getByRole("button",{name:"Preview",exact:true}).click();
  const preview = frame.getByRole("article",{name:"Markdown preview"});
  await expect(preview.getByRole("heading",{name:"Results"})).toBeVisible();
  await expect(preview.getByRole("checkbox").first()).toBeChecked();
  await expect(preview.getByRole("cell",{name:"Astra"})).toBeVisible();
  await expect(preview.locator("pre code")).toHaveText("print(12)\n");
  await expect(title).toHaveCSS("color","rgb(54, 134, 183)");
  await page.screenshot({path:info.outputPath("notebook-markdown.png")});
  await preview.getByRole("link",{name:"Protocol notes"}).click();
  const external=page.getByRole("link",{name:"Open example.org in browser"});
  await expect(external).toHaveAttribute("href","https://example.org/notes?item=12");
  await page.getByRole("button",{name:"Dismiss notebook link"}).click();
  await expect(external).toHaveCount(0);
  await frame.getByRole("button",{name:"Add subpage",exact:true}).click();
  await expect(title).toHaveValue("Untitled");
  await title.fill("Benchmarks"); await editor.fill("Trial two"); await editor.press("Control+s");
  await expect(frame.getByRole("navigation",{name:"Page list"}).getByRole("list").getByRole("list").getByText("Benchmarks")).toBeVisible();
  const {pages:all}=await post(page,notebookPath(book.id),{operation:"list"});
  const parent=all.find((entry:Json)=>entry.title==="Weekly results");
  expect(all.find((entry:Json)=>entry.title==="Benchmarks").parent_id).toBe(parent.id);
  await page.reload(); await expect(title).toHaveValue("Benchmarks");
  await page.setViewportSize({width:390,height:780});
  await frame.getByRole("button",{name:"Pages",exact:true}).click();
  await frame.getByRole("searchbox",{name:"Search page titles"}).fill("week");
  await expect(frame.getByRole("navigation",{name:"Page list"}).getByRole("button")).toHaveCount(1);
  await frame.getByRole("button",{name:"Weekly results",exact:true}).click();
  await expect(editor).toHaveValue(markdown);
  await frame.getByRole("button",{name:"Preview",exact:true}).click();
  await expect(preview.getByRole("table")).toBeVisible();
  expect(await frame.locator("html").evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true);
  await page.screenshot({path:info.outputPath("notebook-phone.png")});
  await page.reload();
  await frame.getByRole("button",{name:"Pages",exact:true}).click();
  await frame.getByRole("button",{name:"Weekly results",exact:true}).click();
  await expect(editor).toHaveValue(markdown);
});

test("notebook keeps a draft through concurrent updates, navigation and reload, and shows fresh agent writes", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const book = await installNotebook(page,"Field notes"), base=notebookPath(book.id);
  const {page:saved} = await post(page,base,{operation:"create",title:"Run log",markdown:"Original entry"});
  await page.goto(origin(page)+"/#/extension?id="+book.id); await page.reload();
  const frame=page.frameLocator('iframe[title="Field notes"]'), editor=frame.getByRole("textbox",{name:"Page Markdown"});
  await expect(editor).toHaveValue("Original entry");
  let release!:()=>void;
  const hold = new Promise<void>(res=>{release=res});
  const pending = page.waitForRequest(req=>req.method()==="POST" && new URL(req.url()).pathname===base && req.postDataJSON()?.operation==="update");
  await page.route("**"+base,async route=>{
    if(route.request().postDataJSON()?.operation==="update") await hold;
    await route.continue();
  });
  await editor.fill("My unfinished analysis");
  try {
    await pending;
    await post(page,base,{operation:"append",page_id:saved.id,markdown:"Scheduled measurements"});
  } finally { release(); }
  await expect(frame.getByText("Another edit was saved")).toBeVisible();
  await expect(editor).toHaveValue("My unfinished analysis");
  await frame.getByText("Compare saved text").click();
  await expect(frame.locator("#saved-text")).toContainText("Scheduled measurements");
  await page.goto(origin(page)+"/#/new"); await page.goBack(); await page.reload();
  await expect(frame.getByText("Another edit was saved")).toBeVisible();
  await expect(editor).toHaveValue("My unfinished analysis");
  await frame.getByRole("button",{name:"Save my draft as a new page"}).click();
  await expect(frame.getByRole("textbox",{name:"Page title"})).toHaveValue("Run log (draft)");
  const {pages:all}=await post(page,base,{operation:"list"});
  expect(all).toHaveLength(2);
  const copy=all.find((entry:Json)=>entry.id!==saved.id);
  expect((await post(page,base,{operation:"get",page_id:copy.id})).page.markdown).toBe("My unfinished analysis");
  await frame.getByRole("button",{name:"Run log",exact:true}).click();
  await expect(editor).toHaveValue(/Scheduled measurements/);
  await post(page,base,{operation:"append",page_id:saved.id,markdown:"Next scheduled result"});
  await expect(editor).toHaveValue(/Next scheduled result/,{timeout:9000});
});

test("notebook schedule setup offers pages in scope, persists the selection and supports detaching it",async({page,workspace})=>{
  await page.goto(workspace.url);
  const projects = await Promise.all(["Pine","Willow"].map(async name => {
    const path=join(workspace.dir,name); await mkdir(path);
    return post(page,"/api/projects",{path});
  }));
  const global=await installNotebook(page,"Global book"), pine=await installNotebook(page,"Pine book",projects[0].id);
  const {page:home}=await post(page,notebookPath(global.id),{operation:"create",title:"Team"});
  const {page:log}=await post(page,notebookPath(global.id),{operation:"create",title:"Results",parent_id:home.id});
  await post(page,notebookPath(pine.id),{operation:"create",title:"Private log"});
  await page.goto(origin(page)+"/#/watches?project="+projects[1].id);await page.reload();
  await page.getByRole("button",{name:"New watch",exact:true}).click();
  let dialog=page.getByRole("dialog",{name:"New watch",exact:true});
  await dialog.getByRole("combobox",{name:"Watch source"}).selectOption("schedule");
  await dialog.getByRole("textbox",{name:"Agent instruction"}).fill("Summarize the local calculation.");
  await dialog.getByRole("textbox",{name:"Cron schedule"}).fill("43 4 3 2 *");
  const destination=dialog.getByRole("combobox",{name:"Save a copy of each result"});
  await expect(destination.getByRole("option",{name:"Team / Results"})).toHaveCount(1);
  await expect(destination.getByRole("option",{name:"Private log"})).toHaveCount(0);
  await destination.selectOption(global.id+"/"+log.id);
  await dialog.getByRole("button",{name:"Create schedule"}).click();
  await expect(dialog).toHaveCount(0);
  const watch=(await hostState(page)).watches.find((w:Json)=>w.prompt==="Summarize the local calculation.");
  expect(watch.notebook_target).toEqual({extension_id:global.id,page_id:log.id});
  await page.goto(origin(page)+"/#/settings?id=interface-recovery");
  await page.getByRole("button",{name:"Remove Global book",exact:true}).click();
  const remove=page.getByRole("dialog",{name:"Remove extension"});
  await expect(remove).toContainText("permanently deletes any pages it stores");
  await remove.getByRole("button",{name:"Remove",exact:true}).click();
  await expect(remove.getByRole("alert")).toContainText("Choose another result page");
  await remove.getByRole("button",{name:"Cancel"}).click();
  expect((await post(page,notebookPath(global.id),{operation:"get",page_id:log.id})).page.title).toBe("Results");
  await page.goto(origin(page)+"/#/watches?project="+projects[1].id);
  await page.getByRole("button",{name:"Edit schedule"}).click();
  dialog=page.getByRole("dialog",{name:"Edit schedule"});
  const existing=dialog.getByRole("combobox",{name:"Save a copy of each result"});
  await expect(existing).toHaveValue(global.id+"/"+log.id);
  await existing.selectOption(""); await dialog.getByRole("button",{name:"Save changes"}).click();
  await expect(dialog).toHaveCount(0);
  expect((await hostState(page)).watches.find((w:Json)=>w.id===watch.id).notebook_target).toBeFalsy();
});

test("interface recovery lists the style that hid the workspace and lets the owner disable it",async({page,workspace})=>{
  await page.goto(workspace.url);
  await installNotebook(page,"Recovery notes");
  await post(page,"/api/extensions",{kind:"style", name:"Focus mode", config:{css:".shell { visibility:hidden }"}});
  await page.reload();
  const shell = page.locator(".shell");
  await expect(page.getByRole("heading",{name:"Manage interface customizations"})).toBeVisible();
  const style = page.getByRole("switch",{name:"Enable Focus mode"});
  await expect(style).toBeChecked();
  await expect(page.getByRole("switch",{name:"Enable Recovery notes"})).toBeChecked();
  await style.click();
  await expect(style).not.toBeChecked();
  await page.getByRole("button",{name:"Back to Appearance"}).click();
  await page.reload();
  await expect(shell).toBeVisible();
  await expect(page.getByRole("switch",{name:"Enable Focus mode"})).not.toBeChecked();
  await post(page,"/api/extensions",{kind:"style", name:"Reader", config:{css:".workbar,.sidebar {display:none!important}"}});
  await page.goto(origin(page)+"/#/new");
  await page.reload();
  await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Manage interface styles"}).click();
  await expect(page.getByRole("switch",{name:"Enable Reader"})).toBeChecked();
});

test("a custom notebook panel uses the approved data store across reloads and the page list stays usable with many entries",async({page,workspace},info)=>{
  await page.goto(workspace.url);
  const panel=await post(page,"/api/extensions",{kind:"view",scope:"global",name:"Lab journal",
    config:{layout:"document",placements:["sidebar"],pages:true,html:`
      <button id="add" type="button">Record</button><output aria-label="Entries"></output>
      <script>const p=window.chaathans.pages,out=document.querySelector("output");
      async function count(){out.textContent=String((await p.list()).pages.length)}
      document.querySelector("button").onclick=async()=>{await p.create({title:"Journal result",markdown:"Twenty-four"});await count()};count();</script>`}});
  const book=await installNotebook(page,"Notebook");
  const base=notebookPath(book.id);
  for(let start=0;start<96;start+=12) {
    await Promise.all(Array.from({length:12},(_,i)=>post(page,base,{operation:"create",title:"Trial "+String(start+i).padStart(2,"0"),markdown:"# Trial "+(start+i)})));
  }
  await page.goto(origin(page)+"/#/extension?id="+panel.id);await page.reload();
  const custom=page.frameLocator('iframe[title="Lab journal"]');
  await expect(custom.getByLabel("Entries")).toHaveText("0");
  await page.screenshot({path:info.outputPath("custom-notebook.png")});
  await custom.getByRole("button",{name:"Record"}).click(); await expect(custom.getByLabel("Entries")).toHaveText("1");
  await page.reload(); await expect(custom.getByLabel("Entries")).toHaveText("1");
  await page.getByRole("region",{name:"Views"}).getByRole("button",{name:"Notebook",exact:true}).click();
  const frame=page.frameLocator('iframe[title="Notebook"]');
  await expect(frame.getByRole("navigation",{name:"Page list"}).getByRole("button")).toHaveCount(96);
  await page.screenshot({path:info.outputPath("notebook-many-pages.png")});
  const search=frame.getByRole("searchbox",{name:"Search page titles"});
  await search.click(); await search.fill("Trial 95");
  await expect(frame.getByRole("navigation",{name:"Page list"}).getByRole("button")).toHaveCount(1);
  await frame.getByRole("button",{name:"Trial 95",exact:true}).click();
  await expect(frame.getByRole("textbox",{name:"Page Markdown"})).toHaveValue("# Trial 95");
  await search.fill("Trial 93");
  await search.press("ArrowDown"); await expect(frame.getByRole("button",{name:"Trial 93",exact:true})).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(frame.getByRole("textbox",{name:"Page title"})).toHaveValue("Trial 93");
  await search.fill("Trial 95"); await search.press("Enter");
  await expect(frame.getByRole("textbox",{name:"Page title"})).toHaveValue("Trial 95");
  await frame.getByRole("button",{name:"Delete",exact:true}).click(); await frame.getByRole("button",{name:"Keep page"}).click();
  await expect(frame.getByRole("textbox",{name:"Page title"})).toHaveValue("Trial 95");
  await frame.getByRole("button",{name:"Delete",exact:true}).click(); await frame.getByRole("button",{name:"Delete page",exact:true}).click();
  await expect.poll(async()=>(await post(page,base,{operation:"list"})).pages.length).toBe(95);
  const other=(await post(page,notebookPath(panel.id),{operation:"list"})).pages;
  expect(other.map((p:Json)=>p.title)).toEqual(["Journal result"]);
});

test("a notebook previews a large Markdown report and named entities while workspace navigation remains responsive",async({page,workspace})=>{
  test.setTimeout(70000);
  await page.goto(workspace.url);
  const book=await installNotebook(page,"Archive");
  const paragraph="One sample of a reproducible observation from the experiment. ".repeat(20);
  const markdown="# Field report &amp; ledger\n\n"+(paragraph+"\n\n").repeat(950)+"\n## End of report";
  expect(markdown.length).toBeGreaterThan(1_048_576);
  await post(page,notebookPath(book.id),{operation:"create",title:"Full report",markdown});
  await page.goto(origin(page)+"/#/extension?id="+book.id);await page.reload();
  const frame=page.frameLocator('iframe[title="Archive"]');
  await expect(frame.getByRole("textbox",{name:"Page title"})).toHaveValue("Full report");
  await frame.getByRole("button",{name:"Preview",exact:true}).click();
  const bell=page.getByRole("button",{name:"Recent responses",exact:true});
  await bell.focus(); await expect(bell).toBeFocused();
  const preview=frame.getByRole("article",{name:"Markdown preview"});
  await expect(preview.getByRole("heading",{name:"Field report & ledger"})).toHaveCount(1,{timeout:25000});
  await expect(preview.getByRole("heading",{name:"End of report"})).toHaveCount(1);
  await expect(preview.locator("p")).toHaveCount(950);
});

test("notebook source links open the recorded chat and run, then disappear on a different page",async({page,workspace})=>{
  await page.goto(workspace.url);
  const book=await installNotebook(page,"Operations");
  const base=notebookPath(book.id);
  const {page:result}=await post(page,base,{operation:"create",title:"Watch log",markdown:"## Nightly check\nAll tests passed."});
  await post(page,base,{operation:"create",title:"Other notes",markdown:"Separate page."});
  const chat=await post(page,"/api/chats",{title:"Nightly check"});
  const source=run({id:"notebook-logged-run",chat_id:chat.id,title:"Nightly check",status:"completed"});
  const watch={id:"notebook-source-watch",name:"Nightly check",enabled:true};
  await overlay(page,state=>{state.runs.push(source);state.watches.push(watch)});
  await page.route("**"+base,async route=>{
    const response=await route.fetch(), data=await response.json();
    if(data.page?.id===result.id) data.page.sources=[{watch_id:watch.id,run_id:source.id,created_at:stamp}];
    await route.fulfill({response,json:data});
  });
  await page.goto(origin(page)+"/#/extension?id="+book.id);await page.reload();
  const frame=page.frameLocator('iframe[title="Operations"]');
  await frame.getByRole("navigation",{name:"Page list"}).getByRole("button",{name:"Watch log"}).click();
  const provenance=page.locator(".notebook-sources");
  await provenance.getByText("Scheduled results (1)").click();
  const link=provenance.getByRole("link",{name:"Nightly check"});
  await expect(link).toHaveAttribute("href",new RegExp("id="+chat.id+".*run="+source.id));
  await link.click();
  await expect(page).toHaveURL(new RegExp("#/chat\\?id="+chat.id+".*run="+source.id));
  await page.goBack();
  await frame.getByRole("navigation",{name:"Page list"}).getByRole("button",{name:"Other notes"}).click();
  await expect(frame.getByRole("textbox",{name:"Page Markdown"})).toHaveValue("Separate page.");
  await expect(provenance).toHaveCount(0);
});

test("notebook source links follow the selected page through a delayed refresh and external deletion", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const book = await installNotebook(page, "Release log");
  const base = notebookPath(book.id);
  const {page: a} = await post(page, base, {operation:"create", title:"First report", markdown:"First"});
  const {page: b} = await post(page, base, {operation:"create", title:"Second report", markdown:"Second"});
  const chat = await post(page, "/api/chats", {title:"Reports"});
  const runs = [a, b].map(p => run({id:"source-" + p.id, chat_id:chat.id, title:p.title}));
  await overlay(page, state => { state.runs.push(...runs); });

  let delayFirst = false;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let waiting = false;
  await page.route("**" + base, async route => {
    const request = route.request().postDataJSON();
    const response = await route.fetch();
    const data = await response.json();
    if (data.page && request.operation === "get") {
      data.page.sources = [{watch_id:"watch", run_id:"source-" + data.page.id, created_at:stamp}];
      if (delayFirst && data.page.id === a.id) {
        waiting = true;
        await gate;
      }
    }
    await route.fulfill({response, json:data});
  });
  await page.goto(origin(page) + "/#/extension?id=" + book.id);
  await page.reload();
  const frame = page.frameLocator('iframe[title="Release log"]');
  const links = page.locator(".notebook-sources");
  const editor = frame.getByRole("textbox", {name:"Page Markdown"});
  const refresh = () => frame.locator("body").evaluate(() => window.dispatchEvent(new Event("focus")));
  await frame.getByRole("button", {name:"First report", exact:true}).click();
  // The first page may already show its sources while the click is still loading it.
  // Finish that selection before holding the background refresh open.
  await expect(editor).toBeEditable();
  await links.locator("summary").click();
  await expect(links.getByRole("link", {name:"First report"})).toBeVisible();
  const {page: updated} = await post(page, base, {operation:"update", page_id:a.id, revision:a.revision, markdown:"Refreshed first report"});
  try {
    delayFirst = true;
    await refresh();
    await expect.poll(() => waiting).toBe(true);
    await frame.getByRole("button", {name:"Second report", exact:true}).click();
    await expect(links.getByRole("link", {name:"Second report"})).toBeVisible();
  } finally {
    release();
  }
  // Let the delayed fetch settle before checking the selected page's source link.
  await expect(editor).toHaveValue("Second");
  await page.waitForLoadState("networkidle");
  await expect(links.getByRole("link", {name:"Second report"})).toHaveAttribute("href", new RegExp("run=source-" + b.id));
  await post(page, base, {operation:"delete", page_id:a.id, revision:updated.revision});
  await post(page, base, {operation:"delete", page_id:b.id, revision:b.revision});
  await refresh();
  await expect(frame.getByRole("button", {name:"Create first page"})).toBeVisible();
  await expect(links).toHaveCount(0);
});

test("chat goal controls keep the objective in view through a pause, reload and completion", async ({page, workspace}) => {
  let goal: Json | undefined;
  await overlay(page, state => { state.goals = goal ? [goal] : []; });
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title: "Release notebook"});
  await page.route("**/api/chats/" + chat.id + "/goals", async route => {
    const draft = route.request().postDataJSON();
    expect(draft).toMatchObject({objective: "Finish the release notebook", criteria: "Every check has a source", interval_seconds: 1800, max_turns: 6});
    goal = {...draft, id: "test-goal", chat_id: chat.id, status: "active", turns: 1, created_at: stamp, last_run_id: "checkpoint-1"};
    await route.fulfill({json: goal});
  });
  const transitions: Record<string,string> = {pause: "paused", resume: "active", complete: "completed"};
  await page.route("**/api/goals/test-goal/*", async route => {
    const action = new URL(route.request().url()).pathname.split("/").at(-1)!;
    expect(goal).toBeDefined();
    goal = {...goal, status: transitions[action]};
    await route.fulfill({json: goal});
  });
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  await page.getByRole("button", {name:"Chat settings", exact:true}).click();
  await page.getByRole("button", {name:"Start a goal…"}).click();
  const dialog = page.getByRole("dialog", {name:"Start a goal"});
  await expect(dialog.getByRole("button", {name:"Start goal"})).toBeDisabled();
  await dialog.getByLabel("Objective").fill("Finish the release notebook");
  await dialog.getByLabel("Done when").fill("Every check has a source");
  await dialog.getByText("Timing and limits").click();
  await dialog.getByLabel("Minutes between turns").fill("30");
  await dialog.getByLabel("Maximum turns").fill("6");
  await dialog.getByRole("button", {name:"Start goal"}).click();
  const panel = page.getByLabel("Chat goal", {exact:true});
  await expect(panel.locator("summary")).toContainText("Finish the release notebook");
  await panel.locator("summary").click();
  await expect(panel).toContainText("1 of 6 turns used");
  await expect(panel.getByRole("link", {name:"Latest checkpoint"})).toHaveAttribute("href", "#/chat?id=" + chat.id + "&run=checkpoint-1");
  await panel.getByRole("button", {name:"Pause goal"}).click();
  await expect(panel.locator("summary")).toContainText("Paused");
  await page.reload();
  await panel.locator("summary").click();
  await panel.getByRole("button", {name:"Resume goal"}).click();
  await expect(panel.locator("summary")).toContainText("Active");
  await panel.getByRole("button", {name:"Mark complete"}).click();
  await expect(panel.locator("summary")).toContainText("Complete");
  await expect(panel.getByRole("button", {name:"Stop goal"})).toHaveCount(0);
});

test("memory proposals show their contents and conditions before approving or forgetting", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat=await post(page,"/api/chats",{title:"Update guidance"});
  const turn=run({id:"guidance-review",chat_id:chat.id,title:"Revise guidance"});
  const before={content:"Run a benchmark.",scope:"project",kind:"rule",condition:"For performance changes."};
  const after={...before,content:"Report baseline and candidate timings.",workflows:["proactive","pull_request"],keywords:["benchmark"],
    skills:["perf-check"],prepare_pr_fixes:true};
  const approvals=["revise","forget"].map(operation=>({
    id:"guidance-"+operation,tool:"propose_rule",status:"pending",title:operation==="revise" ? "Refine the benchmark rule" : "Forget the benchmark rule",
    chat_id:chat.id,run_id:turn.id,value:{...(operation==="revise" ? after : before),operation,before,memory_id:"guidance",expected_revision:2},
  }));
  await overlay(page,state=>{state.runs=[turn];state.approvals=approvals;});
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,messages:[],runs:[turn]}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const revise=page.getByRole("region",{name:"Refine the benchmark rule"});
  await expect(revise.getByRole("heading",{name:"Previous memory"})).toBeVisible();
  await expect(revise.getByRole("heading",{name:"Revised memory"})).toBeVisible();
  await expect(revise.getByRole("button",{name:"Update memory"})).toBeVisible();
  await expect(revise).toContainText("Report baseline and candidate timings.");
  await expect(revise).toContainText("Proactive work + Pull requests");
  await expect(revise).toContainText("Requested skills · perf-check");
  await expect(revise).toContainText("Prepare local pull request fixes for review.");
  const forget=page.getByRole("region",{name:"Forget the benchmark rule"});
  await expect(forget.getByRole("button",{name:"Forget memory"})).toBeVisible();
  await expect(forget).toContainText("Run a benchmark.");
  await revise.getByRole("button",{name:"Review details"}).click();
  const proposal=page.getByRole("tabpanel",{name:"Proposal"});
  await expect(proposal.getByRole("heading",{name:"Revised memory"})).toBeVisible();
  await expect(proposal.locator("pre")).toBeHidden();
  await proposal.getByText("Exact proposal",{exact:true}).click();
  await expect(proposal.locator("pre")).toContainText("expected_revision");
});

test("slash commands save a chat schedule and a scoped memory only after confirmation", async ({page,workspace}) => {
  await overlay(page, state => {state.preferences.provider = "codex";});
  await page.route("**/api/providers/*/commands*", r=>r.fulfill({json:{commands:[]}}));
  await page.goto(workspace.url);
  const message = page.getByRole("textbox",{name:"Message",exact:true});
  await message.fill("/watch Track public releases");
  await message.press("Enter");
  const watch = page.getByRole("dialog",{name:"Schedule a task"});
  await expect(watch.getByLabel("Agent instruction")).toHaveValue("Track public releases");
  await watch.getByRole("button",{name:"Cancel"}).click();
  expect((await hostState(page)).chats).toHaveLength(0);
  await expect(message).toHaveValue("/watch Track public releases");
  await message.press("Enter");
  await watch.getByRole("button",{name:"Create schedule"}).click();
  await expect(page).toHaveURL(/#\/chat\?id=/);
  const first = await hostState(page);
  const chat = first.chats[0];
  expect(first.watches[0]).toMatchObject({chat_id:chat.id,kind:"schedule",prompt:"Track public releases"});

  await message.fill("/remember Link the release notes");
  await message.press("Enter");
  const memory = page.getByRole("dialog",{name:"Remember a note"});
  await expect(memory.getByRole("textbox",{name:"Note",exact:true})).toHaveValue("Link the release notes");
  await expect(memory.getByLabel("Use in").locator("option")).toHaveCount(2);
  await memory.getByRole("button",{name:"Cancel"}).click();
  expect((await hostState(page)).memories).toHaveLength(0);
  await message.press("Enter");
  await page.route("**/api/memories",r=>r.fulfill({status:503,json:{detail:"Storage is unavailable"}}),{times:1});
  await memory.getByText("When to use this note",{exact:true}).click();
  await memory.getByRole("textbox",{name:"Instructions for the agent"}).fill("For major public releases.");
  await memory.getByRole("checkbox",{name:"Pull requests"}).check();
  await memory.getByRole("checkbox",{name:"Proactive work"}).check();
  await memory.getByRole("textbox",{name:"Match any phrase"}).fill("release, changelog");
  await memory.getByRole("textbox",{name:"Skills to request"}).fill("copy-editor");
  await memory.getByRole("checkbox",{name:"Prepare local pull request fixes for review"}).check();
  await memory.getByRole("button",{name:"Save memory"}).click();
  await expect(memory.getByRole("alert")).toContainText("Storage is unavailable");
  await expect(memory.getByRole("textbox",{name:"Note",exact:true})).toHaveValue("Link the release notes");
  await memory.getByRole("button",{name:"Save memory"}).click();
  await expect(memory).toHaveCount(0);
  expect((await hostState(page)).memories[0]).toMatchObject({chat_id:chat.id,scope:"chat",content:"Link the release notes",
    condition:"For major public releases.",workflows:expect.arrayContaining(["pull_request","proactive"]),keywords:expect.arrayContaining(["release","changelog"]),
    skills:["copy-editor"],prepare_pr_fixes:true});

  const folder = join(workspace.dir,"SDK");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder});
  await page.goto(origin(page) + "/#/new?project=" + project.id);
  await page.reload();
  for (const scope of ["project","workspace"]) {
    await message.fill("/remember " + scope + " convention");
    await message.press("Enter");
    await memory.getByLabel("Use in").selectOption(scope);
    await memory.getByRole("button",{name:"Save memory"}).click();
    await expect(memory).toHaveCount(0);
  }
  const state = await hostState(page);
  expect(state.memories).toEqual(expect.arrayContaining([
    expect.objectContaining({scope:"project",project_id:project.id,content:"project convention"}),
    expect.objectContaining({scope:"global",content:"workspace convention"}),
  ]));
  expect(state.chats).toHaveLength(1);
});

test("slash commands distinguish Chaathans goals, agent commands and skills", async ({page,workspace}) => {
  await overlay(page,state=>{state.preferences.provider="codex";});
  await page.route("**/api/providers/*/commands*", r=>r.fulfill({json:{commands:[
    {name:"Goal",invocation:"/goal",description:"Agent goal",kind:"command"},
    {name:"Sample",invocation:"$sample",description:"Run sample skill",kind:"skill"},
    {name:"Logout",invocation:"/logout",description:"Sign out",kind:"command",disabled_reason:"Use the CLI to change the signed-in account."},
  ]}}));
  const requests: Json[] = [];
  await page.route("**/api/chats/*/messages",r=>{requests.push(r.request().postDataJSON());return r.fulfill({json:{run:null}});});
  await page.goto(workspace.url);
  const message = page.getByRole("textbox",{name:"Message",exact:true});
  await message.fill("/");
  const list = page.getByRole("listbox",{name:"Chat commands"});
  await expect(list.getByRole("option",{name:/Logout|logout/})).toHaveAttribute("aria-disabled","true");
  await expect(list.getByRole("option",{name:/peer-review/})).toHaveAttribute("aria-disabled","true");
  await list.getByRole("option",{name:/goal.*Chaathans/}).click();
  const goal = page.getByRole("dialog",{name:"Start a goal"});
  await expect(goal).toBeVisible();
  await goal.getByRole("button",{name:"Cancel"}).click();
  await message.fill("/goal test the host");
  await message.press("Enter");
  await expect.poll(()=>requests.length).toBe(1);
  expect(requests[0]).toMatchObject({content:"/goal test the host"});
  expect(requests[0]).not.toHaveProperty("native_command");
  await expect(page).toHaveURL(/#\/chat\?id=/);
  await message.fill("/goal");
  await list.getByRole("option",{name:/goal.*Codex/}).click();
  await expect(message).toHaveValue("/goal ");
  await message.fill("/goal test the agent");
  await expect(page.getByRole("button",{name:"Send message"})).toBeEnabled();
  await message.press("Enter");
  await expect.poll(()=>requests.length).toBe(2);
  expect(requests[1]).toMatchObject({content:"/goal test the agent",native_command:"/goal",provider:"codex"});
  await expect(message).toHaveValue("");
  await message.fill("/sam");
  await message.press("Tab");
  await expect(message).toHaveValue("$sample ");
  await message.fill("$sample input");
  await message.press("Enter");
  await expect.poll(()=>requests.length).toBe(3);
  expect(requests[2]).toMatchObject({content:"$sample input",native_command:"$sample"});
  await expect(message).toHaveValue("");
  await message.fill("/logout");
  await message.press("Enter");
  await expect(page.getByRole("alert").filter({hasText:"signed-in account"})).toBeVisible();
  await message.press("Escape");
  await message.press("Enter");
  expect(requests).toHaveLength(3);
  await message.fill("/tmp");
  await expect(page.getByText("No matching commands")).toBeVisible();
  await message.press("Escape");
  await message.press("Enter");
  await expect.poll(()=>requests.length).toBe(4);
  expect(requests[3]).toMatchObject({content:"/tmp"});
  expect(requests[3]).not.toHaveProperty("native_command");
});

test.describe("Copilot with native permission modes", () => {
test.use({copilotHost:true});
test("chat permissions expose Copilot Auto and Full per chat", async ({page, workspace}) => {
  await overlay(page,state=>{
    state.providers.push({id:"copilot",name:"GitHub Copilot",available:true,status:"ready",permission_modes:["auto","full"]});
    state.preferences.provider="copilot";
  });
  await page.route("**/api/chats/*/messages",r=>r.fulfill({json:{run:null}}));
  await page.goto(workspace.url);
  const picker=page.getByRole("button",{name:/^Chat permissions:/});
  await picker.click();
  const dialog=page.getByRole("dialog",{name:"Chat permissions"});
  await expect(dialog.getByRole("radio",{name:"Ask"})).toHaveCount(0);
  await dialog.getByRole("radio",{name:"Full access"}).check();
  await expect(dialog.getByText(/signed-in tools/)).toBeVisible();
  await dialog.getByRole("button",{name:"Allow full access"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Full access");
  const message=page.getByRole("textbox",{name:"Message",exact:true});
  await message.fill("Inspect the current files.");
  const posted=messagePosted(page);
  await message.press("Enter");
  expect((await posted).postDataJSON()).toMatchObject({permission_mode:"full",provider:"copilot"});
  await expect(page).toHaveURL(/#\/chat\?id=/);
  await page.reload();
  await expect(picker).toHaveAccessibleName("Chat permissions: Full access");
  await picker.click();
  await dialog.getByRole("radio",{name:"Auto"}).check();
  await dialog.getByRole("button",{name:"Apply"}).click();
  await expect(picker).toHaveAccessibleName("Chat permissions: Auto");
});
});

test("slash commands choose a completed run for peer review and keep attached files out of native commands", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Peer check",provider:"codex"});
  const runs = ["First fix","Second fix"].map((title,i)=>run({
    title,id:"review-source-"+i,provider:"codex",session_id:"session-"+i,chat_id:chat.id,
    created_at:"2026-01-0"+(1+i)+"T12:00:00Z",
  }));
  await overlay(page,state=>state.runs.unshift(...runs));
  await page.route("**/api/chats/"+chat.id,async route=>{
    const response=await route.fetch({headers:{...route.request().headers(),"if-none-match":""}});
    const detail=await response.json();
    await route.fulfill({response,headers:{...response.headers(),etag:""},json:{...detail,runs}});
  });
  await page.route("**/api/providers/*/commands*",r=>r.fulfill({json:{commands:[
    {name:"Status",invocation:"/status",description:"Session status",kind:"command"},
  ]}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  const message=page.getByRole("textbox",{name:"Message",exact:true});
  await message.fill("/peer-review");
  await expect(page.getByRole("option",{name:/peer-review/})).toHaveAttribute("aria-disabled","false");
  await message.press("Enter");
  const dialog=page.getByRole("dialog",{name:"Request independent review"});
  await expect(dialog.getByLabel("Run to review")).toHaveValue("review-source-1");
  await dialog.getByLabel("Run to review").selectOption("review-source-0");
  await dialog.getByRole("combobox",{name:"Reviewer",exact:true}).selectOption("claude");
  await page.route("**/api/runs/review-source-0/review",r=>r.fulfill({json:{id:"requested-review"}}));
  const requested=page.waitForRequest("**/api/runs/review-source-0/review");
  await dialog.getByRole("button",{name:"Request review",exact:true}).click();
  expect((await requested).postDataJSON()).toMatchObject({provider:"claude"});
  await expect(dialog).toHaveCount(0);
  const attached={name:"note.txt",mimeType:"text/plain",buffer:Buffer.from("Example.\n")};
  await page.getByLabel("Choose files to attach").setInputFiles(attached);
  await expect(page.getByText("note.txt",{exact:true})).toBeVisible();
  await message.click();
  await message.fill("/status");
  await expect(message).toBeFocused();
  await expect(page.getByRole("option",{name:/status.*Codex/})).toBeVisible();
  await message.press("Enter");
  await expect(page.getByRole("alert").filter({hasText:"Remove attachments"})).toBeVisible();
  await expect(page.getByText("note.txt",{exact:true})).toBeVisible();
  await expect(message).toHaveValue("/status");
});

test("slash commands keep host actions usable when discovery fails and discard late capabilities", async ({page,workspace}) => {
  await overlay(page,state=>{
    state.preferences.provider="codex";
    state.preferences.model="fixture-gpt";
    state.preferences.effort="high";
    state.providers[0].permission_modes=["auto","ask","full"];
  });
  let release!: () => void;
  const waitFirst = new Promise<void>(resolve=>{release=resolve;});
  let started!: () => void;
  const firstStarted = new Promise<void>(resolve=>{started=resolve;});
  let calls=0;
  let queried = new URLSearchParams();
  await page.route("**/api/providers/codex/commands*",async r=>{
    calls++;
    queried = new URL(r.request().url()).searchParams;
    const first=calls===1;
    if(first){started();await waitFirst;}
    const name=first ? "old-mode" : "current-mode";
    await r.fulfill({json:{commands:[{name,invocation:"/"+name,kind:"command"}]}});
  });
  await page.route("**/api/providers/claude/commands*",r=>r.fulfill({json:{commands:[],detail:"Reconnect Claude to check its commands."}}));
  await page.goto(workspace.url);
  const message=page.getByRole("textbox",{name:"Message",exact:true});
  const list=page.getByRole("listbox",{name:"Chat commands"});
  try {
    await message.fill("/");
    await firstStarted;
    expect(queried.get("model")).toBe("fixture-gpt");
    expect(queried.get("effort")).toBe("high");
    await expect(list.getByRole("option",{name:/watch.*Chaathans/})).toBeVisible();
    await page.getByRole("button",{name:"Chat permissions: Auto"}).click();
    const permission=page.getByRole("dialog",{name:"Chat permissions"});
    await permission.getByRole("radio",{name:"Ask"}).check();
    await permission.getByRole("button",{name:"Apply"}).click();
    await expect(permission).toBeHidden();
    await message.click();
    await expect(list.getByRole("option",{name:/current-mode/})).toBeVisible();
    const older=page.waitForResponse(r=>r.url().includes("/codex/commands"));
    release();await older;
    await expect(list.getByRole("option",{name:/old-mode/})).toHaveCount(0);
    await page.getByRole("button",{name:/^Coding agent:/}).click();
    const agents=page.getByRole("dialog",{name:"Choose agent and model"});
    await agents.getByRole("button",{name:"Claude",exact:true}).click();
    await agents.getByRole("button",{name:"Use selection"}).click();
    await expect(agents).toBeHidden();
    await message.click();
    await expect(page.getByText("Reconnect Claude to check its commands.")).toBeVisible();
    await expect(list.getByRole("option",{name:/current-mode/})).toHaveCount(0);
    await list.getByRole("option",{name:/watch.*Chaathans/}).click();
    await expect(page.getByRole("dialog",{name:"Schedule a task"})).toBeVisible();
  } finally {release();}
});

test("GitHub Watcher groups personal work, filters GitHub search, remembers the account and opens project chats",async({page,workspace},info)=>{
  const prefix = "/api/builtins/github-watcher";
  await page.goto(workspace.url);
  expect((await page.request.patch(origin(page)+prefix,{data:{enabled:true}})).ok()).toBeTruthy();
  let login="widget-dev";
  let setupStatus="ready";
  const setup=()=>({status:setupStatus,account:setupStatus==="ready"?login:null});
  await page.route("**"+prefix+"/setup",route=>route.fulfill({json:setup()}));
  const titles:Record<string,string[]> = {
    authored:["Add async iteration to the client","Document pagination for release 2.1","Handle a missing response header"],
    assigned:["Check nested query parameters","Update the release installation guide"],
    reviews:["Support a new extraction endpoint","Use a stable API fixture"],
    "mentions-pr":["Avoid empty responses in the query builder"],
    "mentions-issue":["Surface the retry interval on quota errors","Support embedded metadata in CSV exports"],
  };
  const queries:URLSearchParams[]=[];
  await page.route("**"+prefix+"/items?*",route=>{
    const params=new URL(route.request().url()).searchParams;
    queries.push(params);
    const view=params.get("view")!;
    const kind=params.get("kind")!;
    const key=view==="mentions"?view+"-"+kind:view;
    const rows=(titles[key] || []).filter(name=>name.toLowerCase().includes(params.get("search")!.toLowerCase()));
    const second=params.get("page")==="2";
    const items=(second?["Follow-up review across clients"]:rows).map((title,i)=>({repository:"widget/sdk",number:10+i,kind,title,
      url:"https://github.com/widget/sdk/"+(kind==="pr"?"pull":"issues")+"/"+(10+i),author:"teammate",state:"open",draft:key==="authored"&&i===2,comments:3,labels:["sdk"],updated_at:new Date(Date.now()-(i+1)*3600000).toISOString()}));
    return route.fulfill({json:{...setup(),items,total:items.length,page:second?2:1,next_page:key==="authored"&&!second?2:null}});
  });
  await page.goto(origin(page)+"/#/github-watcher");
  await page.reload();
  const main=page.getByRole("main");
  await expect(main.getByRole("button",{name:/Add async iteration/})).toBeVisible();
  await expect(main.locator(".gw-column")).toHaveCount(5);
  await expect(main.getByRole("region",{name:"Issue mentions"}).getByText("Support embedded metadata in CSV exports",{exact:false})).toBeVisible();
  await page.setViewportSize({width:1600,height:930});
  await expect.poll(()=>main.locator(".gw-grid").evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(" ").length)).toBe(3);
  const searchGap = () => main.locator(".gw-search").evaluate(el=>{
    const input=el.querySelector("input")!;
    return input.getBoundingClientRect().left+parseFloat(getComputedStyle(input).paddingLeft)-el.querySelector("svg")!.getBoundingClientRect().right;
  });
  expect(await searchGap()).toBeGreaterThanOrEqual(6);
  await page.screenshot({path:info.outputPath("github-watcher-filled.png")});
  await page.emulateMedia({colorScheme:"dark"});
  expect(await searchGap()).toBeGreaterThanOrEqual(6);
  await page.screenshot({path:info.outputPath("github-watcher-dark.png")});
  await page.emulateMedia({colorScheme:"light"});
  await main.getByRole("button",{name:"Next page of Pull requests you opened"}).click();
  await expect(main.getByRole("button",{name:/Follow-up review across clients/})).toBeVisible();
  await main.getByRole("button",{name:"Previous page of Pull requests you opened"}).click();
  await main.getByRole("button",{name:"Filters",exact:true}).click();
  await main.getByLabel("Repository",{exact:true}).fill("incorrect");
  await main.getByRole("button",{name:"Apply filters"}).click();
  await expect(main.getByRole("alert")).toContainText("owner/name");
  await main.getByLabel("Repository",{exact:true}).fill("widget/sdk");
  const ownerField=main.getByLabel("Organization or user");
  await ownerField.fill("widget-dev/");
  await main.getByRole("button",{name:"Apply filters"}).click();
  await expect(main.getByRole("alert")).toContainText("belongs to the selected owner");
  await ownerField.fill("bad/account");
  await main.getByRole("button",{name:"Apply filters"}).click();
  await expect(main.getByRole("alert")).toContainText("organization or username");
  await ownerField.fill("Widget/");
  await main.getByLabel("Sort by").selectOption("comments");
  await main.getByLabel("Search titles").fill("pagination");
  await ownerField.press("Enter");
  await expect(main.getByRole("button",{name:/Document pagination/})).toBeVisible();
  await expect(main.getByText("No matches for these filters.")).toHaveCount(4);
  await expect.poll(()=>new Set(queries.filter(q=>q.get("owner")==="widget" && q.get("repository")==="widget/sdk").map(q=>q.get("view")+"/"+q.get("kind"))).size).toBe(5);
  expect(queries.some(q=>q.get("repository")==="widget/sdk"&&q.get("sort")==="comments"&&q.get("search")==="pagination")).toBe(true);
  await page.reload();
  await expect(main.getByLabel("Search titles")).toHaveValue("pagination");
  await main.getByRole("button",{name:/^Filters.*widget\//}).click();
  await expect(ownerField).toHaveValue("widget");
  await expect(main.getByLabel("Repository",{exact:true})).toHaveValue("widget/sdk");
  await page.screenshot({path:info.outputPath("github-watcher-owner-filter.png")});
  const repoFolder=join(workspace.dir,"widget-sdk");
  await mkdir(repoFolder);
  const project=await post(page,"/api/projects",{path:repoFolder});
  const chat=await post(page,"/api/chats",{project_id:project.id,title:"Plan pagination changes"});
  await page.route("**"+prefix+"/projects?*",r=>r.fulfill({json:{matches:[project]}}));
  let opened:Json|null=null;
  await page.route("**"+prefix+"/open",r=>{opened=r.request().postDataJSON();return r.fulfill({json:{status:"opened",chat,project}});});
  await main.getByRole("button",{name:/Document pagination/}).click();
  const dialog=page.getByRole("dialog");
  await expect(dialog.getByRole("combobox",{name:"Project",exact:true})).toHaveValue(project.id);
  await expect(dialog.getByRole("link",{name:"widget/sdk#10"})).toHaveAttribute("href","https://github.com/widget/sdk/pull/10");
  await dialog.getByRole("button",{name:"Open project chat"}).click();
  await expect(page).toHaveURL(new RegExp(chat.id));
  expect(opened).toMatchObject({repository:"widget/sdk",kind:"pr",number:10,project_id:project.id});
  login="different-dev";
  await page.goto(origin(page)+"/#/github-watcher");
  await expect(main.getByLabel("Search titles")).toHaveValue("");
  await main.getByRole("button",{name:"Filters",exact:true}).click();
  await expect(ownerField).toHaveValue("");
  await page.setViewportSize({width:390,height:844});
  await expect.poll(()=>main.locator(".gw-grid").evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(" ").length)).toBe(1);
  await expect.poll(()=>main.locator(".github-watcher").evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  await page.screenshot({path:info.outputPath("github-watcher-narrow.png")});
});

test("GitHub Watcher handles missing gh, expired login and issue drafts with explicit publication",async({page,workspace},info)=>{
  await page.goto(workspace.url);
  const prefix = "/api/builtins/github-watcher";
  const apiRoot=origin(page)+prefix;
  expect((await page.request.patch(apiRoot,{data:{enabled:true}})).ok()).toBeTruthy();
  let status="missing_cli";
  const setup=()=>({status,account:status==="ready"?"dev":null,...(status==="signed_out"?{
    setup_action:{id:"gh.signin",command:"gh auth login --hostname github.com",runnable:true},
  }:{})});
  await page.route("**"+prefix+"/setup",r=>r.fulfill({json:setup()}));
  let reads=0;
  await page.route("**"+prefix+"/items?*",r=>{reads++;return r.fulfill({json:{...setup(),items:[],total:0,page:1,next_page:null}});});
  const saved:Json={id:"draft-1",title:"",body:"",status:"pending"};
  const rows:Json[]=[];
  let published=0;
  await page.route("**/api/project-picker/repositories?*",r=>r.fulfill({json:[]}));
  await page.route("**"+prefix+"/issues/drafts",r=>{
    if(r.request().method()==="GET")return r.fulfill({json:{drafts:rows}});
    Object.assign(saved,r.request().postDataJSON());rows.push(saved);return r.fulfill({json:saved});
  });
  await page.route("**"+prefix+"/issues/drafts/draft-1/confirm",r=>{published++;Object.assign(saved,{status:"created",number:12});return r.fulfill({json:saved});});
  await page.route("**"+prefix+"/projects?*",r=>r.fulfill({json:{matches:[]}}));
  await page.goto(origin(page)+"/#/github-watcher");
  await page.reload();
  const main=page.getByRole("main");
  await expect(main.getByRole("link",{name:"Install GitHub CLI"})).toHaveAttribute("href","https://cli.github.com/");
  await page.screenshot({path:info.outputPath("github-watcher-missing-cli.png")});
  expect(reads).toBe(0);
  status="signed_out";await main.getByRole("button",{name:"Check again"}).click();
  await expect(main.getByText("gh auth login --hostname github.com")).toBeVisible();
  await expect(main.getByRole("button",{name:"Copy command"})).toBeVisible();
  expect(reads).toBe(0);
  status="ready";await main.getByRole("button",{name:"Check again"}).click();
  await expect(main.getByText("No open items.")).toHaveCount(5);
  await main.getByRole("button",{name:"New issue",exact:true}).click();
  let dialog=page.getByRole("dialog");
  await dialog.getByLabel("GitHub repository").fill("widget/sdk");
  await dialog.getByLabel("Issue title").fill("Return an empty page");
  await dialog.getByLabel("Description").fill("Preserve the pagination cursor.");
  await dialog.getByRole("button",{name:"Save draft"}).click();
  await expect(dialog.getByText("Return an empty page",{exact:true})).toBeVisible();
  expect(published).toBe(0);
  await dialog.getByRole("button",{name:"Close",exact:true}).click();
  await main.getByRole("button",{name:"Issue drafts"}).click();
  dialog=page.getByRole("dialog");
  await dialog.getByRole("button",{name:/Return an empty page/}).click();
  await dialog.getByRole("button",{name:"Publish issue to GitHub"}).click();
  await expect(dialog.getByRole("link",{name:"Open issue on GitHub"})).toHaveAttribute("href","https://github.com/widget/sdk/issues/12");
  expect(published).toBe(1);
  await dialog.getByRole("button",{name:"Open project chat"}).click();
  await expect(dialog.getByRole("combobox",{name:"Project",exact:true})).toBeVisible();
  await dialog.getByLabel("Project",{exact:true}).selectOption("clone");
  await expect(dialog.getByRole("button",{name:"Open project chat"})).toBeDisabled();
  await dialog.getByLabel("New checkout path").fill(join(workspace.dir,"clone"));
  await expect(dialog.getByRole("button",{name:"Open project chat"})).toBeEnabled();
});

test("GitHub Watcher pauses refresh when hidden and recovers search and uncertain publication independently",async({page,workspace})=>{
  await page.goto(workspace.url);
  const prefix="/api/builtins/github-watcher";
  await page.request.patch(origin(page)+prefix,{data:{enabled:true}});
  let setups=0,posts=0;
  const ready={status:"ready",account:"widget-dev"};
  let status="pending";
  const receipt=()=>({id:"uncertain",repository:"widget/sdk",title:"Check timestamps",body:"",status});
  await page.route("**"+prefix+"/setup",r=>{setups++;return r.fulfill({json:ready});});
  await page.route("**"+prefix+"/items?*",r=>{
    const query=new URL(r.request().url()).searchParams;
    const view=query.get("view");
    if(view==="reviews" && query.get("refresh")!=="true")return r.fulfill({json:{status:"rate_limited",retry_after:90,items:[],page:1}});
    return r.fulfill({json:{...ready,items:[],total:0,page:1,incomplete:view==="assigned",message:"Authorize this organization with SSO."}});
  });
  await page.route("**"+prefix+"/issues/drafts",r=>r.fulfill({json:{drafts:[receipt()]}}));
  await page.route("**"+prefix+"/issues/drafts/uncertain/confirm",r=>{posts++;status="unconfirmed";return r.abort("failed");});
  await page.clock.install();
  await page.goto(origin(page)+"/#/github-watcher");
  await page.reload();
  const main=page.getByRole("main");
  const reviews=main.getByRole("region",{name:"Requested reviews"});
  await expect(reviews).toContainText("Try again in 2 min.");
  await expect(main.getByText("Authorize this organization with SSO.")).toBeVisible();
  await reviews.getByRole("button",{name:"Retry",exact:true}).click();
  await expect(reviews).toContainText("No open items.");
  await page.evaluate(()=>Object.defineProperty(document,"visibilityState",{value:"hidden",configurable:true}));
  const before=setups;
  await page.clock.fastForward(310000);
  expect(setups).toBe(before);
  await page.evaluate(()=>{Object.defineProperty(document,"visibilityState",{value:"visible",configurable:true});document.dispatchEvent(new Event("visibilitychange"));});
  await expect.poll(()=>setups).toBeGreaterThan(before);
  await main.getByRole("button",{name:"Issue drafts"}).click();
  const dialog=page.getByRole("dialog");
  await dialog.getByRole("button",{name:/Check timestamps/}).click();
  await dialog.getByRole("button",{name:"Publish issue to GitHub"}).click();
  await expect(dialog.getByRole("button",{name:"Publish issue to GitHub"})).toHaveCount(0);
  await dialog.getByRole("button",{name:"Check publication status"}).click();
  await expect(dialog.getByRole("link",{name:"Check the repository’s issues"})).toHaveAttribute("href","https://github.com/widget/sdk/issues");
  expect(posts).toBe(1);
});

test("Suggestions explains paused discovery and shows where cross-project drafts will open", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const setup = await Promise.all(["Source SDK", "Release tools"].map(async name => {
    const folder = join(workspace.dir,name);
    await mkdir(folder);
    return post(page,"/api/projects",{name,path:folder});
  }));
  const [src,dst] = setup;
  const sourceChat = await post(page,"/api/chats",{project_id:src.id,title:"Format comparison"});
  let level = "medium", enabled = true, populated = false;
  const suggestionsUrl = origin(page) + "/#/suggestions?project=" + src.id;
  await overlay(page,state => {
    state.preferences.initiative = level;
    state.preferences.auto_suggestions = enabled;
    if (populated) state.suggestions = [dst.id,null].map((project_id,i) => ({
      id:"scope-"+i, kind:"research", status:"pending", title:i ? "Compare the saved notes" : "Check the release",
      reason:"The format changed.", prompt:"Compare versions", project_id, chat_id:null,
      sources:[{kind:"chat",id:sourceChat.id,title:sourceChat.title}],
    }));
  });
  await page.goto(suggestionsUrl);
  await expect(page.getByText(/Finish a chat to give Chaathans work/)).toBeVisible();
  level = "no";
  await page.reload();
  await expect(page.getByText("Workspace initiative is off. Automatic suggestions are paused.")).toBeVisible();
  await expect(page.getByRole("button",{name:"Workspace settings"})).toBeVisible();
  enabled = false;
  await page.reload();
  await expect(page.getByText("Automatic suggestions are off.")).toBeVisible();
  populated = true;
  await page.reload();
  await expect(page.getByText("Automatic suggestions are off.")).toBeVisible();
  await expect(page.getByText("Draft in Release tools")).toBeVisible();
  await expect(page.getByText("Draft in One-off chats")).toBeVisible();
  await expect(page.getByRole("link",{name:/Chat · Format comparison/})).toHaveCount(2);
});

test("button colors style actions and preserve navigation, disabled and icon controls", async ({page,workspace}) => {
  await page.goto(workspace.url);
  await page.goto(origin(page) + "/#/new");
  const message = page.getByRole("textbox", {name:"Message", exact:true});
  const send = page.locator(".composer button.send");
  const navigation = page.locator(".sidebar button[title='New chat']");
  const icon = page.locator(".workbar button.icon:visible").first();
  const paint = (element: Locator) => element.evaluate(node => {
    const style = getComputedStyle(node);
    return [style.backgroundColor, style.backgroundImage, style.boxShadow, style.color];
  });
  await expect(message).toBeVisible();
  await expect(send).toBeDisabled();
  const before = await Promise.all([navigation, icon, send].map(paint));
  const ext = await post(page, "/api/extensions", {kind:"style", name:"Coral actions", config:{button_accent:"#ff7f50"}});
  await page.reload();
  await expect(page.locator('link[href*="' + ext.id + '/style.css"]')).toBeAttached();
  await message.fill("Draft a release note");
  await expect(send).toHaveCSS("background-color","rgb(255, 127, 80)");
  await expect(send).toHaveCSS("color","rgb(0, 0, 0)");
  expect(await Promise.all([navigation, icon].map(paint))).toEqual(before.slice(0,2));
  await message.fill("");
  expect(await paint(send)).toEqual(before[2]);

  // Existing approved styles often used :is(button,[role=button]) plus !important.
  await post(page,"/api/extensions",{kind:"style",name:"Legacy highlights",config:{
    css:'.shell :is(button,[role="button"],[type="button"]):not(:disabled){background:linear-gradient(90deg,hotpink,cyan)!important;color:black!important} .shell button:focus-visible{outline-color:lime}',
  }});
  await page.reload();
  await message.fill("Draft a release note");
  await expect(send).toHaveCSS("background-image",/linear-gradient/);
  expect(await Promise.all([navigation, icon].map(paint))).toEqual(before.slice(0,2));
  await page.setViewportSize({width:390,height:740});
  await expect(send).toBeInViewport();
  await expect(send).toHaveCSS("background-image",/linear-gradient/);
  const fits = await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth);
  expect(fits).toBe(true);
});

test("a completed handoff downloads its file from the originating chat", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page, "/api/chats", {title:"Local handoff"});
  const folder = join(workspace.dir, "state", "task-workspaces", chat.id, "workspace", "review");
  await mkdir(folder, {recursive:true});
  const body = "Reviewed local change\n";
  await writeFile(join(folder, "PR draft.md"), body);
  await overlay(page, () => {});
  await writeFile(join(folder, "PR#1.md"), "Literal number sign");
  const message = {id:"handoff", role:"assistant",
    content:"[PR draft](task-files/review/PR%20draft.md#testing) and [Numbered file](task-files/review/PR%231.md)", created_at:stamp};
  await page.route("**/api/chats/" + chat.id, route => route.fulfill({json:{...chat, messages:[message], runs:[]}}));
  await page.goto(origin(page) + "/#/chat?id=" + chat.id);
  const link = page.getByRole("link", {name:"PR draft"});
  await expect(link).toBeVisible();
  await expect(link).toHaveAttribute("download", "PR draft.md");
  const numbered = page.getByRole("link", {name:"Numbered file"});
  await expect(numbered).toHaveAttribute("download", "PR#1.md");
  const file = await page.request.get(new URL((await numbered.getAttribute("href"))!, page.url()).href);
  expect(await file.text()).toBe("Literal number sign");
  const [download] = await Promise.all([page.waitForEvent("download", {timeout:8000}), link.click()]);
  expect(download.suggestedFilename()).toBe("PR draft.md");
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream!) chunks.push(Buffer.from(chunk));
  expect(Buffer.concat(chunks).toString()).toBe(body);
});

test("earlier reviewer images use the reviewing run's project", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Project images"});
  const writer = run({id:"writer",chat_id:chat.id,final_message_id:"answer"});
  const peer = run({id:"review",chat_id:chat.id,project_id:"sample",origin:"review",reviewer_name:"Reviewer",
    review_of:writer.id,review_outcome:"assessed",final_message_id:"report"});
  const runs = [writer,peer];
  const messages = [
    {id:"answer",role:"assistant",run_id:writer.id,content:"See chart.",created_at:stamp},
    {id:"early",role:"assistant",run_id:peer.id,content:"![Result](figure.png)",created_at:stamp},
    {id:"report",role:"assistant",run_id:peer.id,content:"Reviewed.",created_at:stamp},
  ];
  await overlay(page,s=>{s.runs=runs;});
  const png = await page.evaluate(() => document.createElement("canvas").toDataURL().split(",")[1]);
  await page.route("**/api/projects/sample/screenshot?path=figure.png", route =>
    route.fulfill({body:Buffer.from(png,"base64"),contentType:"image/png"}));
  await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,runs,messages}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const review = page.locator(".review-report");
  await review.getByRole("button",{name:"View",exact:true}).click();
  await review.getByText("Earlier reviewer messages").click();
  await expect(review.getByRole("button",{name:"Preview Result"})).toBeVisible();
});

test("a watch result keeps two reviewer reports folded and opens either review alongside the writer", async ({page, workspace}, info) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Weekly release check"});
  const writer = run({id:"release-writer", chat_id:chat.id, origin:"watch", watch_kind:"schedule", final_message_id:"release-final"});
  const peers = ["Opus", "Neon"].map((name, i) => run({id:"peer-"+i, chat_id:chat.id, origin:"review",
    provider:"codex", reviewer_name:name, review_of:writer.id, review_outcome:"assessed", final_message_id:"report-"+i,
    ...(i === 0 ? {review_summary:"The release date checks out."} : {})}));
  const messages = [{id:"release-final",role:"assistant",run_id:writer.id,content:"The release landed on Tuesday.",created_at:stamp},
    ...peers.map((r,i) => ({id:"report-"+i,role:"assistant",run_id:r.id,created_at:stamp,
      content:(i === 0 ? "The release date checks out." : "**Verdict:** One link needs updating.")+"\n\n## Source checks\n\nVerified appendix "+i}))];
  const runs: Json[] = [writer,...peers];
  const schedule: Json = {id:"release-watch",kind:"schedule",name:"Weekly release check",chat_id:chat.id,enabled:true,
    last_run_id:"release-trigger",current_recovered_report_ids:[writer.id]};
  await overlay(page,s=>{
    s.runs=runs;
    s.watches=[schedule];
  });
  await page.route("**/api/chats/"+chat.id,r=>r.fulfill({json:{...chat,runs,messages}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const reports = page.getByRole("region",{name:"Independent reviews"});
  const opus = reports.locator(".review-report").filter({has:page.getByText("Opus",{exact:true})});
  const neon = reports.locator(".review-report").filter({has:page.getByText("Neon",{exact:true})});
  await expect(page.getByRole("heading",{name:"Watch result"})).toBeVisible();
  await expect(neon.locator(".review-preview")).toHaveText("One link needs updating.");
  for (const width of [1280,390]) {
    await page.setViewportSize({width,height:850});
    await expect(page.getByRole("heading",{name:"Source checks"})).toHaveCount(0);
    await opus.getByRole("button",{name:"View",exact:true}).click();
    await expect(opus.getByText("Verified appendix 0")).toBeVisible();
    await expect(neon.getByRole("button",{name:"View",exact:true})).toHaveAttribute("aria-expanded","false");
    await opus.getByRole("button",{name:"Hide",exact:true}).click();
    await neon.getByRole("button",{name:"View in sidebar"}).click();
    const panel = page.getByRole(width === 390 ? "dialog" : "complementary",{name:"Inspector"});
    await expect(panel.getByText("Verified appendix 1")).toBeVisible();
    if (width > 600) await expect(page.getByText("The release landed on Tuesday.",{exact:true})).toBeVisible();
    await page.screenshot({path:info.outputPath("reviews-"+width+".png")});
    await panel.getByRole("button",{name:"Close inspector"}).click();
    await expect(neon.getByRole("button",{name:"View in sidebar"})).toBeFocused();
  }
  const revision = run({id:"release-revision",chat_id:chat.id,origin:"watch",watch_kind:"schedule",
    revision_of:writer.id,final_message_id:"corrected-result"});
  Object.assign(writer,{revision_run_id:revision.id});
  runs.push(revision);
  messages.push({id:"corrected-result",role:"assistant",run_id:revision.id,created_at:stamp,content:"Corrected release link."});
  await page.reload();
  await expect(page.getByRole("heading",{name:"Revised result"})).toBeVisible();
  const original = page.locator("details.earlier-watch-result");
  await expect(original).not.toHaveAttribute("open","");
  await expect(original.getByText("The release landed on Tuesday.",{exact:true})).toBeHidden();
  await expect(page.locator('[data-message-id="corrected-result"] + .result-reviews')).toHaveCount(1);
  await expect(reports.locator(".review-report")).toHaveCount(2);

  Object.assign(revision,{proactive_outdated:"A newer schedule occurrence started."});
  await page.reload();
  await expect(page.getByRole("heading",{name:"Watch result"})).toBeVisible();
  await expect(page.getByText("The release landed on Tuesday.",{exact:true})).toBeVisible();
  await expect(page.locator('[data-message-id="release-final"] + .result-reviews')).toHaveCount(1);
  await expect(page.getByRole("heading",{name:"Outdated revision"})).toBeVisible();
  await expect(page.getByText("Corrected release link.",{exact:true})).toBeVisible();

  // Retrying a schedule reuses the writer ID. Reviews still belong to the
  // packet they assessed, even if a new report has the same writer.
  Object.assign(writer,{watch_id:schedule.id,source_run_id:schedule.last_run_id,revision_run_id:null,owner_retried:true,review_digest:null});
  Object.assign(peers[0],{review_digest:"earlier",auto_review:true,review_changes_requested:true});
  await page.reload();
  await expect(page.getByText("The release landed on Tuesday.",{exact:true})).toBeVisible();
  await expect(reports).toHaveCount(0);
  await expect(page.getByText("Verified appendix 0")).toBeVisible();
  Object.assign(writer,{review_digest:"latest"});
  Object.assign(peers[1],{review_digest:"latest"});
  await page.reload();
  await expect(neon.locator(".review-preview")).toHaveText("One link needs updating.");
  await expect(reports.locator(".review-report")).toHaveCount(1);
  await expect(page.getByText("Verified appendix 0")).toBeVisible();
  const resolve = page.getByRole("button",{name:"Resolve review feedback"});
  await expect(resolve).toHaveCount(0);
  Object.assign(peers[0],{status:"running"});
  Object.assign(peers[1],{auto_review:true,review_changes_requested:true});
  await page.reload();
  await expect(resolve).toBeVisible();

  // Editing the instructions keeps the occurrence and its feedback in history.
  delete schedule.current_recovered_report_ids;
  await page.reload();
  await expect(neon.locator(".review-preview")).toHaveText("One link needs updating.");
  await expect(resolve).toHaveCount(0);
});

test("a repaired schedule keeps outdated feedback in history before a retry", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Daily report"});
  const writer = run({id:"daily",chat_id:chat.id,origin:"watch",watch_kind:"schedule",watch_id:"schedule",
    status:"failed",stop_reason:"provider_error",summary:"Copilot failed.",final_message_id:"failure"});
  const peer = run({id:"peer",chat_id:chat.id,origin:"review",review_of:writer.id,auto_review:true,
    review_outcome:"assessed",review_changes_requested:true,final_message_id:"feedback",
    proactive_outdated:"The original scheduled report failed."});
  const runs = [writer,peer];
  const messages = [
    {id:"failure",role:"assistant",mode:"run_failure",run_id:writer.id,content:writer.summary,created_at:stamp},
    {id:"feedback",role:"assistant",run_id:peer.id,content:"Old report feedback.",created_at:stamp},
  ];
  await overlay(page,s=>{
    s.runs=runs;
    s.watches=[{id:"schedule",kind:"schedule",name:"Daily report",chat_id:chat.id,enabled:true}];
  });
  await page.route("**/api/chats/"+chat.id,r=>r.fulfill({json:{...chat,runs,messages}}));
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const transcript = page.getByRole("region",{name:"Chat transcript"});
  await expect(transcript.getByText("Copilot failed.",{exact:true})).toBeVisible();
  await expect(page.getByRole("region",{name:"Independent reviews"})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"Resolve review feedback"})).toHaveCount(0);
  await expect(transcript.getByText("Old report feedback.",{exact:true})).toBeVisible();
});

test("history dots reach every turn across a slow 250-turn import and stay bounded", async ({page,workspace}, info) => {
  await page.goto(workspace.url);
  const chat = await post(page,"/api/chats",{title:"Release review"});
  const messages = Array.from({length:500},(_,i) => ({
    id:"archived-"+i, role:i%2 ? "assistant":"user", imported:true, created_at:stamp,
    content:i%2 ? "Review completed.\n\n```ts\nconst attempt = "+i+";\n```" : "Check release "+(1+i/2),
  }));
  const detail = {...chat, messages, runs:[], native_import:{provider:"codex",session_id:"hundreds",can_resume:true}};
  let first = true;
  await page.route("**/api/chats/"+chat.id, async route => {
    if (first) {
      first = false;
      await new Promise(resolve => setTimeout(resolve,900));
    }
    await route.fulfill({json:detail});
  });
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  const nav = page.getByRole("navigation",{name:"Chat history"});
  const dots = nav.locator(".history-dot");
  const transcript = page.getByRole("region",{name:"Chat transcript"});
  const message = (n:number) => transcript.locator('[data-message-id="archived-'+n+'"]');
  await expect(message(499)).toBeInViewport();
  expect(await dots.count()).toBeLessThan(32);
  const frameSize = await page.addStyleTag({content:".transcript-scroll { flex:none!important; height:536px!important; }"});
  await expect.poll(() => nav.evaluate(el => el.clientHeight)).toBe(536);
  const targetHeight = await page.evaluate(() => matchMedia("(pointer:coarse), (hover:none), (any-pointer:coarse)").matches ? 44 : 32);
  expect(await dots.first().evaluate(el => el.getBoundingClientRect().height)).toBeGreaterThanOrEqual(targetHeight);
  await dots.nth(2).focus();
  await frameSize.evaluate(el => { el.textContent = ".transcript-scroll { flex:none!important; height:156px!important; }"; });
  await expect.poll(() => nav.evaluate(el => el.clientHeight)).toBe(156);
  await expect(dots.nth(1)).toBeFocused();
  await dots.last().focus();
  await expect(nav.getByRole("tooltip")).toContainText("Turn 250 of 250");
  await frameSize.evaluate(el => { el.textContent = ".transcript-scroll { flex:none!important; height:536px!important; }"; });
  await expect.poll(() => nav.evaluate(el => el.clientHeight)).toBe(536);
  await expect(dots.last()).toBeFocused();
  await expect(nav.getByRole("tooltip")).toContainText("Turn 250 of 250");
  await dots.nth(2).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menu",{name:"Choose a turn"})).toBeVisible();
  // The former trigger disappears when a shorter viewport regroups these turns.
  await frameSize.evaluate(el => { el.textContent = ".transcript-scroll { flex:none!important; height:156px!important; }"; });
  await expect.poll(() => nav.evaluate(el => el.clientHeight)).toBe(156);
  await expect(page.getByRole("menu",{name:"Choose a turn"})).toBeHidden();
  await expect(dots.nth(1)).toBeFocused();
  await frameSize.evaluate(el => el.remove());
  await expect.poll(() => nav.evaluate(el => el.clientHeight)).toBeGreaterThan(156);
  // A swipe beginning on a dot must pan the transcript, including on touch screens.
  if (page.context().browser()?.browserType().name() === "chromium") {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send("Emulation.setTouchEmulationEnabled", {enabled:true});
    try {
      const box = (await nav.boundingBox())!;
      const before = await transcript.evaluate(el => el.scrollTop);
      const touch = (type:"touchStart"|"touchMove"|"touchEnd", offset:number) =>
        cdp.send("Input.dispatchTouchEvent", {type, touchPoints:type === "touchEnd" ? [] :
          [{x:box.x+box.width/2, y:box.y+box.height/3+offset}]});
      await touch("touchStart",0);
      for (const dy of [25,50,80,110]) await touch("touchMove",dy);
      await touch("touchEnd",110);
      await expect.poll(()=>transcript.evaluate(el=>el.scrollTop)).toBeLessThan(before-20);
    } finally {
      await cdp.detach();
    }
  }
  await expect(message(0)).toHaveCount(0);
  await dots.first().hover();
  await expect(nav.getByRole("tooltip")).toContainText("Check release 1");
  await nav.getByRole("tooltip").hover();
  await expect(nav.getByRole("tooltip")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(nav.getByRole("tooltip")).toHaveCount(0);
  await dots.first().click();
  await expect(message(0)).toBeFocused();
  await expect(message(0)).toBeInViewport();
  await expect(dots.first()).toHaveAttribute("aria-current","location");
  await expect(transcript.locator("[data-message-id]")).toHaveCount(80);
  await dots.first().focus();
  await expect(nav.getByRole("tooltip")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(nav.getByRole("tooltip")).toHaveCount(0);
  await expect(dots.first()).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(dots.nth(1)).toBeFocused();
  await page.keyboard.press("Enter");
  const choices = page.getByRole("menu",{name:"Choose a turn"});
  await expect(choices).toBeVisible();
  await expect(choices.locator('[role="menuitem"]:not([tabindex="-1"])')).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(dots.nth(1)).toBeFocused();
  const labels = await dots.evaluateAll(buttons=>buttons.map(b=>b.getAttribute("aria-label")!));
  const target = labels.findIndex(label=>{
    const range = label.match(/^Turns (\d+)–(\d+) of 250/);
    return range && Number(range[1]) <= 124 && Number(range[2]) >= 124;
  });
  expect(target).toBeGreaterThan(0);
  await dots.nth(target).click();
  await expect(choices).toBeVisible();
  await page.screenshot({path:info.outputPath("history-turns.png")});
  await choices.getByRole("menuitem").filter({hasText:"Check release 124"}).click();
  await expect(message(246)).toBeFocused();
  await expect(message(246)).toBeInViewport();
  await page.setViewportSize({width:890,height:580});
  await expect(message(246)).toBeInViewport();
  await page.screenshot({path:info.outputPath("long-history.png")});
  await dots.first().focus();
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await expect(transcript).toBeFocused();
  await dots.first().focus();
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await expect(message(498)).toBeInViewport();
  await expect(message(498)).toBeFocused();
  // Removing Jump to latest grows the transcript. Let the rail regroup
  // before reading or clicking a dot that may move during the resize.
  await expect(page.getByRole("button",{name:"Jump to latest"})).toHaveCount(0);
  await expect(nav).toHaveJSProperty("clientHeight",await transcript.evaluate(el=>el.clientHeight));
  const beforeLast = dots.nth(-2);
  await expect(beforeLast).toHaveAttribute("aria-label",/^Turns? (?:\d+–)?249 of 250/);
  const grouped = await beforeLast.getAttribute("aria-haspopup") === "menu";
  await beforeLast.click();
  if (grouped) {
    await expect(choices).toBeVisible();
    await choices.getByRole("menuitem").filter({hasText:"Check release 249"}).click();
  }
  await expect(message(496)).toBeFocused();
  await expect(dots.nth(-2)).toHaveAttribute("aria-current","location");
  await expect(transcript.locator("[data-message-id]")).toHaveCount(80);
  await expect(transcript.getByRole("button",{name:"Show newer messages"})).toHaveCount(0);
  // Hovering a different turn should only temporarily replace the focused preview.
  await dots.last().focus();
  await dots.first().hover();
  await expect(nav.getByRole("tooltip")).toContainText("Check release 1");
  await page.mouse.move(440,270);
  await expect(dots.last()).toBeFocused();
  await expect(nav.getByRole("tooltip")).toContainText("Check release 250");
  // The next chat poll brings in older prompts ahead of the focused turn.
  messages.unshift({...messages[0], id:"earlier-prompt", content:"Earlier question"});
  await expect(dots.last()).toHaveAttribute("aria-label", /^Turn 251 of 251/, {timeout:12000});
  await expect(dots.last()).toBeFocused();
  await expect(nav.getByRole("tooltip")).toContainText("Check release 250");
});

test("compact mode right-aligns PR badges and reveals project actions on hover and focus", async ({page,workspace}, info) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Juniper SDK");
  await mkdir(folder);
  const project = await post(page,"/api/projects",{path:folder});
  const chat = await post(page,"/api/chats",{project_id:project.id,title:"Retry policy"});
  const experiment = await post(page,"/api/chats",{project_id:project.id,title:"Trial run"});
  await page.route("**/api/state",async route=>{
    const data = await (await route.fetch({headers:{"if-none-match":""}})).json();
    Object.assign(data.chats.find((c:{id:string})=>c.id===experiment.id), {
      origin:"watch", watch_kind:"initiative", latest_result_id:"unseen",
    });
    await route.fulfill({json:data});
  });
  await page.route("**/api/chats/"+chat.id+"/pull-request", r=>r.fulfill({json:{chat_linked:true,
    pull_request:{state:"merged",number:50,title:"Retry policy",url:"https://github.com/juniper/sdk/pull/50"}}}));
  await page.getByRole("button",{name:/^Settings/}).click();
  const density = page.getByRole("group",{name:"Interface density"});
  await expect(density.getByRole("button",{name:"Full"})).toHaveAttribute("aria-pressed","true");
  await density.getByRole("button",{name:"Compact"}).click();
  await expect(page.locator("html")).toHaveAttribute("data-density","compact");
  await page.goto(origin(page)+"/#/chat?id="+chat.id);
  await page.reload();
  const sidebar = page.getByLabel("Workspace navigation",{exact:true});
  await expect(page.getByRole("button",{name:"Close tab for Juniper SDK"})).toBeVisible();
  const row = sidebar.getByRole("button",{name:"Retry policy",exact:true});
  const pr = row.getByRole("img",{name:"Merged pull request #50"});
  await expect(pr).toBeVisible();
  const projectRow = sidebar.getByRole("button",{name:"Juniper SDK",exact:true});
  const add = sidebar.getByRole("button",{name:"New chat in Juniper SDK"});
  for (const action of [sidebar.locator(".project-row .disclosure"), projectRow, add]) {
    const box = await action.boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(28);
    expect(box?.height).toBeGreaterThanOrEqual(28);
  }
  await page.mouse.move(760,400);
  await expect(add).toHaveCSS("opacity","0");
  await expect(row.locator(".chat-tree-age")).toBeHidden();
  const gap = () => pr.evaluate(el=>el.closest("button")!.getBoundingClientRect().right-el.getBoundingClientRect().right);
  expect(await gap()).toBeLessThanOrEqual(12);
  const trial = sidebar.getByRole("button",{name:"Trial run",exact:true});
  const center = async (locator:Locator) => {
    const box = (await locator.boundingBox())!;
    return box.x + box.width/2;
  };
  const badgeX = await center(pr);
  expect(await center(trial.locator(".chat-signal"))).toBeCloseTo(badgeX);
  expect(await center(trial.locator(":scope > svg"))).toBeCloseTo(await center(sidebar.locator(".project-row .disclosure")));
  const titleX = (await row.locator(".ellipsis").boundingBox())!.x;
  expect((await trial.locator(".ellipsis").boundingBox())!.x).toBeCloseTo(titleX);
  await page.screenshot({path:info.outputPath("compact.png")});
  await row.hover();
  const actions = sidebar.getByRole("button",{name:"Chat actions for Retry policy",exact:true});
  await expect(actions).toHaveCSS("opacity","1");
  expect(await center(pr)).toBeCloseTo(badgeX);
  const menu = (await actions.boundingBox())!;
  expect(menu.x + menu.width).toBeLessThanOrEqual((await pr.boundingBox())!.x);
  await actions.click();
  await expect(page.getByRole("menuitem",{name:/Rename chat/})).toBeVisible();
  await page.screenshot({path:info.outputPath("compact-actions.png")});
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"More toolbar actions"}).click();
  await expect(page.getByRole("dialog",{name:"More toolbar actions"}).getByRole("button",{name:"Chat settings"})).toBeVisible();
  await page.keyboard.press("Escape");
  await projectRow.hover();
  await expect(add).toHaveCSS("opacity","1");
  await page.mouse.move(760,400);
  await projectRow.focus();
  await expect(add).toHaveCSS("opacity","1");
  await sidebar.getByRole("button",{name:"More",exact:true}).click();
  await expect(page.getByRole("menuitem",{name:"Watches"})).toBeVisible();
  await page.keyboard.press("Escape");
  await sidebar.locator(".sidebar-list-title").hover();
  await sidebar.getByRole("button",{name:"Recent chats",exact:true}).click();
  await expect(sidebar.getByRole("region",{name:"Recent chats"})).toBeVisible();
  const recent = sidebar.getByRole("img",{name:"Merged pull request #50"});
  await expect(recent).toBeVisible();
  for (const title of await sidebar.locator(".recent-chat-copy").all()) {
    expect((await title.boundingBox())!.x).toBeCloseTo(titleX);
  }
  expect(await recent.evaluate(el=>el.closest("button")!.getBoundingClientRect().right-el.getBoundingClientRect().right)).toBeLessThanOrEqual(12);
});
