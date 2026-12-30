import { test as base, expect, type Locator, type Page } from "@playwright/test";
import { tabKey } from "./keyboard";
import { suggestedPrompt } from "../src/suggestedPrompt";
import type { Run } from "../src/types";
import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, mkdir, writeFile, readFile, realpath, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));
const python = resolve(
  root,
  process.platform === "win32"
    ? ".venv/Scripts/python.exe"
    : ".venv/bin/python",
);
const test = base.extend<{ workspace: { url: string; dir: string }; fixtureAgent: boolean | "offline-schedule"; sidebarFixture: boolean; actionFixture:boolean; watchFixture:boolean; fileTrialFixture:boolean; issueFilesFixture:boolean | 'permissions'; timelineFixture:boolean; githubReviewFixture:boolean; memoryFixture:boolean }>({
  fixtureAgent: [false, { option: true }],
  sidebarFixture: [false, { option: true }],
  actionFixture: [false, { option: true }],
  watchFixture: [false, { option: true }],
  fileTrialFixture: [false, { option: true }],
  issueFilesFixture: [false, { option: true }],
  timelineFixture: [false, { option: true }],
  githubReviewFixture: [false, { option: true }],
  memoryFixture: [false, { option: true }],
  workspace: async ({page, fixtureAgent, sidebarFixture, actionFixture, watchFixture, fileTrialFixture, issueFilesFixture, timelineFixture, githubReviewFixture, memoryFixture}, use) => {
    await page.route("**/api/providers/*/options*", route => route.fulfill({json:{source:"unavailable",options:[],detail:"Fixture agent"}}));
    await page.route("**/api/allowances/*", route => route.fulfill({status:503, json:{detail:"No test subscription."}}));
    const dir = await mkdtemp(join(tmpdir(), "Chaathans UI "));
    if (fileTrialFixture) execFileSync(python, ["ui/tests/fixtures/experiment_files.py", dir], {cwd:root});
    if (issueFilesFixture) execFileSync(python, ["ui/tests/fixtures/issue_files.py", dir, String(issueFilesFixture)], {cwd:root});
    if (watchFixture) execFileSync(python, ["ui/tests/fixtures/followup_watches.py", dir], {cwd:root});
    if (actionFixture) execFileSync(python, ["ui/tests/fixtures/interface_actions.py", dir], {cwd: root});
    if (memoryFixture) execFileSync(python, ["ui/tests/fixtures/feedback_memories.py", dir], {cwd:root});
    if (sidebarFixture) execFileSync(python, ["ui/tests/fixtures/sidebar_projects.py", dir], {cwd: root});
    const entry = fixtureAgent || timelineFixture ? ["-c", [
      "from functools import partial",
      "import sys; sys.path.insert(0, 'tests')",
      fixtureAgent === "offline-schedule" ? "from test_provider_signin import ScheduledCopilot as Runtime" : "from test_core_api import Runtime",
      "from chaathans import api, cli",
      ...(timelineFixture ? ["sys.path.insert(0, 'ui/tests/fixtures')", "from timeline_runtime import TimelineRuntime",
        "from pathlib import Path", "runtime = TimelineRuntime(Path(sys.argv[-1]).parent / 'finish-turn')"] : ["runtime = Runtime()"]),
      "api.create_app = partial(api.create_app, runtime=runtime)",
      ...(watchFixture ? ["from chaathans import github_source", "from test_core_upstream import release",
        "import json; github_source.get=lambda *args: (json.dumps(release('1')).encode(), {})"] : []),
      "sys.exit(cli.main())",
    ].join("\n")] : githubReviewFixture ? ["ui/tests/fixtures/github_review.py"] : ["-m", "chaathans.cli"];
    const proc = spawn(
      python,
      [...entry, "serve", "--data-dir", join(dir, "state")],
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
      await page.unrouteAll({behavior: "wait"});
      await page.close();
      lines.close();
      proc.stdin.end();
      await exit;
      await rm(dir, { recursive: true, force: true });
    }
  },
});
test.describe("GitHub review decisions", () => {
  test.use({githubReviewFixture:true});

  async function openReview(page:Page, url:string, inbox = false) {
    await page.goto(url);
    const state = await (await page.request.get(new URL("/api/state",page.url()).href)).json();
    const approval = state.approvals.find((item:{tool:string}) => item.tool === "draft_github_reply");
    const target = inbox ? "#/approvals?id=approval-"+approval.id : "#/chat?id="+approval.chat_id;
    await page.goto(new URL(target,page.url()).href);
    const card = page.getByRole("region",{name:approval.title,exact:true});
    await expect(card).toBeVisible();
    return {approval,card};
  }

  test("a private revision preserves failed input and supersedes the GitHub draft without publishing", async ({page,workspace},info) => {
    const imageRequests:string[] = [];
    await page.route("https://charts.example.test/**",route => {
      imageRequests.push(route.request().url());
      return route.abort();
    });
    const {approval,card} = await openReview(page,workspace.url);
    await expect(card.getByRole("heading",{name:"Coverage gap"})).toBeVisible();
    await expect(card.locator("code").filter({hasText:/^property_token$/})).toBeVisible();
    await expect(card.getByRole("listitem").filter({hasText:"Check the missing date."})).toBeVisible();
    await card.getByRole("button",{name:"Review details"}).click();
    const inspector = page.getByRole("complementary",{name:"Inspector"});
    await expect(inspector.getByRole("heading",{name:"Coverage gap"})).toBeVisible();
    await expect(inspector.getByRole("link",{name:"example/atlas-sdk#83"})).toHaveAttribute("href","https://github.com/example/atlas-sdk/pull/83");
    await expect(inspector.getByRole("link",{name:/test case/})).toHaveAttribute("href",/\/test\.py#L14$/);
    const raw = inspector.locator("details").filter({has:page.getByText("Raw JSON",{exact:true})});
    await expect(raw.locator("pre")).toBeHidden();
    await raw.locator("summary").click();
    expect(JSON.parse(await raw.locator("pre").innerText())).toEqual(approval.value);
    await raw.locator("summary").click();
    await page.screenshot({path:info.outputPath("github-review-preview.png")});
    expect(imageRequests).toEqual([]);
    const instructions = "If maintainer edits are allowed, fix the test locally and show me the diff.";
    const feedback = inspector.getByRole("button",{name:"Give feedback"});
    const note = page.getByRole("textbox",{name:"Private instructions"});
    const send = page.getByRole("button",{name:"Send to agent"});
    await feedback.click();
    await expect(send).toBeDisabled();
    await note.fill(instructions);
    await page.getByRole("button",{name:"Cancel",exact:true}).click();
    await expect(note).toBeHidden();
    const api = new URL("/api/",page.url()).href;
    const saved = async () => {
      const state = await (await page.request.get(api+"state")).json();
      return state.approvals.find((item:{id:string})=>item.id===approval.id);
    };
    expect((await saved()).status).toBe("pending");
    await feedback.click();
    await note.fill(instructions);
    let attempts = 0;
    let release!: () => void;
    const ready = new Promise<void>(resolve => {release = resolve;});
    await page.route("**/api/approvals/"+approval.id+"/request-changes", async route => {
      attempts++;
      if (attempts === 1) return route.fulfill({status:503,json:{detail:"Temporary queue failure"}});
      await ready;
      await route.continue();
    });
    await send.click();
    await expect(page.getByText(/Temporary queue failure/).first()).toBeVisible();
    await expect(note).toHaveValue(instructions);
    expect((await saved()).status).toBe("pending");
    try {
      await send.press("Enter");
      await expect.poll(()=>attempts).toBe(2);
      await page.keyboard.press("Enter");
      expect(attempts).toBe(2);
    } finally { release(); }
    await expect.poll(async ()=>(await saved()).status).toBe("superseded");
    const updated = await saved();
    await expect.poll(async ()=>{
      const run = await (await page.request.get(api+"runs/"+updated.followup_run_id)).json();
      if (run.status==="failed") throw Error(run.error || run.summary || JSON.stringify(run));
      return run;
    },
      {timeout:15000}).toMatchObject({status:"completed",chat_id:approval.chat_id,project_id:approval.project_id,
        github_maintainer_edits:{allowed:true}});
    await page.reload();
    await expect(card.getByText("Feedback sent to agent",{exact:true})).toBeVisible();
    await expect(card.getByRole("button",{name:"Approve and post to GitHub"})).toHaveCount(0);
    const transcript = page.getByRole("region",{name:"Chat transcript"});
    await expect(transcript.getByText(instructions,{exact:true}).first()).toBeVisible();
    await expect(page.getByRole("group",{name:"Pending approvals"}).getByRole("button",{name:"Apply to PR checkout",exact:true})).toBeVisible();
    expect(await readFile(join(workspace.dir,"atlas-sdk","test.py"),"utf8")).not.toContain("property_token");
    expect(JSON.parse(await readFile(join(workspace.dir,"github-writes.json"),"utf8"))).toEqual([]);
  });

  test("Needs you posts the exact Markdown body only after explicit GitHub approval", async ({page,workspace}) => {
    await page.setViewportSize({width:520,height:750});
    const {approval,card} = await openReview(page,workspace.url,true);
    await expect(card.getByRole("heading",{name:"Coverage gap"})).toBeVisible();
    await expect(card.getByRole("button",{name:"Give feedback"})).toBeVisible();
    await card.getByRole("button",{name:"Review details"}).click();
    const inspector = page.getByRole("dialog",{name:"Inspector",exact:true});
    await inspector.getByRole("button",{name:"Give feedback"}).click();
    await page.getByRole("textbox",{name:"Private instructions"}).fill("This is a private note.");
    await page.getByRole("button",{name:"Cancel",exact:true}).click();
    await expect(inspector).toBeVisible();
    await inspector.getByRole("button",{name:"Close inspector"}).click();
    const writes = async () => JSON.parse(await readFile(join(workspace.dir,"github-writes.json"),"utf8"));
    expect(await writes()).toEqual([]);
    await card.getByRole("button",{name:"Approve and post to GitHub"}).click();
    await expect.poll(writes).toEqual([{endpoint:"repos/example/atlas-sdk/pulls/83/reviews",
      data:{event:"COMMENT",commit_id:approval.value.revision,body:approval.value.body}}]);
    await expect(page.getByText("All caught up",{exact:true})).toBeVisible();
  });
});

test.describe("streamed chat chronology", () => {
  test.use({timelineFixture:true});
  test("Dynamic chat UI isolates a finished visual and keeps its answer when switched off", async ({page,workspace}) => {
    await page.goto(workspace.url+"#/settings");
    const sections = page.getByRole("navigation",{name:"Settings sections"});
    await sections.getByRole("button",{name:"Experimental"}).click();
    const toggle = page.getByRole("switch",{name:"Dynamic chat UI"});
    await expect(toggle).not.toBeChecked();
    await toggle.check();
    await expect(toggle).toBeEnabled();
    const origin = new URL(page.url()).origin;
    const chat = await (await page.request.post(origin+"/api/chats", {data:{provider:"codex"}})).json();
    const chatUrl = origin+"/#/chat?id="+chat.id;
    await page.goto(chatUrl);
    const answer = page.getByText("Doubling multiplies the value by two.", {exact:true});
    const visual = page.locator(".chat-visual");
    const frame = visual.frameLocator("iframe").frameLocator("iframe");
    const double = frame.getByRole("button");
    await page.getByRole("textbox",{name:"Message",exact:true}).fill("Illustrate doubling");
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    try {
      await expect(answer).toBeVisible();
      await expect(visual).toHaveCount(0);
    } finally { await writeFile(join(workspace.dir,"finish-turn"),"done"); }
    await expect(double).toHaveText("2");
    await expect(frame.locator("html")).toHaveCSS("scrollbar-gutter","stable");
    await double.click();
    await expect(double).toHaveText("4");
    const requests: string[] = [];
    page.on("request",r=>{if (r.url().endsWith("/api/visual-probe")) requests.push(r.url());});
    expect(await double.evaluate(async () => {
      let parentBlocked = false;
      try { void window.parent.document; } catch { parentBlocked = true; }
      const blocked = await fetch("/api/visual-probe").then(()=>false,()=>true);
      return {parentBlocked, blocked, origin:window.origin};
    })).toEqual({parentBlocked:true,blocked:true,origin:"null"});
    expect(requests).toEqual([]);
    for (const colorScheme of ["dark","light"] as const) {
      await page.emulateMedia({colorScheme});
      await expect(frame.locator("html")).toHaveCSS("color-scheme",colorScheme);
      if (colorScheme === "dark") await double.evaluate(() => { location.hash = "step2"; });
      await expect.poll(() => double.evaluate(() => location.hash)).toBe("#step2");
      await expect(frame.locator("html")).toHaveCSS("color-scheme",colorScheme);
      await expect(double).toHaveText("4");
    }
    const reset = visual.getByRole("button",{name:"Reset visual"});
    await page.evaluate(() => document.documentElement.style.setProperty("--accent", "#126a35"));
    await expect(frame.locator("html")).toHaveCSS("accent-color", "rgb(18, 106, 53)");
    await reset.click();
    await expect(frame.locator("html")).toHaveCSS("accent-color", "rgb(18, 106, 53)");
    // Detect the request itself. A load-event check cannot undo a network disclosure.
    const outbound: string[] = [];
    await page.route("https://example.invalid/**", async route => {
      outbound.push(route.request().url());
      await route.fulfill({contentType:"text/html",body:"Unexpected navigation"});
    });
    await double.evaluate(() => { location.href = "https://example.invalid/visual-probe"; });
    await expect(visual.getByRole("status")).toContainText("couldn’t load");
    expect(outbound).toEqual([]);
    await reset.click();
    await expect(double).toHaveText("2");
    await page.route("http://localhost:54321/visual-probe", async route => {
      outbound.push(route.request().url());
      await route.fulfill({body:"Unexpected navigation"});
    });
    await double.evaluate(() => { location.href = "http://localhost:54321/visual-probe"; });
    await expect(visual.getByRole("status")).toContainText("couldn’t load");
    expect(outbound).toEqual([]);
    await reset.click();
    await expect(double).toHaveText("2");
    await double.evaluate(() => { location.href = "about:blank"; });
    await expect(visual.locator("iframe")).toHaveCount(0);
    await expect(visual.getByRole("status")).toContainText("couldn’t load");
    await expect(answer).toBeVisible();
    await page.route(/\/api\/messages\/[^/]+\/visual/, route=>route.fulfill({status:404,body:"Missing"}), {times:1});
    await reset.click();
    await expect(visual.getByRole("status")).toContainText("couldn’t load",{timeout:7000});
    await expect(answer).toBeVisible();
    await reset.click();
    await expect(double).toHaveText("2");
    const heading = visual.getByRole("button",{name:"Powers of two"});
    await heading.click();
    await expect(visual.locator("iframe")).toHaveCount(0);
    await heading.click();
    await expect(double).toBeVisible();
    await page.setViewportSize({width:390,height:780});
    await page.reload();
    await expect(double).toHaveText("2");
    await expect(frame.locator("html")).toHaveCSS("scrollbar-gutter","stable");
    await double.click();
    await expect(double).toHaveText("4");
    expect(await visual.evaluate(el => el.getBoundingClientRect().right <= innerWidth)).toBe(true);
    await page.goto(origin+"/#/settings");
    await sections.getByRole("combobox",{name:"Settings section"}).selectOption("Experimental");
    await toggle.uncheck();
    await expect(toggle).toBeEnabled();
    await page.goto(chatUrl);
    await expect(answer).toBeVisible();
    await expect(visual).toHaveCount(0);
  });
  test("keeps a saved memory between the tool calls that preceded and followed it", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const chat = await (await page.request.post(new URL("/api/chats",page.url()).href,
      {data:{title:"Release notes",provider:"test"}})).json();
    await page.goto(new URL("#/chat?id="+chat.id,page.url()).href);
    const transcript = page.getByRole("region",{name:"Chat transcript"});
    const memory = transcript.getByRole("region",{name:"Save a chat rule",exact:true});
    const labels = ["Read release notes","Save a chat rule","Check the version numbers.","Compare release tags"];
    async function expectOrder(expected:string[]) {
      await expect.poll(async () => {
        const text = await transcript.innerText();
        return expected.filter(label=>text.includes(label)).sort((a,b)=>text.indexOf(a)-text.indexOf(b));
      }).toEqual(expected);
    }
    await page.getByRole("textbox",{name:"Message",exact:true}).fill("Check the release notes and suggest a chat rule");
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    const resume = join(workspace.dir,"continue-after-memory");
    try {
      await expectOrder(labels.slice(0,2));
      await expect(memory).toHaveCount(1);
      const pending = page.getByRole("group",{name:"Pending approvals"}).getByRole("region",{name:"Save a chat rule",exact:true});
      await pending.getByRole("button",{name:"Save memory",exact:true}).click();
      await expect(memory.getByText("Applied",{exact:true})).toBeVisible();
      await writeFile(resume,"done");
      await expectOrder([...labels,"Working for "]);
      await page.reload();
      await expectOrder([...labels,"Working for "]);
    } finally {
      await writeFile(resume,"done");
      await writeFile(join(workspace.dir,"finish-turn"),"done");
    }
    const final = "Release tags match the notes.";
    await expect(transcript.getByText(final,{exact:true})).toBeVisible();
    await page.reload();
    await transcript.getByText(/^Worked for /).click();
    await expectOrder([...labels,"Worked for ",final]);
    await expect(memory).toHaveCount(1);
    await expect(memory.getByText("Applied",{exact:true})).toBeVisible();
  });
  test("delegated reviews show each connector, scoped assignment and outcome on a narrow screen", async ({page, workspace}) => {
    await page.setViewportSize({width:390,height:780});
    await page.goto(workspace.url);
    const chat = await (await page.request.post(new URL("/api/chats",page.url()).href, {data:{title:"Review the queue docs"}})).json();
    const base = {chat_id:chat.id, created_at:chat.created_at, status:"completed", summary:"", evidence:[]};
    const writer = {...base, id:"writer", origin:"user", title:"Check the docs", provider:"codex"};
    const helper = {...base, origin:"helper", helper_of:writer.id, review_of:writer.id, provider:"copilot"};
    const first = {...helper, id:"first-review", review_outcome:"assessed", model:"source-reader", title:"Read the source", helper_question:"Which calls are cancelled?", helper_paths:["index.js"], final_message_id:"verdict"};
    const second = {...helper, id:"second-review", model:"docs-reader", title:"Verify the docs", status:"failed", summary:"The reviewer disconnected."};
    const historical = {...helper, id:"historical", model:"audit", title:"Check prior decisions"};
    const partial = {...helper, id:"gap-review", model:"reader", title:"Check the missing source", status:"blocked", review_outcome:"unconfirmed", review_source_coverage:"partial"};
    await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat, runs:[writer,first,second,partial,historical], messages:[
      {id:"request", created_at:chat.created_at, role:"user", run_id:writer.id, content:"Read this in parallel."},
      {id:"verdict", created_at:chat.created_at, role:"assistant", run_id:first.id, content:"**Active calls continue.**"},
      {id:"partial", created_at:chat.created_at, role:"assistant", run_id:second.id, content:"Checking the docs."},
    ]}}));
    await page.goto(new URL("#/chat?id="+chat.id,page.url()).href);
    const group = page.getByRole("region",{name:"Delegated reviews"});
    const rows = group.locator("summary");
    await expect(rows).toHaveCount(4);
    await expect(rows.nth(2)).toContainText("Partial source coverage");
    await expect(rows.first()).toContainText("GitHub Copilot");
    await expect(rows.first()).toContainText("Assessed");
    await expect(rows.last()).toContainText("Assessment unverified");
    await rows.first().focus();
    await rows.first().press("Enter");
    await expect(group.getByText("Which calls are cancelled?",{exact:true})).toBeVisible();
    await expect(group.getByLabel("Requested sources")).toHaveText("index.js");
    await expect(group.locator("strong",{hasText:"Active calls continue."})).toBeVisible();
    await expect(rows.nth(1)).toContainText("Failed");
    await rows.nth(1).click();
    await expect(group.getByText("The reviewer disconnected.",{exact:true})).toBeVisible();
    expect(await group.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  });
  test("model choices and user answers stay in the transcript after reload", async ({page, workspace}, info) => {
    page.setDefaultTimeout(8_000);
    await page.route("**/api/providers/test/options*", route => route.fulfill({json:{source:"live", options:[
      {id:"model", category:"model", options:[{value:"alpha",name:"Alpha"},{value:"beta",name:"Beta"}]},
      {id:"effort", category:"thought_level", options:[{value:"high",name:"High"}]},
    ]}}));
    await page.goto(workspace.url);
    const api = new URL("/api/", page.url()).href;
    const chat = await (await page.request.post(api + "chats", {data:{title:"Rollout", provider:"test", model:"alpha"}})).json();
    await writeFile(join(workspace.dir, "finish-turn"), "done");
    await page.goto(new URL("#/chat?id=" + chat.id, page.url()).href);
    const input = page.getByRole("textbox", {name:"Message", exact:true});
    const transcript = page.getByRole("region", {name:"Chat transcript"});
    await input.fill("Smoke test");
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    await expect(transcript.getByText("Both engine checks passed.", {exact:true})).toBeVisible();
    await page.getByRole("button",{name:/^Coding agent:/}).click();
    const picker = page.getByRole("dialog", {name:"Choose agent and model"});
    const configuredHelp = picker.getByRole("button",{name:"About the configured model"});
    await configuredHelp.click();
    await expect(picker.getByRole("note")).toContainText("Settings → Agents");
    await configuredHelp.click();
    await expect(picker.getByRole("note")).toHaveCount(0);
    await picker.getByRole("button",{name:"Beta",exact:true}).click();
    await picker.getByRole("radio",{name:"High",exact:true}).check();
    await picker.getByRole("button",{name:"Use selection"}).click();
    await expect(transcript.getByText("Model changed to Beta · High")).toBeVisible();
    await input.fill("Choose rollout options");
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    await page.getByRole("group",{name:"Pending approvals"}).getByRole("button",{name:"Allow once",exact:true}).click();
    await transcript.getByLabel("Stage name").fill("canary");
    await transcript.getByRole("button",{name:"Send answer", exact:true}).click();
    await expect(transcript.getByText("Checked stage canary", {exact:true})).toBeVisible();
    await page.evaluate(() => localStorage.clear());
    await page.reload();
    const ordered = ["Both engine checks passed.", "Model changed to Beta · High", "Choose rollout options",
      "You chose Allow once", "Which stage should I test?", "canary", "Checked stage canary"];
    await expect.poll(async () => {
      const text = await transcript.innerText();
      const offsets = ordered.map(label => text.indexOf(label));
      return offsets.every((offset,i) => offset >= 0 && (!i || offset > offsets[i-1]));
    }).toBe(true);
    await transcript.getByText("Permission details").click();
    await expect(transcript.getByText("Run the staging check?", {exact:true})).toBeVisible();
    const receipt = transcript.locator(".user-decision");
    const finalReply = transcript.locator(".message.assistant").filter({hasText:"Checked stage canary"});
    const verifyReceiptAlignment = async () => {
      const reply = await finalReply.boundingBox();
      const icon = await receipt.locator("svg").boundingBox();
      expect(Math.abs(icon!.x - reply!.x)).toBeLessThanOrEqual(1);
      expect(await receipt.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    };
    await verifyReceiptAlignment();
    await transcript.screenshot({path:info.outputPath("model-change-and-answers.png")});
    await page.setViewportSize({width:1024,height:800});
    await finalReply.getByRole("button",{name:"Inspect run"}).click();
    const inspector = page.getByRole("complementary",{name:"Inspector"});
    await expect(inspector).toBeVisible();
    await receipt.scrollIntoViewIfNeeded();
    await verifyReceiptAlignment();
    await page.screenshot({path:info.outputPath("permission-receipt-with-inspector.png")});
    await inspector.getByRole("button",{name:"Close inspector"}).click();
    await page.getByRole("button",{name:/^Coding agent:/}).click();
    await expect(picker.getByRole("button",{name:"Beta",exact:true})).toHaveAttribute("aria-pressed","true");
    await expect(picker.getByRole("radio",{name:"High",exact:true})).toBeChecked();
    await picker.getByRole("button",{name:"Use selection"}).click();
    await expect(picker).toHaveCount(0);
    for (const [action, receipt] of [["Decline request","Declined the question."],["Cancel request","Dismissed the question."]]) {
      await input.fill("Choose rollout options");
      await expect(input).toHaveValue("Choose rollout options");
      await page.getByRole("button",{name:"Send message",exact:true}).click();
      await page.getByRole("group",{name:"Pending approvals"}).getByRole("button",{name:"Allow once",exact:true}).click();
      await transcript.getByRole("button",{name:action,exact:true}).click();
      await expect(transcript.getByText(receipt,{exact:true})).toBeVisible();
      await expect(page.getByRole("button",{name:"Stop run"})).toHaveCount(0);
    }
    await page.reload();
    await expect(transcript.getByText("Declined the question.",{exact:true})).toBeVisible();
    await expect(transcript.getByText("Dismissed the question.",{exact:true})).toBeVisible();
    await expect(transcript.getByText("Model changed to Beta · High")).toHaveCount(1);
  });
  test("interleaves messages and commands, then keeps elapsed time directly above the final reply", async ({page,workspace}, info) => {
    await page.emulateMedia({colorScheme:"dark"});
    await page.goto(workspace.url);
    const base = new URL("/api/", page.url()).href;
    const chat = await (await page.request.post(base+"chats",{data:{title:"Engine smoke tests",provider:"test"}})).json();
    await page.goto(new URL("#/chat?id="+chat.id,page.url()).href);
    await page.getByRole("textbox",{name:"Message",exact:true}).fill("Test both engines");
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    const transcript = page.getByRole("region",{name:"Chat transcript"});
    const working = transcript.getByText(/^Working for /);
    const worked = transcript.getByText(/^Worked for /);
    const intro = "I’ll check the engine list.", update = "I found two engines.", answer = "Both engine checks passed.";
    const ordered = ["Test both engines",intro,"List engines",update,"Check each engine separately.","Run engine checks"];
    async function inOrder(labels:string[]) {
      await expect.poll(async () => {
        const text = await transcript.innerText();
        const positions = labels.map(label=>text.indexOf(label));
        return positions.every((pos,index)=>pos>=0 && (!index || pos>positions[index-1]));
      }).toBe(true);
    }
    const current = transcript.getByText(update, {exact:true});
    let mounted;
    try {
      await expect(transcript.getByText("Run engine checks",{exact:true})).toBeVisible();
      mounted = await current.elementHandle();
      await expect(working).toBeVisible();
      await inOrder([...ordered,"Working for "]);
      await expect(transcript.getByText("List engines",{exact:true})).toHaveCount(1);
      await transcript.screenshot({path:info.outputPath("chronological-work.png")});
    } finally {
      await writeFile(join(workspace.dir,"finish-turn"),"done");
    }
    await expect(worked).toBeVisible();
    // Remounting the earlier prose releases the inspector opened by its links.
    expect(await mounted.evaluate(node => node.isConnected)).toBe(true);
    const duration = await worked.innerText();
    await inOrder([intro,update,duration,answer]);
    const notes = transcript.getByRole("note",{name:"Agent progress"});
    const actions = transcript.getByRole("group",{name:"Response actions"});
    await expect(actions).toHaveCount(1);
    await expect(notes).toHaveText([intro,update]);
    await expect(working).toHaveCount(0);
    await page.reload();
    await expect(worked).toHaveText(duration);
    await expect(transcript.getByText(answer,{exact:true})).toHaveCount(1);
    await inOrder([intro,update,duration,answer]);
    await expect(notes).toHaveText([intro,update]);
    await expect(actions).toHaveCount(1);
    const reply = transcript.getByRole("article").filter({hasText:answer});
    await expect(reply.getByRole("button",{name:"Copy response",exact:true})).toBeVisible();
    await expect(reply.getByRole("button",{name:"Quote in reply"})).toBeVisible();
    await worked.click();
    await inOrder([...ordered,duration,answer]);
    await transcript.screenshot({path:info.outputPath("chronological-result.png")});
    const detail = await (await page.request.get(base+"chats/"+chat.id)).json();
    const final = detail.messages.find((m:{id:string})=>m.id===detail.runs[0].final_message_id);
    expect(final.content).toBe(answer);
    // A wide progress table should scroll inside its note, even on a phone.
    const columns = Array(30).fill("Engine");
    const table = [columns, columns.map(() => "---"), columns.map(() => "Pass")]
      .map(row => "|" + row.join("|") + "|").join("\n");
    const progress = detail.messages.find((m:{content:string}) => m.content === update);
    progress.content = table;
    await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:detail}));
    await page.setViewportSize({width:375,height:740});
    await page.reload();
    const grid = notes.getByRole("table");
    await expect(grid).toBeVisible();
    expect(await grid.evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true);
    expect(await transcript.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  });
});
test.describe("workspace recovery", () => {
  test.use({fixtureAgent: true});
  for (const moved of [false, true]) test("diff discussions append while a saved chat is opening" +
    (moved ? " and keep a later keyboard selection" : " and focus the composer"), async ({page,workspace}) => {
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    const folder = join(workspace.dir,"Project");
    await mkdir(folder);
    const project = await (await page.request.post(host+"/api/projects",{data:{path:folder}})).json();
    const chat = await (await page.request.post(host+"/api/chats",{data:{project_id:project.id,title:"Review"}})).json();
    const key = "chaathans.draft."+chat.id;
    await page.evaluate(key => localStorage.setItem(key,"My notes"),key);
    await page.route("**/api/projects/"+project.id+"/changes",route=>route.fulfill({json:{
      is_git:true, groups:{unstaged:[{path:"example.txt",status:"M"}]},
    }}));
    await page.route("**/api/projects/"+project.id+"/diff?*",route=>route.fulfill({json:{
      path:"example.txt",content:"@@ -1 +1 @@\n-one\n+two\n@@ -20 +20 @@\n-three\n+four",
    }}));
    let resume!: () => void;
    const held = new Promise<void>(resolve => { resume = resolve; });
    await page.route("**/api/chats/"+chat.id, async route=>{await held;await route.continue();});
    try {
      await page.goto(host+"/#/chat?id="+chat.id);
      await page.reload();
      await expect(page.getByText("Opening chat…",{exact:true})).toBeVisible();
      await page.getByRole("button",{name:"Open project diff",exact:true}).click();
      const changes = page.getByRole("region",{name:"Project changes"});
      await changes.getByRole("button",{name:/example\.txt/}).click();
      for (const hunk of ["0","1"]) {
        await changes.getByLabel("Diff hunk").selectOption(hunk);
        await changes.getByRole("button",{name:"Discuss hunk"}).press("Enter");
      }
      if (moved) await changes.getByLabel("Diff hunk").focus();
    } finally {
      resume();
    }
    const message = page.getByRole("textbox",{name:"Message",exact:true});
    await expect(message).toHaveValue(/^My notes[\s\S]+\+two[\s\S]+\+four/);
    await expect(moved ? page.getByLabel("Diff hunk") : message).toBeFocused();
  });

  test("a rejected first message survives reload before its transcript arrives", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    await page.request.patch(host+"/api/preferences",{data:{provider:"test"}});
    await page.reload();
    const editor = page.getByRole("textbox",{name:"Message",exact:true});
    await editor.fill("Keep this rejected message");
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    await page.route(/\/api\/chats\/[^/]+$/, async route => {
      if (route.request().method() === "GET") await pending;
      await route.continue();
    });
    await page.route("**/api/chats/*/messages", route => route.fulfill({status:409,json:{detail:"Try later"}}));
    try {
      await editor.press("Enter");
      await expect(page.getByText("Opening chat…",{exact:true})).toBeVisible();
      await page.reload();
    } finally { release(); }
    await expect(editor).toHaveValue("Keep this rejected message");
  });

  test.describe("touch restore", () => {
    test.use({hasTouch:true});
    test("archived chat focuses the composer after a delayed transcript", async ({page,workspace}) => {
      await page.goto(workspace.url);
      const host = new URL(page.url()).origin;
      const chat = await (await page.request.post(host+"/api/chats",{data:{title:"Slow restore"}})).json();
      const path = host+"/api/chats/"+chat.id;
      await page.request.patch(path,{data:{archived:true}});
      await page.goto(host+"/#/archive");
      await page.reload();
      let release!: () => void;
      const pending = new Promise<void>(resolve => { release = resolve; });
      await page.route(path, async route => {
        if (route.request().method() === "GET") await pending;
        await route.continue();
      });
      try {
        await page.getByRole("button",{name:/^Restore Slow restore/}).tap();
        await expect(page.getByText("Opening chat…",{exact:true})).toBeVisible();
      } finally { release(); }
      await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeFocused();
    });
  });

  for (const restored of [false,true]) for (const target of ["side chat", "sidebar menu", "keyboard selection"]) test(
    (restored ? "restoring an archived chat" : "opening a saved chat") +
    " waits for its transcript without stealing focus from the " + target,
    async ({page, workspace}) => {
    await page.goto(workspace.url);
    const baseUrl = new URL("/api/", page.url()).href;
    const chat = await (await page.request.post(baseUrl + "chats", {data:{title:"Saved conversation", provider:"test"}})).json();
    const prompt = "A message from earlier";
    expect((await page.request.post(baseUrl + "chats/" + chat.id + "/messages", {data:{content:prompt}})).ok()).toBeTruthy();
    if (restored) {
      await expect.poll(async () => {
        const detail = await (await page.request.get(baseUrl+"chats/"+chat.id)).json();
        return detail.runs[0]?.status;
      }).toBe("completed");
      expect((await page.request.patch(baseUrl+"chats/"+chat.id,{data:{archived:true}})).ok()).toBeTruthy();
      await page.goto(new URL("#/archive",page.url()).href);
    }
    await page.reload();
    const composer = page.getByRole("textbox", {name:"Message", exact:true});
    if (!restored) await expect(composer).toBeEditable();

    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    await page.route("**/api/chats/" + chat.id, async route => {
      if (route.request().method() !== "GET") return route.continue();
      await pending;
      await route.continue();
    });
    const opening = page.getByText("Opening chat…", {exact:true});
    const saved = page.getByRole("button", {name:"Saved conversation", exact:true});
    const pin = page.getByRole("menuitem", {name:"Pin to sidebar", exact:true});
    const draft = page.getByRole("textbox", {name:"Side message"});
    try {
      if (restored) await page.getByRole("button",{name:/^Restore Saved conversation/}).click();
      else await saved.click();
      await expect(opening).toBeVisible();
      await expect(composer).toBeHidden();
      if (target === "keyboard selection") {
        await saved.focus();
        await page.keyboard.press("Tab");
        await expect(saved).not.toBeFocused();
        await page.locator(":focus").evaluate(el => el.setAttribute("data-test-focus", "selected"));
      } else if (target === "side chat") {
        await page.getByRole("button", {name:"Open side chat", exact:true}).click();
        await draft.fill("Side question");
        await expect(draft).toBeFocused();
      } else {
        await saved.click({button:"right"});
        await expect(pin).toBeFocused();
      }
    } finally {
      release();
    }
    await expect(page.locator(".transcript .message.user").getByText(prompt, {exact:true})).toBeVisible();
    await expect(opening).toBeHidden();
    await expect(composer).toBeEditable();
    if (target === "keyboard selection") {
      await expect(page.locator('[data-test-focus="selected"]')).toBeFocused();
    } else if (target === "side chat") {
      await expect(draft).toBeFocused();
      await page.keyboard.type(" here");
      await expect(draft).toHaveValue("Side question here");
      await expect(composer).toHaveValue("");
    } else {
      await expect(pin).toBeFocused();
      await pin.click();
    }
  });

  test("switching new chats between projects focuses the new composer", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const projects = ["First notes", "Second notes"];
    for (const name of projects) {
      const path = join(workspace.dir, name);
      await mkdir(path);
      expect((await page.request.post(new URL("/api/projects", page.url()).href, {data:{path}})).ok()).toBeTruthy();
    }
    await page.reload();
    const message = page.getByRole("textbox", {name:"Message", exact:true});
    for (const name of projects) {
      const previous = await message.elementHandle();
      await page.getByRole("button", {name:"New chat in " + name, exact:true}).press("Enter");
      // WebKit can leave focus on the old textarea until the new scope mounts.
      await previous.waitForElementState("hidden");
      await expect(message).toBeEditable();
      await expect(message).toBeFocused();
      await expect(message).toHaveValue("");
      await page.keyboard.type(name);
      await expect(message).toHaveValue(name);
    }
  });

  test("restoring the last conversation skips the new chat screen", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const url = new URL("/api/chats", page.url()).href;
    const chat = await (await page.request.post(url, {data:{title:"Restore me", provider:"test"}})).json();
    await page.addInitScript(id => {
      localStorage.setItem("chaathans.lastRoute", "#/chat?id=" + id);
      // Catch even a single render before the browser dispatches hashchange.
      new MutationObserver(() => {
        if (document.querySelector(".chat-view.fresh")) sessionStorage.setItem("saw-new-chat", "yes");
      }).observe(document, {childList:true, subtree:true});
    }, chat.id);
    await page.reload();
    await expect(page).toHaveURL(new RegExp("#/chat\\?id=" + chat.id + "$"));
    await expect(page.getByRole("textbox", {name:"Message", exact:true})).toBeEditable();
    expect(await page.evaluate(() => sessionStorage.getItem("saw-new-chat"))).toBeNull();
  });
  test("a failed refresh keeps the transcript and unsent draft through manual reconnect", async ({page, workspace}) => {
    await page.addInitScript(() => Object.defineProperty(window, "chaathansDesktop", {value: {
      platform: "darwin", reconnectWorkspace: async () => { sessionStorage.setItem("host-retried", "yes"); },
    }}));
    await page.goto(workspace.url);
    const baseUrl = new URL("/api/", page.url()).href;
    const chat = await (await page.request.post(baseUrl + "chats", {data:{title:"Recovery check", provider:"test"}})).json();
    const prompt = "Original message in the saved chat";
    expect((await page.request.post(baseUrl + "chats/" + chat.id + "/messages", {data:{content:prompt}})).ok()).toBeTruthy();
    await page.goto(new URL("#/chat?id=" + chat.id, page.url()).href);
    await expect(page.getByText("hello world", {exact:true}).last()).toBeVisible();
    const composer = page.getByRole("textbox", {name:"Message",exact:true});
    await composer.fill("Keep this unsent edit");
    let offline = true;
    const chatPath = "**/api/chats/" + chat.id;
    for (const path of ["**/api/state", chatPath]) {
      await page.route(path, route => offline ? route.abort("connectionreset") : route.continue());
    }
    const retry = page.getByRole("button", {name:"Retry now",exact:true});
    await expect(retry).toBeVisible({timeout:12000});
    await expect(page.getByRole("heading", {name:"Could not open chat"})).toHaveCount(0);
    await expect(page.getByText("hello world", {exact:true}).last()).toBeVisible();
    await expect(composer).toHaveValue("Keep this unsent edit");
    offline = false;
    await retry.click();
    await expect(retry).toBeHidden();
    expect(await page.evaluate(() => sessionStorage.getItem("host-retried"))).toBe("yes");
    await expect(composer).toHaveValue("Keep this unsent edit");
    // The original API connection can expire during the simulated outage.
    // Retry only the read on a socket reset. Never resubmit the message.
    const saved = await (await page.request.get(baseUrl + "chats/" + chat.id, {
      maxRetries: 1, failOnStatusCode: true,
    })).json();
    expect(saved.messages.filter((m: {role:string}) => m.role === "user")).toHaveLength(1);
  });
});
test("the workspace header opens the matching PR and clears it when the active chat changes", async ({page,workspace}, info) => {
  await page.addInitScript(() => Object.assign(window, {chaathansDesktop:{platform:"darwin"}}));
  await page.goto(workspace.url);
  const base = new URL("/api/",page.url()).href;
  const folder = join(workspace.dir,"Python SDK");
  await mkdir(folder);
  const project = await (await page.request.post(base+"projects",{data:{path:folder}})).json();
  async function chat(title:string) {
    return (await (await page.request.post(base+"chats",{data:{project_id:project.id,title}})).json()).id as string;
  }
  const merged = await chat("Async support"), pending = await chat("Draft proposal"), plain = await chat("Other work");
  const pr = (number:number,state:string) => ({
    number,state,title:"Add async support via optional extra",url:"https://github.com/juniper/juniper-python/pull/"+number,
  });
  const mergedPR = pr(50,"merged"), projectPR = pr(51,"open");
  await page.route("**/api/projects/"+project.id+"/pull-request", r=>r.fulfill({json:{pull_request:projectPR}}));
  await page.route("**/api/chats/"+merged+"/pull-request", r=>r.fulfill({json:{pull_request:mergedPR,chat_linked:true}}));
  await page.route("**/api/chats/"+plain+"/pull-request", r=>r.fulfill({json:{pull_request:null,chat_linked:false}}));
  let release!:()=>void;
  let currentState = "draft";
  const gate = new Promise<void>(resolve=>{release=resolve});
  await page.route("**/api/chats/"+pending+"/pull-request", async r=>{
    await gate;
    await r.fulfill({json:{pull_request:pr(52,currentState),chat_linked:true}}).catch(()=>{});
  });
  const nav = page.getByLabel("Workspace navigation",{exact:true});
  const header = page.locator("header.workspace-heading");
  const badge = header.getByRole("link",{name:/^View PR #/});
  try {
    await nav.getByRole("button",{name:"Python SDK",exact:true}).click();
    await expect(badge).toHaveAccessibleName(/#51.*Open/i);
    await nav.getByRole("button",{name:"Async support",exact:true}).click();
    await expect(badge).toHaveAccessibleName(/#50.*Merged/i);
    await expect(badge).toHaveAttribute("href",mergedPR.url);
    await page.context().route(mergedPR.url,r=>r.fulfill({contentType:"text/html",body:"<title>Example PR</title>"}));
    const opened=page.waitForEvent("popup");
    await badge.click();
    const destination=await opened;
    await expect(destination).toHaveURL(mergedPR.url);
    await destination.close();
    await expect(nav.getByRole("button",{name:"Async support",exact:true}).getByRole("img",{name:"Merged pull request #50"})).toBeVisible();
    await page.screenshot({path:info.outputPath("chat-pr-desktop.png")});
    const waiting=page.waitForRequest(r=>r.url().includes("/chats/"+pending+"/pull-request"));
    await nav.getByRole("button",{name:"Draft proposal",exact:true}).click();
    await waiting;
    await expect(badge).toHaveCount(0);
    await nav.getByRole("button",{name:"Other work",exact:true}).click();
    release();
    await expect(page.getByRole("textbox",{name:"Message",exact:true})).toBeVisible();
    await expect(badge).toHaveCount(0);
    await nav.getByRole("button",{name:"Draft proposal",exact:true}).click();
    await expect(badge).toHaveAccessibleName(/#52.*Draft/i);
    const more = header.getByRole("button",{name:"More toolbar actions"});
    const toolbar = header.locator(".workbar");
    const rowHeight = (await toolbar.boundingBox())!.height;
    // Dragging the inspector can make the header narrow even on a large desktop.
    await page.setViewportSize({width:1040,height:790});
    await header.getByRole("button",{name:"Workspace inspector"}).click();
    await expect(more).toBeVisible();
    await expect.poll(async () => (await toolbar.boundingBox())!.height).toBe(rowHeight);
    await page.getByRole("button",{name:"Close inspector",exact:true}).click();
    await expect(more).toBeHidden();
    await page.setViewportSize({width:390,height:790});
    await expect(badge).toBeVisible();
    await expect(badge).toBeInViewport({ratio:1});
    await expect(more).toBeInViewport({ratio:1});
    await expect(header.getByRole("button",{name:"Chat settings"})).toBeHidden();
    const title = toolbar.locator(".title");
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:790});
      const row = (await toolbar.boundingBox())!;
      expect(row.height).toBe(rowHeight);
      for (const item of [badge, title, more]) {
        const box = (await item.boundingBox())!;
        expect(box.width, width + "px " + await item.evaluate(el => el.className)).toBeGreaterThan(0);
        expect(Math.abs(box.y + box.height/2 - row.y - row.height/2)).toBeLessThanOrEqual(1);
        await expect(item).toBeInViewport({ratio:1});
      }
    }
    await more.press("Space");
    await expect(header.getByRole("dialog",{name:"More toolbar actions"}).getByRole("button",{name:"Recent responses"})).toBeFocused();
    await page.keyboard.press("Escape");
    await page.setViewportSize({width:390,height:790});
    await expect(header.getByRole("button",{name:"Recent responses"})).toBeInViewport({ratio:1});
    await page.screenshot({path:info.outputPath("chat-pr-mobile.png")});
    await more.press("Enter");
    const actions = header.getByRole("dialog",{name:"More toolbar actions"});
    await expect(actions.getByRole("button",{name:"Open Python SDK"})).toBeFocused();
    await expect(actions.getByRole("button",{name:"Chat settings"})).toBeVisible();
    await expect(actions.getByRole("button",{name:/Availability/})).toBeVisible();
    await actions.getByRole("button",{name:"Chat settings"}).press("Space");
    await expect(page.getByRole("dialog",{name:"Chat settings"})).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(more).toBeFocused();
    await more.press("Enter");
    await page.keyboard.press("Escape");
    await expect(actions).toBeHidden();
    await expect(more).toBeFocused();
    await page.setViewportSize({width:1180,height:790});
    await expect(more).toBeHidden();
    await expect(header.getByRole("button",{name:"Chat settings"})).toBeVisible();
    currentState = "closed";
    await page.evaluate(()=>window.dispatchEvent(new Event("focus")));
    await expect(badge).toHaveAccessibleName(/#52.*Closed/i);
  } finally { release(); }
});

test.describe("project sidebar visibility", () => {
  test.use({sidebarFixture: true, fixtureAgent: true});
  test("duplicate project tabs include their folder qualifiers", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const tabs = page.getByRole("tablist",{name:"Open tabs"});
    for (const parent of ["main","work"]) {
      await page.getByRole("button",{name:"New chat in Juniper · " + parent,exact:true}).click();
    }
    for (const parent of ["main","work"]) {
      const label = "Juniper · " + parent;
      const tab = tabs.getByRole("tab",{name:label,exact:true});
      await expect(tab).toHaveText(label);
      await expect(tab).toHaveAttribute("title",label);
      await expect(page.getByRole("button",{name:"Close tab for " + label})).toBeVisible();
      await tab.click();
      await expect(tab).toHaveAttribute("aria-selected","true");
    }
  });

  test("an approved chat customization reorders and pages sidebar chat lists", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const api = new URL("/api/",page.url()).href;
    const data = await (await page.request.get(api+"state")).json();
    const project = data.projects.find((p:{name:string})=>p.name==="juniper-mcp");
    for (let i=1; i<=7; i++) {
      for (const [title, project_id] of [["Solo "+i,null],["SDK "+i,project.id]]) {
        expect((await page.request.post(api+"chats",{data:{title,project_id}})).ok()).toBe(true);
      }
    }
    const draft = data.approvals.find((a:{title:string})=>a.title==="Reorder and page chats");
    await page.goto(new URL("#/approvals?id=approval-"+draft.id,page.url()).href);
    const card = page.getByRole("region",{name:draft.title});
    await expect(card.getByRole("definition").filter({hasText:"One-off chats first"})).toBeVisible();
    await card.getByRole("button",{name:"Approve local action"}).click();
    const nav = page.getByLabel("Workspace navigation",{exact:true});
    const oneOffs = nav.getByRole("group",{name:"One-off chats",exact:true});
    const folder = nav.getByRole("group",{name:"juniper-mcp",exact:true});
    const solos = oneOffs.getByRole("button",{name:/^Solo /});
    await expect(solos).toHaveCount(5);
    await expect(folder.getByRole("button",{name:/^SDK /})).toHaveCount(5);
    expect(await oneOffs.evaluate(el => !!(el.compareDocumentPosition(document.querySelector(".sidebar-list-title")!) & Node.DOCUMENT_POSITION_FOLLOWING))).toBe(true);
    await oneOffs.getByRole("button",{name:/Show more/}).click();
    await expect(solos).toHaveCount(7);
    await oneOffs.getByRole("button",{name:"Solo 1",exact:true}).click();
    await page.reload();
    await expect(oneOffs.getByRole("button",{name:"Solo 1",exact:true})).toHaveAttribute("aria-current","page");
    await expect(solos).toHaveCount(5);
    await nav.getByRole("button",{name:"Recent chats",exact:true}).click();
    const recent=nav.getByRole("region",{name:"Recent chats"});
    await expect(recent.locator(".chat-tree-row")).toHaveCount(5);
    await recent.getByRole("button",{name:/Show more/}).click();
    await expect(recent.locator(".chat-tree-row")).toHaveCount(10);
  });
  test("slash commands stay active on menu padding and return with dialog focus", async ({page,workspace}) => {
    await page.goto(workspace.url);
    await page.getByRole("button",{name:/^New chat/}).first().click();
    const message = page.getByRole("textbox",{name:"Message",exact:true});
    const commands = page.getByRole("listbox",{name:"Chat commands"});
    await message.fill("/");
    await expect(commands).toBeVisible();
    await page.locator(".composer-command-menu").click({position:{x:10,y:2}});
    await expect.soft(message).toBeFocused({timeout:1500});
    await expect.soft(commands).toBeVisible({timeout:1500});
    await message.focus();
    await page.keyboard.press("Control+k");
    await expect(commands).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(message).toBeFocused();
    await expect(commands).toBeVisible();
    await message.press("ArrowDown");
    await expect(commands.getByRole("option").nth(1)).toHaveAttribute("aria-selected","true");
  });

  test("slash options clear on outside interaction without losing the draft", async ({page,workspace}) => {
    await page.goto(workspace.url);
    await page.getByRole("button",{name:"Organize my sidebar",exact:true}).click();
    const message = page.getByRole("textbox",{name:"Message",exact:true});
    const commands = page.getByRole("listbox",{name:"Chat commands"});
    await message.fill("/");
    await expect(commands).toBeVisible();
    await page.getByRole("tab",{name:"One-off chats"}).click();
    await expect(commands).toBeHidden();
    await expect(message).toHaveValue("/");
    const review = page.getByRole("button",{name:"Review details",exact:true}).last();
    await review.click({trial:true});
    await message.fill("/wat");
    await expect(commands).toBeVisible();
    await message.press("Escape");
    await expect(commands).toBeHidden();
    await expect(message).toHaveValue("/wat");
  });

  test("slash selection stays visible below the tab bar in a short window", async ({page,workspace}) => {
    await page.goto(workspace.url);
    await page.getByRole("button",{name:/^New chat/}).first().click();
    await page.setViewportSize({width:400,height:420});
    const message = page.getByRole("textbox",{name:"Message",exact:true});
    await message.fill("/");
    const selected = page.getByRole("listbox",{name:"Chat commands"}).getByRole("option",{selected:true});
    const fullyVisible = () => selected.evaluate(el => {
      const box = el.getBoundingClientRect();
      return [box.top + 5, box.bottom - 5].every(y => el.contains(document.elementFromPoint(box.left + 12, y)));
    });
    await expect(selected).toContainText("/goal");
    await expect.poll(fullyVisible).toBe(true);
    const menuHeight = () => selected.evaluate(el => el.closest(".composer-command-menu")!.clientHeight);
    await page.setViewportSize({width:400,height:860});
    await expect.poll(menuHeight).toBeGreaterThan(200);
    await message.press("ArrowDown");
    await message.press("ArrowDown");
    await message.press("ArrowDown");
    await expect(selected).toContainText("/tonight");
    await expect.poll(fullyVisible).toBe(true);
    await page.setViewportSize({width:400,height:420});
    await expect.poll(menuHeight).toBeLessThan(160);
    await expect.poll(fullyVisible).toBe(true);
    await message.press("ArrowUp");
    await message.press("ArrowUp");
    await expect(selected).toContainText("/side");
    await selected.click();
    await expect(page.getByRole("textbox",{name:"Side message"})).toBeVisible();
  });

  test("review, decline, hide and restore projects while keeping chats and top tabs", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const nav = page.getByLabel("Workspace navigation", {exact: true});
    const base = new URL("/api/", page.url()).href;
    const state = async () => (await page.request.get(base + "state")).json();
    const approvals = (await state()).approvals.filter((a:{title:string})=>a.title==="Organize project sidebar");
    const draft = page.getByRole("region", {name: "Organize project sidebar", exact: true});
    const pinned = nav.getByRole("region", {name:"Pinned", exact:true});
    for (const [index, button] of ["Decline", "Apply sidebar changes"].entries()) {
      await page.goto(new URL("#/approvals?id=approval-" + approvals[index].id, page.url()).href);
      await expect(draft.getByText("Show in sidebar (4)")).toBeVisible();
      await expect(draft.getByText("Hide from sidebar (2)")).toBeVisible();
      for (const folder of [join("main","Juniper"), join("work","Juniper"), join("archive","notes")]) {
        await expect(draft.locator("small").filter({hasText: folder})).toBeVisible();
      }
      await expect(pinned.getByRole("button", {name:"Review research notes", exact:true})).toBeVisible();
      await draft.getByRole("button", {name:button, exact:true}).click();
      await expect(draft).toHaveCount(0);
    }
    await page.reload();
    await expect(nav.getByRole("group", {name:"Juniper · main", exact:true})).toBeVisible();
    await expect(nav.getByRole("group", {name:"Juniper · work", exact:true})).toBeVisible();
    await expect(nav.getByRole("group", {name:"juniper-mcp", exact:true})).toBeVisible();
    await expect(nav.getByRole("group", {name:"juniper-python", exact:true})).toBeVisible();
    await expect(nav.getByRole("group", {name:/^notes/})).toHaveCount(0);
    await expect(pinned).toHaveCount(0);
    const live = await state(), hidden = live.projects.filter((p:{sidebar_hidden?:boolean}) => p.sidebar_hidden);
    expect(hidden).toHaveLength(2);
    const pinnedProject = hidden.find((p:{sidebar_pinned?:boolean}) => p.sidebar_pinned);
    expect(pinnedProject.top_pinned).toBe(true);
    expect(live.chats.find((c:{title:string})=>c.title==="Review research notes").archived).toBeFalsy();
    await nav.getByRole("button", {name:/^Search/}).click();
    await page.getByRole("combobox", {name:"Search projects, chats, and messages"}).fill("archive notes");
    await page.getByRole("option", {name:/notes.*archive/}).click();
    const folder = join(workspace.dir, "Future project");
    await mkdir(folder);
    expect((await page.request.post(base+"projects", {data:{path:folder}})).ok()).toBe(true);
    await page.reload();
    await expect(nav.getByRole("group", {name:"Future project"})).toBeVisible();
    await nav.getByRole("button", {name:"Hidden projects (2)"}).click();
    const dialog = page.getByRole("dialog", {name:"Hidden projects"});
    await expect(dialog.getByText(pinnedProject.path, {exact:true})).toBeVisible();
    await dialog.getByRole("listitem").filter({has:page.getByText(pinnedProject.path, {exact:true})})
      .getByRole("button").click();
    await dialog.getByRole("button", {name:"Close"}).click();
    await expect(pinned.getByRole("button", {name:"Review research notes", exact:true})).toBeVisible();
    await expect(nav.getByRole("button", {name:"Hidden projects (1)"})).toBeVisible();
  });
});
test("Appearance opens a verified source checkout with a reusable unsent draft", async ({page, workspace})=>{
  await page.goto(workspace.url);
  const checkout = join(workspace.dir, "UI experiments");
  for (const dir of ["desktop","ui/src","src/chaathans"]) await mkdir(join(checkout,dir),{recursive:true});
  await writeFile(join(checkout,"pyproject.toml"), '[project]\nname="chaathans"');
  await writeFile(join(checkout,"desktop/package.json"), '{"name":"chaathans-desktop"}');
  await writeFile(join(checkout,"ui/src/App.tsx"), "");
  await writeFile(join(checkout,"src/chaathans/api.py"), "");
  const sidebar = page.getByLabel("Workspace navigation", {exact:true});
  async function openDialog() {
    await sidebar.getByRole("button",{name:"Settings",exact:true}).click();
    await page.getByRole("button",{name:"Open source chat…"}).click();
    return page.getByRole("dialog",{name:"Customize Chaathans source"});
  }
  let dialog = await openDialog();
  await dialog.getByLabel("Source checkout").selectOption("url");
  await expect(dialog.getByLabel("Repository URL")).toHaveValue("https://github.com/adarshdigievo/chaathans");
  await expect(dialog.getByRole("button",{name:"Clone and open chat"})).toBeDisabled();
  await dialog.getByLabel("Source checkout").selectOption("open");
  await dialog.getByLabel("Project folder").fill(workspace.dir);
  await dialog.getByRole("button",{name:"Open source chat",exact:true}).click();
  await expect(dialog.getByRole("alert")).toBeVisible();
  await dialog.getByLabel("Project folder").fill(checkout);
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/chats/*", async route => {
    if (route.request().method() === "GET") await pending;
    await route.continue();
  });
  const pin = page.getByRole("menuitem", { name:"Pin to sidebar", exact:true });
  try {
    await dialog.getByRole("button",{name:"Open source chat",exact:true}).click();
    await expect(page.getByText("Opening chat…", {exact:true})).toBeVisible();
    await page.getByRole("button", {name:"Customize Chaathans", exact:true}).click({button:"right"});
    await expect(pin).toBeFocused();
  } finally {
    release();
  }
  const composer = page.locator(".composer textarea");
  await expect(composer).toHaveValue(/Test the change and build a local preview/);
  await expect(pin).toBeFocused();
  await page.keyboard.press("Escape");
  const chatUrl = page.url();
  await composer.fill("Move the project actions closer to the title.");
  dialog = await openDialog();
  await expect(dialog.getByLabel("Project folder")).toHaveValue(await realpath(checkout));
  await dialog.getByRole("button",{name:"Open source chat",exact:true}).click();
  await expect(page).toHaveURL(chatUrl);
  await expect(composer).toHaveValue("Move the project actions closer to the title.");
  await page.reload();
  await expect(composer).toHaveValue("Move the project actions closer to the title.");
  const state = await (await page.request.get(new URL("/api/state",page.url()).href)).json();
  expect(state.projects).toHaveLength(1);
  expect(state.chats).toHaveLength(1);
  expect(state.runs).toEqual([]);
});

async function longPressForMenu(page: Page, target: Locator, menu: Locator) {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  if (!box) throw new Error("Touch target is not visible.");
  const point = {x: box.x + box.width / 2, y: box.y + box.height / 2};
  if (page.context().browser()?.browserType().name() !== "chromium") {
    const pointer = {pointerId:1, pointerType:"touch", isPrimary:true, clientX:point.x, clientY:point.y};
    await target.dispatchEvent("pointerdown",pointer);
    await expect(menu).toBeVisible();
    await target.dispatchEvent("pointerup",pointer);
    await expect(menu).toBeVisible();
    return;
  }
  const client = await page.context().newCDPSession(page);
  try {
    await client.send("Input.dispatchTouchEvent", {type:"touchStart", touchPoints:[point]});
    await expect(menu).toBeVisible();
    await client.send("Input.dispatchTouchEvent", {type:"touchEnd", touchPoints:[]});
    await expect(menu).toBeVisible();
  } finally { await client.detach(); }
}

test("sidebar project actions have separate hit targets beside a two-line label", async ({page,browser,workspace}, info)=>{
  await page.emulateMedia({colorScheme:"dark"});
  await page.goto(workspace.url);
  for (const parent of ["projects","work"]) {
    const path = join(workspace.dir, parent, "juniper-python");
    await mkdir(path, {recursive:true});
    expect((await page.request.post(new URL("/api/projects", page.url()).href, {data:{path}})).ok()).toBeTruthy();
  }
  await page.reload();
  const name = "juniper-python · projects";
  const row = page.getByRole("group", {name, exact:true}).locator(".project-row");
  const link = row.getByRole("button", {name, exact:true});
  const menu = page.getByRole("menu", {name:"Actions for " + name});
  const optionsButton = row.getByRole("button", {name:"Actions for " + name, includeHidden:true});
  const add = row.getByRole("button", {name:"New chat in " + name});
  await link.click();
  await expect(link).toHaveAttribute("aria-current", "page");
  await expect(link.getByText("projects", {exact:true})).toBeVisible();
  for (const width of [850,1180]) {
    await page.setViewportSize({width, height:800});
    await page.getByRole("button",{name:"Hide sidebar",exact:true}).focus();
    await page.mouse.move(width-1, 1);
    await expect(optionsButton).toHaveCount(0);
    const resting = await link.boundingBox();
    await link.hover();
    await expect(optionsButton).toHaveCount(0);
    const label = await link.boundingBox(), plus = await add.boundingBox();
    expect(label).toEqual(resting);
    const gap = plus!.x - (label!.x + label!.width);
    expect(gap).toBeGreaterThanOrEqual(-0.5);
    expect(gap).toBeLessThanOrEqual(8);
    await row.screenshot({path:info.outputPath("project-row-" + width + ".png")});
  }
  await link.click({button:"right"});
  await expect(menu.getByRole("menuitem", {name:"Pin to sidebar"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(link).toBeFocused();
  await add.click();
  await expect(page).toHaveURL(/#\/new\?project=/);

  const phone = await browser.newContext({
    viewport:{width:375,height:740},hasTouch:true,isMobile:browser.browserType().name()!=="firefox",
  });
  try {
    const mobile = await phone.newPage();
    await mobile.goto(workspace.url);
    await mobile.getByRole("button",{name:"Show navigation"}).tap();
    const folder = mobile.getByRole("group",{name,exact:true});
    const mobileLink = folder.getByRole("button",{name,exact:true});
    const mobileMenu = mobile.getByRole("menu",{name:"Actions for " + name});
    await expect(folder.getByRole("button",{name:"Actions for " + name,includeHidden:true})).toHaveCount(0);
    const startUrl = mobile.url();
    await longPressForMenu(mobile,mobileLink,mobileMenu);
    await expect(mobile).toHaveURL(startUrl);
    await mobileMenu.getByRole("menuitem",{name:"Pin to sidebar"}).tap();
    const pinned = mobile.getByRole("region",{name:"Pinned"});
    await expect(pinned.getByRole("button",{name:"juniper-python",exact:true})).toBeVisible();
    await expect(mobileMenu).toBeHidden();
    await mobileLink.tap();
    await expect(mobile).toHaveURL(/#\/project\?project=/);
    await mobile.getByRole("button",{name:"Show navigation"}).tap();
    await folder.getByRole("button",{name:"New chat in " + name}).tap();
    await expect(mobile).toHaveURL(/#\/new\?project=/);
    const tabs = mobile.getByRole("tablist",{name:"Open tabs"});
    const tab = tabs.getByRole("tab",{name,exact:true});
    await longPressForMenu(mobile,tab,mobile.getByRole("menu",{name:"Actions for " + name, exact:true}));
    await mobile.keyboard.press("Escape");
    await expect(tab).toBeFocused();
  } finally { await phone.close(); }
});

test("sidebar pins give projects and one-off chats independent shortcuts", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"Release tools");
  await mkdir(folder);
  const base=new URL("/api/",page.url()).href;
  const project=await (await page.request.post(base+"projects",{data:{path:folder}})).json();
  expect((await page.request.post(base+"chats",{data:{title:"Inspect release diff",project_id:project.id}})).ok()).toBeTruthy();
  const chat=await (await page.request.post(base+"chats",{data:{title:"Read release notes"}})).json();
  await page.reload();
  const sidebar=page.getByLabel("Workspace navigation",{exact:true});
  const group=sidebar.getByRole("group",{name:"Release tools",exact:true});
  const projectLink=group.getByRole("button",{name:"Release tools",exact:true});
  const nested=group.getByRole("button",{name:"Inspect release diff",exact:true});
  const chatLink=sidebar.getByRole("group",{name:"One-off chats"}).getByRole("button",{name:"Read release notes",exact:true});
  const projectMenu=page.getByRole("menu",{name:"Actions for Release tools"});
  await expect(projectLink).toBeVisible();
  await expect(sidebar.getByRole("button",{name:/^Actions for /,includeHidden:true})).toHaveCount(0);
  await projectLink.press("Shift+F10");
  await expect(projectMenu.getByRole("menuitem",{name:"Pin to sidebar"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(projectMenu).toBeHidden();
  await expect(projectLink).toBeFocused();
  const startUrl=page.url();
  await nested.click({button:"right"});
  const nestedMenu=page.getByRole("menu",{name:"Actions for Inspect release diff"});
  await expect(nestedMenu.getByRole("menuitem",{name:"Pin to sidebar"})).toBeFocused();
  await expect(page).toHaveURL(startUrl);
  await page.getByRole("textbox",{name:"Message",exact:true}).click();
  await expect(nestedMenu).toBeHidden();
  await projectLink.click({button:"right"});
  await projectMenu.getByRole("menuitem",{name:"Pin to sidebar"}).click();
  await chatLink.press("ContextMenu");
  await page.getByRole("menu",{name:"Actions for Read release notes"}).getByRole("menuitem",{name:"Pin to sidebar"}).click();
  const pinned=sidebar.getByRole("region",{name:"Pinned",exact:true});
  const pinnedProject=pinned.getByRole("button",{name:"Release tools",exact:true});
  await pinnedProject.click({button:"right"});
  await expect(projectMenu.getByRole("menuitem",{name:"Unpin from sidebar"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(pinnedProject).toBeFocused();
  await expect(pinned.getByRole("button",{name:/^Actions for /,includeHidden:true})).toHaveCount(0);
  await page.reload();
  await pinned.getByRole("button",{name:"Read release notes",exact:true}).click();
  await expect(page).toHaveURL(new RegExp("id="+chat.id));
  const live=await (await page.request.get(base+"state")).json();
  expect(live.projects.find((p:{id:string})=>p.id===project.id).top_pinned).toBeFalsy();
  await pinned.getByRole("button",{name:"Read release notes",exact:true}).click({button:"right"});
  await page.getByRole("menuitem",{name:"Unpin from sidebar"}).click();
  await expect(pinned.getByRole("button",{name:"Read release notes",exact:true})).toHaveCount(0);
  await expect(sidebar.getByRole("group",{name:"One-off chats"}).getByRole("button",{name:"Read release notes",exact:true})).toBeVisible();
});
test("owner chooses which projects share context for suggestions", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const projects = new URL("/api/projects", page.url()).href;
  const state = new URL("/api/state", page.url()).href;
  const ids = [];
  for (const name of ["SDK", "Conformance", "Private notes", ...Array.from({length:10},(_,i)=>"Sample "+i)]) {
    const path = join(workspace.dir, name);
    await mkdir(path);
    const response = await page.request.post(projects, { data: {path} });
    expect(response.ok()).toBeTruthy();
    ids.push((await response.json()).id);
  }
  await page.reload();
  await page.getByRole("button", {name: /^Settings/}).click();
  await page.getByRole("navigation", {name:"Settings sections"}).getByRole("button", {name:"Workspace"}).click();
  const choose = page.getByRole("button", {name: "Choose projects"});
  await choose.click();
  const dialog = page.getByRole("dialog", {name:"Projects for suggestions"});
  const search = dialog.getByRole("searchbox",{name:"Find projects"});
  await search.fill("SDK");
  await dialog.getByRole("checkbox", {name:/SDK/}).check();
  await expect(dialog.getByRole("button", {name:"Save projects"})).toBeDisabled();
  await search.fill("Conformance");
  await expect(dialog.getByRole("checkbox", {name:/SDK/})).toHaveCount(0);
  await dialog.getByRole("checkbox", {name:/Conformance/}).check();
  await dialog.getByRole("button", {name:"Save projects"}).click();
  await expect(dialog).toBeHidden();
  expect((await (await page.request.get(state)).json()).preferences.suggestion_project_ids.sort()).toEqual(ids.slice(0,2).sort());
  await choose.click();
  await expect(dialog.getByRole("checkbox", {name:/Private notes/})).not.toBeChecked();
  await dialog.getByRole("checkbox", {name:/SDK/}).uncheck();
  await dialog.getByRole("button", {name:"Cancel"}).click();
  const enabled = page.getByRole("switch", {name:"Suggest follow-up work"});
  await enabled.click();
  await expect(enabled).not.toBeChecked();
  await expect(choose).toBeHidden();
  const prefs = (await (await page.request.get(state)).json()).preferences;
  expect(prefs.auto_suggestions).toBe(false);
  expect(prefs.suggestion_project_ids.sort()).toEqual(ids.slice(0,2).sort());
});
test("local experiments show effective coverage and leave GitHub roles intact", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const base = new URL("/api/", page.url()).href;
  expect((await page.request.patch(base+"preferences", {data:{initiative:"high",auto_suggestions:false}})).ok()).toBe(true);
  const ids: Record<string,string> = {};
  for (const [name, role] of [["Engine", "Maintainer"], ["SDK", "Contributor"]]) {
    const path = join(workspace.dir,name);
    await mkdir(path);
    const created = await page.request.post(base+"projects",{data:{path,role}});
    expect(created.ok()).toBe(true);
    ids[name] = (await created.json()).id;
  }
  await page.goto(workspace.url+"#/settings");
  await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Workspace",exact:true}).click();
  const summary = page.locator("summary").filter({hasText:"Local experiments"});
  await expect(summary).toContainText("1 of 2 projects eligible");
  await summary.click();
  const coverage = summary.locator("..");
  await coverage.getByRole("combobox",{name:"Project",exact:true}).selectOption(ids.SDK);
  await expect(coverage).toContainText("GitHub role · Contributor");
  const experiments = coverage.getByRole("combobox",{name:"Local experiments"});
  await expect(experiments).toHaveValue("inherit");
  await experiments.selectOption("on");
  await expect(summary).toContainText("2 of 2 projects eligible");
  await expect(coverage).toContainText("After 30 idle minutes");
  await expect(coverage).toContainText("Contributor watches still follow only your own pull requests");
  await page.getByRole("combobox",{name:"Workspace initiative"}).selectOption("no");
  await expect(summary).toContainText("0 of 2 projects eligible");
  await expect(coverage).toContainText("Paused while workspace initiative is Off");
  await expect(experiments).toHaveValue("on");
  await page.getByRole("combobox",{name:"Workspace initiative"}).selectOption("medium");
  await expect(summary).toContainText("1 of 2 projects eligible");
  await page.getByLabel("Workspace navigation",{exact:true}).getByRole("button",{name:"SDK",exact:true}).click();
  const projectSetting = page.getByRole("combobox",{name:"Local experiments"});
  await expect(projectSetting).toHaveValue("on");
  await expect(page.getByRole("combobox",{name:"Project role"})).toHaveValue("Contributor");
  await projectSetting.selectOption("off");
  await expect(page.locator("#project-experiments-status")).toHaveText("Off for this project.");
  await page.reload();
  await expect(projectSetting).toHaveValue("off");
});

test("project role watches follow a fork, persist opt-out and retire previous scopes", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const base = new URL("/api/",page.url()).href;
  expect((await page.request.patch(base+"preferences",{data:{initiative:"no"}})).ok()).toBeTruthy();
  const projectName = "Review workflow";
  const folder = join(workspace.dir,projectName);
  execFileSync("git",["init","--quiet",folder]);
  const remote = (name:string, owner:string) => execFileSync("git",["-C",folder,"remote","add",name,"https://github.com/"+owner+"/widget.git"]);
  remote("origin","fixture-owner");
  remote("upstream","fixture-upstream");
  const result = await page.request.post(base+"projects",{data:{path:folder}});
  expect(result.ok()).toBeTruthy();
  const projectId = (await result.json()).id;
  await page.reload();
  const nav = page.getByLabel("Workspace navigation",{exact:true});
  const openProject = () => nav.getByRole("button",{name:projectName,exact:true}).click();
  await openProject();
  const role = page.getByRole("combobox",{name:"Project role"});
  const toggle = page.getByRole("switch",{name:"Watch GitHub for my role"});
  const status = page.locator("#github-role-watch-status");
  await expect(role).toHaveValue("Contributor");
  await expect(toggle).toBeChecked();
  await expect(status).toContainText("Reviews on pull requests you opened in fixture-upstream/widget.",{timeout:15000});
  await expect(status).toContainText("Paused while workspace initiative is Off.");
  await role.selectOption("Maintainer");
  await expect(status).toContainText("Issues, pull requests and reviews on your PRs in fixture-owner/widget.",{timeout:15000});
  const about = page.getByRole("button",{name:"About project roles"});
  await about.click();
  await about.scrollIntoViewIfNeeded();
  await page.screenshot({path:info.outputPath("project-role-watch.png")});
  await about.click();
  await toggle.uncheck();
  // The switch changes optimistically. Wait for the saved preference before reloading.
  await expect(toggle).toBeEnabled();
  await expect(status).toContainText("off for this project");
  await page.reload();
  await expect(toggle).not.toBeChecked();
  await toggle.check();
  // The host reads Git remotes asynchronously, then the idle workspace polls every 4.5s.
  await expect(status).toContainText("Issues, pull requests and reviews on your PRs in fixture-owner/widget.",{timeout:15000});
  await page.getByRole("button",{name:"Open project watches"}).click();
  const rows = page.locator(".watch-list .watch-row");
  await expect(rows.filter({hasText:"fixture-owner/widget"})).toHaveCount(1);
  await expect(rows.filter({hasText:"fixture-upstream/widget"})).toHaveCount(0);
  const state = await (await page.request.get(base+"state")).json();
  expect(state.projects.find((project:{id:string}) => project.id === projectId).github_role_watch).toBe(true);
});

test("Recent chats combines project and one-off activity, then restores the sidebar filters and folders", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const endpoint = (path: string) => new URL("/api/" + path, page.url()).href;
  async function create(path: string, data: Record<string, unknown>) {
    const response = await page.request.post(endpoint(path), {data});
    expect(response.ok()).toBe(true);
    return (await response.json()).id as string;
  }
  async function patch(path: string, data: Record<string, unknown>) {
    expect((await page.request.patch(endpoint(path), {data})).ok()).toBe(true);
  }
  async function project(name: string) {
    const path = join(workspace.dir, name);
    await mkdir(path);
    return create("projects", {path});
  }
  const research = await project("Research");
  const sdk = await project("SDK");
  const hidden = await project("Hidden project");
  const revised = await create("chats", {project_id: research, title:"Check cache"});
  const solo = await create("chats", {title:"Plan upgrade"});
  await create("chats", {project_id: sdk, title:"Review retry policy"});
  await patch("chats/" + revised, {title:"Check cache invalidation"});
  await create("chats", {project_id: hidden, title:"Concealed discussion"});
  await patch("projects/" + hidden, {sidebar_hidden:true});
  const archived = await create("chats", {title:"Retired discussion"});
  await patch("chats/" + archived, {archived:true});
  const preferences = {projects_group:"role", projects_sort:"name", chats_sort:"name"};
  await patch("preferences", preferences);
  await page.reload();

  const nav = page.getByRole("complementary", {name:"Workspace navigation"});
  const toggle = nav.getByRole("button", {name:"Recent chats", exact:true});
  const sdkFolder = nav.getByRole("button", {name:"Toggle SDK", exact:true});
  await sdkFolder.click();
  await expect(sdkFolder).toHaveAttribute("aria-expanded", "false");
  await expect(nav.getByRole("heading", {name:"Contributor", exact:true})).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await toggle.press("Enter");
  await expect(toggle).toHaveAttribute("aria-pressed", "true");

  const recent = nav.getByRole("region", {name:"Recent chats", exact:true});
  const rows = recent.locator("button.chat-tree-row");
  await expect(rows).toHaveCount(3);
  const state = async () => (await (await page.request.get(endpoint("state"))).json()).preferences;
  await expect.poll(state).toMatchObject({...preferences, sidebar_recent_chats: true});
  await page.reload();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await expect(rows.nth(0)).toHaveAccessibleName(/Check cache invalidation.*Research/i);
  await expect(rows.nth(0)).toContainText("Check cache invalidation");
  await expect(rows.nth(0).getByText("Research", {exact:true})).toBeVisible();
  await expect(rows.nth(1)).toContainText("Review retry policy");
  await expect(rows.nth(1).getByText("SDK", {exact:true})).toBeVisible();
  await expect(rows.nth(2)).toContainText("Plan upgrade");
  await expect(rows.nth(2)).not.toContainText(/Research|SDK/);
  await expect(nav.getByRole("group", {name:"One-off chats", exact:true})).toHaveCount(0);
  await rows.nth(0).click();
  await expect(page).toHaveURL(new RegExp("#/chat\\?id=" + revised));
  await rows.nth(2).click();
  await expect(page).toHaveURL(new RegExp("#/chat\\?id=" + solo));
  await toggle.click();

  await expect(recent).toHaveCount(0);
  await expect(sdkFolder).toHaveAttribute("aria-expanded", "false");
  await expect(nav.getByRole("heading", {name:"Contributor", exact:true})).toBeVisible();
  await expect(nav.getByRole("group", {name:"One-off chats", exact:true}).getByRole("button", {name:"Plan upgrade", exact:true})).toBeVisible();
  await expect.poll(state).toMatchObject({...preferences, sidebar_recent_chats:false});
  await toggle.click();
  const orderButton = nav.getByRole("button", {name:"Group and sort projects and chats"});
  await orderButton.click();
  await expect(recent).toHaveCount(0);
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(nav.getByRole("radio", {name:"Name (A–Z)"})).toBeChecked();
});

test("Recent chats pages through similar project names at the narrowest sidebar width", async ({page, workspace}, info) => {
  await page.goto(workspace.url);
  const nav = page.getByRole("complementary", {name:"Workspace navigation"});
  await nav.getByRole("button", {name:"Recent chats", exact:true}).click();
  const recent = nav.getByRole("region", {name:"Recent chats", exact:true});
  await expect(recent.getByText("No recent chats.", {exact:true})).toBeVisible();

  const api = new URL("/api/", page.url()).href;
  const projects: string[] = [];
  const projectName = "Search Infra SDK";
  for (const copy of ["upstream", "fork"]) {
    const path = join(workspace.dir, copy, projectName);
    await mkdir(path, {recursive:true});
    const response = await page.request.post(api + "projects", {data:{path}});
    expect(response.ok()).toBe(true);
    projects.push((await response.json()).id);
  }
  const longTitle = "Investigate the regression in the search result parser";
  for (let i = 0; i < 18; i++) {
    const data = {title:i < 2 ? longTitle : "Research note " + i, project_id:projects[i] ?? null};
    expect((await page.request.post(api + "chats", {data})).ok()).toBe(true);
  }
  await nav.getByRole("separator", {name:"Sidebar width"}).press("Home");
  await expect.poll(async () => (await (await page.request.get(api + "state")).json()).preferences.sidebar_width).toBe(192);
  await page.reload();
  const rows = recent.locator(".chat-tree-row");
  await expect(rows).toHaveCount(15);
  await recent.getByRole("button", {name:"Show more chats (3)"}).click();
  await expect(rows).toHaveCount(18);
  for (const copy of ["upstream", "fork"]) {
    const projectLabel = projectName + " · " + copy;
    const row = recent.getByRole("button", {name:longTitle + " · " + projectLabel, exact:true});
    await row.scrollIntoViewIfNeeded();
    await expect(row.getByText(projectLabel, {exact:true})).toBeVisible();
    expect(await row.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  }
  expect(await nav.evaluate(el => Math.round(el.getBoundingClientRect().width))).toBe(192);
  await nav.screenshot({path:info.outputPath("recent-sidebar-narrow.png")});
});

test("Recent chats folds automatic updates per project and PR while each conversation stays reachable", async ({page, workspace}, info) => {
  await page.goto(workspace.url);
  const api = new URL("/api/", page.url()).href;
  async function create(resource:string, data:Record<string,unknown>) {
    const response = await page.request.post(api + resource, {data});
    expect(response.ok()).toBe(true);
    return (await response.json()).id as string;
  }
  async function project(name:string) {
    const path = join(workspace.dir, name);
    await mkdir(path);
    return create("projects", {path});
  }
  const sdk = await project("Search SDK");
  const fork = await project("Other checkout");
  const events = [
    {project_id:sdk, repository:"org/sdk", reviewer:"reviewer[bot]", review_state:"inline", status:"completed"},
    {project_id:sdk, repository:"other/sdk", reviewer:"sam", review_state:"comment", status:"completed"},
    {project_id:sdk, repository:"org/sdk", reviewer:"alex", review_state:"COMMENTED", status:"waiting_input"},
    {project_id:fork, repository:"org/sdk", reviewer:"lee", review_state:"comment", status:"completed"},
    {project_id:sdk, repository:"org/sdk", reviewer:"pat", review_state:"COMMENTED", status:"failed"},
    {project_id:sdk, repository:"org/sdk", reviewer:"jo", review_state:"comment", status:"completed", manual:true},
  ];
  const chats = await Promise.all(events.map(async event => {
    const title = event.reviewer + " · Feedback on your PR · " + event.repository + "#10: Improve search results";
    const id = await create("chats", {project_id:event.project_id, title:event.manual ? "My notes" : title});
    return {...event, id, title};
  }));
  const experiment = await create("chats", {project_id:sdk, title:"Experiment · Search SDK"});
  await page.request.patch(api + "preferences", {data:{sidebar_recent_chats:true, sidebar_chat_page_size:2, sidebar_width:362}});
  const stamp = Date.now();
  await page.route("**/api/state", async route => {
    const data = await (await route.fetch({headers:{"if-none-match":""}})).json();
    Object.assign(data.chats.find((item:{id:string}) => item.id === experiment), {
      origin:"watch", watch_kind:"initiative", title_source:undefined, updated_at:new Date(stamp - 3600000).toISOString(),
    });
    chats.forEach(({id, reviewer, repository, review_state, status, title, manual}, index) => {
      const chat = data.chats.find((item:{id:string}) => item.id === id);
      const updated_at = new Date(stamp - (index+1)*60000).toISOString();
      Object.assign(chat, {updated_at, origin:"watch", watch_kind:"github_notifications", title_source:manual ? "manual" : undefined});
      if (!index) chat.latest_result_id = "writer-" + id;
      if (!index || status === "failed") {
        // Late inline evidence reuses the chat even if the PR was renamed in between.
        const later = new Date(stamp).toISOString();
        data.runs.push({
          id:"late-"+id, chat_id:id, project_id:chat.project_id, provider:"github-inbox", status:"completed",
          github_work:"feedback_fix", repository, subject_number:10, reviewer, review_state:"inline",
          title:index ? title : title.replace("Improve search results", "Rank search results"), created_at:later, updated_at:later,
        });
      }
      const base = {chat_id:id, project_id:chat.project_id, title, created_at:updated_at, updated_at};
      data.runs.push(
        {...base, id:"writer-"+id, provider:"copilot", status, question: status === "waiting_input" ? {id:"q",message:"Confirm changes"} : null},
        {...base, id:"inbox-"+id, provider:"github-inbox", status:"completed", github_work:"feedback_fix",
          repository, subject_number:10, reviewer, review_state},
      );
    });
    await route.fulfill({json:data});
  });
  await page.reload();
  const recent = page.getByRole("region", {name:"Recent chats"});
  const group = recent.getByRole("button", {name:/Improve search results.*Search SDK.*3 updates/});
  await expect(group).toHaveAttribute("aria-expanded", "false");
  await expect(group).toHaveAccessibleDescription(/Failed/);
  await expect(group.locator('[data-state="waiting"]')).toBeVisible();
  await expect(group.locator('[data-state="unread"]')).toBeVisible();
  await expect(recent.getByRole("button", {name:/^Comment .*sam .*other\/sdk/})).toBeVisible();
  await recent.getByRole("button", {name:"Show more chats (3)"}).click();
  await expect(recent.getByRole("button", {name:/^Comment .*lee .*Other checkout/})).toBeVisible();
  await expect(recent.getByRole("button", {name:"My notes · Search SDK"})).toBeVisible();
  await recent.getByRole("button", {name:"Show more chats (1)"}).click();
  const trial = recent.getByRole("button", {name:"Experiment · Search SDK", exact:true});
  await expect(trial.getByText("Experiment", {exact:true})).toBeVisible();
  await expect(trial.getByText("Search SDK", {exact:true})).toBeVisible();
  await group.press("Enter");
  const updates = recent.getByRole("group", {name:/Improve search results/});
  const rows = updates.locator("button.chat-tree-row");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toContainText("reviewer");
  await expect(rows.nth(1)).toContainText("alex");
  await expect(rows.nth(2)).toContainText("Review");
  await expect(rows.nth(2)).toContainText("Failed");
  await rows.first().press("Shift+F10");
  await expect(page.getByRole("menuitem", {name:"Pin to sidebar"})).toBeFocused();
  await page.keyboard.press("Escape");
  await rows.first().click();
  await expect(page).toHaveURL(new RegExp("#/chat\\?id=" + chats[0].id));
  await page.reload();
  await expect(rows.first()).toHaveAttribute("aria-current","page");
  await expect(group.locator('[data-state="unread"]')).toHaveCount(0);
  await expect(group.locator('[data-state="waiting"]')).toBeVisible();
  await page.getByRole("separator", {name:"Sidebar width"}).press("Home");
  await expect.poll(() => recent.evaluate(el => el.clientWidth)).toBeLessThan(192);
  expect(await recent.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
  await recent.screenshot({path:info.outputPath("recent-updates-narrow.png")});
  await group.click();
  await expect(updates).toBeHidden();
});

test("saved list order is shared by sidebar and project after reload", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const endpoint = (path: string) => new URL("/api/" + path, page.url()).href;
  for (const name of ["Zebra", "Alder"]) {
    const path = join(workspace.dir, name);
    await mkdir(path);
    const result = await page.request.post(endpoint("projects"), { data: { path, role: name === "Zebra" ? "Maintainer" : "Contributor" } });
    expect(result.ok()).toBeTruthy();
    const { id } = await result.json();
    if (name === "Zebra") for (const title of ["Review logs", "Check release"]) {
      expect((await page.request.post(endpoint("chats"), { data: { title, project_id: id } })).ok()).toBeTruthy();
    }
  }
  await page.reload();
  const nav = page.locator("aside.sidebar");
  await nav.getByRole("button", { name: "Group and sort projects and chats" }).click();
  await nav.getByRole("radio",{name:"Project role"}).check();
  await expect(nav.getByRole("heading", { name: "Contributor" })).toBeVisible();
  await nav.getByRole("region",{name:"Group and sort projects and chats"}).getByRole("button",{name:"Chats"}).click();
  await nav.getByRole("radio",{name:"Name (A–Z)"}).check();
  await page.keyboard.press("Escape");
  await nav.getByRole("button", { name: "Zebra", exact: true }).click();
  const role = page.getByRole("combobox", {name: "Project role"});
  const aboutRole = page.getByRole("button", {name:"About project roles"});
  await aboutRole.focus();
  await aboutRole.press("Enter");
  await expect(aboutRole).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator("#project-role-help")).toContainText("Copilot, a maintainer or another contributor");
  await expect(page.locator("#project-role-help")).toContainText("Each new issue or incoming pull request starts a project chat");
  await aboutRole.press("Escape");
  await expect(page.locator("#project-role-help")).toBeHidden();
  await expect(aboutRole).toBeFocused();
  await expect(page.getByRole("textbox", {name:"Custom project role"})).toHaveCount(0);
  await role.selectOption("");
  const customRole = page.getByRole("textbox", {name:"Custom project role"});
  await expect(customRole).toBeFocused();
  await customRole.fill("  ");
  await expect(page.getByRole("button",{name:"Save role"})).toBeDisabled();
  await customRole.press("Escape");
  await expect(role).toHaveValue("Maintainer");
  await role.selectOption("Contributor");
  await expect.poll(async () => (await (await page.request.get(endpoint("state"))).json()).projects.find((p: {name:string}) => p.name === "Zebra").role).toBe("Contributor");
  await role.selectOption("");
  await customRole.fill("Release engineer");
  await customRole.press("Enter");
  await expect(role).toHaveValue("Release engineer");
  await expect(page.getByRole("switch", {name:"Watch GitHub for my role"})).toHaveCount(0);
  await page.reload();
  await expect(role).toHaveValue("Release engineer");
  await role.selectOption("Maintainer");
  await expect(nav.getByRole("heading", { name: "Maintainer", exact: true })).toBeVisible();
  await page.getByRole("main").getByRole("button", { name: "Group and sort chats" }).click();
  await expect(page.getByRole("main").getByRole("radio",{name:"Name (A–Z)"})).toBeChecked();
  await expect(page.getByRole("main").locator(".list-row").first()).toContainText("Check release");
  await page.getByRole("main").getByRole("radio",{name:"Started by"}).check();
  await expect(page.getByRole("main").getByRole("heading", { name: "You", exact: true })).toBeVisible();
  await page.reload();
  await expect(nav.getByRole("heading", { name: "Maintainer", exact: true })).toBeVisible();
  await expect(nav.getByRole("heading", { name: "You", exact: true })).toBeVisible();
  await expect(page.getByRole("main").locator(".list-row").first()).toContainText("Check release");
});

test("imported chats show conversation activity, keep later replies and omit unavailable dates", async ({ page, workspace }) => {
  const now = Date.now();
  const hoursAgo = (hours: number) => new Date(now - hours * 3_600_000).toISOString();
  const importedAt = hoursAgo(8);
  const original = hoursAgo(12 * 24);
  const resumed = hoursAgo(2);
  const imported = {provider:"codex", cwd:null, can_resume:false, imported_at:importedAt};
  const chats = [
    {id:"undated", title:"Undated conversation", updated_at:importedAt, native_import:{...imported, last_activity_at:null}},
    {id:"historical", title:"Historical conversation", updated_at:original, native_import:{...imported, last_activity_at:original}},
    {id:"continued", title:"Continued conversation", updated_at:resumed, native_import:{...imported, last_activity_at:original}},
  ].map(chat => ({...chat, created_at:importedAt, project_id:null, native_import:{...chat.native_import, session_id:chat.id}}));
  const unknown = chats[0];
  await page.route("**/api/state", async route => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
    const state = await response.json();
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json:{...state, chats:[...chats, ...state.chats]}});
  });
  await page.route("**/api/chats/undated", route => route.fulfill({json:{...unknown, runs:[], messages:[
    {id:"undated-message", role:"assistant", content:"Original reply without a timestamp", imported:true, created_at:importedAt, native_time_unknown:true},
  ]}}));
  await page.goto(workspace.url);
  const list = page.getByRole("group",{name:"One-off chats"});
  const rows = list.locator("button.chat-tree-row");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toHaveAccessibleName("Continued conversation");
  await expect(rows.nth(0).locator("time")).toHaveAttribute("datetime", resumed);
  await expect(rows.nth(1).locator("time")).toHaveAttribute("datetime", original);
  await expect(rows.nth(1).locator("time")).toHaveText("12d");
  const undated = list.getByRole("button",{name:unknown.title, exact:true});
  await expect(undated.locator("time")).toHaveCount(0);
  const preferences = new URL("/api/preferences", workspace.url);
  expect((await page.request.patch(preferences.href,{data:{chats_sort:"oldest", chats_group:"date"}})).ok()).toBe(true);
  await page.reload();
  await expect(rows.nth(0)).toHaveAccessibleName("Historical conversation");
  await expect(rows.nth(2)).toHaveAccessibleName(unknown.title);
  await expect(list.getByRole("heading").last()).toHaveText("Date unknown");
  const recentToggle = page.getByRole("button", {name:"Recent chats", exact:true});
  await recentToggle.click();
  const recentRows = page.getByRole("region", {name:"Recent chats", exact:true}).locator("button.chat-tree-row");
  await expect(recentRows).toHaveCount(3);
  await expect(recentRows.nth(0)).toHaveAccessibleName("Continued conversation");
  await expect(recentRows.nth(1)).toHaveAccessibleName("Historical conversation");
  await expect(recentRows.nth(2)).toHaveAccessibleName(unknown.title);
  await recentToggle.click();
  await undated.click();
  const message = page.locator("[data-message-id=undated-message]");
  await expect(message).toContainText("Original reply without a timestamp");
  await expect(message.locator("time")).toHaveCount(0);
});

function markImportedChats(dir: string, sessions: {id:string, cwd:string | null, canResume?:boolean}[]) {
  // Store native source metadata while the real host serves the transcript and workspace.
  execFileSync(python,["-c",[
    "import json, sqlite3, sys",
    "with sqlite3.connect(sys.argv[1]) as db:",
    "    for chat in json.loads(sys.argv[2]):",
    "        db.execute(\"UPDATE objects SET data=json_set(data, '$.native_import', json_object('provider','codex','account','fixture','session_id',?, 'cwd',?, 'can_resume',?)) WHERE kind='chat' AND id=?\", (chat['id'], chat['cwd'], int(chat.get('canResume', False)), chat['id']))",
  ].join("\n"),join(dir,"state","workspace.sqlite3"),JSON.stringify(sessions)]);
}

test("the project tree keeps imported and local chats together and reveals older chats in place", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const endpoint = (path: string) => new URL("/api/" + path, page.url()).href;
  const path = join(workspace.dir,"Catalog");
  await mkdir(path);
  const project = await (await page.request.post(endpoint("projects"),{data:{path}})).json();
  async function add(title: string, project_id: string | null) {
    return (await (await page.request.post(endpoint("chats"),{data:{title,project_id}})).json()).id as string;
  }
  const imported = await add("Imported project chat",project.id);
  const old = await add("Z earlier imported chat",project.id);
  const oneOff = await add("Imported one-off",null);
  await add("Local project chat",project.id);
  for (let n=0;n<8;n++) await add("Routine project chat " + n,project.id);
  markImportedChats(workspace.dir,[{id:imported,cwd:path},{id:old,cwd:path},{id:oneOff,cwd:null}]);
  const nav = page.getByRole("complementary",{name:"Workspace navigation"});
  const folder = nav.getByRole("group",{name:"Catalog",exact:true});
  const oneOffs = nav.getByRole("group",{name:"One-off chats"});
  expect((await page.request.patch(endpoint("preferences"),{data:{chats_sort:"name"}})).ok()).toBe(true);
  await page.goto(new URL("#/new",workspace.url).href);
  await page.reload();
  await expect(folder.getByRole("button",{name:"Imported project chat",exact:true})).toBeVisible();
  await expect(folder.getByRole("button",{name:"Local project chat",exact:true})).toBeVisible();
  await expect(oneOffs.getByRole("button",{name:"Imported one-off",exact:true})).toBeVisible();
  await expect(nav.getByRole("button",{name:"Imported project chat",exact:true})).toHaveCount(1);
  await expect(oneOffs.getByRole("button",{name:"Imported project chat",exact:true})).toHaveCount(0);
  await expect(folder.locator(".chat-signal")).toHaveCount(0);
  await expect(folder.getByRole("button",{name:"Local project chat",exact:true}).locator("time")).toBeVisible();
  await page.screenshot({path:info.outputPath("project-tree.png")});
  const older = folder.getByRole("button",{name:"Z earlier imported chat",exact:true});
  await expect(older).toHaveCount(0);
  await folder.getByRole("button",{name:/Show more chats/}).click();
  await expect(older).toBeVisible();
  expect(new URL(page.url()).hash).toBe("#/new");
  await older.click();
  await page.reload();
  await expect(older).toHaveAttribute("aria-current","page");
  await expect(older).toHaveCount(1);
});

test("imported session notice aligns with the composer and appears only before a fresh session", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const endpoint = new URL("/api/chats",workspace.url).href;
  const chat = await (await page.request.post(endpoint,{data:{title:"Imported research"}})).json();
  markImportedChats(workspace.dir,[{id:chat.id,cwd:null}]);
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await page.reload();
  const composer = page.locator(".chat-view .composer");
  const message = composer.getByRole("textbox",{name:"Message",exact:true});
  const notice = page.getByText("Your next message starts a new session using this chat as context.",{exact:true});
  async function checkAlignment(width:number, layout:string) {
    await page.setViewportSize({width,height:800});
    await expect(notice).toBeVisible();
    await expect(message).toHaveAccessibleDescription(/Your next message starts a new session/);
    // Read both siblings in one frame as the Inspector responds to the new viewport.
    const spacing = await notice.evaluate(el => {
      const hint = el.getBoundingClientRect();
      const input = el.parentElement!.querySelector(".composer")!.getBoundingClientRect();
      return {left: Math.abs(hint.left - input.left), width: Math.abs(hint.width - input.width), gap: input.top - hint.bottom};
    });
    expect(spacing.left).toBeLessThan(1);
    expect(spacing.width).toBeLessThan(1);
    expect(spacing.gap).toBeGreaterThanOrEqual(6);
    if (layout === "mobile") {
      expect(await notice.evaluate(el=>el.clientHeight / parseFloat(getComputedStyle(el).lineHeight))).toBeGreaterThan(1);
    }
    await page.screenshot({path:info.outputPath("imported-session-"+layout+".png")});
  }
  await checkAlignment(1440,"desktop");
  await page.getByRole("button",{name:"Workspace inspector"}).click();
  const inspector = page.getByRole("complementary",{name:"Inspector",exact:true});
  await expect(inspector).toBeVisible();
  await checkAlignment(960,"inspector");
  await inspector.getByRole("button",{name:"Close inspector"}).click();
  await checkAlignment(350,"mobile");
  markImportedChats(workspace.dir,[{id:chat.id,cwd:null,canResume:true}]);
  await page.reload();
  await expect(message).toBeEnabled();
  await expect(notice).toHaveCount(0);
  markImportedChats(workspace.dir,[{id:chat.id,cwd:null}]);
  expect((await page.request.patch(endpoint+"/"+chat.id,{data:{archived:true}})).ok()).toBe(true);
  await page.reload();
  await expect(page.getByText("Archived chat",{exact:true})).toBeVisible();
  await expect(notice).toHaveCount(0);
});

test("large project trees remember folder choices and distinguish duplicate checkouts", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const endpoint = (path: string) => new URL("/api/" + path, page.url()).href;
  const paths = [join(workspace.dir,"team","sdk"),join(workspace.dir,"personal","sdk"),
    ...Array.from({length:12},(_,i)=>join(workspace.dir,"Project-"+i))];
  await Promise.all(paths.map(path=>mkdir(path,{recursive:true})));
  const batch = await (await page.request.post(endpoint("projects/open-folders"),{data:{paths}})).json();
  expect(batch.projects).toHaveLength(14);
  const canonicalPath = await realpath(paths[0]);
  const sdk = batch.projects.find((project:{path:string})=>project.path===canonicalPath);
  const chat = await (await page.request.post(endpoint("chats"),{data:{title:"Selected session",project_id:sdk.id}})).json();
  await page.reload();
  const nav = page.getByRole("complementary",{name:"Workspace navigation"});
  const team = nav.getByRole("group",{name:"sdk · team",exact:true});
  const personal = nav.getByRole("group",{name:"sdk · personal",exact:true});
  await expect(nav.locator(".disclosure[aria-expanded=true]")).toHaveCount(0);
  await expect(team.getByRole("button",{name:"sdk · team",exact:true})).toHaveAttribute("title",canonicalPath);
  await expect(nav.locator(".project-signals")).toHaveCount(0);
  const fold = personal.getByRole("button",{name:"Toggle sdk · personal"});
  await fold.click();
  await page.reload();
  await expect(fold).toHaveAttribute("aria-expanded","true");
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await expect(team.getByRole("button",{name:"Selected session",exact:true})).toHaveAttribute("aria-current","page");
  await expect(nav.locator(".disclosure[aria-expanded=true]")).toHaveCount(2);
  await team.getByRole("button",{name:"Toggle sdk · team"}).click();
  await expect(team.getByRole("button",{name:"Selected session",exact:true})).toHaveCount(0);
  await page.goto(new URL("#/new",workspace.url).href);
  await page.reload();
  await expect(team.getByRole("button",{name:"Toggle sdk · team"})).toHaveAttribute("aria-expanded","false");
  await expect(fold).toHaveAttribute("aria-expanded","true");
});

test("Windows caption buttons leave space for all six project chat tools", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Sample");
  await mkdir(folder);
  const post = async (path:string,data:object) =>
    (await page.request.post(new URL("/api/"+path,workspace.url).href,{data})).json();
  const project = await post("projects",{path:folder});
  const chat = await post("chats",{title:"Review this",project_id:project.id});
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await page.reload();
  await page.getByRole("button",{name:"Workspace inspector"}).click();
  const tools = page.getByRole("group",{name:"Workspace tools"});
  await expect(tools.getByRole("button")).toHaveCount(6);
  await page.locator(".with-inspector").evaluate(el => {
    document.documentElement.classList.add("windows-overlay");
    document.documentElement.style.setProperty("--caption-width","255px");
    (el as HTMLElement).style.setProperty("--inspector-width","520px");
  });
  const scope = page.locator(".inspector-heading .eyebrow");
  const files = tools.getByRole("button",{name:"Files",exact:true});
  await expect(scope).toBeVisible();
  const label = (await scope.boundingBox())!;
  const firstTool = (await files.boundingBox())!;
  expect(label.x + label.width).toBeLessThanOrEqual(firstTool.x);
  expect(firstTool.y).toBeGreaterThanOrEqual(40);
  // At lower Electron zoom the caption grows in both dimensions. The
  // narrow dock puts the tools on a separate row below the close button.
  for (const [width, height, dock] of [[284,83,420], [340,100,450]]) {
    await page.locator(".with-inspector").evaluate((el, [w,h,d]) => {
      document.documentElement.style.setProperty("--caption-width", w+"px");
      document.documentElement.style.setProperty("--caption-height", h+"px");
      (el as HTMLElement).style.setProperty("--inspector-width", d+"px");
    }, [width,height,dock]);
    const blocked = await page.locator(".inspector-header button").evaluateAll((buttons,[w,h]) =>
      buttons.filter(button => {
        const rect = button.getBoundingClientRect();
        return rect.width && rect.right > innerWidth-w && rect.top < h;
      }).map(button => button.getAttribute("aria-label")), [width,height]);
    expect(blocked).toEqual([]);
  }
});

test.describe("Windows caption with a compact Side chat", () => {
  test.use({hasTouch:true});
  test("keeps the close button and the first content row below or beside the controls", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const folder = join(workspace.dir,"Sample");
    await mkdir(folder);
    const post = async (path:string,data:object) =>
      (await page.request.post(new URL("/api/"+path,workspace.url).href,{data})).json();
    const project = await post("projects",{path:folder});
    const chat = await post("chats",{title:"Review this",project_id:project.id});
    await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
    await page.reload();
    await page.getByRole("button",{name:"Open a surface",exact:true}).click();
    await page.getByRole("menuitem",{name:"Side chat",exact:true}).click();
    const popout = page.getByRole("button",{name:"Open side chat in main view"});
    await expect(popout).toBeVisible();
    for (const [dock,width,height] of [[328,230,67],[352,255,74],[640,340,100]]) {
      await page.locator(".with-inspector").evaluate((el,[d,w,h]) => {
        const root = document.documentElement;
        root.classList.add("windows-overlay");
        root.style.setProperty("--caption-width",w+"px");
        root.style.setProperty("--caption-height",h+"px");
        (el as HTMLElement).style.setProperty("--inspector-width",d+"px");
      },[dock,width,height]);
      for (const button of [page.getByRole("button",{name:"Close inspector"}),popout]) {
        const rect = (await button.boundingBox())!;
        expect(rect.y >= height || rect.x+rect.width <= page.viewportSize()!.width-width).toBe(true);
      }
    }
  });
});

test("Windows caption space follows the docked inspector", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Sample");
  await mkdir(folder);
  const project = await (await page.request.post(new URL("/api/projects",workspace.url).href,{data:{path:folder}})).json();
  await page.goto(new URL("#/project?project="+project.id,workspace.url).href);
  // Chromium outside Electron has no native window buttons.
  await page.evaluate(() => {
    document.documentElement.classList.add("windows-overlay");
    document.documentElement.style.setProperty("--caption-width", "140px");
  });
  const toolbar = page.locator(".workbar");
  const rightGap = () => toolbar.evaluate(el =>
    el.closest(".work")!.getBoundingClientRect().right - el.getBoundingClientRect().right);
  const open = page.getByRole("button",{name:"Workspace inspector"});
  await expect(open).toBeVisible();
  await expect.poll(rightGap).toBe(140);
  await open.click();
  const close = page.getByRole("button",{name:"Close inspector"});
  await expect(close).toBeVisible();
  await expect.poll(rightGap).toBe(0);
  await expect(page.locator(".open-projects")).toHaveCSS("margin-right","0px");
  // A wider Inspector can show all five Workspace tools in the title row.
  const layout = page.locator(".with-inspector");
  const original = await layout.evaluate(el => {
    const style = (el as HTMLElement).style;
    const width = style.getPropertyValue("--inspector-width");
    style.setProperty("--inspector-width","520px");
    document.documentElement.style.setProperty("--caption-width","340px");
    return width;
  });
  expect(await close.evaluate(el => {
    const box = el.getBoundingClientRect();
    return box.top >= 40 || innerWidth - box.right >= 340;
  })).toBe(true);
  await layout.evaluate((el,width) => {
    (el as HTMLElement).style.setProperty("--inspector-width",width);
    document.documentElement.style.setProperty("--caption-width","140px");
  },original);
  await page.setViewportSize({width:880,height:800});
  await expect.poll(rightGap).toBe(0);
  expect(await close.evaluate(el => innerWidth - el.getBoundingClientRect().right)).toBeGreaterThanOrEqual(140);
  // At high display scale, the caption can span the Inspector and the splitter.
  const dock = await page.locator(".with-inspector").evaluate(el =>
    parseFloat(getComputedStyle(el).getPropertyValue("--inspector-width")));
  await page.evaluate(width => document.documentElement.style.setProperty("--caption-width",width+"px"),dock+40);
  await expect.poll(rightGap).toBe(32);
  expect(await close.evaluate(el => el.getBoundingClientRect().top)).toBeGreaterThanOrEqual(40);
  await expect(page.locator(".open-projects")).toHaveCSS("margin-right","-32px");
  await page.evaluate(() => document.documentElement.style.setProperty("--caption-width","140px"));
  // At 879px the dock becomes a modal sheet, still under the native window controls.
  await page.setViewportSize({width:879,height:800});
  await expect(page.locator(".inspector-sheet")).toBeVisible();
  await expect.poll(() => close.evaluate(el => {
    const box = el.getBoundingClientRect();
    return box.top >= 40 || innerWidth - box.right >= 140;
  })).toBe(true);
  await close.click();
  await expect.poll(rightGap).toBe(140);
});

test("workspace switches inspector tools and keeps Settings navigable on mobile", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const sidebar = page.getByRole("complementary",{name:"Workspace navigation"});
  await expect(sidebar.getByRole("button",{name:"Open folder…"})).toBeVisible();
  await page.screenshot({path:info.outputPath("empty-workspace.png")});
  await page.getByRole("button",{name:"Workspace inspector"}).click();
  const inspector = page.getByRole("complementary",{name:"Inspector",exact:true});
  await inspector.getByRole("group",{name:"Workspace tools"}).getByRole("button",{name:"Activity",exact:true}).click();
  await expect(inspector.getByRole("region",{name:"Agent activity"})).toBeVisible();
  await inspector.getByRole("button",{name:"Close inspector"}).click();
  const folder = join(workspace.dir,"Search adapter");
  await mkdir(folder);
  await writeFile(join(folder,"config.json"),JSON.stringify({maxRetries:3,region:"eu"},null,2));
  const project = await (await page.request.post(new URL("/api/projects",workspace.url).href,{data:{path:folder}})).json();
  const chat = await (await page.request.post(new URL("/api/chats",workspace.url).href,{data:{title:"Review retry settings",project_id:project.id}})).json();
  await page.goto(new URL("#/project?project="+project.id,workspace.url).href);
  await expect(sidebar.getByRole("button",{name:"Review retry settings",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Workspace inspector"}).click();
  await expect(inspector.getByRole("group",{name:"Workspace tools"}).getByRole("button",{name:"Files",exact:true})).toHaveAttribute("aria-pressed","true");
  await inspector.getByRole("button",{name:/config.json/}).click();
  await expect(inspector.getByLabel("File contents")).toContainText("maxRetries");
  await page.screenshot({path:info.outputPath("project-and-inspector.png")});
  await page.setViewportSize({width:390,height:800});
  const sheet = page.getByRole("dialog",{name:"Inspector"});
  await expect(sheet.getByLabel("File contents")).toContainText("maxRetries");
  await page.screenshot({path:info.outputPath("mobile-inspector.png")});
  await sheet.getByRole("button",{name:"Close inspector"}).click();
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await page.getByRole("button",{name:"Show navigation"}).click();
  const drawer = page.getByRole("dialog",{name:"Workspace navigation"});
  await expect(drawer.getByRole("button",{name:"Review retry settings",exact:true})).toHaveAttribute("aria-current","page");
  await page.screenshot({path:info.outputPath("mobile-project-tree.png")});
  await drawer.getByRole("button",{name:"Hide sidebar"}).click();
  await page.setViewportSize({width:1180,height:800});
  await sidebar.getByRole("button",{name:"Settings",exact:true}).click();
  const sections = page.getByRole("main").getByRole("navigation",{name:"Settings sections"});
  await sections.getByRole("button",{name:"Workspace"}).click();
  await expect(page.getByRole("heading",{name:"Workspace",exact:true})).toBeVisible();
  await page.setViewportSize({width:390,height:800});
  await expect(sections).toBeVisible();
  await sections.getByRole("combobox",{name:"Settings section"}).selectOption("Appearance");
  await expect(page.getByRole("heading",{name:"Appearance",exact:true})).toBeVisible();
});

test("usage headings stay clear of the toolbar when a new chat shrinks", async ({page,workspace}) => {
  await page.route("**/api/state", async route => {
    const response = await route.fetch({headers:{...route.request().headers(),"if-none-match":""}});
    const state = await response.json();
    state.providers = Array.from({length:7}, (_,i) => ({
      id:"sample-"+i, name:"Sample "+i, status:"signed_out", available:false, allowance_supported:true,
    }));
    await route.fulfill({response,headers:{...response.headers(),etag:""},json:state});
  });
  await page.setViewportSize({width:600,height:860});
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Usage limits"}).click();
  const panel = page.getByRole("region",{name:"Provider quotas"});
  await expect(panel.getByText("Sample 0")).toBeVisible();
  await page.setViewportSize({width:600,height:580});
  for (const name of ["Usage limits","Sample 0"]) {
    await expect.poll(() => panel.getByRole("heading",{name}).evaluate(el => {
      const r = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.left + 10,r.top + 5));
    })).toBe(true);
  }
  await panel.getByText("Sample 6").scrollIntoViewIfNeeded();
  await expect(panel.getByText("Sample 6")).toBeInViewport();
});

test("one-off chats align with their heading and the welcome mark centers in both themes", async ({page, workspace}, info) => {
  await page.goto(workspace.url);
  const origin = new URL(page.url()).origin;
  const projectPath = join(workspace.dir, "Studio");
  await mkdir(projectPath);
  const project = await (await page.request.post(origin+"/api/projects",{data:{path:projectPath}})).json();
  for (const [title, project_id] of [["First standalone",null],["First project chat",project.id]]) {
    expect((await page.request.post(origin+"/api/chats",{data:{title,project_id}})).ok()).toBe(true);
  }
  await page.reload();
  const nav = page.getByRole("complementary",{name:"Workspace navigation"});
  const standalone = nav.getByRole("button",{name:"First standalone",exact:true});
  const nested = nav.getByRole("button",{name:"First project chat",exact:true});
  const heading = nav.locator(".side-heading").filter({hasText:/^One-off chats$/});
  await expect(standalone).toBeVisible();
  const headingX = await heading.evaluate(el=>{
    const range = document.createRange(); range.selectNodeContents(el);
    return range.getBoundingClientRect().left;
  });
  const rootX = (await standalone.locator("svg").first().boundingBox())!.x;
  const nestedX = (await nested.locator(".ellipsis").boundingBox())!.x;
  const projectX = (await nav.getByRole("button",{name:"Studio",exact:true}).locator(".project-tree-name").boundingBox())!.x;
  expect(Math.abs(rootX-headingX)).toBeLessThanOrEqual(1);
  expect(nestedX-rootX).toBeGreaterThan(2);
  expect(Math.abs(nestedX-projectX)).toBeLessThanOrEqual(2);
  const mark = page.locator(".new-symbol .imp-mark");
  for (const theme of ["light","dark"] as const) {
    await page.emulateMedia({colorScheme:theme});
    await expect(mark).toBeVisible();
    const result = await mark.evaluate(el=>{
      const box = el.getBoundingClientRect();
      const title = el.closest(".new-center")!.querySelector("h1")!.getBoundingClientRect();
      const wrappers = [el.parentElement!,el.closest(".new-symbol")!].map(node=>getComputedStyle(node));
      return {width:box.width, centerOffset:box.x+box.width/2-title.x-title.width/2,
        ink:getComputedStyle(el).backgroundColor,
        borderless:wrappers.every(s=>s.backgroundColor==="rgba(0, 0, 0, 0)" && s.borderTopWidth==="0px" && s.boxShadow==="none")};
    });
    expect(result.width).toBeGreaterThan(24);
    expect(Math.abs(result.centerOffset)).toBeLessThanOrEqual(1);
    expect(result.borderless).toBe(true);
    expect(result.ink).not.toBe("rgba(0, 0, 0, 0)");
    await info.attach(theme+" layout",{body:JSON.stringify({headingX,rootX,nestedX,...result}),contentType:"application/json"});
  }
  await nav.getByRole("button",{name:"Suggestions",exact:true}).click();
  await expect(page.getByRole("heading",{name:"No suggestions here"})).toBeVisible();
  await expect(page.locator(".suggestion-page > p:visible").filter({hasText:/\S/})).toHaveCount(0);
  await page.goto(origin+"/#/suggestions?project="+project.id);
  await expect(page.locator(".suggestion-scope")).toHaveText("Studio");
  await expect(page.getByRole("heading",{name:"No suggestions here"})).toBeVisible();
});

test("Appshot opens macOS settings only on request and lets the user retry capture", async ({page,workspace},info) => {
  await page.addInitScript(() => {
    let allowed = false;
    (window as any).chaathansDesktop = {
      platform:"darwin",
      listWindows:async () => [],
      captureWindow:async () => {
        if (!allowed) throw Error("Error invoking remote method 'appshot:pick': Error: Screen Recording access is unavailable. Check Chaathans in System Settings, or choose a screenshot file.");
        return {src:document.createElement("canvas").toDataURL(),title:"Fixture window",source:"Test capture"};
      },
      getAppshotSettings:async () => ({screenPermission:allowed ? "granted" : "denied"}),
      openScreenRecordingSettings:async () => {
        document.documentElement.dataset.settingsOpened="yes";
        allowed=true;
      },
    };
  });
  await page.goto(workspace.url);
  await page.getByLabel("Attach",{exact:true}).click();
  await page.getByRole("button",{name:"Capture a window…"}).click();
  const dialog=page.getByRole("dialog",{name:"Appshot",exact:true});
  const settings=dialog.getByRole("button",{name:"Open System Settings"});
  await expect(dialog.getByRole("alert")).toContainText("Screen Recording");
  await expect(dialog).not.toContainText("Error invoking remote method");
  await expect(settings).toBeEnabled();
  await expect(page.locator("html")).not.toHaveAttribute("data-settings-opened");
  await dialog.screenshot({path:info.outputPath("screen-permission.png")});
  await settings.click();
  await expect(page.locator("html")).toHaveAttribute("data-settings-opened","yes");
  await dialog.getByRole("button",{name:"Choose a window…"}).click();
  await expect(dialog.getByRole("button",{name:"Attach",exact:true})).toBeEnabled();
  await expect(settings).toBeHidden();
});

test("Appshot distinguishes Mac picker cancellation from a restricted named capture and keeps file import available", async ({page,workspace}) => {
  await page.addInitScript(() => {
    let restricted=false;
    (window as any).chaathansDesktop = {
      platform:"darwin",
      listWindows:async () => [{id:"sample",name:"Sample window"}],
      captureWindow:async (_text:boolean,id?:string) => {
        restricted=id==="sample";
        throw Error("Error invoking remote method 'appshot:pick': Error: "+(restricted ? "Screen Recording access is unavailable." : "Window selection cancelled"));
      },
      getAppshotSettings:async () => ({screenPermission:restricted ? "restricted" : "granted"}),
      openScreenRecordingSettings:async () => { throw Error("Error invoking remote method 'appshot:screen-settings': Error: Launch failed"); },
    };
  });
  await page.goto(workspace.url);
  await page.getByLabel("Attach",{exact:true}).click();
  await page.getByRole("button",{name:"Capture a window…"}).click();
  const dialog=page.getByRole("dialog",{name:"Appshot",exact:true});
  const settings=dialog.getByRole("button",{name:"Open System Settings"});
  await expect(dialog.getByRole("alert")).toHaveText("Window selection cancelled");
  await expect(settings).toBeHidden();
  await dialog.getByRole("button",{name:"Select window by name…"}).click();
  await dialog.getByRole("combobox",{name:"Window",exact:true}).selectOption("sample");
  await dialog.getByRole("button",{name:"Capture selected window"}).click();
  await expect(dialog.getByRole("alert")).toContainText(/restrict/i);
  await expect(dialog.getByRole("button",{name:"Capture selected window"})).toBeHidden();
  await settings.click();
  await expect(dialog).toContainText("Privacy & Security");
  await expect(dialog).not.toContainText("Error invoking remote method");
  const chooser=page.waitForEvent("filechooser");
  await dialog.getByRole("button",{name:"Choose screenshot file…"}).click();
  const png=await page.evaluate(()=>document.createElement("canvas").toDataURL().split(",")[1]);
  await (await chooser).setFiles({name:"sample.png",mimeType:"image/png",buffer:Buffer.from(png,"base64")});
  await expect(dialog.getByRole("button",{name:"Attach",exact:true})).toBeEnabled();
  await expect(settings).toBeHidden();
});

test("discarding an unrestorable Appshot removes only the file-bound draft block", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const message = page.getByRole("textbox",{name:"Message",exact:true});
  const send = page.getByRole("button",{name:"Send message",exact:true});
  for (const prose of ["Keep this note.", ""]) {
    await page.evaluate(text => {
      const block = "[Reviewed attachment]\nScreenshot\n[Chaathans draft file: missing]\n[/Reviewed attachment]";
      localStorage.setItem("chaathans.draft.new-general",text ? text + "\n\n" + block : block);
      localStorage.setItem("chaathans.draft-file-keys.new-general",JSON.stringify(["missing"]));
    },prose);
    await page.reload();
    await page.getByRole("button",{name:"Discard draft attachments"}).click();
    await expect(message).toHaveValue(prose);
    await expect(send).toBeEnabled({enabled:!!prose});
    await expect.poll(() => page.evaluate(() => localStorage.getItem("chaathans.draft.new-general") || "")).toBe(prose);
  }
});

test("agent images preview inline without changing task downloads", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chat = await (await page.request.post(new URL("/api/chats",workspace.url).href,{data:{title:"Screenshots"}})).json();
  const files = join(workspace.dir,"state","task-workspaces",chat.id,"workspace");
  await mkdir(join(files,"shots"),{recursive:true});
  const png = Buffer.from(await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 1200;
    return canvas.toDataURL().split(",")[1];
  }),"base64");
  await writeFile(join(files,"before.png"),png);
  await writeFile(join(files,"shots","after image.png"),png);
  await writeFile(join(files,"shots","after#2.png"),png);
  await writeFile(join(files,"invalid.png"),"<svg></svg>");
  await writeFile(join(files,"notes.txt"),"Notes");
  const content = [
    "[Before](task-files/before.png) · ![After](task-files/shots/after%20image.png)",
    "[![Version](task-files/shots/after%232.png#detail)](task-files/shots/after%232.png#detail) ![Fragment](task-files/unused#fragment.png)",
    "[Empty anchor](task-files/#detail)",
    "[![First](task-files/before.png) ![Second](task-files/shots/after%20image.png)](task-files/before.png)",
    "[![Evidence](task-files/before.png)](https://example.org/report)",
    "[Notes](task-files/notes.txt) [Invalid](task-files/invalid.png)",
    "![External](https://example.org/pixel.png)",
  ].join("\n\n");
  await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat,runs:[],messages:[
    {id:"reply",role:"assistant",created_at:chat.created_at,content},
  ]}}));
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await page.reload();
  const reply = page.locator(".markdown").filter({hasText:"Before"});
  await expect(reply.getByLabel("Preview unavailable")).toBeVisible();
  await expect.poll(() => reply.locator("img").evaluateAll(images =>
    images.map(image => (image as HTMLImageElement).naturalWidth))).toEqual([1200,1200,1200,1200,1200,1200]);
  await expect(reply.getByRole("link",{name:"Evidence",exact:true})).toHaveAttribute("download","before.png");
  await expect(reply.getByRole("button",{name:"Open link",exact:true})).toBeVisible();
  await expect(reply.getByRole("button",{name:"Preview Second",exact:true})).toBeVisible();
  await expect(reply.locator("a button, a a")).toHaveCount(0);
  await expect(reply.getByRole("link",{name:"Version"})).toHaveAttribute("download","after#2.png");
  await expect(reply.getByRole("button",{name:"Preview Version",exact:true})).toBeVisible();
  await expect(reply.getByRole("link",{name:"Empty anchor"})).toHaveCount(0);
  await expect(reply.getByRole("link",{name:"Notes"})).toHaveAttribute("download","notes.txt");
  await reply.getByRole("button",{name:"Preview After"}).click();
  await expect(page.getByRole("dialog").getByRole("img",{name:"After"})).toBeVisible();
  await page.keyboard.press("Escape");
  const download = page.waitForEvent("download");
  await reply.getByRole("link",{name:"Before"}).click();
  expect(await readFile(await (await download).path())).toEqual(png);

  await page.request.patch(new URL("/api/preferences",workspace.url).href,{data:{chat_image_previews:false}});
  await page.reload();
  await expect(reply.getByRole("link",{name:"After"})).toHaveAttribute("download","after image.png");
  await expect(reply.locator("img")).toHaveCount(0);
});

test("agent images in project Markdown preview only local embeds", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir,"Sample");
  await mkdir(folder);
  const project = await (await page.request.post(new URL("/api/projects",workspace.url).href,{data:{path:folder}})).json();
  const chat = await (await page.request.post(new URL("/api/chats",workspace.url).href,
    {data:{title:"Diagram",project_id:project.id}})).json();
  const png = await page.evaluate(() => document.createElement("canvas").toDataURL().split(",")[1]);
  await writeFile(join(folder,"flow chart.png"),Buffer.from(png,"base64"));
  await writeFile(join(folder,"flow#2.png"),Buffer.from(png,"base64"));
  await writeFile(join(folder," leading.png"),Buffer.from(png,"base64"));
  await writeFile(join(folder,"flow.png"),Buffer.from(png,"base64"));
  const content = [
    "![Chart](flow%20chart.png) [Link only](chart.png) ![Remote](https://example.org/pixel.png)",
    "[![Version](flow%232.png)](flow%232.png) ![Encoded](flow%2Epng) ![Leading](%20leading.png)",
    "![Query](flow?other.png) ![Fragment](flow#2.png) ![Parent](%2E%2E%2Fflow.png) ![Absolute](%2Fflow.png)",
  ].join("\n\n");
  await page.route("**/api/chats/"+chat.id, route => route.fulfill({json:{...chat,runs:[],messages:[
    {id:"reply",role:"assistant",created_at:chat.created_at,content},
  ]}}));
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await page.reload();
  const reply = page.locator(".markdown").filter({hasText:"Link only"});
  await expect(reply.locator("button button")).toHaveCount(0);
  await expect.poll(() => reply.locator("img").evaluateAll(images =>
    images.map(image => (image as HTMLImageElement).naturalWidth))).toEqual([300,300,300,300]);
  await reply.getByRole("button",{name:"Preview Version"}).click();
  await expect(page.getByRole("dialog").getByRole("img",{name:"Version"})).toBeVisible();
  await expect(page.getByRole("complementary",{name:"Inspector"})).not.toBeVisible();
  await page.keyboard.press("Escape");
  await reply.getByRole("button",{name:"Version",exact:true}).click();
  await expect(page.getByRole("complementary",{name:"Inspector"}).getByRole("img",{name:"flow#2.png"})).toBeVisible();
});

test("Appshot attaches a reviewed image to an unsent draft without creating a chat", async ({page, workspace}) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {configurable:true,value:{getDisplayMedia: () => {
      document.documentElement.dataset.windowPicker = "called";
      return Promise.reject(new DOMException("Window selection cancelled", "NotAllowedError"));
    }}});
  });
  await page.goto(workspace.url);
  const message = page.getByRole("textbox", {name:"Message", exact:true});
  await message.fill("Keep these notes.");
  await page.getByLabel("Attach", {exact:true}).click();
  await page.getByRole("button", {name:"Capture a window…"}).click();
  const capture = page.getByRole("dialog", {name:"Appshot",exact:true});
  await expect(page.locator("html")).toHaveAttribute("data-window-picker","called");
  await expect(capture.getByRole("alert")).toContainText("Window selection cancelled");
  await expect(capture.getByRole("button",{name:"Open System Settings"})).toBeHidden();
  const bytes = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width=300;canvas.height=1200;
    canvas.getContext("2d")!.fillRect(0,0,canvas.width,canvas.height);
    return canvas.toDataURL().split(",")[1];
  });
  await capture.locator('input[type=file][accept*="image/png"]').setInputFiles({name:"window.png", mimeType:"image/png", buffer:Buffer.from(bytes,"base64")});
  await expect(capture.getByRole("button",{name:"Attach",exact:true})).toBeEnabled();
  await expect(capture.getByLabel("Attachment title")).toBeHidden();
  await capture.getByRole("button",{name:"Redact",exact:true}).click();
  const overlay=capture.getByRole("button",{name:"Select two corners on the preview"});
  expect(await overlay.boundingBox()).toEqual(await capture.getByRole("img",{name:"window.png"}).boundingBox());
  await overlay.click({position:{x:10,y:10}});
  await overlay.click({position:{x:25,y:35}});
  await expect(capture.getByRole("button",{name:"Undo last redaction"})).toBeVisible();
  await capture.getByRole("button",{name:"Edit details"}).click();
  await capture.getByLabel("Attachment title").fill("Reviewed build");
  await capture.getByLabel("What should change?").fill("Inspect the border.");
  await capture.getByRole("button", {name:"Attach",exact:true}).click();
  await expect(page.getByRole("button", {name:"Remove Reviewed build.png", exact:true})).toBeVisible();
  await expect(message).toHaveValue("Keep these notes.");
  await page.getByLabel("Files to send").getByText("Details",{exact:true}).click();
  await expect(page.getByLabel("Files to send")).toContainText("Inspect the border.");
  await page.reload();
  await expect(page.getByRole("button", {name:"Remove Reviewed build.png", exact:true})).toBeVisible();
  expect((await (await page.request.get(new URL("/api/state",page.url()).href)).json()).chats).toEqual([]);
});

test("global capture keeps the project draft and ignores repeated shortcuts during review", async ({page,workspace},info) => {
  await page.addInitScript(() => {
    (window as any).chaathansDesktop = {
      platform:"darwin",
      onAppshotShortcut: (callback: () => void) => {
        window.addEventListener("fixture-capture-shortcut", callback);
        return () => window.removeEventListener("fixture-capture-shortcut", callback);
      },
      captureWindow: async () => {
        const calls = Number(document.documentElement.dataset.captures || "0") + 1;
        document.documentElement.dataset.captures = String(calls);
        const image = document.createElement("canvas");
        image.width=660; image.height=180;
        const ctx=image.getContext("2d")!;
        ctx.fillStyle="#162028";ctx.fillRect(0,0,image.width,image.height);
        ctx.font="20px monospace";ctx.fillStyle="#a0d5c3";ctx.fillText("$ uv run pytest tests/render",22,46);
        ctx.fillStyle="#e6e9ed";ctx.fillText("41 passed in 0.86s",22,91);
        return {src:image.toDataURL(), title:"Fixture window", source:"Test capture"};
      },
    };
  });
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"Render pipeline"); await mkdir(folder);
  const project=await (await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}})).json();
  await page.goto(new URL("/#/new?project="+project.id,page.url()).href);
  await page.getByRole("textbox",{name:"Message",exact:true}).fill("Keep the changelog.");
  await page.goto(new URL("/#/project?project="+project.id,page.url()).href);
  await page.getByRole("heading",{name:"Render pipeline",exact:true}).first().waitFor();
  const trigger=()=>page.evaluate(()=>window.dispatchEvent(new Event("fixture-capture-shortcut")));
  await trigger();await trigger();
  const review=page.getByRole("dialog",{name:"Appshot",exact:true});
  await expect(review.getByRole("img",{name:"Fixture window"})).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-captures","1");
  await page.keyboard.press("Escape");
  await expect(review).not.toBeVisible();
  await expect(page).toHaveURL(/#\/project/);
  await trigger();
  await review.getByRole("button",{name:"Edit details"}).click();
  await review.getByLabel("What should change?").fill("Check the selected window.");
  await review.getByRole("button",{name:"Hide details"}).click();
  await page.screenshot({path:info.outputPath("review-window-capture.png")});
  // An interrupted save must not let a capture overwrite a partially restored draft.
  const scope = "new-"+project.id;
  await page.evaluate(scope => new Promise<void>((resolve,reject) => {
    localStorage.setItem("chaathans.draft-file-keys."+scope, JSON.stringify(["keep","lost"]));
    const request = indexedDB.open("chaathans-chat-drafts",1);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const tx = request.result.transaction("files","readwrite");
      tx.objectStore("files").put([{key:"keep",name:"retained.txt",type:"text/plain",
        lastModified:123,bytes:new Uint8Array([42])}],scope);
      tx.oncomplete = () => { request.result.close(); resolve(); };
      tx.onabort = () => reject(tx.error);
    };
  }), scope);
  await review.getByRole("button",{name:"Attach",exact:true}).click();
  await expect(review.getByRole("alert")).toContainText("draft attachments");
  await page.evaluate(scope => localStorage.setItem("chaathans.draft-file-keys."+scope, JSON.stringify(["keep"])), scope);
  await review.getByRole("button",{name:"Attach",exact:true}).click();
  await expect(page).toHaveURL(new RegExp("#/new\\?project="+project.id));
  await expect(page.getByRole("button",{name:"Remove retained.txt",exact:true})).toBeVisible();
  await expect(page.getByRole("textbox",{name:"Message",exact:true})).toHaveValue("Keep the changelog.");
  await page.getByLabel("Files to send").getByText("Details",{exact:true}).click();
  await expect(page.getByLabel("Files to send")).toContainText("Check the selected window");
  await expect(page.getByRole("button",{name:"Remove Fixture window.png",exact:true})).toBeVisible();
  expect((await (await page.request.get(new URL("/api/state",page.url()).href)).json()).chats).toEqual([]);
  await page.getByRole("button",{name:"Open a surface",exact:true}).click();
  await expect(page.getByRole("menuitem",{name:"Appshot",exact:true})).toHaveCount(0);
});

test.describe("local project preview recovery", () => {
  async function setup(page:import("@playwright/test").Page, workspace:{url:string;dir:string}, failure:"refused"|"certificate"|"changed"|"worktree") {
    await page.addInitScript(failure => {
      const record = {starts:[] as string[],closed:[] as string[], revisions:0, lookups:0, ready:false};
      (window as any).previewFixture = record;
      Object.defineProperty(window, "chaathansDesktop", {value:{
        platform:"darwin",
        async setPreview(value:{bounds:unknown;revision:number}|null) {
          if (!value?.bounds) return {ok:true};
          if (failure==="certificate") return {ok:false,message:"The local certificate is invalid."};
          if (record.ready) return {ok:true};
          return {ok:false,unreachable:true,message:"Could not load this local site."};
        },
        async projectDevScript(_id:string, chatId?:string) {
          if (failure==="worktree" && chatId!==location.hash.split("id=")[1]) throw Error("Wrong script checkout");
          record.lookups++;
          return {command:"npm run dev",detail:record.revisions ? "node revised.mjs" : "node site.mjs",revision:"manifest-"+record.revisions};
        },
        async startProjectDevShell(id:string, revision:string, _cols:number, _rows:number, chatId?:string) {
          if (failure==="worktree" && chatId!==location.hash.split("id=")[1]) throw Error("Wrong launch checkout");
          record.starts.push(id+"/"+revision);
          if (failure==="changed" && !record.revisions) {
            record.revisions++;
            throw Error("The project dev script changed. Review the updated command.");
          }
          return {id:"fixture-dev"};
        },
        async readShell() {await new Promise(resolve=>setTimeout(resolve,100));return {data:"",ended:false};},
        async writeShell() {},
        async closeShell(id:string) {record.closed.push(id);},
        async startShell() {throw Error("The ordinary project shell must be started separately.");},
      }});
    }, failure);
    await page.goto(workspace.url);
    const path=join(workspace.dir,"Local site"); await mkdir(path);
    if (failure==="worktree") {
      execFileSync("git",["-C",path,"init","-q"]);
      execFileSync("git",["-C",path,"-c","user.name=Fixture","-c","user.email=fixture@example.test",
        "-c","commit.gpgsign=false","commit","--allow-empty","-m","Initial"]);
    }
    const project=await (await page.request.post(new URL("/api/projects",page.url()).href,{data:{path}})).json();
    if (failure==="worktree") {
      const chat=await (await page.request.post(new URL("/api/chats",page.url()).href,{data:{project_id:project.id}})).json();
      await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
      await page.reload();
    } else await page.goto(new URL("#/project?project="+project.id,workspace.url).href);
    await page.getByRole("button",{name:"Open a surface",exact:true}).click();
    await page.getByRole("menuitem",{name:"Browser",exact:true}).click();
    const address=page.getByRole("textbox",{name:"Preview URL"});
    await address.fill("http://127.0.0.1:43129/"); await address.press("Enter");
    return project.id;
  }
  test("chat preview checks the worktree at script lookup and launch", async({page,workspace})=>{
    const id=await setup(page,workspace,"worktree");
    await page.getByRole("button",{name:"Run npm run dev in project terminal"}).click({timeout:8000});
    await expect.poll(()=>page.evaluate(()=>(window as any).previewFixture.starts)).toEqual([id+"/manifest-0"]);
  });
  test("starts only the reviewed project command, retains its terminal and retries the browser", async({page,workspace})=>{
    const id=await setup(page,workspace,"refused");
    const start=page.getByRole("button",{name:"Run npm run dev in project terminal"});
    await expect(page.getByText("node site.mjs",{exact:true})).toBeVisible();
    expect(await page.evaluate(()=>(window as any).previewFixture.starts)).toEqual([]);
    await start.click(); await expect(start).toHaveCount(0);
    const output=page.getByRole("button",{name:"Show terminal output"});
    await output.click();
    await expect(page.getByRole("button",{name:"Stop command"})).toBeVisible();
    const tools=page.getByRole("group",{name:"Workspace tools"});
    await tools.getByRole("button",{name:"Activity"}).click();
    await tools.getByRole("button",{name:"Browser"}).click();
    await expect(page.getByRole("button",{name:"Stop command"})).toBeVisible();
    await page.getByRole("button",{name:"Hide terminal output"}).click();
    // Settle layout before making the server ready, so only the retry can load it.
    await expect(page.getByRole("button",{name:"Retry preview"})).toBeVisible();
    await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    await page.evaluate(()=>{(window as any).previewFixture.ready=true;});
    await expect(page.getByRole("button",{name:"Retry preview"})).toHaveCount(0);
    await expect(output).toBeVisible();
    const calls=await page.evaluate(()=>(window as any).previewFixture);
    expect(calls.starts).toEqual([id+"/manifest-0"]); expect(calls.closed).toEqual([]);
  });
  test("recovers a changed manifest and asks for a fresh click",async({page,workspace})=>{
    const id=await setup(page,workspace,"changed");
    const start=page.getByRole("button",{name:"Run npm run dev in project terminal"});
    await start.click();
    await expect(page.getByRole("alert").filter({hasText:"The project dev script changed."})).toBeVisible();
    await expect(page.getByText("node revised.mjs",{exact:true})).toBeVisible();
    expect(await page.evaluate(()=>(window as any).previewFixture.starts)).toEqual([id+"/manifest-0"]);
    await start.click();
    await expect.poll(()=>page.evaluate(()=>(window as any).previewFixture.starts)).toEqual([id+"/manifest-0",id+"/manifest-1"]);
  });
  test("offers an ordinary terminal for a certificate failure",async({page,workspace})=>{
    await setup(page,workspace,"certificate");
    await expect(page.getByText("The local certificate is invalid.",{exact:true})).toBeVisible();
    await expect(page.getByRole("button",{name:"Run npm run dev in project terminal"})).toHaveCount(0);
    await page.getByRole("button",{name:"Open project terminal"}).click();
    await expect(page.getByRole("button",{name:"Start shell"})).toBeVisible();
    expect(await page.evaluate(()=>(window as any).previewFixture.lookups)).toBe(0);
  });
});

test("shared tab import opens its own review directly from Settings",async({page,workspace})=>{
  await page.addInitScript(()=>{
    Object.defineProperty(navigator,"mediaDevices",{configurable:true,value:{getDisplayMedia:()=>{
      document.documentElement.dataset.unexpectedPicker="opened";
      return Promise.reject(Error("Unexpected window picker"));
    }}});
  });
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await page.getByRole("navigation",{name:"Settings sections"}).getByRole("button",{name:"Computer & browser"}).click();
  const image=await page.evaluate(()=>{
    const canvas=document.createElement("canvas");canvas.width=120;canvas.height=75;
    canvas.getContext("2d")!.fillRect(5,5,18,18);
    return canvas.toDataURL("image/jpeg");
  });
  const payload={format:"chaathans.tab.v1",image,title:"API reference",url:"https://example.test/docs",selection:"Example request"};
  const chooser=page.waitForEvent("filechooser");
  await page.getByRole("button",{name:"Choose capture file…"}).click();
  await (await chooser).setFiles({name:"capture.chaathans-tab.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(payload))});
  const review=page.getByRole("dialog",{name:"Import shared tab"});
  await expect(review.getByLabel("Attachment title")).toHaveValue("API reference");
  await expect(review.getByLabel("Captured text")).toHaveValue("Example request");
  await review.getByRole("button",{name:"Add to chat draft"}).click();
  await expect(page.getByRole("textbox",{name:"Message",exact:true})).toHaveValue("");
  await page.getByText("Details",{exact:true}).click();
  await expect(page.getByText(/Captured text: Example request/)).toBeVisible();
  await expect(page.getByRole("button",{name:"Remove API reference.png",exact:true})).toBeVisible();
  expect(await page.locator("html").getAttribute("data-unexpected-picker")).toBeNull();
  expect((await (await page.request.get(new URL("/api/state",page.url()).href)).json()).chats).toEqual([]);
});

test("theme creation keeps an existing one-off draft and its files separate", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const message = page.getByRole("textbox",{name:"Message",exact:true});
  await message.fill("Compare the attached release notes");
  await page.getByLabel("Choose files to attach").setInputFiles({
    name:"notes.md", mimeType:"text/markdown", buffer:Buffer.from("Release notes"),
  });
  const file = page.getByRole("button",{name:"Remove notes.md"});
  await expect(file).toBeVisible();
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await page.getByRole("button",{name:"Create in chat"}).click();
  await expect(message).toHaveValue(/graphite/);
  await expect(message).toBeEditable();
  await expect(file).toHaveCount(0);
  await page.getByRole("button",{name:/^New chat/}).first().click();
  await page.reload();
  await expect(message).toHaveValue("Compare the attached release notes");
  await expect(file).toBeVisible();
});

test("a full attachment manifest store does not hide a saved draft file on reload", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chats = new URL("/api/chats", page.url()).href;
  const chat = await (await page.request.post(chats, {data: {title:"Quota test"}})).json();
  await page.goto(new URL("#/chat?id=" + chat.id, page.url()).href);
  await expect(page.getByRole("textbox", {name:"Message", exact:true})).toBeEditable();
  await page.evaluate(id => {
    const key = "chaathans.draft-file-keys." + id;
    localStorage.setItem(key, "[]");
    const set = Storage.prototype.setItem;
    Storage.prototype.setItem = function(k, value) {
      if (k === key) throw new DOMException("Full", "QuotaExceededError");
      set.call(this, k, value);
    };
  }, chat.id);
  const file = page.getByRole("button", {name:"Remove notes.txt"});
  await page.getByLabel("Choose files to attach").setInputFiles({
    name:"notes.txt", mimeType:"text/plain", buffer:Buffer.from("Notes"),
  });
  await expect(file).toBeVisible();
  // Wait for the file transaction itself so this is distinct from an interrupted write.
  await expect.poll(() => page.evaluate(id => new Promise<number>((resolve, reject) => {
    const open = indexedDB.open("chaathans-chat-drafts", 1);
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const request = open.result.transaction("files").objectStore("files").get(id);
      request.onsuccess = () => { open.result.close(); resolve(request.result?.length ?? 0); };
      request.onerror = () => reject(request.error);
    };
  }), chat.id)).toBe(1);
  await page.reload();
  await expect(file).toBeVisible();
});

test("side drafts with files require the main composer before sending", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const parent = await page.request.post(new URL("/api/chats",page.url()).href,{data:{title:"Parent chat"}});
  const url = new URL("#/chat?id=" + (await parent.json()).id, page.url()).href;
  const open = page.getByRole("button",{name:"Open side chat",exact:true});
  const expand = page.getByRole("button",{name:"Open side chat in main view"});
  const side = page.getByRole("textbox",{name:"Side message"});
  await page.goto(url);
  await open.click();
  await side.fill("Check this file");
  await expand.click();
  const message = page.getByRole("textbox",{name:"Message",exact:true});
  await expect(message).toHaveValue("Check this file");
  await expect(message).toBeEditable();
  const file = page.getByRole("button",{name:"Remove changes.txt"});
  await page.getByLabel("Choose files to attach").setInputFiles({
    name:"changes.txt", mimeType:"text/plain", buffer:Buffer.from("Changed timeout"),
  });
  await expect(file).toBeVisible();
  await page.goto(url);
  await open.click();
  await expect(page.getByText(/changes\.txt/)).toBeVisible();
  await expect(page.getByRole("button",{name:"Send side message"})).toBeDisabled();
  let sent = false;
  await page.route("**/api/chats/*/messages", route => { sent = true; return route.abort(); });
  await page.evaluate(() => {
    const set = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key,value) {
      if (key.startsWith("chaathans.draft.")) throw new DOMException("Full","QuotaExceededError");
      set.call(this,key,value);
    };
  });
  await side.fill("Edited with storage full");
  await side.press("Enter");
  await page.getByRole("button",{name:"Open in main view to send"}).click();
  await expect(message).toHaveValue("Edited with storage full");
  await expect(file).toBeVisible();
  expect(sent).toBe(false);
  await file.click();
  await page.goto(url);
  await open.click();
  await expect(page.getByRole("button",{name:"Send side message"})).toBeEnabled();
});

test("side drafts block sending after interrupted or corrupt attachment writes", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chats = new URL("/api/chats",page.url()).href;
  const parent = await (await page.request.post(chats,{data:{title:"Parent chat"}})).json();
  const child = await (await page.request.post(chats+"/"+parent.id+"/side-chat",{data:{}})).json();
  await page.goto(new URL("#/chat?id="+parent.id,page.url()).href);
  await page.evaluate(id => {
    localStorage.setItem("chaathans.draft."+id,"Use the missing file");
    localStorage.setItem("chaathans.draft-file-keys."+id,JSON.stringify(["lost"]));
  },child.id);
  await page.getByRole("button",{name:"Open side chat",exact:true}).click();
  const message = page.getByRole("textbox",{name:"Side message"});
  const send = page.getByRole("button",{name:"Send side message"});
  const retry = page.getByRole("button",{name:"Retry loading attachments"});
  await expect(message).toHaveValue("Use the missing file");
  await expect(retry).toBeVisible();
  await expect(send).toBeDisabled();
  const saveCorruptRecord = () => page.evaluate(id => new Promise<void>((resolve,reject) => {
    const request = indexedDB.open("chaathans-chat-drafts",1);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const tx = request.result.transaction("files","readwrite");
      // Matching the manifest key is insufficient if the stored bytes are missing.
      tx.objectStore("files").put([{key:"lost",name:"notes.txt",type:"text/plain",lastModified:1}],id);
      tx.oncomplete = () => { request.result.close(); resolve(); };
      tx.onabort = () => reject(tx.error);
    };
  }),child.id);
  await saveCorruptRecord();
  await retry.click();
  await expect(retry).toBeVisible();
  await expect(send).toBeDisabled();
  await page.getByRole("button",{name:"Discard draft attachments"}).click();
  await expect(send).toBeEnabled();
  await expect(message).toHaveValue("Use the missing file");
  // Simulate a reload that interrupted deletion after the manifest was cleared.
  await saveCorruptRecord();
  await page.reload();
  const open = page.getByRole("button",{name:"Open side chat",exact:true});
  await expect(open.or(message)).toBeVisible();
  if (await open.isVisible()) await open.click();
  await expect(message).toHaveValue("Use the missing file");
  await expect(send).toBeEnabled();
});

test("draft text stays editable when an unknown attachment list cannot be checked", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chats = new URL("/api/chats", page.url()).href;
  const chat = await (await page.request.post(chats, {data:{title:"Offline draft"}})).json();
  await page.addInitScript(id => {
    localStorage.setItem("chaathans.draft." + id, "Saved text");
    localStorage.removeItem("chaathans.draft-file-keys." + id);
    IDBFactory.prototype.open = () => { throw new DOMException("Blocked", "SecurityError"); };
  }, chat.id);
  await page.goto(new URL("#/chat?id=" + chat.id, page.url()).href);
  await page.reload();
  const input = page.getByRole("textbox", {name:"Message",exact:true});
  const send = page.getByRole("button", {name:"Send message",exact:true});
  await expect(page.getByRole("button", {name:"Retry loading attachments"})).toBeVisible();
  await expect(input).toHaveValue("Saved text");
  await expect(input).toBeEditable();
  await input.fill("/peer-review");
  await expect(page.getByRole("listbox", {name:"Chat commands"})).toHaveCount(0);
  await input.fill("Edited offline");
  await input.press("Enter");
  await expect(send).toBeDisabled();
  await expect(input).toHaveValue("Edited offline");
  await page.getByRole("button", {name:"Discard draft attachments"}).click();
  await expect(input).toHaveValue("Edited offline");
  await expect(send).toBeEnabled();
});

test("an explicitly empty attachment list permits text when IndexedDB is blocked", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chats = new URL("/api/chats", page.url()).href;
  const chat = await (await page.request.post(chats, {data:{title:"Text only"}})).json();
  await page.addInitScript(id => {
    localStorage.setItem("chaathans.draft." + id, "Just text");
    localStorage.setItem("chaathans.draft-file-keys." + id, "[]");
    IDBFactory.prototype.open = () => { throw new DOMException("Blocked", "SecurityError"); };
  }, chat.id);
  await page.goto(new URL("#/chat?id=" + chat.id, page.url()).href);
  await page.reload();
  await expect(page.getByRole("textbox", {name:"Message",exact:true})).toHaveValue("Just text");
  await expect(page.getByRole("button", {name:"Send message",exact:true})).toBeEnabled();
  await expect(page.getByRole("button", {name:"Retry loading attachments"})).toHaveCount(0);
});

test("side drafts with unreadable files stay blocked until a successful retry", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const chats = new URL("/api/chats",page.url()).href;
  const parent = await (await page.request.post(chats,{data:{title:"Parent chat"}})).json();
  const child = await (await page.request.post(chats+"/"+parent.id+"/side-chat",{data:{}})).json();
  await page.goto(new URL("#/chat?id="+parent.id,page.url()).href);
  const open = page.getByRole("button",{name:"Open side chat",exact:true});
  await expect(open).toBeVisible();
  await page.evaluate(id => {
    localStorage.setItem("chaathans.draft."+id,"A restored message");
    const get = IDBObjectStore.prototype.get;
    IDBObjectStore.prototype.get = function(key) {
      if (this.name === "files" && key === id) {
        IDBObjectStore.prototype.get = get;
        throw Error("Draft storage unavailable");
      }
      return get.call(this,key);
    };
  }, child.id);
  await open.click();
  const message = page.getByRole("textbox",{name:"Side message"});
  const send = page.getByRole("button",{name:"Send side message"});
  const retry = page.getByRole("button",{name:"Retry loading attachments"});
  await expect(message).toHaveValue("A restored message");
  await expect(retry).toBeVisible();
  await expect(send).toBeDisabled();
  // A damaged manifest is not evidence that the saved text has no files.
  await page.evaluate(id => localStorage.setItem("chaathans.draft-file-keys."+id, "{"),child.id);
  await retry.click();
  await expect(retry).toBeVisible();
  await expect(send).toBeDisabled();
  await page.evaluate(id => localStorage.removeItem("chaathans.draft-file-keys."+id),child.id);
  await retry.click();
  await expect(retry).toBeHidden();
  await expect(send).toBeEnabled();
  await expect(message).toHaveValue("A restored message");
});

test("system appearance follows OS; overrides, theme prompts and drafts persist", async ({
  page,
  workspace,
}) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto(workspace.url);
  await expect(
    page.getByRole("heading", { name: "What would you like to work on?" }),
  ).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  expect(
    await page
      .locator(".imp-mark")
      .first()
      .evaluate((n) => getComputedStyle(n).maskImage),
  ).toContain("watchful-imp");
  await page.getByRole("button", { name: /^Settings/ }).click();
  await page.getByRole("button", { name: "Dark", exact: true }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.emulateMedia({ colorScheme: "dark" });
  await page.emulateMedia({ colorScheme: "light" });
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("button", { name: "Create in chat" }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(
    /graphite/,
  );
  await page.getByRole("button", { name: "Send message" }).click();
  await page.getByRole("button", { name: "Apply to workspace" }).click();
  await expect(page.locator("html")).toHaveCSS("--bg", "#212125");
  await page.reload();
  await expect(page.getByRole("button", { name: "Applied" })).toBeVisible();
  await expect(page.locator("html")).toHaveCSS("--bg", "#212125");
  await page.getByRole("button", { name: /^Settings/ }).click();
  await page.getByRole("button", { name: "Restore" }).click();
  await expect(
    page.getByRole("button", { name: "Dark", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await page
    .getByRole("button", { name: /^New chat/ })
    .first()
    .click();
  await page.getByLabel("Message", { exact: true }).fill("Unsaved draft");
  await page.reload();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(
    "Unsaved draft",
  );
});
test("a project request installs global Kanban; watch evidence and approval point to real project files", async ({
  page,
  workspace,
}) => {
  const folders = ["First project", "Second project"];
  for (const name of folders) await mkdir(join(workspace.dir, name));
  const project = join(workspace.dir, folders[0]);
  const schema = {
    type: "object",
    properties: { name: { type: "string" } },
    required: ["name"],
  };
  await writeFile(join(project, "spec.json"), JSON.stringify(schema));
  await writeFile(
    join(project, "example.json"),
    JSON.stringify({ name: "Fixture" }),
  );
  await page.goto(workspace.url);
  for (const name of folders) {
    await page
      .getByRole("button", { name: "Add project", exact: true })
      .click();
    const d = page.getByRole("dialog");
    await d.getByRole("option", {name:/Local folder/}).click();
    await d.getByLabel("Project folder").fill(join(workspace.dir, name));
    await d.getByRole("button", { name: "Open project", exact: true }).click();
    await expect(
      page.getByRole("heading", { name, exact: true }),
    ).toBeVisible();
  }
  await page
    .getByRole("button", { name: "New chat in Second project" })
    .click();
  await page.getByLabel("Message", { exact: true }).fill("Use light mode");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(
    page.getByRole("button", { name: "Apply to workspace" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "New chat in First project" }).click();
  await page
    .getByLabel("Message", { exact: true })
    .fill("Add a Kanban board to the sidebar");
  await page.getByRole("button", { name: "Send message" }).click();
  const transcript = page.getByRole("region", {name:"Chat transcript"});
  await expect(transcript).toHaveCount(1);
  await expect(transcript).toContainText("Add Kanban");
  await expect(transcript).not.toContainText("Use light appearance");
  await page.getByRole("button", { name: "Apply to workspace" }).click();
  const globalBoard = page
    .getByRole("region", { name: "Views" }).getByRole("button")
    .filter({ hasText: "Kanban" });
  await expect(globalBoard).toBeVisible();
  await globalBoard.click();
  await expect(page.getByText("All projects", { exact: true })).toBeVisible();
  await expect(page.locator(".board")).toContainText("First project");
  await expect(page.locator(".board")).toContainText("Second project");
  await page.getByRole("button", { name: "Watches", exact: true }).click();
  await page.getByRole("button", {name:"All watches",exact:true}).click();
  await page.getByRole("button", { name: "New watch" }).click();
  const d = page.getByRole("dialog");
  await d.getByLabel("Watch source").selectOption("file");
  await d
    .getByRole("combobox", { name: "Project", exact: true })
    .selectOption({ label: folders[0] });
  await d
    .getByRole("textbox", { name: "Specification file", exact: true })
    .fill("spec.json");
  await d
    .getByRole("textbox", {
      name: "Example JSON to validate (optional)",
      exact: true,
    })
    .fill("example.json");
  await d.getByRole("button", { name: "Start watching" }).click();
  await expect(d).not.toBeVisible();
  const pause = page.getByRole("button", {name: /^Pause .+/});
  await expect(pause).toHaveAccessibleName(await pause.getAttribute("title") || "");
  let releasePause!: () => void;
  const holdPause = new Promise<void>((resolve) => { releasePause = resolve; });
  await page.route("**/api/watches/*", async (route) => {
    if (route.request().method() === "PATCH") await holdPause;
    await route.continue();
  });
  await pause.click();
  await expect(pause).toBeDisabled();
  await expect(pause).toHaveAttribute("aria-busy", "true");
  releasePause();
  await expect(page.getByText("Paused", {exact: true})).toBeVisible();
  const resume = page.getByRole("button", {name: /^Resume .+/});
  await resume.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Watching", {exact: true})).toBeVisible();
  await writeFile(
    join(project, "spec.json"),
    JSON.stringify({
      ...schema,
      required: ["name", "version"],
      properties: {
        ...schema.properties,
        version: { type: "integer", default: 2 },
      },
    }),
  );
  await page.getByRole("button", { name: "Check now" }).click();
  await page.getByRole("button", { name: "Review details" }).click();
  await expect(page.locator(".action-card")).toContainText(
    "Save validated example",
  );
  await page.getByRole("button", { name: "Approve local action" }).click();
  await expect(page.locator(".action-card .tag")).toHaveText("Applied");
  const state = await (
    await page.request.get(new URL("/api/state", page.url()).href)
  ).json();
  const fileApproval = state.approvals.find((approval: {title:string}) => approval.title === "Save validated example");
  expect(fileApproval).toMatchObject({status: "approved", path: expect.any(String)});
  expect(
    JSON.parse(await readFile(join(project, fileApproval.path), "utf8")),
  ).toEqual({ name: "Fixture", version: 2 });
  const sensor = state.runs.find((run: {id:string}) => run.id === fileApproval.run_id);
  const evidencePath = "/api/runs/" + sensor.id + "/evidence";
  const evidenceReads: string[] = [];
  page.on("request", req => { if (new URL(req.url()).pathname === evidencePath) evidenceReads.push(req.url()); });
  const chatURL = new URL(page.url());
  chatURL.hash = "/chat?id=" + sensor.chat_id;
  await page.goto(chatURL.href);
  const row = page.locator(".run").filter({has: page.getByText(sensor.title, {exact:true})}).first();
  const toggle = row.locator(".run-toggle");
  if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
  expect(evidenceReads).toHaveLength(0);
  await row.getByRole("button", {name:"Inspect run"}).click();
  const inspector = page.getByRole("complementary",{name:"Inspector"});
  await inspector.getByRole("tab",{name:"Output"}).click();
  await expect(inspector.getByRole("tabpanel")).toContainText("Compatibility check");
  expect(evidenceReads.length).toBeGreaterThan(0);
  await inspector.getByRole("button",{name:"Close inspector"}).click();
  await page
    .getByRole("button", { name: "First project", exact: true })
    .first()
    .click();
  const projectNav = page.getByRole("navigation", {name: "Project navigation"});
  await projectNav.getByRole("link", { name: "Files", exact: true }).click();
  await expect(projectNav.getByRole("link", { name: "Files" })).toHaveAttribute("aria-current", "page");
  const main = page.getByRole("main");
  await expect(main.getByRole("heading", {name:"Files", exact:true})).toBeVisible();
  await expect(inspector).toHaveCount(0);
  await main.getByRole("button", {name:/spec.json/}).click();
  await expect(main.getByLabel("File contents")).toContainText("version");
  await page.setViewportSize({width: 390, height: 760});
  await projectNav.getByRole("link", {name: "Changes"}).click();
  await expect(main.getByRole("region", {name:"Project changes"})).toBeVisible();
  await expect(page.getByRole("dialog", {name:"Inspector"})).toHaveCount(0);
  await expect(projectNav.getByRole("link", {name: "Changes"})).toHaveAttribute("aria-current", "page");
  await projectNav.getByRole("link", {name: "Activity"}).press("Enter");
  await expect(projectNav.getByRole("link", {name: "Activity"})).toBeFocused();
  await expect(page.getByRole("main").getByRole("heading", {name: "Activity", exact: true})).toBeVisible();
  await page.goBack();
  await expect(main.getByRole("heading", {name:"Changes", exact:true})).toBeVisible();
  await expect(page.getByRole("dialog", {name:"Inspector"})).toHaveCount(0);
  await expect(projectNav.getByRole("link", {name: "Changes"})).toHaveAttribute("aria-current", "page");
});
test("narrow workspace supports keyboard search, navigation and an empty-state folder picker", async ({
  page,
  workspace,
}) => {
  await page.setViewportSize({ width: 520, height: 750 });
  await page.goto(workspace.url);
  await page.getByRole("button", { name: "Show navigation" }).click();
  await page.getByRole("button", { name: /^Search/ }).click();
  await page.getByLabel("Search projects, chats, and messages").fill("Open project");
  await page
    .getByRole("dialog")
    .getByRole("option", { name: "Open project" })
    .click();
  await expect(page.getByRole("dialog", { name: "Add project" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /^Search/ })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy();
});

test("imported plugin shows where its components go and opens its sidebar view", async ({
  page,
  workspace,
}) => {
  await page.goto(workspace.url);
  await page.getByRole("button", { name: /^Settings/ }).click();
  await page.getByRole("button", { name: "Extensions", exact: true }).click();
  await page.getByRole("button", { name: "Import file or folder" }).click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByLabel("File or folder")
    .fill(join(root, "examples", "maintainer-lab", "maintainer-kit"));
  await dialog.getByRole("button", { name: "Preview contents" }).click();
  await expect(dialog.getByText("spec-check · skill")).toBeVisible();
  await dialog.getByRole("button", { name: "Import components" }).click();
  await expect(dialog).toHaveCount(0);
  const enabled = page.getByRole("switch", {name: "Enable Maintainer runs"});
  await expect(enabled).toBeChecked();
  const aligned = await enabled.evaluate((input) => {
    const bounds = (element: Element) => element.getBoundingClientRect();
    const track = bounds(input);
    const text = bounds(input.closest("label")!.querySelector("span")!);
    return Math.abs(track.y + track.height / 2 - text.y - text.height / 2) <= 1;
  });
  expect(aligned).toBe(true);
  await enabled.click();
  await expect(enabled).not.toBeChecked();
  await expect(page.getByRole("button", {name: "Maintainer runs", exact: true})).toHaveCount(0);
  await enabled.click();
  await expect(enabled).toBeChecked();
  await page
    .getByRole("button", { name: "Maintainer runs", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Maintainer runs", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("No matching tasks.")).toBeVisible();
});

test("installed styles are managed in Appearance and imports stay in Extensions", async ({page, workspace}) => {
  await page.goto(workspace.url);
  await page.getByRole("button", {name:/^Settings/}).click();
  const styles = page.getByRole("heading", {name:"Interface styles"});
  await expect(styles).toHaveCount(0);
  const created = await page.request.post(new URL("/api/extensions", page.url()).href, {
    data:{kind:"style", name:"Roomy transcript", enabled:false, config:{css:".transcript { line-height: 1.7; }"}},
  });
  expect(created.ok()).toBe(true);
  await page.reload();
  await expect(styles).toBeVisible();
  const enabled = page.getByRole("switch", {name:"Enable Roomy transcript"});
  await enabled.click();
  await expect(enabled).toBeChecked();
  await page.getByRole("button", {name:"Extensions", exact:true}).click();
  await expect(styles).toHaveCount(0);
  await expect(page.getByText("Roomy transcript", {exact:true})).toHaveCount(0);
  await page.getByText("Import from another agent", {exact:true}).click();
  await expect(page.getByLabel("Local plugin folder")).toBeVisible();
  await page.getByRole("button", {name:"Appearance", exact:true}).click();
  await expect(enabled).toBeChecked();
});

test("a stale appearance command keeps newer settings and a fresh preview applies once", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const send = async () => {
    await page.getByLabel("Message", {exact: true}).fill("Use dark mode");
    await page.getByRole("button", {name: "Send message"}).click();
  };
  await send();
  const cards = page.locator(".action-card").filter({has: page.getByText("Use dark appearance", {exact: true})});
  await expect(cards).toHaveCount(1);
  const prefs = new URL("/api/preferences", workspace.url).href;
  expect((await page.request.patch(prefs, {data: {theme: "light"}})).ok()).toBeTruthy();
  await cards.first().getByRole("button", {name: "Apply to workspace"}).click();
  await expect(cards.first().getByRole("alert")).toContainText("changed since this draft");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await cards.first().getByRole("button", {name: "Decline"}).click();
  await expect(cards.first().getByRole("button", {name: "Declined"})).toBeDisabled();
  await send();
  await expect(cards).toHaveCount(2);
  await expect(cards.last().getByLabel("Appearance settings")).toContainText("Light");
  await cards.last().getByRole("button", {name: "Apply to workspace"}).click();
  await expect(cards.last().getByRole("button", {name: "Applied"})).toBeDisabled();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  expect((await page.request.patch(prefs, {data: {theme: "light"}})).ok()).toBeTruthy();
  await page.reload();
  await expect(cards.last().getByRole("button", {name: "Applied"})).toBeDisabled();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("editor menu opens a project and remembers only a successful choice", async ({page, workspace}) => {
  await page.addInitScript(() => Object.defineProperty(window, "chaathansDesktop", {value:{
    listEditors: async () => [
      {id:"code",name:"VS Code",available:true}, {id:"cursor",name:"Cursor",available:true},
      {id:"zed",name:"Zed",available:false}, {id:"pycharm",name:"PyCharm",available:true},
      {id:"ide-fleet-1234567890abcdef",name:"Fleet",available:true},
    ],
    openInEditor: async (id:string, editor:string) => {
      if (editor==="cursor") throw Error("Cursor could not open this folder.");
      sessionStorage.setItem("editor-open", JSON.stringify({id,editor}));
    }
  }}));
  await page.goto(workspace.url);
  const path=join(workspace.dir,"Editor Project");
  await mkdir(path);
  const project=await (await page.request.post(new URL("/api/projects",page.url()).href,{data:{path}})).json();
  await page.request.patch(new URL("/api/preferences",page.url()).href,{data:{editor:"pycharm",ide_pinned:true}});
  await page.goto(new URL("#/project?project="+project.id,workspace.url).href);
  const caret=page.getByRole("button",{name:"Choose an IDE"});
  const menu=page.getByRole("menu",{name:"Open project in"});
  await caret.press("ArrowDown");
  await expect(menu.getByRole("menuitem",{name:"PyCharm"})).toBeFocused();
  await expect(menu.getByRole("menuitem",{name:"Zed"})).toBeDisabled();
  await page.setViewportSize({width:390,height:720});
  const more = page.getByRole("button",{name:"More toolbar actions"});
  await expect(menu).toBeHidden();
  await more.press("Enter");
  await caret.press("ArrowDown");
  await expect.poll(async () => {
    const anchor=await caret.boundingBox(), panel=await menu.boundingBox();
    return !!anchor && !!panel && panel.x>=7 && panel.x+panel.width<=383 &&
      Math.abs(panel.y-anchor.y-anchor.height-5)<=1;
  }).toBe(true);
  await menu.getByRole("menuitem",{name:"Cursor"}).click();
  await expect(page.getByText("Cursor could not open this folder.")).toBeVisible();
  await expect(page.getByRole("button",{name:"Open in PyCharm"})).toBeVisible();
  await caret.click();
  await menu.getByRole("menuitem",{name:"VS Code"}).click();
  await expect(page.getByRole("button",{name:"Open in VS Code",exact:true})).toBeVisible();
  expect(await page.evaluate(()=>JSON.parse(sessionStorage.getItem("editor-open")!))).toEqual({id:project.id,editor:"code"});
  await page.reload();
  await more.click();
  await expect(page.getByRole("button",{name:"Open in VS Code",exact:true})).toBeVisible();
  await caret.press("Enter");
  await menu.getByRole("menuitem",{name:"VS Code"}).press("End");
  await expect(menu.getByRole("menuitem",{name:"Fleet"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(caret).toBeFocused();
  await expect(menu).toBeHidden();
  await caret.click();
  await menu.getByRole("menuitem",{name:"Fleet"}).click();
  await expect(page.getByRole("button",{name:"Open in Fleet"})).toBeVisible();
  await page.reload();
  await more.click();
  await expect(page.getByRole("button",{name:"Open in Fleet"})).toBeVisible();
  expect(await page.evaluate(()=>JSON.parse(sessionStorage.getItem("editor-open")!))).toEqual({id:project.id,editor:"ide-fleet-1234567890abcdef"});
});

test("chat applies a project-only board and pins and unpins the requested editor", async ({ page, workspace }) => {
  await page.addInitScript(() => Object.defineProperty(window, "chaathansDesktop", {
    value: {platform:"darwin", openInEditor: async (id:string) => sessionStorage.setItem("opened-project",id)}
  }));
  await page.goto(workspace.url);
  const path = join(workspace.dir, "Notebook");
  await mkdir(path);
  const project = await (await page.request.post(new URL("/api/projects", page.url()).href, {data:{path}})).json();
  await page.reload();
  await page.getByRole("button", {name:"New chat in Notebook"}).click();
  const apply = async (prompt:string, title:string) => {
    await page.getByLabel("Message", {exact:true}).fill(prompt);
    await page.getByRole("button", {name:"Send message"}).click();
    const card = page.locator(".action-card").filter({has:page.getByText(title,{exact:true})});
    await card.getByRole("button",{name:"Apply to workspace"}).click();
    await expect(card.getByRole("button",{name:"Applied"})).toBeDisabled();
  };
  await apply("Give this project a Kanban board", "Add Kanban");
  const state = async () => (await page.request.get(new URL("/api/state", page.url()).href)).json();
  expect((await state()).extensions).toMatchObject([{scope:"project",project_id:project.id}]);
  await expect(page.getByRole("region",{name:"Views"})).toHaveCount(0);
  await expect(page.locator("aside.sidebar").getByRole("button",{name:"Kanban",exact:true})).toBeVisible();
  await apply("Add Open in PyCharm to this toolbar", "Pin Open in PyCharm");
  expect((await state()).preferences).toMatchObject({editor:"pycharm",ide_pinned:true});
  const editor = page.getByRole("button",{name:"Open in PyCharm",exact:true});
  await editor.click();
  expect(await page.evaluate(() => sessionStorage.getItem("opened-project"))).toBe(project.id);
  await apply("Unpin the editor shortcut", "Unpin Open in IDE");
  await expect(editor).toHaveCount(0);
  expect((await state()).preferences).toMatchObject({editor:"pycharm",ide_pinned:false});
});

test("a filtered custom board groups matching runs with a status dot and count", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const post = async (path: string, data: unknown) => {
    const result = await page.request.post(new URL("/api/" + path, page.url()).href, { data });
    expect(result.ok()).toBeTruthy();
    return result.json();
  };
  await post("extensions", { kind: "view", name: "Blocked tasks", config: {layout: "board", status: "blocked", fields:["title","provider"]} });
  await page.reload();
  await page.getByRole("button", {name: "Blocked tasks", exact: true}).click();
  await expect(page.getByText("No matching tasks.")).toBeVisible();
  const chat = await post("chats", {title: "Test run", provider: "uninstalled-test-agent"});
  await post("chats/" + chat.id + "/messages", {content: "Check the fixture"});
  const lane = page.locator(".board section");
  await expect(lane).toHaveCount(1);
  await expect(lane.getByRole("heading")).toHaveText("Blocked1");
  await expect(lane.locator(".lane-dot")).toHaveAttribute("data-status", "attention");
  await expect(lane.getByRole("button")).toContainText("uninstalled-test-agent");
  await lane.getByRole("button").click();
  await expect(page.getByLabel("Message", {exact: true})).toBeVisible();
});

test("dialogs focus their fields, protect unsaved input and return focus", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const search = page.getByRole("button", { name: /^Search/ }).first();
  await search.click();
  const input = page.getByRole("combobox", { name: "Search projects, chats, and messages" });
  await expect(input).toBeFocused();
  await input.fill("keep this search");
  await page.keyboard.press("Control+n");
  await expect(input).toHaveValue("keep this search");
  await page.keyboard.press("Escape");
  await expect(search).toBeFocused();

  await page.getByRole("button", { name: /^Settings/ }).click();
  await page.getByRole("button", { name: "Memory", exact: true }).click();
  const add = page.getByRole("button", { name: "Add rule" });
  await add.click();
  await expect(page.getByLabel("Rule", { exact: true })).toBeFocused();
  await page.keyboard.press("Control+k");
  await expect(page.getByRole("dialog", { name: "Add a rule" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(add).toBeFocused();
});

test("navigation transfers focus and the mobile drawer contains keyboard navigation", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const hide = page.getByRole("button", { name: "Hide sidebar" });
  const show = page.getByRole("button", { name: "Show navigation" });
  const logo = page.locator(".side-title .brand-mark");
  const togglePrecedesLogo = async () => {
    const [toggleBounds, logoBounds] = await Promise.all([hide.boundingBox(), logo.boundingBox()]);
    return !!toggleBounds && !!logoBounds && toggleBounds.x + toggleBounds.width <= logoBounds.x;
  };
  await expect.poll(togglePrecedesLogo).toBe(true);
  await hide.click();
  await expect(show).toBeFocused();
  await show.click();
  await expect(hide).toBeFocused();

  await page.setViewportSize({ width: 390, height: 800 });
  await expect(show).toHaveAttribute("aria-expanded", "false");
  await show.click();
  const drawer = page.getByRole("dialog", { name: "Workspace navigation" });
  await expect(drawer).toBeVisible();
  await expect(hide).toBeFocused();
  await expect.poll(togglePrecedesLogo).toBe(true);
  await expect(page.locator("main")).toHaveAttribute("inert", "");
  await page.keyboard.press(tabKey(page,true));
  await expect(drawer.getByRole("button", { name: "Usage limits" })).toBeFocused();
  await page.keyboard.press(tabKey(page));
  await expect(drawer.getByRole("region", { name: "Provider quotas" })).toBeFocused();
  await page.keyboard.press(tabKey(page));
  await expect(hide).toBeFocused();

  const search = drawer.getByRole("button", { name: /^Search/ });
  await search.click();
  await expect(page.getByRole("combobox", { name: "Search projects, chats, and messages" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(search).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(show).toBeFocused();
  await expect(drawer).toHaveCount(0);

  await show.click();
  await page.setViewportSize({ width: 1100, height: 800 });
  await expect(drawer).toHaveCount(0);
  await expect(page.locator("main")).not.toHaveAttribute("inert", "");
  await page.setViewportSize({ width: 390, height: 800 });
  await expect(show).toHaveAttribute("aria-expanded", "false");
});

test("project folder picker browses the host and opens only the confirmed folder", async ({ page, workspace }) => {
  const folder = join(workspace.dir, "Selected project");
  await mkdir(folder);
  await page.goto(workspace.url);
  await page.getByRole("button", { name: "Add project", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Initialize Git" })).toHaveCount(0);
  await dialog.getByRole("option", {name:/Local folder/}).click();
  await dialog.getByLabel("Project folder").fill(workspace.dir);
  await dialog.getByRole("button", { name: "Browse" }).click();
  await expect(dialog.getByRole("button", { name: "Selected project" })).toBeVisible();
  await dialog.getByLabel("Folder on this computer").fill(join(workspace.dir, "unavailable"));
  await dialog.getByLabel("Folder on this computer").press("Enter");
  await expect(dialog.getByRole("alert")).toContainText("Folder unavailable");
  await expect(dialog.getByRole("button", { name: "Select folder" })).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(dialog.getByRole("button", { name: "Browse" })).toBeFocused();
  await dialog.getByRole("button", { name: "Browse" }).press("Enter");
  await dialog.getByRole("button", { name: "Selected project" }).press("Enter");
  await expect(dialog.getByText("No visible subfolders.")).toBeVisible();
  await dialog.getByRole("button", { name: "Select folder" }).press("Enter");
  // macOS resolves the /var alias when the host canonicalizes a folder.
  await expect(dialog.getByLabel("Project folder")).toHaveValue(/Selected project$/);
  expect(await page.evaluate(async () => (await (await fetch("/api/state")).json()).projects.length)).toBe(0);
  await dialog.getByRole("button", { name: "Open project" }).click();
  await expect(page.getByRole("heading", { name: "Selected project", exact: true })).toBeVisible();
});

test("clone a local checkout using separate source and destination folder pickers", async ({page, workspace}) => {
  const repository = join(workspace.dir, "Source checkout");
  const destination = join(workspace.dir, "New checkout");
  await mkdir(repository);
  await mkdir(destination);
  execFileSync("git", ["init", "--quiet", repository]);
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Add project",exact:true}).click();
  const dialog = page.getByRole("dialog");
  const search = dialog.getByRole("combobox",{name:"Search project sources"});
  await search.fill("local repository");
  await expect(dialog.getByRole("option")).toHaveCount(1);
  await search.press("Enter");
  for (const [label, button, target] of [
    ["Source repository folder", "Browse source folder", repository],
    ["Local destination", "Browse", destination],
  ]) {
    await dialog.getByLabel(label,{exact:true}).fill(workspace.dir);
    await dialog.getByRole("button",{name:button,exact:true}).click();
    await dialog.getByRole("button",{name:target===repository?"Source checkout":"New checkout",exact:true}).click();
    if (target === repository) {
      // Focus the next field as soon as the form returns, before its next paint.
      await dialog.evaluate(element => {
        const observer = new MutationObserver(() => {
          const destination = element.querySelector<HTMLInputElement>("#project-folder");
          if (destination) { observer.disconnect(); destination.focus(); }
        });
        observer.observe(element, {childList:true, subtree:true});
      });
    }
    await dialog.getByRole("button",{name:"Select folder"}).click();
    await expect(dialog.getByLabel(label,{exact:true})).toHaveValue(new RegExp(target.split(/[\\/]/).at(-1)+"$"));
    if (target === repository) {
      await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      await expect(dialog.getByLabel("Local destination",{exact:true})).toBeFocused();
    }
  }
  await dialog.getByRole("button",{name:"Clone project"}).click();
  await expect(page.getByRole("heading",{name:"New checkout",exact:true})).toBeVisible();
  expect(execFileSync("git",["-C",destination,"rev-parse","--is-inside-work-tree"],{encoding:"utf8"}).trim()).toBe("true");
  const origin = execFileSync("git",["-C",destination,"remote","get-url","origin"],{encoding:"utf8"}).trim();
  expect(origin).toMatch(/Source checkout$/);
});

test("GitHub picker retries, handles empty search and confirms a keyboard selection before cloning", async ({ page, workspace }) => {
  let fail = true;
  let submissions = 0;
  let submitted: unknown;
  await page.route("**/api/project-picker/repositories?*", async route => {
    const term = new URL(route.request().url()).searchParams.get("q");
    if (fail) { fail = false; return route.fulfill({ status: 503, json: { detail: "Check gh auth status." } }); }
    await route.fulfill({ json: term === "missing" ? [] : term === "juniper/dashboard"
      ? [{ name: "juniper/juniper-dashboard", private: true }] : [{ name: "sample/ledger", private: true }] });
  });
  await page.route("**/api/projects", async route => {
    if (route.request().method() !== "POST") return route.continue();
    submissions++;
    submitted = route.request().postDataJSON();
    await route.fulfill({ status: 409, json: { detail: "Destination already exists." } });
  });
  await page.goto(workspace.url);
  await page.getByRole("button", { name: "Add project", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("option", { name: /GitHub repository/ }).click();
  const source = dialog.getByRole("combobox", { name: "GitHub repository" });
  await source.focus();
  await expect(dialog.getByRole("status")).toContainText("gh auth status");
  await dialog.getByRole("button", { name: "Retry" }).click();
  await expect(dialog.getByRole("option", { name: /sample\/ledger/ })).toBeVisible();
  await source.fill("missing");
  await expect(dialog.getByRole("status")).toHaveText("No matching repositories.");
  await source.fill("juniper/ dashboard");
  await expect(dialog.getByRole("option", { name: /juniper\/juniper-dashboard/ })).toBeVisible();
  await source.press("Escape");
  await expect(dialog).toBeVisible();
  await source.press("ArrowDown");
  await expect(dialog.getByRole("option", { name: /juniper\/juniper-dashboard/ })).toBeVisible();
  await source.press("ArrowDown");
  await source.press("Enter");
  await expect(source).toHaveValue("juniper/juniper-dashboard");
  expect(submissions).toBe(0);
  const destination = join(workspace.dir, "ledger");
  await dialog.getByLabel("Local destination").fill(destination);
  await dialog.getByRole("button", { name: "Clone project" }).click();
  await expect(dialog.getByRole("alert")).toHaveText("Destination already exists.");
  expect(submissions).toBe(1);
  expect(submitted).toEqual({ source: "juniper/juniper-dashboard", mode: "clone", path: destination });
});

test("desktop project browse uses the native dialog and honors cancellation", async ({ page, workspace }) => {
  await page.addInitScript(() => {
    let picks = 0;
    Object.defineProperty(window, "chaathansDesktop", { value: {
      platform: "darwin", pickFolder: async () => ++picks === 1 ? null : "/Sample Folder",
    } });
  });
  await page.goto(workspace.url);
  await page.getByRole("button", { name: "Add project", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("option", {name:/Local folder/}).click();
  await dialog.getByLabel("Project folder").fill("/Original Folder");
  await dialog.getByRole("button", { name: "Browse" }).click();
  await expect(dialog.getByLabel("Project folder")).toHaveValue("/Original Folder");
  await dialog.getByRole("button", { name: "Browse" }).click();
  await expect(dialog.getByLabel("Project folder")).toHaveValue("/Sample Folder");
  await expect(dialog.getByRole("button", { name: "Select folder" })).toHaveCount(0);
});


test("project surfaces browse real files and compare independent index, working-tree and committed patches", async ({ page, workspace }) => {
  const repo = join(workspace.dir, "Field client");
  const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", ...args], {cwd:repo, stdio:"ignore"});
  await mkdir(join(repo, "src"), {recursive:true});
  const source = join(repo, "src", "retry.txt");
  await writeFile(source, "original\n");
  await writeFile(join(repo, "src", "old label.txt"), "unchanged by the rename\n");
  git("init", "-b", "main"); git("add", "."); git("commit", "-m", "Seed temporary test repository");
  git("switch", "-c", "feature");
  await writeFile(source, "feature commit\n"); git("add", "."); git("commit", "-m", "Fixture feature revision");
  const renamed = process.platform === "win32" ? "new label.txt" : "new\tlabel.txt";
  git("mv", "--", "src/old label.txt", "src/" + renamed);
  await writeFile(source, "staged edit\n"); git("add", ".");
  await writeFile(source, "worktree edit\n");
  await writeFile(join(repo, "src", "notes.csv"), "observations,2\n");
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Add project", exact:true}).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("option", {name:/Local folder/}).click();
  await dialog.getByLabel("Project folder").fill(repo);
  await dialog.getByRole("button", {name:"Open project", exact:true}).click();
  const requested: string[] = [];
  page.on("request", req => { if (/\/api\/projects\/[^/]+\/diff$/.test(new URL(req.url()).pathname)) requested.push(req.url()); });
  await page.getByRole("button", {name:"Open project diff"}).click();
  const pane = page.getByRole("complementary", {name:"Inspector"});
  const diff = pane.getByRole("region", {name:"Project changes"});
  const staged = diff.getByRole("region", {name:"Staged", exact:true}).getByRole("button", {name:/retry.txt/});
  await expect(staged).toHaveAttribute("aria-expanded","false");
  expect(requested).toHaveLength(0);
  await staged.press("Enter");
  await expect(diff.getByLabel("Unified diff")).toContainText("-feature commit\n+staged edit");
  await expect(staged).toHaveAttribute("aria-expanded","true");
  await staged.press("Enter");
  await expect(diff.getByLabel("Unified diff")).toHaveCount(0);
  expect(requested).toHaveLength(1);
  await diff.getByRole("region", {name:"Unstaged", exact:true}).getByRole("button", {name:/retry.txt/}).click();
  await expect(diff.getByLabel("Unified diff")).toContainText("-staged edit\n+worktree edit");
  await diff.getByRole("region", {name:"Untracked", exact:true}).getByRole("button", {name:/notes.csv/}).click();
  await expect(diff.getByLabel("Unified diff")).toContainText("+observations,2");
  await diff.getByLabel("Filter changed files").fill("old label");
  const moved = diff.getByRole("button", {name:/Renamed.*old label/});
  await expect(moved).toContainText("src/old label.txt → src/" + renamed.replaceAll("\t", "\\t"));
  await moved.click();
  await expect(diff.getByLabel("Unified diff")).toContainText("similarity index 100%");
  await expect(moved.getByLabel("0 added lines")).toBeVisible();
  await diff.getByLabel("Clear file filter").click();
  await diff.getByRole("combobox", {name:"Compare",exact:true}).selectOption("refs/heads/main");
  const committed = diff.getByRole("region", {name:"Committed", exact:true}).getByRole("button", {name:/retry.txt/});
  await expect(committed).toHaveAttribute("aria-expanded","false");
  await committed.click();
  await expect(diff.getByLabel("Unified diff")).toContainText("-original\n+feature commit");
  await expect(diff.getByRole("region", {name:"Unstaged", exact:true})).toHaveCount(0);
  await pane.getByRole("group",{name:"Workspace tools"}).getByRole("button",{name:"Files",exact:true}).click();
  const files = pane.getByRole("region", {name:"Project files"});
  await files.getByRole("button", {name:"src", exact:true}).click();
  await files.getByRole("button", {name:/notes.csv/}).click();
  await expect(files.getByLabel("File contents")).toHaveText("observations,2\n");
  await files.getByRole("navigation", {name:"Project folders"}).getByRole("button", {name:"Field client"}).click();
  await expect(files.getByLabel("File contents")).toHaveCount(0);
});

test("sidebar and workspace search reveal commands and shortcut hints on demand", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const search = page.getByRole("button", {name:"Search", exact:true});
  const shortcuts = search.locator("kbd");
  await expect(search).toBeVisible();
  await expect(shortcuts).toBeHidden();
  await page.keyboard.down("Alt");
  await expect(shortcuts).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event("blur")));
  await expect(shortcuts).toBeHidden();
  await page.keyboard.up("Alt");
  // A keyboard layout change while holding Alt can change the key reported on release.
  await page.keyboard.down("Alt");
  await expect(shortcuts).toBeVisible();
  await page.evaluate(() => {
    window.dispatchEvent(new KeyboardEvent("keyup", {key:"Meta",code:"AltLeft",altKey:false}));
  });
  await expect(shortcuts).toBeHidden();
  await page.keyboard.up("Alt");

  await search.click();
  const dialog = page.getByRole("dialog", {name:"Search workspace"});
  const field = dialog.getByRole("combobox");
  const toggle = dialog.getByRole("button", {name:"Commands and shortcuts"});
  const commands = dialog.getByRole("group", {name:"Commands"});
  await expect(field).toBeFocused();
  await expect(commands).toBeHidden();
  await expect(dialog.getByText("Esc", {exact:true})).toBeHidden();
  await expect(dialog.getByRole("status")).toHaveText("No recent projects or chats.");
  await page.keyboard.down("Alt");
  await expect(commands).toBeVisible();
  await expect(dialog.getByText("Esc", {exact:true})).toBeVisible();
  await page.keyboard.up("Alt");
  await expect(commands).toBeHidden();
  await page.emulateMedia({forcedColors:"active"});
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  if (await page.evaluate(() => matchMedia("(forced-colors: active)").matches)) {
    await expect(toggle).toHaveCSS("outline-style","solid");
  }
  await page.emulateMedia({forcedColors:null});
  await expect(field).toBeFocused();
  await expect(commands.getByRole("option", {selected:true})).toHaveText("New chat");
  await toggle.click();
  await expect(commands).toBeHidden();
  await field.fill("Settings");
  await expect(commands.getByRole("option",{selected:true})).toHaveText("Settings");
  await field.fill("");
  await expect(commands).toBeHidden();
  await expect(field).not.toHaveAttribute("aria-activedescendant");

  // The bundled mono font exercises wide labels even on systems with a narrow default font.
  for (const typography of [
    {ui_size:13}, {ui_size:20}, {ui_size:12,ui_font:"Geist Mono"}, {ui_size:20,ui_font:"Geist Mono"},
  ]) {
    const response = await page.request.patch(new URL("/api/preferences",page.url()).href, {
      data:{interface_density:"compact",sidebar_width:192,typography},
    });
    expect(response.ok()).toBeTruthy();
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-density","compact");
    await expect(search).toHaveCSS("font-size",typography.ui_size+"px");
    if (typography.ui_font) await expect(search).toHaveCSS("font-family", /Geist Mono/);
    await page.evaluate(async () => { await document.fonts.ready; });
    for (const name of ["Search", "New chat", "Open folder…"]) {
      const button = page.locator(".sidebar").getByRole("button", {name,exact:true}).first();
      const bounds = await button.boundingBox();
      await page.keyboard.down("Alt");
      await expect(button.locator("kbd")).toBeVisible();
      expect(await button.boundingBox(),name).toEqual(bounds);
      expect(await button.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      await page.keyboard.up("Alt");
      await expect(button.locator("kbd")).toBeHidden();
      expect(await button.boundingBox(),name).toEqual(bounds);
    }
  }
});

test("workspace search keeps the selected match visible when hints shrink the list", async ({page,workspace}) => {
  await page.setViewportSize({width:1024,height:375});
  await page.goto(workspace.url);
  await page.getByRole("button", {name:"Search", exact:true}).click();
  const dialog = page.getByRole("dialog", {name:"Search workspace"});
  const field = dialog.getByRole("combobox");
  const toggle = dialog.getByRole("button", {name:"Commands and shortcuts"});
  const hints = dialog.getByText("Esc", {exact:true});
  const selected = dialog.getByRole("option", {selected:true});
  await field.fill("a");
  await field.press("ArrowUp");
  await expect(selected).toHaveText("Settings");
  await expect(selected).toBeInViewport({ratio:0.95});
  await toggle.click();
  await expect(hints).toBeVisible();
  await expect(selected).toHaveText("Settings");
  await expect(selected).toBeInViewport({ratio:0.95});
  await toggle.click();
  await expect(hints).toBeHidden();
  await page.keyboard.down("Alt");
  await expect(hints).toBeVisible();
  await expect(selected).toHaveText("Settings");
  await expect(selected).toBeInViewport({ratio:0.95});
  await page.keyboard.up("Alt");
  await page.setViewportSize({width:1024,height:275});
  await expect(selected).toHaveText("Settings");
  await expect(selected).toBeInViewport({ratio:0.95});
});

for (const {height,query} of [{height:580,query:""}, {height:500,query:"a"}]) {
  test(`workspace search keeps the selected ${query ? "filtered" : "pinned"} command visible at phone width`, async ({page,workspace}) => {
    await page.setViewportSize({width:1024,height});
    await page.goto(workspace.url);
    await page.getByRole("button", {name:"Search", exact:true}).click();
    const dialog = page.getByRole("dialog", {name:"Search workspace"});
    const field = dialog.getByRole("combobox");
    const selected = dialog.getByRole("option", {selected:true});
    if (query) await field.fill(query);
    else await dialog.getByRole("button", {name:"Commands and shortcuts"}).click();
    await field.press("ArrowUp");
    await expect(selected).toHaveText("Settings");
    await expect(selected).toBeInViewport({ratio:0.95});
    await page.setViewportSize({width:650,height});
    await expect(selected).toHaveCSS("min-height","44px");
    await expect(selected).toHaveText("Settings");
    await expect(selected).toBeInViewport({ratio:0.95});
  });
}

test("workspace search restores the selected chat after a temporary command preview", async ({page,workspace}) => {
  await page.setViewportSize({width:1024, height:500});
  await page.goto(workspace.url);
  const chats = new URL("/api/chats", page.url()).href;
  const first = await (await page.request.post(chats, {data:{title:"Earlier chat"}})).json();
  await page.request.post(chats, {data:{title:"Later chat"}});
  await page.reload();
  await page.getByRole("button", {name:"Search", exact:true}).click();
  const dialog = page.getByRole("dialog", {name:"Search workspace"});
  const field = dialog.getByRole("combobox");
  const earlier = dialog.getByRole("option", {name:/Earlier chat/});
  await field.press("ArrowDown");
  await expect(earlier).toHaveAttribute("aria-selected", "true");
  const commands = dialog.getByRole("group", {name:"Commands"});
  const toggle = dialog.getByRole("button", {name:"Commands and shortcuts"});
  await page.keyboard.down("Alt");
  await expect(commands).toBeVisible();
  await toggle.click();
  await page.keyboard.up("Alt");
  const active = dialog.getByRole("option", {selected:true});
  await expect(active).toHaveText("New chat");
  await expect(active).toBeInViewport({ratio:1});
  await field.press("ArrowUp");
  await expect(earlier).toHaveAttribute("aria-selected", "true");
  await toggle.click();
  await expect(commands).toBeHidden();
  await expect(active).toHaveAccessibleName(/Later chat/);
  await expect(active).toBeInViewport({ratio:1});
  await field.press("ArrowDown");
  await page.keyboard.down("Alt");
  await expect(commands).toBeVisible();
  await field.fill("chat");
  await page.keyboard.up("Alt");
  await expect(active).toHaveText("New chat");
  await expect(active).toBeInViewport({ratio:1});
  await field.fill("");
  await field.press("ArrowDown");
  await expect(earlier).toHaveAttribute("aria-selected", "true");
  await page.keyboard.down("Alt");
  await expect(commands).toBeVisible();
  const preview = commands.getByRole("option", {name:"Open project"});
  await preview.hover();
  await expect(preview).toHaveAttribute("aria-selected", "true");
  await page.keyboard.up("Alt");
  await expect(commands).toBeHidden();
  await expect(field).toHaveAttribute("aria-activedescendant", (await earlier.getAttribute("id"))!);
  await field.press("Enter");
  await expect(page).toHaveURL(new RegExp(first.id));
});

test.describe("tablet command palette", () => {
  test.use({hasTouch:true, viewport:{width:1024,height:768}});

  test("workspace search offers full-size touch targets for commands", async ({page,workspace}) => {
    await page.goto(workspace.url);
    await page.getByRole("button", {name:"Search", exact:true}).tap();
    const dialog = page.getByRole("dialog", {name:"Search workspace"});
    const toggle = dialog.getByRole("button", {name:"Commands and shortcuts"});
    await toggle.tap();
    const command = dialog.getByRole("option", {name:"New chat"});
    const box = (await toggle.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect((await command.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await command.tap();
    await expect(dialog).toHaveCount(0);
  });
});

test("command palette ranks projects, distinguishes chat scope and opens the keyboard selection", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  async function post(path: string, data: Record<string, string>) {
    const response = await page.request.post(new URL("/api/" + path, page.url()).href, {data});
    expect(response.ok()).toBeTruthy();
    return response.json();
  }
  await post("chats", {title:"İstanbul [roadmap]"});
  const chatIds: string[] = [];
  for (const name of ["Juniper SDK", "Field Notes"]) {
    const path = join(workspace.dir, name);
    await mkdir(path);
    const project = await post("projects", {path});
    const chat = await post("chats", {title:"Release review", project_id:project.id});
    chatIds.push(chat.id);
  }
  await page.reload();
  const input = page.getByRole("combobox", {name:"Search projects, chats, and messages"});
  const dialog = page.getByRole("dialog", {name:"Search workspace"});
  await expect(page.getByRole("button", {name:/^Search/})).toBeVisible();
  await page.keyboard.press("Control+k");
  await expect(dialog.getByRole("group", {name:"Commands"})).toBeHidden();
  await dialog.getByRole("button", {name:"Commands and shortcuts"}).click();
  const list = dialog.getByRole("listbox");
  const field = (await dialog.locator(".palette-input").boundingBox())!;
  await input.press("ArrowUp");
  const selected = list.getByRole("option", {selected:true});
  await expect(selected).toBeInViewport({ratio:1});
  const bounds = (await list.boundingBox())!;
  const row = (await selected.boundingBox())!;
  expect(bounds.y).toBeGreaterThan(field.y + field.height);
  expect(row.x + row.width).toBeLessThan(bounds.x + await list.evaluate(el => el.clientWidth));
  await dialog.getByRole("button", {name:"Commands and shortcuts"}).click();
  await expect(dialog.getByRole("group", {name:"Commands"})).toBeHidden();
  await input.fill("[roadmap]");
  await expect(dialog.getByRole("option", {selected:true}).locator("mark")).toHaveText("[roadmap]");
  await input.fill("Juniper");
  await expect(dialog.getByRole("option", {selected:true})).toHaveText("Juniper SDK");
  await input.press("ArrowDown");
  await expect(input).toBeFocused();
  await input.press("Enter");
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("heading", {name:"Juniper SDK", exact:true})).toBeVisible();

  await page.keyboard.press("Control+k");
  await input.fill("release review");
  const options = dialog.getByRole("group", {name:"Chats"}).getByRole("option");
  await expect(options).toHaveCount(2);
  await expect(dialog.getByRole("option", {name:"Release review Juniper SDK"})).toBeVisible();
  await expect(dialog.getByRole("option", {name:"Release review Field Notes"})).toBeVisible();
  await expect(dialog.getByText("Searching messages…")).toBeHidden();
  await page.screenshot({path:info.outputPath("search-results.png")});
  const expected = /Juniper/.test(await options.nth(1).innerText()) ? chatIds[0] : chatIds[1];
  await input.press("ArrowDown");
  await expect(options.nth(1)).toHaveAttribute("aria-selected","true");
  await expect(input).toHaveAttribute("aria-activedescendant", (await options.nth(1).getAttribute("id"))!);
  await input.press("Enter");
  await expect(page).toHaveURL(new RegExp(expected));
  await expect(dialog).toHaveCount(0);

  await page.keyboard.press("Control+k");
  await input.fill("Juniper release");
  // A project path may itself contain "release". Check the scoped chat matches.
  await expect(options).toHaveCount(1);
  await expect(options).toHaveAccessibleName("Release review Juniper SDK");
  await input.fill("unfindable-composer");
  await expect(dialog.getByRole("status")).toContainText("No matches");
  await input.press("Enter");
  await expect(dialog).toBeVisible();
  await expect(input).not.toHaveAttribute("aria-activedescendant");
  for (const term of ["approvals", "permission", "answer", "question"]) {
    await input.fill(term);
    await expect(dialog.getByRole("option", {selected:true})).toHaveAccessibleName("Needs you");
  }
  await input.dispatchEvent("keydown", {key:"Enter", isComposing:true});
  await expect(dialog).toBeVisible();
  await input.press("Enter");
  await expect(page.getByRole("heading", {name:"Needs you",exact:true})).toBeVisible();
  await expect(page.getByRole("heading", {name:"All caught up", exact:true})).toBeVisible();
});

test.describe("Message search", () => {
  test.use({fixtureAgent: true});
  test("message results show the search term on a phone even after a long identifier", async ({page,workspace}) => {
    await page.setViewportSize({width: 375, height: 740});
    await page.goto(workspace.url);
    const api = new URL("/api/chats", page.url()).href;
    const chat = await (await page.request.post(api, {data: {title: "Cafe\u0301 notes"}})).json();
    const other = await (await page.request.post(api, {data: {title: "Preflight"}})).json();
    const short = await page.request.post(api + "/" + other.id + "/messages",
      {data:{content:"The full prefix should be visible before flightcheck."}});
    expect(short.ok()).toBeTruthy();
    const content = "x".repeat(400) + " deployment passed. Check the résumé.";
    const response = await page.request.post(api + "/" + chat.id + "/messages", {data: {content}});
    expect(response.ok()).toBeTruthy();
    await page.reload();
    await page.getByRole("button",{name:"Show navigation"}).click();
    await page.getByRole("button",{name:/^Search/}).first().click();
    const dialog = page.getByRole("dialog", {name:"Search workspace"});
    const input = dialog.getByRole("combobox");
    await input.fill("Cafe\u0301");
    await expect(dialog.getByRole("group",{name:"Chats"}).locator("mark")).toHaveText("Café");
    await input.fill("resume");
    const option = dialog.getByRole("group",{name:"Messages"}).getByRole("option");
    await expect(option.locator("mark")).toHaveText("résumé");
    await expect(option.locator("mark")).toBeInViewport({ratio:1});
    await input.fill("re\u0301sume\u0301");
    await expect(option.locator("mark")).toHaveText("résumé");
    await page.setViewportSize({width:1180, height:800});
    await input.fill("flightcheck");
    await expect(option.locator("mark")).toHaveText("flightcheck");
    const context = option.locator(".match-context");
    expect(await context.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await page.setViewportSize({width:375, height:740});
    await input.fill("deployment");
    const match = option.locator("mark").first();
    await expect(match).toHaveText("deployment");
    await expect(match).toBeInViewport({ratio: 1});
    await input.press("Enter");
    await expect(page.locator("[data-message-id]").filter({hasText: "deployment"}).first()).toBeFocused();
  });

  test("message highlighting uses word starts and nonadjacent query prefixes", async ({page,workspace}) => {
    await page.setViewportSize({width:375, height:740});
    await page.goto(workspace.url);
    const api = new URL("/api/chats", page.url()).href;
    const chat = await (await page.request.post(api, {data:{title:"Release checklist"}})).json();
    const content = "predeployment " + "x".repeat(150) + " deployment passed. alpha beta";
    const response = await page.request.post(api + "/" + chat.id + "/messages", {data:{content}});
    expect(response.ok()).toBeTruthy();
    await page.reload();
    await page.getByRole("button",{name:"Show navigation"}).click();
    await page.getByRole("button",{name:/^Search/}).first().click();
    const dialog = page.getByRole("dialog", {name:"Search workspace"});
    const input = dialog.getByRole("combobox");
    const option = dialog.getByRole("group",{name:"Messages"}).getByRole("option").first();
    await input.fill("deployment");
    await expect(option.locator("mark")).toHaveText(["deployment"]);
    await expect(option.locator("mark")).toBeInViewport({ratio:1});
    await input.fill("bet alp");
    await expect(option.locator("mark")).toHaveText(["alp","bet"]);
    await expect(option.locator("mark").first()).toBeInViewport({ratio:1});
    await expect(option.locator("mark").last()).toBeInViewport({ratio:1});
    // A portable index can return folded matches the platform FTS tokenizer cannot.
    await page.route("**/api/search/messages*", route => route.fulfill({json:[{
      message_id:"unicode",chat_id:chat.id,chat_title:"Release checklist",role:"user",
      snippet:"x".repeat(150)+" Straße test\u0332ing beta",
    }]}));
    await input.fill("strasse");
    await expect(option.locator("mark")).toHaveText("Straße");
    await expect(option.locator("mark")).toBeInViewport({ratio:1});
    await input.fill("testing");
    await expect(option.locator("mark")).toHaveText("test\u0332ing");
    await expect(option.locator("mark")).toBeInViewport({ratio:1});
    // SQLite unicode61 can start a token after a combining mark. A long
    // excerpt can also arrive with the kana already normalized to NFC.
    await input.fill("ing");
    await expect(option.locator("mark")).toHaveText("ing");
    await expect(option.locator("mark")).toBeInViewport({ratio:1});
    for (const query of ["ing beta", "beta ing"]) {
      await input.fill(query);
      await expect(option.locator("mark")).toHaveText(["ing", "beta"]);
      await expect(option.locator("mark").first()).toBeInViewport({ratio:1});
    }
    await page.route("**/api/search/messages*", route => route.fulfill({json:[{
      message_id:"kana",chat_id:chat.id,chat_title:"Release checklist",role:"user",
      snippet:"x".repeat(150)+" ガイド.txt",
    }]}));
    await input.fill("イト");
    await expect(option.locator("mark")).toHaveText("イド");
    await expect(option.locator("mark")).toBeInViewport({ratio:1});
  });

  test("message search drops stale results and keyboard selection focuses the matching passage", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const endpoint = (path:string) => new URL("/api/" + path, page.url()).href;
    async function post(path: string, data: unknown) {
      const response = await page.request.post(endpoint(path), {data});
      expect(response.ok(), await response.text()).toBeTruthy();
      return response.json();
    }
    async function addSearchableTurn(chatId: string) {
      const {run} = await post("chats/" + chatId + "/messages", {content:"Hello from the pilot."});
      const read = async () => (await page.request.get(endpoint("runs/" + run.id))).json();
      await expect.poll(async () => (await read()).status).toBe("completed");
      return (await read()).final_message_id as string;
    }
    const chat = await post("chats",{title:"Pilot notes"});
    const replyId = await addSearchableTurn(chat.id);
    for (let i=0;i<15;i++) await post("chats/"+chat.id+"/messages",{content:"Use dark mode"});
    const archived = await post("chats",{title:"Retired pilot"});
    await addSearchableTurn(archived.id);
    const archivedResponse = await page.request.patch(endpoint("chats/"+archived.id),{data:{archived:true}});
    expect(archivedResponse.ok(),await archivedResponse.text()).toBeTruthy();
    expect((await archivedResponse.json()).archived).toBe(true);
    await page.reload();
    await expect(page.getByRole("button", {name:/^Search/}).first()).toBeVisible();
    await page.keyboard.press("Control+k");
    const dialog = page.getByRole("dialog",{name:"Search workspace"});
    const input = dialog.getByRole("combobox");
    let started!:() => void, release!:() => void;
    const intercepted = new Promise<void>(r => {started=r;});
    const held = new Promise<void>(r => {release=r;});
    await page.route("**/api/search/messages?q=stalequery",async route => {
      started(); await held;
      await route.fulfill({json:[{chat_id:"old",message_id:"old",chat_title:"Stale result",role:"user",snippet:"Old message"}]}).catch(()=>{});
    });
    await input.fill("stalequery");
    await intercepted;
    await input.fill("hello");
    const matches = dialog.getByRole("group",{name:"Messages"}).getByRole("option");
    await expect(matches).toHaveCount(2);
    release();
    await expect(dialog.getByText("Old message")).toHaveCount(0);
    const agentReply = matches.filter({hasText:"Agent · Pilot notes"});
    if (await agentReply.getAttribute("aria-selected") !== "true") await input.press("ArrowDown");
    await expect(agentReply).toHaveAttribute("aria-selected","true");
    await input.press("Enter");
    await expect(page).toHaveURL(new RegExp("message="+replyId));
    const exact = page.locator('[data-message-id="'+replyId+'"]');
    await expect(exact).toBeFocused();
    await expect(exact).toBeInViewport();
    await page.reload();
    await expect(exact).toBeFocused();
    await expect(exact).toBeInViewport();
  });
});

test("phone command palette opens proactive views with taps and supports native Tab and dismissal", async ({browser,workspace}) => {
  const context = await browser.newContext({viewport:{width:375,height:740},hasTouch:true,isMobile:true});
  try {
    const page = await context.newPage();
    await page.route("**/api/allowances/*", route => route.fulfill({status:503,json:{detail:"No test subscription."}}));
    await page.goto(workspace.url);
    await page.request.patch(new URL("/api/preferences",page.url()).href, {data:{morning_digest_enabled:true}});
    await page.reload();
    const openNav = page.getByRole("button", {name:"Show navigation"});
    const search = page.getByRole("button", {name:/^Search/});
    const dialog = page.getByRole("dialog", {name:"Search workspace"});
    for (const destination of ["Watches","Morning digest"]) {
      await openNav.tap();
      await search.tap();
      const input = dialog.getByRole("combobox");
      await expect(input).toBeFocused();
      await input.press(tabKey(page,true));
      await expect(dialog.getByRole("button", {name:"Close"})).toBeFocused();
      await page.keyboard.press(tabKey(page));
      await expect(input).toBeFocused();
      await input.fill("proactive");
      const row = dialog.getByRole("option", {name:destination,exact:true});
      await expect(row).toBeInViewport();
      await row.tap();
      await expect(dialog).toHaveCount(0);
      await expect(page.getByRole("heading", {name:destination,exact:true})).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
    await openNav.tap();
    await search.tap();
    await dialog.getByRole("button", {name:"Commands and shortcuts"}).tap();
    await expect(dialog.getByRole("group", {name:"Commands"})).toBeVisible();
    await dialog.getByRole("button", {name:"Close"}).tap();
    await expect(search).toBeFocused();
  } finally {
    await context.close();
  }
});

test("project starter opens the scoped watch form, preserves a draft on cancel and follows the saved watch", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const paths = ["First project", "Juniper SDK"].map(name => join(workspace.dir, name));
  let projectId = "";
  for (const path of paths) {
    await mkdir(path);
    const response = await page.request.post(new URL("/api/projects", page.url()).href, {data:{path}});
    expect(response.ok()).toBeTruthy();
    projectId = (await response.json()).id;
  }
  await writeFile(join(paths[1], "spec.json"), '{"type":"object"}');
  await page.reload();
  await page.getByRole("button",{name:"New chat in Juniper SDK"}).click();
  const input = page.getByLabel("Message", {exact:true});
  await input.fill("Compare the next revision");
  const starter = page.getByRole("button",{name:"Set up a watch"});
  const dialog = page.getByRole("dialog",{name:"New watch"});
  await starter.click();
  await expect(dialog.getByRole("combobox",{name:"Project",exact:true})).toHaveValue(projectId);
  await expect(dialog.getByRole("combobox",{name:"Project",exact:true})).toBeFocused();
  await page.setViewportSize({width: 320, height: 760});
  const form = dialog.locator("form");
  expect(await form.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  await dialog.getByRole("button",{name:"Cancel"}).click();
  await expect(starter).toBeFocused();
  await expect(input).toHaveValue("Compare the next revision");
  expect((await (await page.request.get(new URL("/api/state",page.url()).href)).json()).watches).toHaveLength(0);
  await starter.click();
  await dialog.getByLabel("Specification file",{exact:true}).fill("spec.json");
  await dialog.getByRole("button",{name:"Start watching"}).click();
  await expect(page.getByRole("heading",{name:"Watches",exact:true})).toBeVisible();
  await expect(dialog).toHaveCount(0);
  const watches = (await (await page.request.get(new URL("/api/state",page.url()).href)).json()).watches;
  expect(watches).toHaveLength(1);
  expect(watches[0].project_id).toBe(projectId);
  await page.goBack();
  await expect(starter).toBeVisible();
  await expect(input).toHaveValue("Compare the next revision");
  await expect(dialog).toHaveCount(0);
  await page.goForward();
  await expect(page.getByRole("heading",{name:"Watches",exact:true})).toBeVisible();
  await expect(dialog).toHaveCount(0);
});

test("agent onboarding requires confirmed missing foreground options and preserves offline drafts", async ({page,workspace}) => {
  let providers: Record<string, unknown>[] = [];
  await page.route("**/api/state", async route => {
    const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
    await route.fulfill({response, headers:{...response.headers(), etag:""}, json:{...await response.json(),providers}});
  });
  await page.goto(workspace.url);
  const input = page.getByLabel("Message",{exact:true});
  const setup = page.getByRole("button",{name:"Connect agent",exact:true});
  const disconnected = {id:"codex",name:"Codex",available:false,status:"signed_out"};
  for (const rows of [[], [disconnected, {id:"claude",status:"unknown",available:false}],
    [disconnected, {id:"claude",name:"Claude",status:"configured",available:true,subscription_available:false,credential_source:"environment"}]]) {
    providers = rows;
    await page.reload();
    await expect(input).toBeVisible();
    await expect(setup).toHaveCount(0);
    if (rows.some(p => p.status === "unknown")) {
      await page.getByRole("button",{name:/^Coding agent:/}).click();
      const menu=page.getByRole("dialog",{name:"Choose agent and model"});
      await expect(menu.getByRole("button",{name:/^claude$/i})).toHaveAccessibleDescription("Status unknown");
      await expect(menu.getByText("Status unknown",{exact:true})).toBeVisible();
      await expect(menu.getByRole("button",{name:"Codex",exact:true})).toHaveAccessibleDescription("Setup needed");
      await page.keyboard.press("Escape");
      await page.getByRole("button", {name:/^Settings/}).click();
      await page.getByRole("button", {name:"Agents",exact:true}).click();
      await expect(page.getByText("Status unknown",{exact:true})).toBeVisible();
      await page.goBack();
    }
  }
  await page.getByRole("button",{name:/^Coding agent:/}).click();
  const available=page.getByRole("dialog",{name:"Choose agent and model"}).getByRole("button",{name:"Claude",exact:true});
  await expect(available).toHaveAccessibleDescription("Available");
  await available.click();
  await page.getByRole("button",{name:"Use selection"}).click();
  await expect(page.getByRole("button",{name:"Coding agent: Claude"})).toBeVisible();
  await expect(setup).toHaveCount(0);
  providers = [disconnected,{id:"claude",name:"Claude",available:false,status:"unavailable"}];
  await page.reload();
  await input.fill("An offline draft");
  await setup.click();
  await expect(page.getByRole("list",{name:"Local coding clients"})).toBeVisible();
  await expect(page.getByText("Foreground billing",{exact:true})).toHaveCount(0);
  await page.goBack();
  await expect(input).toHaveValue("An offline draft");
  await expect(page.getByRole("button",{name:"Send message"})).toBeEnabled();
  await page.unrouteAll({behavior:"wait"});
});

test("GitHub watch setup scopes assigned issues and explicitly approved revision commands", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"Fixture project");
  await mkdir(folder);
  const response=await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}});
  const project=(await response.json()).id;
  const received: Record<string,unknown>[]=[];
  await page.route("**/api/watches",async route=>{
    if(route.request().method()!=="POST") return route.continue();
    received.push(route.request().postDataJSON());
    await route.fulfill({status:201,json:{id:"fixture-only",project_id:project}});
  });
  await page.reload();
  await page.getByRole("button",{name:"New chat in Fixture project"}).click();
  await page.getByRole("button",{name:"Set up a watch"}).click();
  const form=page.getByRole("dialog",{name:"New watch"});
  await form.getByLabel("Watch source").selectOption("github_notifications");
  await form.getByLabel("Watch for").selectOption("assigned");
  await expect(form.getByRole("checkbox",{name:/Run my command/})).toHaveCount(0);
  await form.getByRole("textbox",{name:"GitHub repository"}).fill("fixture/tools");
  await form.getByRole("button",{name:"Start watching"}).click();
  await expect(form).toHaveCount(0);
  expect(received[0]).toMatchObject({project_id:project,inbox_mode:"assigned",repository:"fixture/tools"});
  expect(received[0]).not.toHaveProperty("project_check");
  await page.getByRole("button",{name:"New watch"}).click();
  await form.getByLabel("Watch source").selectOption("github_notifications");
  await form.getByLabel("Watch for").selectOption("maintainer");
  await form.getByLabel("Notification scope").selectOption("organization");
  await expect(form.getByRole("checkbox",{name:/Run my command/})).toHaveCount(0);
  await form.getByLabel("Notification scope").selectOption("repository");
  await form.getByRole("textbox",{name:"GitHub repository"}).fill("fixture/tools");
  await form.getByRole("checkbox",{name:/Run my command/}).check();
  const image="sha256:"+"c".repeat(64);
  await form.getByRole("textbox",{name:"Local Docker image ID"}).fill(image);
  await form.getByRole("textbox",{name:/Command and arguments/}).fill("python\ntests/preview.py");
  await form.getByRole("combobox",{name:"Command output"}).selectOption("image");
  await form.getByRole("textbox",{name:"Review focus (optional)"}).fill("Check the rendered fixture");
  await form.getByRole("button",{name:"Start watching"}).click();
  await expect(form).toHaveCount(0);
  expect(received[1]).toMatchObject({inbox_mode:"maintainer",research_focus:"Check the rendered fixture",
    project_check:{image,argv:["python","tests/preview.py"],output:"image"}});
});

test("project header cues support keyboard access, editing and scheduling at narrow widths", async ({page,workspace},info) => {
  const folder=join(workspace.dir,"Research notes");
  await mkdir(folder);
  await page.goto(workspace.url);
  const api=(path:string)=>new URL("/api/"+path,page.url()).href;
  const project=await (await page.request.post(api("projects"),{data:{path:folder}})).json();
  await page.request.post(api("projects/"+project.id+"/cues"),{data:{name:"Check the build",instruction:"Look for failing tests.",sources:[]}});
  await page.reload();
  await page.getByRole("button",{name:"Research notes",exact:true}).click();
  const trigger=page.getByRole("button",{name:"Project cues",exact:true});
  const panel=page.getByRole("dialog",{name:"Project cues",exact:true});
  await trigger.focus();
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("button",{name:"Open draft: Check the build"})).toBeVisible();
  await page.screenshot({path:info.outputPath("project-cues-desktop.png")});
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await page.setViewportSize({width:390,height:730});
  await trigger.click();
  await panel.getByRole("button",{name:"More actions for Check the build"}).click();
  await panel.getByRole("button",{name:"Edit",exact:true}).click();
  const edit=page.getByRole("dialog",{name:"Edit cue",exact:true});
  await edit.getByLabel("Cue name").fill("Review the build");
  await edit.getByRole("button",{name:"Save cue",exact:true}).click();
  await expect(panel.getByRole("button",{name:"Open draft: Review the build"})).toBeVisible();
  await panel.getByRole("button",{name:"Schedule",exact:true}).click();
  await page.getByRole("dialog",{name:"Schedule Review the build"}).getByRole("button",{name:"Schedule watch"}).click();
  await expect(panel.getByRole("status")).toHaveText("Scheduled in project Watches.");
  const bounds=await panel.boundingBox();
  expect(bounds!.x).toBeGreaterThanOrEqual(0);
  expect(bounds!.x+bounds!.width).toBeLessThanOrEqual(390);
  await page.screenshot({path:info.outputPath("project-cues-narrow.png")});
  await panel.getByRole("button",{name:"Edit",exact:true}).click();
  await edit.getByRole("button",{name:"Delete cue"}).click();
  await expect(panel.getByText("Save a prompt to use again in this project.")).toBeVisible();
});

test("project cues open an editable sourced draft and calendar preview schedules only selected events", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"Research project");
  await mkdir(folder);
  await writeFile(join(folder,"notes.md"),"First public observation");
  const result=await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}});
  const project=(await result.json()).id;
  await page.reload();
  await page.getByRole("button",{name:"Research project",exact:true}).click();
  await page.getByRole("button",{name:"Project cues",exact:true}).click();
  await page.getByRole("button",{name:"New cue"}).click();
  const cueForm=page.getByRole("dialog",{name:"New cue",exact:true});
  await cueForm.getByLabel("Cue name").fill("Research brief");
  await cueForm.getByLabel("Instruction",{exact:true}).fill("Review the source");
  await cueForm.getByLabel(/Project sources/).fill("notes.md");
  await cueForm.getByRole("button",{name:"Save cue"}).click();
  await page.getByRole("button",{name:"Open draft: Research brief"}).click();
  await expect(page.getByLabel("Message",{exact:true})).toHaveValue(/First public observation/);
  expect((await (await page.request.get(new URL("/api/state",page.url()).href)).json()).runs).toHaveLength(0);
  await page.goBack();
  const dialog=page.getByRole("dialog",{name:"Import meeting reminders",exact:true});
  await expect(page.getByRole("heading",{name:"Research project"})).toBeVisible();
  await expect(page.getByText("Meeting reminders",{exact:true})).toHaveCount(0);
  await page.getByRole("navigation",{name:"Project navigation"}).getByRole("link",{name:"Watches"}).click();
  await expect(page.getByRole("region",{name:"Meeting reminders"})).toHaveCount(0);
  await page.getByRole("button",{name:"Import calendar file…"}).click();
  const body=["BEGIN:VCALENDAR","VERSION:2.0","BEGIN:VEVENT","UID:one","SUMMARY:Project sync","DTSTART:20991225T090000Z","END:VEVENT",
    "BEGIN:VEVENT","UID:two","SUMMARY:Design review","DTSTART:20991226T090000Z","END:VEVENT","END:VCALENDAR"].join("\r\n");
  await dialog.getByLabel("Calendar export").setInputFiles({name:"team.ics",mimeType:"text/calendar",buffer:Buffer.from(body)});
  const selected=dialog.getByRole("checkbox",{name:/Project sync/});
  await expect(selected).not.toBeChecked();
  await expect(dialog.getByRole("button",{name:"Save selected reminders"})).toBeDisabled();
  const reminders=new URL("/api/projects/"+project+"/calendar/reminders",page.url()).href;
  expect((await (await page.request.get(reminders)).json())).toHaveLength(0);
  await selected.check();
  await dialog.getByRole("button",{name:"Save selected reminders"}).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("Project sync",{exact:true})).toBeVisible();
  const scheduled=await (await page.request.get(reminders)).json();
  expect(scheduled.map((r:{title:string})=>r.title)).toEqual(["Project sync"]);
  await page.reload();
  await expect(page.getByRole("region",{name:"Meeting reminders"}).getByText("Project sync")).toBeVisible();
  // Make this fixture due while Watches stays open; the host delivers it on its next tick.
  execFileSync(python,["-c",[
    "import sqlite3, sys",
    "with sqlite3.connect(sys.argv[1]) as db:",
    "    db.execute(\"UPDATE objects SET data=json_set(data,'$.due_at','2000-01-01T00:00:00+00:00') WHERE kind='visual_reminder' AND id=?\", (sys.argv[2],))",
  ].join("\n"),join(workspace.dir,"state","workspace.sqlite3"),scheduled[0].id]);
  await expect(page.getByRole("complementary",{name:"Due follow-up"}).getByText("Project sync")).toBeVisible({timeout:15000});
  await expect(page.getByRole("button",{name:"Cancel reminder"})).toHaveCount(0);
  await expect(page.getByRole("region",{name:"Meeting reminders"})).toHaveCount(0);
  expect((await (await page.request.get(reminders)).json())).toHaveLength(0);
});

test("review a single diff hunk in the current draft or start a project draft from Changes", async ({page, workspace}, info) => {
  const folder = join(workspace.dir, "Orbit SDK");
  await mkdir(join(folder, "src"), {recursive:true});
  const source = join(folder, "src", "retry.ts");
  const lines = Array.from({length:32}, (_, i) => "// checkpoint " + i);
  await writeFile(source, lines.join("\n") + "\n");
  const git = (...args: string[]) => execFileSync("git", args, {cwd:folder, stdio:"ignore"});
  git("init"); git("add", ".");
  lines[1] = "const firstAttempt = 1;";
  lines[25] = "const retryBudget = 4;";
  await writeFile(source, lines.join("\n") + "\n");
  await writeFile(join(folder, "notes.txt"), "release notes\n");
  await page.goto(workspace.url);
  const api = (path: string) => new URL("/api/" + path, page.url()).href;
  const project = await (await page.request.post(api("projects"), {data:{path:folder}})).json();
  const chat = await (await page.request.post(api("chats"), {data:{title:"Retry review", project_id:project.id}})).json();
  const go = async (hash: string) => { const url = new URL(workspace.url); url.hash = hash; await page.goto(url.href); await page.reload(); };
  await go("/chat?id=" + chat.id);
  const message = page.getByRole("textbox", {name:"Message",exact:true});
  await message.fill("Check the timeout behavior.");
  await page.getByRole("button",{name:"Open project diff"}).click();
  const view = page.getByRole("region",{name:"Project changes"});
  const filter = view.getByRole("textbox",{name:"Filter changed files"});
  await filter.fill("missing");
  await expect(view.getByRole("status")).toHaveText("No changed files match this filter.");
  await view.getByRole("button",{name:"Clear file filter"}).click();
  await filter.fill("RETRY.TS");
  await expect(view.getByRole("region",{name:"Untracked",exact:true})).toHaveCount(0);
  await view.getByRole("region",{name:"Unstaged",exact:true}).getByRole("button",{name:/retry.ts/}).click();
  await view.getByLabel("Diff hunk").selectOption("1");
  await expect(view.getByLabel("Unified diff")).toContainText("retryBudget");
  await expect(view.getByLabel("Unified diff")).not.toContainText("firstAttempt");
  const added = view.getByLabel("Unified diff").locator(".diff-row").filter({hasText:"+const retryBudget = 4;"});
  await expect(added.locator(".diff-gutter")).toHaveAttribute("data-after","26");
  await expect(added.locator(".diff-gutter")).not.toHaveAttribute("data-before",/.+/);
  const fileReview=view.getByRole("checkbox",{name:"Viewed src/retry.ts"});
  await fileReview.check();
  await expect(view.getByText(/^1 of \d+ viewed$/)).toBeVisible();
  await page.evaluate(() => {Object.defineProperty(navigator,"clipboard",{configurable:true,value:{
    writeText:async (value:string)=>{sessionStorage.setItem("review-copy-test",value);}
  }});});
  await view.getByRole("button",{name:"Copy hunk"}).click();
  expect(await page.evaluate(()=>sessionStorage.getItem("review-copy-test"))).toBe(await view.getByLabel("Unified diff").textContent());
  const row=view.getByRole("region",{name:"Unstaged",exact:true}).getByRole("button",{name:/retry.ts/});
  await row.click();
  // A new working-tree patch for the same filename must ask for review again.
  lines[1]="const firstAttempt = 2;";
  await writeFile(source,lines.join("\n")+"\n");
  await row.click();
  await expect(fileReview).not.toBeChecked();
  await expect(view.getByText(/^0 of \d+ viewed$/)).toBeVisible();
  await fileReview.check();
  await view.getByRole("button",{name:"Refresh changes"}).click();
  await expect(fileReview).not.toBeChecked();
  await view.getByLabel("Diff hunk").selectOption("1");
  await page.screenshot({path:info.outputPath("review-hunk.png")});
  await page.emulateMedia({colorScheme:"dark"});
  await page.screenshot({path:info.outputPath("review-hunk-dark.png")});
  await page.setViewportSize({width:390,height:780});
  await view.getByRole("button",{name:"Discuss hunk"}).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(message).toBeFocused();
  await expect(message).toHaveValue(/^Check the timeout behavior\.[\s\S]+Review src\/retry\.ts \(unstaged, hunk at line \d+\)[\s\S]+retryBudget/);
  const draft = await message.inputValue();
  expect(draft).not.toContain("firstAttempt");
  await page.reload();
  await expect(message).toHaveValue(draft);
  await go("/changes?project=" + project.id);
  await view.getByRole("region",{name:"Untracked",exact:true}).getByRole("button",{name:/notes.txt/}).click();
  await view.getByRole("button",{name:"Discuss change"}).click();
  await expect(message).toHaveValue(/^Review notes\.txt \(untracked\)[\s\S]+release notes/);
  await expect(page).toHaveURL(new RegExp("#/new\\?project=" + project.id));
  const state = await (await page.request.get(api("state"))).json();
  expect(state.chats.map((record: {id:string}) => record.id)).toEqual([chat.id]);
  expect(state.runs).toHaveLength(0);
});

function makeWatchDue(dir: string, id: string) {
  // Advance only this saved watch. The host's normal scheduler, run and notification paths stay live.
  execFileSync(python, ["-c", [
    "import sqlite3, sys",
    "with sqlite3.connect(sys.argv[1]) as db:",
    "    db.execute(\"UPDATE objects SET data=json_set(data,'$.next_check_at',?) WHERE kind='watch' AND id=?\", ('2000-01-03T03:30:00.000+00:00',sys.argv[2]))",
  ].join("\n"), join(dir, "state", "workspace.sqlite3"), id]);
}

test.describe("offline Copilot schedule", () => {
  test.use({fixtureAgent: "offline-schedule"});
  test("a network retry survives reload and leaves the owner free to send a message", async ({page, workspace}, info) => {
    await page.goto(workspace.url);
    const origin = new URL(page.url()).origin;
    const chat = await (await page.request.post(origin + "/api/chats", {data: {
      title: "Daily research", provider: "copilot",
    }})).json();
    const watch = await (await page.request.post(origin + "/api/watches", {data: {
      kind: "schedule", chat_id: chat.id, prompt: "Check project changes", cron: "0 9 * * *", timezone: "Asia/Kolkata",
    }})).json();
    makeWatchDue(workspace.dir, watch.id);
    await page.goto(origin + "/#/chat?id=" + chat.id);
    const pending = page.getByRole("button", {name: /Network retry at/});
    await expect(pending).toBeVisible({timeout: 15000});
    await page.reload();
    await expect(pending).toBeVisible();
    await expect(page.getByText(/Sign in to the coding client/)).toHaveCount(0);
    await page.getByRole("textbox", {name: "Message", exact: true}).fill("What changed?");
    await page.getByRole("button", {name: "Send message", exact: true}).click();
    await expect(page.getByText("hello world", {exact: true}).first()).toBeVisible();
    await expect(pending).toBeVisible();
    await page.screenshot({path: info.outputPath("schedule-network-retry.png")});
    const cancel = page.getByRole("button", {name:"Cancel retry"});
    await page.route("**/api/runs/*/cancel", route => {
      expect(route.request().postDataJSON().network_retry_at).toEqual(expect.any(String));
      return route.fulfill({status:409, json:{detail:"Retry cancellation failed."}});
    }, {times:1});
    await cancel.click();
    const failure = page.getByText("Retry cancellation failed.");
    await expect(failure).toBeVisible();
    await cancel.click();
    await expect(failure).toHaveCount(0);
    await expect(pending).toHaveCount(0);
    await expect(cancel).toHaveCount(0);
    await expect(page.getByText("You cancelled this network retry.")).toBeVisible();
    await page.reload();
    await expect(page.getByText("hello world", {exact:true}).first()).toBeVisible();
    await expect(pending).toHaveCount(0);
    await expect(page.getByText("You cancelled this network retry.")).toBeVisible();
    const state = await (await page.request.get(origin + "/api/state")).json();
    expect(state.watches.find((item:{id:string}) => item.id === watch.id).enabled).toBe(true);
  });
});

test.describe("one-off chat schedules", () => {
  test.use({fixtureAgent: true});

  test("a scheduled research report returns to its chat and clears its unread notification when opened", async ({page, workspace}, info) => {
    await page.goto(workspace.url);
    const origin = new URL(page.url()).origin;
    const api = origin + "/api";
    const preferences = await page.request.patch(api + "/preferences", {data: {
      provider: "test", initiative: "medium", auto_suggestions: false, background_daily_limit: 5,
    }});
    expect(preferences.ok()).toBeTruthy();
    const owner = await (await page.request.post(api + "/chats", {data: {title: "Competitor research and integration opportunities across several open-source projects"}})).json();
    await page.goto(origin + "/#/chat?id=" + owner.id);
    await page.reload();
    const purpose = page.getByRole("region", {name:"Task purpose"});
    await expect(purpose).toHaveCount(0);
    await expect(page.getByRole("button", {name:"Chat schedules"})).toHaveCount(0);
    const settings = page.getByRole("button", {name: "Chat settings", exact: true});
    await settings.click();
    await page.getByRole("button", {name: /Schedule a task/}).click();
    const dialog = page.getByRole("dialog", {name: "Schedule a task"});
    await expect(dialog.getByRole("checkbox", {name:"Search the public web"})).toBeChecked();
    await dialog.getByLabel("Agent instruction").fill("Compare the changes in public pricing from this conversation.");
    await dialog.getByLabel("Cron schedule").fill("0 9 * * 1");
    await dialog.getByLabel("Timezone").fill("Asia/Kolkata");
    await dialog.getByRole("button", {name: "Create schedule", exact: true}).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", {name: /Chat schedules/}).click();
    const row = page.getByRole("listitem").filter({hasText: "Compare the changes in public pricing"});
    await expect(row).toContainText("Asia/Kolkata");
    const state = async () => (await page.request.get(api + "/state")).json();
    const created = await state();
    expect(created.projects).toHaveLength(0);
    expect(created.watches).toHaveLength(1);
    expect(created.watches[0]).toMatchObject({chat_id: owner.id, project_id: null});

    makeWatchDue(workspace.dir, created.watches[0].id);
    const bell = page.getByRole("button", {name: "Recent responses", exact: true});
    await expect(bell).toHaveAccessibleDescription(/1 unread/, {timeout: 15000});
    await bell.click();
    const responses = page.getByRole("dialog", {name: "Recent responses"});
    await responses.getByRole("button", {name: /Unread results/}).click();
    await responses.getByRole("button").filter({hasText: "Competitor research"}).click();
    await expect(page).toHaveURL(new RegExp("id=" + owner.id));
    await expect(purpose).toContainText("Compare the changes in public pricing from this conversation.");
    const about = purpose.getByRole("button", {name:"About this task"});
    await about.press("Enter");
    await expect(purpose.getByRole("link", {name:"Manage schedule"})).toHaveAttribute("href", new RegExp("chat=" + owner.id));
    await about.press("Escape");
    await expect(about).toHaveAttribute("aria-expanded","false");
    await expect(page.getByText("hello world", {exact: true}).first()).toBeVisible();
    await expect.poll(async () => {
      const chat = (await state()).chats.find((item: {id: string}) => item.id === owner.id);
      return !!chat.latest_result_id && chat.seen_result_id === chat.latest_result_id;
    }).toBe(true);
    expect((await state()).chats).toHaveLength(1);
    await page.getByRole("button", {name: /Chat schedules/}).click();
    await row.getByRole("button", {name: /^Pause /}).click();
    await expect(row.getByText("Paused", {exact:true})).toBeVisible();
    const back = page.getByRole("button", {name:"Back to chat", exact:true});
    const heading = page.getByRole("heading", {name:"Chat schedules", exact:true});
    const add = page.getByRole("button", {name:"New schedule", exact:true});
    await page.emulateMedia({colorScheme:"dark"});
    for (const width of [1180,320]) {
      await page.setViewportSize({width,height:800});
      await expect(back).toBeInViewport();
      await expect(add).toBeInViewport();
      const backBox = (await back.boundingBox())!;
      const headingBox = (await heading.boundingBox())!;
      expect(Math.abs(backBox.x - headingBox.x)).toBeLessThan(2);
      expect(backBox.y + backBox.height).toBeLessThanOrEqual(headingBox.y);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.screenshot({path:info.outputPath("chat-schedules-"+width+".png")});
    }
    await back.press("Enter");
    await expect(page).toHaveURL(origin+"/#/chat?id="+owner.id);
    await page.goBack();
    await expect(back).toBeFocused();
  });
});

test("workspace Watches opens recurring jobs and keeps other watches available by filter and deep link", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const host = new URL(page.url()).origin;
  const create = async (path:string, data:Record<string,unknown>) => {
    const response = await page.request.post(host+"/api/"+path,{data});
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  const folder = join(workspace.dir,"Libraries");
  await mkdir(folder);
  await writeFile(join(folder,"spec.json"),"{}");
  const project = await create("projects",{path:folder});
  const file = await create("watches",{project_id:project.id,path:"spec.json"});
  const chat = await create("chats",{title:"Integration ideas"});
  const job = await create("watches",{kind:"schedule",chat_id:chat.id,prompt:"Draft an integration daily",cron:"0 9 * * *",timezone:"Asia/Kolkata"});
  await page.request.patch(host+"/api/watches/"+job.id,{data:{enabled:false}});
  await page.reload();
  const watches = page.getByRole("button",{name:"Watches",exact:true});
  await watches.click();
  const jobs = page.getByRole("button",{name:"Schedules",exact:true});
  const all = page.getByRole("button",{name:"All watches",exact:true});
  await expect(jobs).toHaveAttribute("aria-pressed","true");
  const row = page.getByRole("region",{name:"Integration ideas"}).getByRole("listitem");
  await expect(row).toContainText("Paused");
  await expect(row).toContainText(job.name);
  const fileTitle = page.getByRole("heading",{name:file.name,exact:true});
  await expect(fileTitle).toHaveCount(0);
  await all.click();
  await page.reload();
  await expect(all).toHaveAttribute("aria-pressed","true");
  await expect(fileTitle).toBeVisible();
  await watches.click();
  await expect(fileTitle).toHaveCount(0);
  await row.getByRole("button",{name:"Open chat",exact:true}).click();
  await expect(page).toHaveURL(host+"/#/chat?id="+chat.id);
  await page.goto(host+"/#/watches?id="+file.id);
  await expect(fileTitle).toBeFocused();
});

test("Watches and Recent responses show blocked and failed chat schedules without an assistant reply", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const api = new URL("/api/",page.url()).href;
  await page.request.patch(api+"preferences",{data:{initiative:"no",auto_suggestions:false}});
  const cases = [
    {status:"blocked",title:"Pricing research",reason:"Reconnect the research account before the next run."},
    {status:"failed",title:"Launch research",reason:"The source returned a server error."},
  ];
  const chats = new Map<string,string>();
  for (const item of cases) {
    const chat = await (await page.request.post(api+"chats",{data:{title:item.title}})).json();
    chats.set(item.status,chat.id);
    const response = await page.request.post(api+"watches",{data:{kind:"schedule",chat_id:chat.id,prompt:item.title,cron:"0 9 * * 1",timezone:"UTC"}});
    expect(response.ok()).toBeTruthy();
    const watch = await response.json();
    const at = new Date().toISOString();
    const sensor = {id:"trigger-"+item.status,watch_id:watch.id,chat_id:chat.id,project_id:null,title:item.title,
      origin:"watch",status:"completed",summary:"Trigger recorded",updated_at:at,created_at:at,finished_at:at,evidence:[]};
    const worker = {...sensor,id:"research-"+item.status,schedule_owner_chat_id:chat.id,source_run_id:sensor.id,status:item.status,summary:item.reason};
    // Older persisted outcomes can lack a transcript message. Exercise real list, watch-target and receipt APIs.
    execFileSync(python,["-c",[
      "import sqlite3,sys,json",
      "sensor,worker=json.load(sys.stdin.buffer)",
      "with sqlite3.connect(sys.argv[1]) as db:",
      "    db.executemany(\"INSERT INTO objects(kind,id,data) VALUES('run',?,?)\", [(r['id'],json.dumps(r)) for r in (sensor,worker)])",
      "    db.execute(\"UPDATE objects SET data=json_set(data,'$.latest_result_id',?) WHERE kind='chat' AND id=?\",(worker['id'],worker['chat_id']))",
      "    db.execute(\"UPDATE objects SET data=json_set(data,'$.last_run_id',?,'$.last_status','queued') WHERE kind='watch' AND id=?\",(sensor['id'],sensor['watch_id']))",
    ].join("\n"),join(workspace.dir,"state","workspace.sqlite3")],{input:JSON.stringify([sensor,worker])});
  }
  await page.goto(new URL("/#/watches",page.url()).href);
  await page.reload();
  for (const item of cases) {
    const row = page.getByRole("region",{name:item.title,exact:true});
    await expect(row.getByText(item.reason,{exact:true})).toBeVisible();
    await expect(row.getByText(item.status === "failed" ? "Last run · Failed" : "Last run · Blocked",{exact:true})).toBeVisible();
  }
  const bell = page.getByRole("button",{name:"Recent responses",exact:true});
  await bell.click();
  const recent = page.getByRole("dialog",{name:"Recent responses"});
  for (const item of cases) {
    const reply = recent.getByRole("button").filter({hasText:item.title});
    await expect(reply).toContainText(item.reason);
    await expect(reply).toContainText(item.status === "failed" ? "Failed" : "Blocked");
  }
  await recent.getByRole("button",{name:"Unread results (2)"}).click();
  await recent.getByRole("button").filter({hasText:"Pricing research"}).click();
  await expect(page).toHaveURL(new RegExp("id="+chats.get("blocked")+"&run=research-blocked"));
  await expect(bell).toHaveAccessibleDescription("1 unread result");
  await page.getByRole("button",{name:"Watches",exact:true}).click();
  await page.getByRole("region",{name:"Launch research",exact:true}).getByRole("button",{name:"Open result",exact:true}).click();
  await expect(page).toHaveURL(new RegExp("id="+chats.get("failed")+"&run=research-failed"));
});

test("Watches validates the first sample and links an explicitly run paused schedule to its chat", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const host = new URL(page.url()).origin;
  const folder = join(workspace.dir, "Delivery fixture");
  await mkdir(folder);
  await writeFile(join(folder,"schema.json"), '{"type":"object","required":["batchId"]}');
  await writeFile(join(folder,"sample.json"), '{}');
  const project = await (await page.request.post(host+"/api/projects",{data:{path:folder}})).json();
  const paused = await page.request.patch(host+"/api/preferences",{data:{initiative:"no"}});
  expect(paused.ok()).toBeTruthy();
  await page.request.patch(host+"/api/projects/"+project.id,{data:{provider:"fixture-unavailable"}});
  await page.goto(host+"/#/watches?project="+project.id);
  await page.reload();
  await page.getByRole("button",{name:"New watch"}).click();
  const form = page.getByRole("dialog");
  await form.getByLabel("Specification file",{exact:true}).fill("schema.json");
  await form.getByLabel("Example JSON to validate (optional)",{exact:true}).fill("sample.json");
  await form.getByRole("button",{name:"Start watching"}).click();
  await expect(page.getByText("Example failed",{exact:true})).toBeVisible();
  await expect(page.getByText(/'batchId' is a required property/)).toBeVisible();
  await expect(page.getByText("Workspace initiative off",{exact:true})).toBeVisible();
  await writeFile(join(folder,"sample.json"), '{"batchId":2}');
  await page.getByRole("button",{name:"Check now"}).click();
  await expect(page.getByText("Example passed",{exact:true})).toBeVisible();
  await page.getByRole("button",{name:"New watch"}).click();
  await form.getByLabel("Watch source").selectOption("schedule");
  await form.getByLabel("Agent instruction").fill("Inspect fixture releases");
  await form.getByRole("button",{name:"Create schedule"}).click();
  await page.getByRole("button",{name:"Run now",exact:true}).click();
  await expect(page).toHaveURL(/#\/chat\?id=/);
  const state=await (await page.request.get(host+"/api/state")).json();
  const assigned=state.runs.filter((r:{requested_schedule?:boolean})=>r.requested_schedule);
  expect(assigned).toHaveLength(1);
  expect(assigned[0].chat_id).toBe(new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id"));
});

test("schedule owners can correct an instruction, pause, resume and remove it with keyboard confirmation", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const folder = join(workspace.dir, "Juniper SDK");
  await mkdir(folder);
  const project = await page.request.post(new URL("/api/projects",page.url()).href, {data:{path:folder}});
  expect(project.ok()).toBeTruthy();
  await page.reload();
  await page.getByRole("button",{name:"Watches",exact:true}).click();
  await page.getByRole("button",{name:"New schedule"}).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByLabel("Watch source")).toHaveValue("schedule");
  await dialog.getByLabel("Agent instruction").fill("Check the draft.");
  const webSearch = dialog.getByRole("checkbox", {name:"Search the public web"});
  await expect(webSearch).not.toBeChecked();
  await webSearch.check();
  await dialog.getByLabel("Cron schedule").fill("0 8 * * 1");
  await dialog.getByLabel("Timezone").fill("UTC");
  await expect(dialog.locator(".schedule-preview")).toContainText("Mondays at 08:00");
  await dialog.getByRole("button",{name:"Create schedule"}).click();
  const projectWatches = page.getByRole("region",{name:"Juniper SDK",exact:true});
  const row = projectWatches.getByRole("listitem").filter({hasText:"Check the draft."});
  await row.getByRole("button",{name:"Edit schedule"}).click();
  await expect(dialog.getByLabel("Agent instruction")).toBeFocused();
  await expect(webSearch).toBeChecked();
  await webSearch.uncheck();
  await dialog.getByLabel("Agent instruction").fill("Review final notes.");
  await dialog.getByLabel("Cron schedule").fill("bad cron");
  await dialog.getByLabel("Timezone").fill("Asia/Kolkata");
  await dialog.getByRole("button",{name:"Save changes"}).click();
  await expect(dialog.getByRole("alert")).toContainText("five cron fields");
  await dialog.getByLabel("Cron schedule").fill("30 10 * * 2");
  await dialog.getByRole("button",{name:"Save changes"}).click();
  const revised = projectWatches.getByRole("listitem").filter({hasText:"Review final notes."});
  await expect(revised).toContainText("Tuesdays at 10:30 · Asia/Kolkata");
  await expect(revised.getByTitle("30 10 * * 2 · Asia/Kolkata")).toBeVisible();
  await revised.getByRole("button",{name:"Pause Review final notes."}).click();
  await expect(revised.getByText("Paused",{exact:true})).toBeVisible();
  await revised.getByRole("button",{name:"Resume Review final notes."}).click();
  await expect(revised.getByText("Schedule active",{exact:true})).toBeVisible();
  await page.setViewportSize({width:320,height:670});
  await revised.getByRole("button",{name:"Edit schedule"}).click();
  await expect(webSearch).not.toBeChecked();
  await expect(dialog.getByLabel("Agent instruction")).toHaveValue("Review final notes.");
  await dialog.getByRole("button",{name:"Remove schedule…",exact:true}).click();
  await expect(dialog.getByRole("button",{name:"Keep schedule"})).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog.getByLabel("Timezone")).toHaveValue("Asia/Kolkata");
  await dialog.getByRole("button",{name:"Remove schedule…",exact:true}).click();
  await dialog.getByRole("button",{name:"Remove schedule",exact:true}).click();
  await expect(revised).toHaveCount(0);
  await expect(page.getByRole("button",{name:"New schedule"})).toBeFocused();
  await page.reload();
  await expect(page.getByRole("heading",{name:"No schedules yet"})).toBeVisible();
});

test("archive and restore a chat by keyboard without losing its history or draft", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const host=new URL(page.url()).origin;
  const chat=await (await page.request.post(host+"/api/chats",{data:{title:"Delivery history"}})).json();
  await page.request.post(host+"/api/chats/"+chat.id+"/messages",{data:{content:"Use light mode"}});
  await page.goto(host+"/#/chat?id="+chat.id);
  await page.reload();
  const composer=page.getByRole("textbox",{name:"Message",exact:true});
  await composer.fill("my unsent draft");
  await page.getByRole("button",{name:"Chat settings"}).focus(); await page.keyboard.press("Enter");
  const settings=page.getByRole("dialog",{name:"Chat settings"});
  await expect(settings.getByRole("button",{name:"Archive chat"})).toBeDisabled();
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"Decline",exact:true}).click();
  await expect(page.getByRole("button",{name:"Declined",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Chat settings"}).focus(); await page.keyboard.press("Enter");
  await settings.getByRole("button",{name:"Archive chat"}).focus(); await page.keyboard.press("Enter");
  await expect(page.getByRole("heading",{name:"Archived chats",exact:true})).toBeFocused();
  await expect(page.locator("aside.sidebar").getByRole("button",{name:"Delivery history",exact:true})).toHaveCount(0);
  await page.getByRole("button",{name:"Delivery history",exact:true}).focus(); await page.keyboard.press("Enter");
  await expect(page.getByText("Use light mode",{exact:true}).first()).toBeVisible();
  await expect(composer).toHaveCount(0);
  await page.reload();
  await page.getByRole("button",{name:"Restore chat",exact:true}).focus(); await page.keyboard.press("Enter");
  await expect(composer).toBeFocused();
  await expect(composer).toHaveValue("my unsent draft");
  await expect(page.locator("aside.sidebar").getByRole("button",{name:"Delivery history",exact:true})).toBeVisible();
});

test("deleting an archived chat confirms on keyboard, forgets local draft and preserves sibling history", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const host = new URL(page.url()).origin;
  const a = await (await page.request.post(host+"/api/chats",{data:{title:"Retired draft"}})).json();
  const b = await (await page.request.post(host+"/api/chats",{data:{title:"Keep this chat"}})).json();
  await page.request.patch(host+"/api/chats/"+a.id,{data:{archived:true}});
  await page.evaluate(id=>localStorage.setItem("chaathans.draft."+id,"unsent"),a.id);
  await page.goto(host+"/#/archive");
  await page.reload();
  const remove = page.getByRole("button",{name:"Delete Retired draft · One-off chats"});
  await remove.focus(); await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog",{name:"Delete archived chat?"});
  await expect(dialog.getByRole("button",{name:"Keep chat"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(remove).toBeFocused();
  expect((await page.request.get(host+"/api/chats/"+a.id)).ok()).toBeTruthy();
  await page.keyboard.press("Enter");
  await dialog.getByRole("button",{name:"Delete permanently"}).focus(); await page.keyboard.press("Enter");
  await expect(page.getByRole("heading",{name:"No archived chats"})).toBeVisible();
  await expect(page.getByRole("heading",{name:"Archived chats",exact:true})).toBeFocused();
  expect((await page.request.get(host+"/api/chats/"+a.id)).status()).toBe(404);
  expect((await page.request.get(host+"/api/chats/"+b.id)).status()).toBe(200);
  expect(await page.evaluate(id=>localStorage.getItem("chaathans.draft."+id),a.id)).toBeNull();
});

test("remove a Git project, resolve a blocking reminder and reopen the same folder with its history", async ({page,workspace})=>{
  await page.goto(workspace.url);
  const folder=join(workspace.dir,"Juniper SDK"); await mkdir(folder);
  execFileSync("git",["init","--quiet",folder]);
  const file=join(folder,"schema.json"); await writeFile(file,'{"type":"object"}\n');
  const head=await readFile(join(folder,".git","HEAD"));
  const base=new URL(page.url()).origin;
  async function create(resource:string, data:Record<string,unknown>) {
    const result=await page.request.post(base+"/api/"+resource,{data});
    expect(result.ok()).toBeTruthy(); return result.json();
  }
  const project=await create("projects",{path:folder});
  const chat=await create("chats",{project_id:project.id,title:"Original project chat"});
  await create("watches",{project_id:project.id,path:"schema.json"});
  const calendar="projects/"+project.id+"/calendar";
  const event={file_name:"fixture.ics",content:"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:removal-fixture\r\nSUMMARY:Project handoff\r\nDTSTART:20991220T120000Z\r\nEND:VEVENT\r\nEND:VCALENDAR"};
  const preview=await create(calendar+"/preview",event);
  await create(calendar+"/reminders",{...event,selected:[preview.events[0].key],minutes_before:5});
  await page.reload();
  await page.getByRole("button",{name:"Juniper SDK",exact:true}).click();
  await page.getByRole("button",{name:"Remove project…",exact:true}).click();
  const dialog=page.getByRole("dialog",{name:"Remove Juniper SDK?"});
  await expect(dialog.getByRole("button",{name:"Keep project"})).toBeFocused();
  await dialog.getByRole("button",{name:"Remove project",exact:true}).click();
  await expect(dialog.getByRole("alert")).toContainText("Project handoff");
  await dialog.getByRole("button",{name:"Keep project"}).click();
  const nav=page.getByRole("navigation",{name:"Project navigation"});
  await nav.getByRole("link",{name:"Watches"}).click();
  await page.getByRole("button",{name:"Cancel reminder"}).click();
  await expect(page.getByRole("button",{name:"Cancel reminder"})).toHaveCount(0);
  await nav.getByRole("link",{name:"Overview"}).click();
  await page.getByRole("button",{name:"Remove project…",exact:true}).click();
  await dialog.getByRole("button",{name:"Remove project",exact:true}).click();
  await expect(page.getByRole("heading",{name:"What would you like to work on?"})).toBeVisible();
  await expect(page.getByRole("button",{name:"Juniper SDK",exact:true})).toHaveCount(0);
  expect(await readFile(file,"utf8")).toBe('{"type":"object"}\n');
  expect(await readFile(join(folder,".git","HEAD"))).toEqual(head);
  await page.getByRole("button",{name:"Open project",exact:true}).click();
  const add=page.getByRole("dialog");
  await add.getByRole("option", {name:/Local folder/}).click();
  await add.getByLabel("Project folder",{exact:true}).fill(folder);
  await add.getByRole("button",{name:"Open project",exact:true}).click();
  await expect(page.getByRole("heading",{name:"Juniper SDK",exact:true})).toBeVisible();
  const restored=await (await page.request.get(base+"/api/state")).json();
  expect(restored.projects.map((p:{id:string})=>p.id)).toEqual([project.id]);
  expect(restored.chats.find((c:{id:string})=>c.id===chat.id).archived).toBe(false);
  expect(restored.watches[0].enabled).toBe(false);
});

test("recurring watch and digest links focus the exact run and return to their source", async ({ page, workspace }) => {
  await page.goto(workspace.url);
  const base = new URL(page.url()).origin;
  const endpoint = (path:string) => base + "/api/" + path;
  const folder = join(workspace.dir, "Delivery examples");
  await mkdir(folder);
  const project = await (await page.request.post(endpoint("projects"), {data:{path:folder}})).json();
  await page.request.patch(endpoint("projects/"+project.id),{data:{provider:"fixture-unavailable"}});
  const watch = await (await page.request.post(endpoint("watches"),{data:{
    kind:"schedule",project_id:project.id,prompt:"Review the example payload for missing required fields",cron:"0 9 * * 1",timezone:"UTC"
  }})).json();
  await page.request.patch(endpoint("preferences"),{data:{availability:"sleeping", morning_digest_enabled:true}});
  const check = async () => {
    const response = await page.request.post(endpoint("watches/"+watch.id+"/check"), {data:{}});
    expect(response.ok()).toBeTruthy();
    const result = await response.json();
    await expect.poll(async ()=>(await (await page.request.get(endpoint("runs/"+result.agent_run.id))).json()).status)
      .not.toMatch(/^(queued|running|waiting)$/);
    return result;
  };
  await page.goto(base+"/#/watches?project="+project.id); await page.reload();
  const openChat = page.getByRole("heading",{name:watch.name,exact:true}).getByRole("button");
  await openChat.press("Enter");
  await expect(page).toHaveURL(/#\/chat\?id=/);
  const opened = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id");
  const empty = await (await page.request.get(endpoint("chats/"+opened))).json();
  expect(empty.project_id).toBe(project.id);
  expect(empty.messages).toHaveLength(0);
  expect(empty.runs).toHaveLength(0);
  await page.goBack();
  await expect(openChat).toBeFocused();
  const first = await check();
  expect(first.chat_id).toBe(opened);
  const second = await check();
  expect(second.chat_id).toBe(first.chat_id);
  expect(second.run.id).not.toBe(first.run.id);
  await page.request.patch(endpoint("preferences"),{data:{availability:"available"}});
  for(let i=0;i<9;i++) {
    await page.request.post(endpoint("chats/"+first.chat_id+"/messages"),{data:{content:"Use light mode"}});
  }

  await page.goto(base+"/#/watches?project="+project.id); await page.reload();
  const result = page.getByRole("button",{name:"Open result",exact:true});
  await result.focus(); await page.keyboard.press("Enter");
  const scheduleRun = (title: string) => page.locator(".run-toggle").filter({has:page.getByTitle(title,{exact:true})});
  const latest = scheduleRun(second.run.title).filter({hasText:"Schedule triggered"});
  await expect.poll(() => new URLSearchParams(page.url().split("?")[1]).get("run")).toBe(second.run.id);
  await expect(latest).toBeFocused();
  await expect(latest).toHaveAttribute("aria-expanded","true");
  await expect(latest).toBeInViewport();
  await page.goBack();
  await expect(result).toBeFocused();

  await page.goto(base+"/#/digest"); await page.reload();
  const assessment = page.locator(".digest-group button").filter({hasText:first.agent_run.title});
  await assessment.focus(); await page.keyboard.press("Enter");
  const earlier = scheduleRun(first.agent_run.title).filter({hasText:"Blocked"});
  await expect.poll(() => new URLSearchParams(page.url().split("?")[1]).get("run")).toBe(first.agent_run.id);
  await expect(earlier).toBeFocused();
  await expect(earlier).toHaveAttribute("aria-expanded","true");
  await expect(earlier).toBeInViewport();
  await page.setViewportSize({width:320,height:760});
  const titleBounds = await earlier.locator(".run-name").boundingBox();
  const labelBounds = await earlier.locator(".run-metadata").boundingBox();
  expect(titleBounds!.width).toBeGreaterThan(180);
  expect(labelBounds!.y).toBeGreaterThanOrEqual(titleBounds!.y + titleBounds!.height - 1);
  await page.reload();
  await expect(earlier).toBeFocused();
  await page.goBack();
  await expect(assessment).toBeFocused();
});

test("file links and image previews stay in the chat checkout", async ({page, workspace}) => {
  const folder = join(workspace.dir, "Chat source");
  await mkdir(folder);
  const git = (...args:string[]) => execFileSync("git", ["-C", folder, ...args]);
  git("init", "-q");
  git("-c","user.name=Fixture","-c","user.email=fixture@example.test","-c","commit.gpgsign=false",
      "commit","--allow-empty","-m","Initial");
  await page.goto(workspace.url);
  const project = await (await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}})).json();
  const chat = await (await page.request.post(new URL("/api/chats",page.url()).href,{data:{project_id:project.id}})).json();
  const checkout = chat.worktree.path;
  await writeFile(join(checkout,"rows.txt"),Array.from({length:1001},(_,i)=>"chat line "+(i+1)).join("\n"));
  await writeFile(join(checkout,"README.md"),"[See figure](figure.png)");
  await writeFile(join(checkout,"notes.txt"),"Checkout notes");
  const png = await page.evaluate(() => document.createElement("canvas").toDataURL().split(",")[1]);
  await writeFile(join(checkout,"figure.png"),Buffer.from(png,"base64"));
  await writeFile(join(checkout,"linked.png"),Buffer.from(png,"base64"));
  await writeFile(join(folder,"figure.png"),"different project contents");
  const api = new URL("/api/",page.url()).href;
  const message = await page.request.post(api+"chats/"+chat.id+"/messages", {
    data:{content:"![Chat image](figure.png) [Open figure](linked.png)",provider:"test"}
  });
  expect(message.ok()).toBeTruthy();
  await page.goto(workspace.url+"#/chat?id="+chat.id);
  await page.reload();
  const preview = page.getByRole("button",{name:"Preview Chat image"}).locator("img");
  await expect(preview).toHaveAttribute("src",new RegExp("chat_id="+chat.id));
  const linked = page.waitForResponse(r=>new URL(r.url()).pathname.endsWith("/screenshot") && r.url().includes("linked.png"));
  await page.getByRole("button",{name:"Open figure",exact:true}).click();
  const opened = await linked;
  expect(new URL(opened.url()).searchParams.get("chat_id")).toBe(chat.id);
  expect(opened.ok()).toBeTruthy();
  await page.request.patch(api+"projects/"+project.id,{data:{chat_worktrees:false}});
  const shared = await (await page.request.post(api+"chats",{data:{project_id:project.id}})).json();
  await writeFile(join(folder,"shared.png"),Buffer.from(png,"base64"));
  await page.request.post(api+"chats/"+shared.id+"/messages",{data:{content:"![Shared image](shared.png)",provider:"test"}});
  await page.goto(workspace.url+"#/chat?id="+shared.id);
  await page.reload();
  const sharedPreview = page.getByRole("button",{name:"Preview Shared image"}).locator("img");
  await expect(sharedPreview).toHaveAttribute("src",/shared\.png/);
  expect(await sharedPreview.getAttribute("src")).not.toContain("chat_id=");
  const files = workspace.url+"#/files?project="+project.id+"&chat="+chat.id;
  await page.goto(files+"&path=rows.txt&line=2");
  const source = page.getByLabel("File contents");
  await expect(source.locator("mark")).toHaveText("chat line 2");
  await page.getByRole("link",{name:"Next lines"}).click();
  await expect(source.locator("mark")).toHaveText("chat line 1001");
  await page.getByRole("link",{name:"Previous lines"}).click();
  await source.getByRole("link",{name:"Link to line 3",exact:true}).click();
  await expect(source.locator("mark")).toHaveText("chat line 3");
  const changes = () => page.waitForResponse(r=>new URL(r.url()).pathname.endsWith("/changes"));
  const fromHeader = changes();
  await page.getByRole("button",{name:"Open project diff",exact:true}).click();
  expect(new URL((await fromHeader).url()).searchParams.get("chat_id")).toBe(chat.id);
  const inspector = page.getByRole("region",{name:"Project changes"});
  await inspector.getByRole("region",{name:"Untracked",exact:true}).getByRole("button",{name:/notes\.txt/}).click();
  await inspector.getByRole("button",{name:"Discuss change"}).click();
  await expect(page).toHaveURL(url => url.hash === "#/chat?id="+chat.id);
  const composer = page.getByLabel("Message",{exact:true});
  await expect(composer).toHaveValue(/^Review notes\.txt \(untracked\)[\s\S]+Checkout notes/);
  const fromRoute = changes();
  await page.goto(workspace.url+"#/changes?project="+project.id+"&chat="+chat.id);
  expect(new URL((await fromRoute).url()).searchParams.get("chat_id")).toBe(chat.id);
  await page.goto(files+"&path=README.md");
  const image = page.waitForResponse(response => new URL(response.url()).pathname.endsWith("/screenshot"));
  await page.getByRole("button",{name:"See figure"}).click();
  const response = await image;
  expect(new URL(response.url()).searchParams.get("chat_id")).toBe(chat.id);
  expect(response.ok()).toBeTruthy();

  await page.reload();
  const nav = page.getByRole("navigation",{name:"Project navigation"});
  const tabs = (name:string) => nav.getByRole("link",{name, exact:true});
  for (const label of ["Overview","Watches","Activity"]) {
    await expect(tabs(label)).not.toHaveAttribute("href",/chat=/);
  }
  const checkoutChanges = "#/changes?project="+project.id+"&chat="+chat.id;
  const checkoutFiles = "#/files?project="+project.id+"&chat="+chat.id;
  await expect(tabs("Changes")).toHaveAttribute("href",checkoutChanges);
  await tabs("Changes").click();
  await expect(page).toHaveURL(url => url.hash === checkoutChanges);
  await expect(tabs("Files")).toHaveAttribute("href",checkoutFiles);
  await tabs("Files").click();
  await expect(page).toHaveURL(url => url.hash === checkoutFiles);
  await tabs("Changes").click();
  const main = page.getByRole("main");
  await main.getByRole("region",{name:"Untracked",exact:true}).getByRole("button",{name:/README.md/}).click();
  await main.getByRole("button",{name:"Discuss change"}).click();
  await expect(page).toHaveURL(url => url.hash === "#/chat?id="+chat.id);
  await expect(composer).toHaveValue(/^Review notes\.txt [\s\S]+Checkout notes[\s\S]+Review README\.md \(untracked\)[\s\S]+See figure/);

  expect((await page.request.patch(api+"chats/"+chat.id,{data:{archived:true}})).ok()).toBeTruthy();
  await page.goto(workspace.url+checkoutChanges);
  await page.reload();
  await main.getByRole("region",{name:"Untracked",exact:true}).getByRole("button",{name:/README\.md/}).click();
  await main.getByRole("button",{name:"Discuss change"}).click();
  await expect(page.getByText("Restore this chat before adding a draft.",{exact:true})).toBeVisible();
  await expect(page).toHaveURL(url => url.hash === checkoutChanges);
});

test("large source previews keep line links bounded and open the cited page", async ({page,workspace}) => {
  const folder = join(workspace.dir,"Long source");
  await mkdir(folder);
  await writeFile(join(folder,"rows.txt"),Array.from({length:20001},(_,i)=>"row "+(i+1)).join("\n"));
  await page.goto(workspace.url);
  const response = await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}});
  expect(response.ok()).toBeTruthy();
  const project = await response.json();
  await page.goto(workspace.url+"#/files?project="+project.id+"&path=rows.txt&line=19345");
  const source = page.getByLabel("File contents");
  await expect(source.locator("mark")).toHaveText("row 19345");
  expect(await source.locator("a").count()).toBeLessThanOrEqual(1000);
  await page.getByRole("link",{name:"Next lines"}).click();
  await expect(source.locator("mark")).toHaveText("row 20001");
  await expect(page.getByRole("link",{name:"Next lines"})).toHaveCount(0);
  await page.getByRole("link",{name:"Previous lines"}).click();
  await expect(source.locator("mark")).toHaveText("row 19001");
  await expect(source.locator("a").last()).toHaveAttribute("href",/line=20000$/);
  await source.focus();
  await page.keyboard.press("Tab");
  await expect(source.locator("a").first()).toBeFocused();
  await page.keyboard.press("End");
  await expect(source.locator("a").last()).toBeFocused();
  await page.keyboard.press("ArrowUp");
  await expect(source.getByRole("link",{name:"Link to line 19999",exact:true})).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(source.locator("mark")).toHaveText("row 19999");
  await expect(source.locator("a[tabindex='0']")).toHaveCount(1);
});

test("project navigation keeps five full pages aligned and docks diffs on demand", async ({page,workspace},info) => {
  const folder = join(workspace.dir,"Juniper SDK");
  await mkdir(folder);
  execFileSync("git",["init","-q",folder]);
  await writeFile(join(folder,"README.md"),"# Juniper SDK\n\nTest the transport before publishing.\n");
  await page.goto(workspace.url);
  const response = await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}});
  const project = await response.json();
  expect(response.ok()).toBeTruthy();
  await page.goto(workspace.url + "#/project?project=" + project.id);
  const main = page.getByRole("main");
  const nav = main.getByRole("navigation",{name:"Project navigation"});
  for (const width of [1360,390]) {
    await page.setViewportSize({width,height:844});
    const positions = [];
    for (const label of ["Overview","Files","Changes","Watches","Activity"]) {
      await nav.getByRole("link",{name:label,exact:true}).click();
      const heading = main.getByRole("heading",{level:1,name:label === "Overview" ? "Juniper SDK" : label,exact:true});
      await expect(heading).toBeVisible();
      if (label === "Files") {
        await main.getByRole("button",{name:/README.md/}).click();
        const source = main.getByLabel("File contents");
        await expect(source).toContainText("Test the transport");
        await main.getByRole("button",{name:"Source",exact:true}).click();
        await source.getByRole("link",{name:"Link to line 3",exact:true}).click();
        await expect(page).toHaveURL(/line=3/);
        await expect(source.locator("mark")).toHaveText("Test the transport before publishing.");
        await expect(source).toHaveText("# Juniper SDK\n\nTest the transport before publishing.\n");
      } else if (label === "Changes") {
        await main.getByRole("button",{name:/README.md/}).click();
        await expect(main.getByLabel("Unified diff")).toContainText("+# Juniper SDK");
      }
      await expect(page.getByLabel("Close inspector")).toHaveCount(0);
      positions.push(await heading.evaluate(el => el.getBoundingClientRect().top));
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({path:info.outputPath(width+"-"+label+".png")});
    }
    expect(Math.max(...positions) - Math.min(...positions)).toBeLessThanOrEqual(1);
    await nav.getByRole("link",{name:"Changes"}).click();
    await main.getByRole("button",{name:"Open project diff"}).click();
    const inspector = page.getByRole(width > 879 ? "complementary" : "dialog",{name:"Inspector"});
    await expect(inspector.getByRole("region",{name:"Project changes"})).toBeVisible();
    await expect(page.locator("main .project-surface")).toHaveCount(0);
    if (width < 880) await inspector.getByRole("button",{name:"Close inspector"}).click();
    await nav.getByRole("link",{name:"Changes"}).click();
    await expect(main.getByRole("region",{name:"Project changes"})).toBeVisible();
    await expect(inspector).toHaveCount(0);
  }
});

test.describe("one-off chat navigation", () => {
  test.use({fixtureAgent:true});

  test("one shared tab returns to the draft and then the latest one-off chat", async ({page,workspace},info) => {
    await page.goto(workspace.url);
    const api=new URL("/api/",page.url()).href;
    const folder=join(workspace.dir,"Juniper SDK");
    await mkdir(folder);
    expect((await page.request.post(api+"projects",{data:{path:folder}})).ok()).toBeTruthy();
    const earlier=await (await page.request.post(api+"chats",{data:{title:"Earlier research",provider:"test"}})).json();
    await page.reload();
    const side=page.getByLabel("Workspace navigation");
    const bar=page.getByRole("tablist",{name:"Open tabs"});
    const generic=bar.getByRole("tab",{name:"One-off chats",exact:true});
    const project=bar.getByRole("tab",{name:"Juniper SDK",exact:true});
    const input=page.getByRole("textbox",{name:"Message",exact:true});
    await side.getByRole("button",{name:"Juniper SDK",exact:true}).click();
    await expect(project).toHaveAttribute("aria-selected","true");
    await side.getByTitle("New chat",{exact:true}).click();
    await expect(generic).toHaveAttribute("aria-selected","true");
    await expect(project).toHaveAttribute("aria-selected","false");
    const prompt="Compare two release plans";
    await input.fill(prompt);
    await project.click();
    await generic.click();
    await expect(input).toHaveValue(prompt);
    await page.getByRole("button",{name:"Send message",exact:true}).click();
    await expect(page.getByRole("region",{name:"Chat transcript"}).getByText("hello world",{exact:true})).toBeVisible();
    await expect(generic).toHaveAttribute("aria-selected","true");
    await expect(bar.getByRole("tab")).toHaveCount(2);
    const sentURL=page.url();
    await project.click();
    await generic.click();
    await expect(page).toHaveURL(sentURL);

    await side.getByRole("button",{name:"Earlier research",exact:true}).click();
    await expect(page).toHaveURL(new RegExp("id="+earlier.id));
    await expect(generic).toHaveAttribute("aria-selected","true");
    await project.click();
    await page.reload();
    await page.setViewportSize({width:390,height:780});
    await project.press("ArrowRight");
    await expect(generic).toBeFocused();
    await expect(generic).toBeInViewport();
    await expect(page).toHaveURL(new RegExp("id="+earlier.id));
    await expect(bar.getByRole("tab")).toHaveCount(2);
    await page.screenshot({path:info.outputPath("one-off-and-project-tabs-mobile.png")});
    await generic.press("Shift+F10");
    const menu=page.getByRole("menu",{name:"Actions for One-off chats"});
    await menu.getByRole("menuitem",{name:"Close tab",exact:true}).click();
    await expect(project).toBeFocused();
    await expect(project).toHaveAttribute("aria-selected","true");
    await expect(generic).toHaveCount(0);
    await project.press("Delete");
    await expect(bar).toHaveCount(0);
    await expect(input).toBeFocused();
  });

  test("pinned one-offs keep a titled tab and the tab visibility preference applies to both", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const api=new URL("/api/",page.url()).href;
    const pinned=await (await page.request.post(api+"chats",{data:{title:"Field notes",provider:"test"}})).json();
    expect((await page.request.patch(api+"chats/"+pinned.id,{data:{top_pinned:true}})).ok()).toBeTruthy();
    const plain=await (await page.request.post(api+"chats",{data:{title:"Lunch notes",provider:"test"}})).json();
    await page.goto(new URL("#/chat?id="+plain.id,workspace.url).href);
    await page.reload();
    const bar=page.getByRole("tablist",{name:"Open tabs"});
    const generic=bar.getByRole("tab",{name:"One-off chats",exact:true});
    const named=bar.getByRole("tab",{name:"Field notes",exact:true});
    await expect(generic).toHaveAttribute("aria-selected","true");
    await named.click();
    await expect(named).toHaveAttribute("aria-selected","true");
    await expect(page).toHaveURL(new RegExp("id="+pinned.id));
    await generic.click();
    await expect(page).toHaveURL(new RegExp("id="+plain.id));
    await page.getByLabel("Workspace navigation").getByRole("button",{name:"Settings",exact:true}).click();
    await page.getByRole("switch",{name:"Show top tabs"}).uncheck();
    await expect(bar).toHaveCount(0);
    await page.goto(new URL("#/chat?id="+plain.id,workspace.url).href);
    await page.reload();
    await expect(page.locator(".workbar .title")).toHaveText("Lunch notes");
    await expect(bar).toHaveCount(0);
  });
});

test("open project tabs retain each view and close without removing projects", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  for (const name of ["Juniper SDK","Field Notes"]) {
    const folder=join(workspace.dir,name);
    await mkdir(folder);
    const res=await page.request.post(new URL("/api/projects",page.url()).href,{data:{path:folder}});
    expect(res.ok()).toBeTruthy();
  }
  await page.reload();
  const side=page.getByLabel("Workspace navigation");
  await side.getByRole("button",{name:"Juniper SDK",exact:true}).click();
  await page.getByRole("navigation",{name:"Project navigation"}).getByRole("link",{name:"Files"}).click();
  await side.getByRole("button",{name:"Field Notes",exact:true}).click();
  const bar=page.getByRole("tablist",{name:"Open tabs"});
  const first=bar.getByRole("tab",{name:"Juniper SDK",exact:true});
  const second=bar.getByRole("tab",{name:"Field Notes",exact:true});
  await expect(second).toHaveAttribute("aria-selected","true");
  const tabsTop=(await bar.boundingBox())!.y;
  await side.getByRole("button",{name:"Settings",exact:true}).click();
  const showTabs=page.getByRole("switch",{name:"Show top tabs"});
  await expect(showTabs).toBeChecked();
  expect((await bar.boundingBox())!.y).toBe(tabsTop);
  await showTabs.uncheck();
  await expect(bar).toHaveCount(0);
  await page.reload();
  await expect(showTabs).not.toBeChecked();
  await expect(bar).toHaveCount(0);
  await showTabs.check();
  await expect(first).toBeVisible();
  await second.click();
  await second.press("Home");
  await expect(first).toBeFocused();
  await expect(page.getByRole("navigation",{name:"Project navigation"}).getByRole("link",{name:"Files"})).toHaveAttribute("aria-current","page");
  await page.reload();
  await expect(bar.getByRole("tab")).toHaveCount(2);
  await first.press("End");
  await expect(second).toBeFocused();
  const name=page.getByRole("textbox",{name:"Name",exact:true});
  await name.fill("Field journal");
  await name.press("Enter");
  await expect(bar.getByRole("tab",{name:"Field journal"})).toHaveAttribute("aria-selected","true");
  await page.screenshot({path:info.outputPath("open-projects-desktop.png")});
  await page.setViewportSize({width:390,height:780});
  await page.getByRole("button",{name:"Close tab for Field journal"}).click();
  await expect(first).toBeFocused();
  await expect(bar.getByRole("tab")).toHaveCount(1);
  await expect(page.getByRole("navigation",{name:"Project navigation"}).getByRole("link",{name:"Files"})).toHaveAttribute("aria-current","page");
  await first.press("Delete");
  await expect(bar).toHaveCount(0);
  await expect(page.getByLabel("Message",{exact:true})).toBeFocused();
  await page.getByRole("button",{name:"Show navigation"}).click();
  await expect(side.getByRole("button",{name:"Field journal",exact:true})).toBeVisible();
  await side.getByRole("button",{name:"Field journal",exact:true}).click();
  await expect(bar.getByRole("tab",{name:"Field journal"})).toHaveAttribute("aria-selected","true");
  await page.screenshot({path:info.outputPath("open-projects-phone.png")});
});

test("project sources filter by keyboard and require an explicit clone destination",async ({page,workspace},info)=>{
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Add project",exact:true}).click();
  const dialog=page.getByRole("dialog",{name:"Add project"});
  const search=dialog.getByRole("combobox",{name:"Search project sources"});
  await expect(search).toBeFocused();
  await page.screenshot({path:info.outputPath("project-sources.png")});
  await search.fill("nothing like this");
  await expect(dialog.getByRole("status")).toHaveText("No matching sources.");
  await search.fill("Git URL");
  await search.press("Enter");
  const url=dialog.getByRole("textbox",{name:"Repository URL"});
  await expect(url).toBeFocused();
  await url.fill("https://example.invalid/team/repo");
  await expect(dialog.getByRole("button",{name:"Clone project"})).toBeDisabled();
  await dialog.getByRole("button",{name:"Project sources"}).click();
  await expect(search).toBeFocused();
  await search.press("Escape");
  await expect(page.getByRole("button",{name:"Add project",exact:true})).toBeFocused();
});

test("new automatic result is visible in its project until read and the next result marks it again", async ({page,workspace}) => {
  await page.goto(workspace.url);
  const endpoint = (path: string) => new URL("/api/" + path, page.url()).href;
  const folder = join(workspace.dir,"Unread fixture");
  await mkdir(folder);
  const project = await (await page.request.post(endpoint("projects"), {data:{path:folder}})).json();
  const createChat = async (title: string) => (await (await page.request.post(endpoint("chats"), {data:{title, project_id:project.id}})).json()).id;
  const source = await createChat("Scheduled findings");
  const other = await createChat("Conversation I am reading");
  await page.goto(new URL("#/chat?id=" + other, page.url()).href);
  // Seed only the completion receipt. The schedule dispatch/finish path is exercised by
  // test_automatic_text_results_have_durable_exact_read_receipts. All reads and acks use the owner API.
  async function result(id: string) {
    execFileSync(python, ["-c", [
      "import sqlite3, sys",
      "with sqlite3.connect(sys.argv[1]) as db:",
      "    db.execute(\"UPDATE objects SET data=json_set(data,'$.latest_result_id',?) WHERE kind='chat' AND id=?\",sys.argv[2:])",
    ].join("\n"), join(workspace.dir,"state","workspace.sqlite3"),id,source]);
    // Signal the host's ETag cache that the fixture's external write has landed.
    expect((await page.request.patch(endpoint("chats/"+source),{data:{title:"Scheduled findings"}})).ok()).toBeTruthy();
  }
  const sidebar = page.getByRole("complementary", {name:"Workspace navigation"});
  const row = sidebar.getByRole("button",{name:"Scheduled findings",exact:true});
  await result("assessment-one");
  await expect(row).toHaveAccessibleDescription("New result",{timeout:10000});
  const fold = sidebar.getByRole("button",{name:"Toggle Unread fixture"});
  await fold.click();
  await expect(sidebar.getByRole("img",{name:"New result in this project"})).toBeVisible();
  await sidebar.getByRole("button",{name:"Unread fixture",exact:true}).click({button:"right"});
  await expect(page.getByRole("menu",{name:"Actions for Unread fixture"})).toBeVisible();
  await page.keyboard.press("Escape");
  await sidebar.getByRole("button",{name:"New chat in Unread fixture"}).click({trial:true});
  await fold.click();
  await sidebar.getByRole("button",{name:"Unread fixture",exact:true}).click();
  await expect(page.getByRole("button",{name:/Scheduled findings/}).filter({hasText:"New result"})).toBeVisible();
  const seen = page.waitForResponse(r => r.url().endsWith("/results/assessment-one/seen") && r.request().method()==="POST");
  await row.click();
  expect((await (await seen).json()).changed).toBe(true);
  await expect(row).toHaveAccessibleDescription("Idle");
  await sidebar.getByRole("button",{name:"Conversation I am reading",exact:true}).click();
  await page.reload();
  await expect(row).toHaveAccessibleDescription("Idle");
  await result("assessment-two");
  await expect(row).toHaveAccessibleDescription("New result",{timeout:10000});
  await page.reload();
  await expect(row).toHaveAccessibleDescription("New result");
  const seenAgain = page.waitForResponse(r=>r.url().endsWith("/results/assessment-two/seen"));
  await row.click();
  expect((await (await seenAgain).json()).changed).toBe(true);
  await expect(row).toHaveAccessibleDescription("Idle");
});

test("opening several existing project folders keeps valid imports and retries only the missing folder", async ({page,workspace})=>{
  const first=join(workspace.dir,"alpha");
  const second=join(workspace.dir,"beta");
  await mkdir(first);
  await page.goto(workspace.url);
  await page.getByRole("button",{name:"Add project",exact:true}).click();
  const dialog=page.getByRole("dialog",{name:"Add project"});
  await dialog.getByRole("option",{name:/Local folder/}).click();
  await dialog.getByRole("button",{name:"Open several folders…"}).click();
  const paths=dialog.getByRole("textbox",{name:"Project folders"});
  await paths.fill([first,second,first].join("\n"));
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/projects/open-folders",async route => {
    await pending;
    await route.continue();
  },{times:1});
  try {
    await dialog.getByRole("button",{name:"Open folders"}).click();
    await expect(dialog.getByRole("button",{name:"Opening…"})).toBeDisabled();
    await expect(dialog.getByRole("button",{name:"Close",exact:true})).toBeDisabled();
    await expect(dialog.getByRole("button",{name:"Cancel",exact:true})).toBeDisabled();
    await page.keyboard.press("Escape");
    await page.mouse.click(1,1);
    await expect(dialog).toBeVisible();
  } finally { release(); }
  await expect(dialog.getByRole("alert")).toContainText("1 project opened.");
  await expect(paths).toHaveValue(second);
  await mkdir(second);
  await dialog.getByRole("button",{name:"Open folders"}).click();
  await expect(dialog).toHaveCount(0);
  const sidebar=page.getByRole("complementary",{name:"Workspace navigation"});
  await expect(sidebar.getByRole("button",{name:"alpha",exact:true})).toHaveCount(1);
  await expect(sidebar.getByRole("button",{name:"beta",exact:true})).toHaveCount(1);
});

test("title bar distinguishes a menu click, double-click, drag and embedded controls", async({page,workspace})=>{
  await page.addInitScript(()=>{
    let toggles=0;
    Object.assign(window,{headerToggles:()=>toggles,chaathansDesktop:{
      platform:"darwin",toggleWindowMaximized:async()=>{toggles++;}
    }});
  });
  await page.goto(workspace.url);
  const title=page.locator(".workbar .title");
  const menu=page.getByRole("menu",{name:"Workspace header"});
  await title.click();
  await expect(menu.getByRole("menuitem")).toHaveCount(1);
  await menu.getByRole("menuitem",{name:"Chaathans settings"}).click();
  await expect(page).toHaveURL(/#\/settings/);
  await title.dblclick();
  await expect.poll(()=>page.evaluate(()=>(window as any).headerToggles())).toBe(1);
  await page.waitForTimeout(400);
  await expect(menu).toHaveCount(0);
  const box=await title.boundingBox();
  await page.mouse.move(box!.x+5,box!.y+5);
  await page.mouse.down();
  await page.mouse.move(box!.x+20,box!.y+5);
  await page.mouse.up();
  await page.waitForTimeout(400);
  await expect(menu).toHaveCount(0);
  const chat=await (await page.request.post(new URL("/api/chats",workspace.url).href,{data:{title:"Release notes"}})).json();
  await page.goto(new URL("#/chat?id="+chat.id,workspace.url).href);
  await expect(title).toHaveText("Release notes");
  await title.click();
  await expect(menu.getByRole("menuitem",{name:"Hide tab bar"})).toHaveCount(0);
  await menu.getByRole("menuitem",{name:"Chat settings"}).click();
  const dialog=page.getByRole("dialog",{name:"Chat settings"});
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"Chat settings",exact:true}).click();
  await expect(dialog).toBeVisible();
  await page.waitForTimeout(400);
  await expect(menu).toHaveCount(0);
});

test("top tabs keep pinned chats and projects through directional closes and a fresh session", async ({page,workspace},info)=>{
  await page.goto(workspace.url);
  const endpoint = (p:string) => new URL("/api/"+p,workspace.url).href;
  const projects = [];
  for(const name of ["Alpha","Bravo","Charlie","Delta"]) {
    const path=join(workspace.dir,name);
    await mkdir(path);
    const response=await page.request.post(endpoint("projects"),{data:{path}});
    expect(response.ok()).toBe(true);
    projects.push(await response.json());
  }
  const result=await page.request.post(endpoint("chats"),{data:{title:"Release checklist",project_id:projects[1].id}});
  const chat=await result.json();
  for(const path of ["projects/"+projects[1].id,"chats/"+chat.id]) {
    expect((await page.request.patch(endpoint(path),{data:{top_pinned:true}})).ok()).toBe(true);
  }
  await page.goto(new URL("#/project?project="+projects[2].id,workspace.url).href);
  await expect(page.getByRole("main").getByRole("heading",{name:"Charlie",exact:true})).toBeVisible();
  await page.evaluate(ids=>{
    sessionStorage.removeItem("chaathans.openTabs.v2");
    sessionStorage.setItem("chaathans.openProjects.v1", JSON.stringify(ids.map(id=>({id,route:{view:"project",project:id}}))));
  },projects.map(p=>p.id));
  await page.reload();
  const bar=page.getByRole("tablist",{name:"Open tabs"});
  const tab=(name:string)=>bar.getByRole("tab",{name,exact:true});
  const menu=page.getByRole("menu");
  await expect(bar.getByRole("tab")).toHaveCount(5);
  await expect(bar.getByRole("button",{name:/^Tab actions for /,includeHidden:true})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"Close tab for Charlie"})).toBeVisible();
  await tab("Charlie").click({button:"right"});
  await menu.getByRole("menuitem",{name:"Close tabs to the left"}).click();
  await expect(tab("Alpha")).toHaveCount(0);
  await expect(tab("Bravo")).toBeVisible();
  await expect(tab("Release checklist")).toBeVisible();
  await tab("Charlie").press("Shift+F10");
  await menu.getByRole("menuitem",{name:"Close tabs to the right"}).click();
  await expect(tab("Delta")).toHaveCount(0);
  await tab("Charlie").press("ContextMenu");
  await menu.getByRole("menuitem",{name:"Pin to top bar"}).click();
  await expect(page.getByRole("button",{name:"Close tab for Charlie"})).toHaveCount(0);
  let finishUnpin!:()=>void;
  const waitForUnpin=new Promise<void>(resolve=>{finishUnpin=resolve;});
  await page.route("**/api/projects/"+projects[1].id,async route=>{
    if(route.request().method()==="PATCH")await waitForUnpin;
    await route.continue();
  });
  await tab("Bravo").click({button:"right"});
  await menu.getByRole("menuitem",{name:"Unpin from top bar"}).click();
  await tab("Charlie").press("Shift+F10");
  finishUnpin();
  await expect(page.getByRole("button",{name:"Close tab for Bravo"})).toBeVisible();
  await expect(menu.getByRole("menuitem",{name:"Pin to sidebar"})).toBeFocused();
  await menu.getByRole("menuitem",{name:"Close other tabs"}).click();
  await expect(bar.getByRole("tab")).toHaveCount(2);
  await tab("Release checklist").click();
  await expect(tab("Release checklist")).toHaveAttribute("aria-selected","true");
  await expect(page).toHaveURL(new RegExp("id="+chat.id));
  await page.evaluate(()=>sessionStorage.clear());
  await page.reload();
  await expect(tab("Release checklist")).toHaveAttribute("aria-selected","true");
  await expect(tab("Charlie")).toBeVisible();
  const settings=page.getByRole("button",{name:"Chat settings",exact:true});
  await expect(settings).toBeVisible();
  await expect(settings).toHaveText("");
  await expect(page.getByText("Enter to send · Shift + Enter for a new line",{exact:true})).toHaveCount(0);
  await tab("Charlie").click({button:"right"});
  await menu.getByRole("menuitem",{name:"Hide tab bar"}).click();
  await expect(bar).toHaveCount(0);
  await page.reload();
  await expect(settings).toBeVisible();
  await expect(bar).toHaveCount(0);
  await page.locator(".workbar .title").click({button:"right"});
  await expect(menu.getByRole("menuitem",{name:"Show tab bar"})).toBeFocused();
  await menu.getByRole("menuitem",{name:"Show tab bar"}).press("Enter");
  await expect(tab("Release checklist")).toHaveAttribute("aria-selected","true");
  await settings.press("Shift+F10");
  await expect(menu.getByRole("menuitem",{name:"Hide tab bar"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(settings).toBeFocused();
  await page.setViewportSize({width:390,height:780});
  await tab("Charlie").click({button:"right"});
  await expect(menu.getByRole("menuitem",{name:"Close other tabs"})).toBeDisabled();
  await page.screenshot({path:info.outputPath("pinned-tabs-menu.png")});
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
});

test("a first-commit worktree keeps Unicode paths, real file previews and hunk drafts usable on a narrow screen", async ({page,workspace},info)=>{
  // Inspecting a real worktree starts several Git processes on each reopen.
  test.slow(process.platform === "win32", "Native Git process startup on Windows");
  const expectGit = expect.configure({timeout: 15_000});
  await page.goto(workspace.url);
  const host=new URL(page.url()).origin;
  const projectDir=join(workspace.dir,"Atlas");
  const nested=["modules","東京","averylongsegmentwithoutspacesforlayout01234567890123456789012345","docs"];
  const directory=join(projectDir,...nested);
  const leaf="第 2 章 [draft] #%.md", relative=[...nested,leaf].join("/");
  await mkdir(directory,{recursive:true});
  const git=(...args:string[])=>execFileSync("git",["-c","core.autocrlf=false","-c","core.hooksPath=/dev/null",
    ...args],{cwd:projectDir,stdio:"pipe"});
  git("init","--quiet");
  const project=await (await page.request.post(host+"/api/projects",{data:{path:projectDir}})).json();
  const chat=await (await page.request.post(host+"/api/chats",{data:{title:"Review the conversion",project_id:project.id}})).json();
  await page.goto(host+"/#/chat?id="+chat.id); await page.reload();
  await page.getByRole("button",{name:"Open project diff"}).press("Enter");
  const view=page.getByRole("region",{name:"Project changes"});
  await expect(view).toBeVisible();
  await expectGit(view.getByText("No changes to viewable project files.")).toBeVisible();
  const base=Array.from({length:48},(_,i)=>i===0 ? "# Measurements" : "Observation "+i);
  await writeFile(join(directory,leaf),base.join("\n")+"\n"); git("add","--",relative);
  base[3]="First draft update"; base[39]="Calibration Δ";
  await writeFile(join(directory,leaf),base.join("\n")+"\n");
  await writeFile(join(directory,"sample.bin"),Buffer.from([0,1,255]));
  await writeFile(join(directory,"empty.txt"),"");
  await writeFile(join(directory,"cafe\u0301.txt"),"One sample");
  await view.getByRole("button",{name:"Refresh changes"}).click();
  const filter=view.getByRole("textbox",{name:"Filter changed files"});
  for (const spelling of ["café","cafe\u0301"]) {
    await filter.fill(spelling);
    await expect(view.getByRole("status")).toHaveText("1 matching change");
  }
  await view.getByRole("button",{name:"Clear file filter"}).click();
  const staged=view.getByRole("region",{name:"Staged",exact:true}).getByRole("button",{name:/第 2 章/});
  const unstaged=view.getByRole("region",{name:"Unstaged",exact:true}).getByRole("button",{name:/第 2 章/});
  await staged.press("Enter"); await expectGit(view.getByLabel("Unified diff")).toContainText("+# Measurements");
  await staged.press("Space"); await expect(view.getByLabel("Unified diff")).toHaveCount(0);
  await unstaged.press("Enter"); await view.getByLabel("Diff hunk").selectOption("1");
  await expect(view.getByLabel("Unified diff")).toContainText("+Calibration Δ");
  await expect(view.getByLabel("Unified diff")).not.toContainText("First draft update");
  const draft=page.getByRole("textbox",{name:"Message",exact:true});
  await draft.fill("Double-check the units.");
  await view.getByRole("button",{name:"Discuss hunk"}).click();
  await expect(draft).toHaveValue(/Calibration Δ/);
  const pending=await draft.inputValue();
  expect(pending).toContain("Double-check the units."); expect(pending).toContain(relative);
  expect(pending).toContain("+Calibration Δ"); expect(pending).not.toContain("First draft update");
  await page.screenshot({path:info.outputPath("unicode-hunk-and-draft.png")});
  const tools=page.getByRole("group",{name:"Workspace tools"});
  await tools.getByRole("button",{name:"Files",exact:true}).press("Enter");
  const files=page.getByRole("region",{name:"Project files"});
  for(const segment of nested) await files.getByRole("button",{name:segment,exact:true}).press("Enter");
  await files.getByRole("button",{name:/第 2 章/}).press("Enter");
  await expect(files.getByRole("heading",{name:"Measurements",exact:true})).toBeVisible();
  await files.getByRole("button",{name:"Source",exact:true}).click();
  await expect(files.getByLabel("File contents")).toContainText("# Measurements");
  await page.setViewportSize({width:360,height:780});
  const panel=page.getByRole("dialog",{name:"Inspector"});
  const crumbs=panel.getByRole("navigation",{name:"Project folders"});
  expect(await crumbs.evaluate(el=>el.scrollWidth<=el.clientWidth+1)).toBe(true);
  const source=files.getByRole("button",{name:"Source",exact:true});
  expect(await source.evaluate(button=>{
    const range=document.createRange(); range.selectNodeContents(button);
    return range.getClientRects().length;
  })).toBe(1);
  await page.screenshot({path:info.outputPath("unicode-file-phone.png")});
  await page.keyboard.press("Escape"); await expect(panel).toHaveCount(0);
  await page.getByRole("button",{name:"Workspace inspector"}).press("Enter");
  await expect(panel.getByRole("heading",{name:"Files",exact:true})).toBeVisible();
  await expect(source).toHaveAttribute("aria-pressed","true");
  await expect(files.getByLabel("File contents")).toContainText("# Measurements");
  await files.getByRole("button",{name:/sample.bin/}).press("Enter");
  await expect(files.getByText("Binary file. A text preview is unavailable.")).toBeVisible();
  const empty=files.getByRole("button",{name:/empty.txt/});
  await empty.press("Enter"); await expect(files.getByText("Empty file.")).toBeVisible();
  await rm(join(directory,"empty.txt"));
  await files.getByRole("button",{name:"Refresh files"}).click();
  await expect(files.getByRole("alert")).toContainText("no longer exists");
  await expect(files.getByRole("alert")).not.toContainText(projectDir);
  await expect(empty).toHaveCount(0);
  await tools.getByRole("button",{name:"Diff",exact:true}).click();
  await expectGit(view.getByLabel("Diff hunk")).toHaveValue("1");
  await view.getByLabel("Diff hunk").selectOption("0");
  await view.getByRole("button",{name:"Discuss hunk"}).press("Enter");
  await expect(panel).toHaveCount(0); await expect(draft).toBeFocused();
  expect(await draft.inputValue()).toContain(pending);
  await expect(draft).toHaveValue(/First draft update/);
  await page.getByRole("button",{name:"Workspace inspector"}).press("Enter");
  await expect(panel.getByRole("heading",{name:"Diff",exact:true})).toBeVisible();
  await expectGit(view.getByLabel("Diff hunk")).toHaveValue("0");
  await expect(view.getByLabel("Unified diff")).toContainText("First draft update");
  base[3]="Revised units"; await writeFile(join(directory,leaf),base.join("\n")+"\n");
  await panel.getByRole("button",{name:"Refresh changes"}).press("Enter");
  await expectGit(view.getByLabel("Diff hunk")).toHaveValue("-1");
  await expect(view.getByLabel("Unified diff")).toContainText("+Revised units");
  await expect(view.getByRole("button",{name:/empty.txt/})).toHaveCount(0);
  await page.keyboard.press("Escape"); await expect(panel).toHaveCount(0);
  expect((await(await page.request.get(host+"/api/state")).json()).runs).toHaveLength(0);
});

test.describe("automated issue file review", () => {
  test.use({fixtureAgent:true, issueFilesFixture:true});
  async function issue(page: Page, url: string) {
    await page.goto(url);
    const state = async () => (await (await page.request.get(new URL("/api/state", page.url()).href)).json()).approvals;
    const files = (await state()).filter((a:{kind:string}) => a.kind === "file_edit");
    return {files, state, chat: new URL("#/chat?id=" + files[0].chat_id, page.url()).href};
  }

  test("one review shows every diff and applies the selected files without posting", async ({page,workspace}, info) => {
    const {files, state, chat} = await issue(page, workspace.url);
    await page.goto(chat + "&decision=approval:" + files[2].id);
    const review = page.getByRole("region", {name:"3 file changes in Widget SDK"});
    await expect(review).toBeFocused();
    const pending = page.getByRole("group", {name:"Pending approvals"});
    await expect(pending.getByRole("button", {name:"See changes"})).toHaveCount(1);
    await expect(pending.getByRole("button", {name:"Apply to project"})).toHaveCount(0);
    await expect(pending.getByRole("button", {name:"Approve and post to GitHub"})).toBeVisible();
    await review.getByRole("button", {name:"See changes"}).click();
    const panel = page.getByRole("complementary", {name:"Inspector"});
    const diffs = panel.getByLabel("Unified diff");
    await expect(diffs).toHaveCount(3);
    await expect(panel.getByText(/Executable permission/)).toHaveCount(0);
    await expect(diffs.nth(0)).toContainText("+fixed");
    await expect(diffs.nth(1)).toContainText("+test");
    await expect(diffs.nth(2)).toContainText("-obsolete");
    await page.screenshot({path: info.outputPath("issue-changes.png")});
    await panel.getByRole("button", {name:"Collapse all"}).click();
    await expect(diffs).toHaveCount(0);
    await panel.getByRole("button", {name:"Expand all"}).click();
    await panel.getByRole("checkbox", {name:"Select all files"}).uncheck();
    await expect(panel.getByRole("button", {name:"Apply 0 files"})).toBeDisabled();
    await panel.getByRole("checkbox", {name:"Select all files"}).check();
    await panel.getByRole("checkbox", {name:"Include old.py"}).uncheck();
    await panel.getByRole("button", {name:"Close inspector"}).click();
    await review.getByRole("button", {name:"See changes"}).click();
    await expect(panel.getByRole("checkbox", {name:"Include old.py"})).not.toBeChecked();
    const batch = page.waitForRequest(req => req.method() === "POST" && req.url().endsWith("/issue-files"));
    await panel.getByRole("button", {name:"Apply 2 files"}).click();
    expect((await batch).postDataJSON()).toEqual({decision:"approve",approval_ids:[files[0].id,files[1].id]});
    await expect(panel).toHaveCount(0);
    await expect(pending.getByRole("region", {name:"Delete old.py"})).toBeFocused();
    await page.reload();
    await expect(page.getByRole("region", {name:"2 file changes in Widget SDK"}).getByText("Applied")).toBeVisible();
    expect(await readFile(join(workspace.dir,"project","widget.py"),"utf8")).toBe("fixed\n");
    expect(await readFile(join(workspace.dir,"project","tests/test_widget.py"),"utf8")).toBe("test\n");
    expect(await readFile(join(workspace.dir,"project","old.py"),"utf8")).toBe("obsolete\n");
    expect((await state()).map((a:{status:string}) => a.status)).toEqual(["approved","approved","pending","pending"]);
  });

  test("the inbox opens any member link and declines all files in one mobile review", async ({page,workspace}, info) => {
    await page.setViewportSize({width:390, height:844});
    const {files, state} = await issue(page, workspace.url);
    await page.goto(new URL("#/approvals?id=approval-" + files[1].id, page.url()).href);
    const count = page.getByRole("status", {name:"Inbox scope and count"});
    await expect(count).toContainText("2 open requests");
    await expect(page.getByRole("main").getByRole("button",{name:/Approval · 3 file changes/})).toHaveAttribute("aria-expanded","true");
    await page.getByRole("button", {name:"See changes"}).click();
    const panel = page.getByRole("dialog", {name:"Inspector"});
    await expect(panel.getByLabel("Unified diff")).toHaveCount(3);
    const decline = panel.getByRole("button",{name:"Decline 3 files"});
    await expect(decline).toBeInViewport({ratio:1});
    await page.screenshot({path:info.outputPath("issue-mobile.png")});
    await decline.click();
    await expect(count).toContainText("1 open request");
    expect((await state()).map((a:{status:string}) => a.status)).toEqual(["rejected","rejected","rejected","pending"]);
    expect(await readFile(join(workspace.dir,"project","widget.py"),"utf8")).toBe("original\n");
  });

  test.describe("executable permissions", () => {
    test.use({issueFilesFixture:"permissions"});
    test("shows permission-only changes and the exact proposal before deciding", async ({page, workspace}) => {
      const {chat} = await issue(page, workspace.url);
      await page.goto(chat);
      await page.getByRole("button", {name:"See changes"}).click();
      const panel = page.getByRole("complementary", {name:"Inspector"});
      const edit = panel.getByRole("region", {name:"Edit widget.py"});
      await expect(edit.getByText("Executable permission enabled")).toBeVisible();
      await expect(panel.getByText("Executable permission disabled")).toHaveCount(0);
      const legacy = panel.getByRole("region", {name:"Create tests/test_widget.py"});
      await legacy.getByText("Exact proposal").click();
      await expect(legacy.locator("details pre")).toContainText('"executable": false');
      await expect(edit.getByText("Permission change only")).toBeVisible();
      await edit.getByText("Exact proposal").click();
      await expect(edit.locator("details pre")).toContainText('"executable": true');
      await expect(edit.locator("details pre")).toContainText("original");
      await panel.getByRole("button", {name:"Collapse all"}).click();
      await expect(edit.getByText("Executable permission enabled")).toBeVisible();
    });
  });

  test("a late issue decision leaves a newly opened reply inspector in place", async ({page, workspace}) => {
    const {chat} = await issue(page, workspace.url);
    await page.goto(chat);
    const pending = page.getByRole("group", {name:"Pending approvals"});
    await pending.getByRole("button", {name:"See changes"}).click();
    const panel = page.getByRole("complementary", {name:"Inspector"});
    let resume!: () => void;
    const paused = new Promise<void>(resolve => { resume = resolve; });
    await page.route("**/issue-files", async route => {
      await paused;
      await route.continue();
    });
    const started = page.waitForRequest("**/issue-files");
    await panel.getByRole("button", {name:"Decline 3 files"}).click();
    await started;
    try {
      await pending.getByRole("button", {name:"Review details"}).click();
      await expect(panel.getByText("I reproduced the problem with empty input.", {exact:true})).toBeVisible();
    } finally {
      resume();
    }
    await expect(pending.getByRole("button", {name:"See changes"})).toHaveCount(0);
    await expect(panel.getByText("I reproduced the problem with empty input.", {exact:true})).toBeVisible();
  });

  test("a changed destination stops the review without applying earlier files", async ({page,workspace}) => {
    const {chat} = await issue(page, workspace.url);
    await page.goto(chat);
    await page.getByRole("button",{name:"See changes"}).click();
    const panel = page.getByRole("complementary",{name:"Inspector"});
    await writeFile(join(workspace.dir,"project","old.py"), "owner edit\n");
    await panel.getByRole("button",{name:"Apply 3 files"}).click();
    await expect(panel.getByRole("alert")).toContainText("No new files were applied");
    await expect(panel.getByRole("button",{name:"Apply 2 files"})).toBeVisible();
    await expect(panel.getByLabel("Unified diff")).toHaveCount(2);
    expect(await readFile(join(workspace.dir,"project","widget.py"),"utf8")).toBe("original\n");
    expect(await readFile(join(workspace.dir,"project","old.py"),"utf8")).toBe("owner edit\n");
  });
});

test.describe("finished experiment file decisions", () => {
  test.use({fixtureAgent:true, fileTrialFixture:true});
  test("the inbox groups private files into one optional result and preserves the old file link", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const stateUrl = new URL("/api/state", page.url()).href;
    const state = await (await page.request.get(stateUrl)).json();
    const file = state.approvals.find((a:{kind:string;path?:string}) => a.kind === "file_edit" && a.path === "parse.py");
    await page.goto(new URL("#/approvals?id=approval-" + file.id, page.url()).href);
    const counts = page.getByRole("status", {name:"Inbox scope and count"});
    await expect(counts).toContainText("1 open request · 1 experiment ready to review");
    const sidebar = page.locator("aside.sidebar");
    await expect(sidebar.getByRole("button",{name:/^Experiment results\s*1$/})).toBeVisible();
    await expect(sidebar.getByRole("button",{name:/^Needs you\s*1$/})).toBeVisible();
    await expect(page.getByRole("button", {name:/Experiment result.*2 files to review/})).toHaveAttribute("aria-expanded","true");
    const details = page.locator(".attention-form");
    await expect(details.getByRole("region", {name:"Create parse.py",exact:true})).toBeVisible();
    await expect(details.getByRole("region",{name:"Create parse.py",exact:true}).getByText("Ready to apply",{exact:true})).toBeVisible();
    await details.getByRole("button", {name:"Decline 2 files"}).click();
    await expect(counts).toContainText("1 open request · All projects");
    expect((await (await page.request.get(stateUrl)).json()).approvals.find((a:{tool?:string}) => a.tool === "propose_rule").status).toBe("pending");
  });
  test("a feedback-targeted file remains an individual approval alongside a local experiment", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const stateUrl = new URL("/api/state", page.url()).href;
    const state = await (await page.request.get(stateUrl)).json();
    const file = state.approvals.find((a:{path?:string}) => a.path === "parse.py");
    execFileSync(python, ["-c", [
      "import sqlite3, sys",
      "with sqlite3.connect(sys.argv[1]) as db:",
      "    db.execute(\"UPDATE objects SET data=json_set(data,'$.feedback_target',json_object('branch','shared')) WHERE kind='approval' AND id=?\", (sys.argv[2],))",
    ].join("\n"), join(workspace.dir, "state", "workspace.sqlite3"), file.id]);
    await page.request.patch(new URL("/api/chats/" + file.chat_id, page.url()).href, {data:{title:"Evaluate scoped changes"}});
    await page.goto(new URL("#/approvals?id=approval-" + file.id, page.url()).href);
    await expect(page.getByRole("status", {name:"Inbox scope and count"})).toContainText("2 open requests · 1 experiment ready to review");
    await expect(page.getByRole("button", {name:/Approval · Create parse.py · Awaiting approval/})).toHaveAttribute("aria-expanded","true");
    await expect(page.getByRole("button", {name:/Experiment result.*1 file to review/})).toBeVisible();
    await page.goto(new URL("#/chat?id=" + file.chat_id, page.url()).href);
    await expect(page.getByRole("region", {name:"Create parse.py",exact:true}).getByText("Awaiting approval")).toBeVisible();
    await expect(page.getByRole("region", {name:"Create test_parse.py",exact:true}).getByText("Ready to apply")).toBeVisible();
    await expect(page.getByRole("group", {name:"Decide on the experiment files"})).toHaveCount(0);
  });
  for (const apply of [true, false]) {
    test(`a single decision ${apply ? "applies" : "declines"} both files without deciding the memory proposal`, async ({page,workspace}) => {
      await page.goto(workspace.url);
      const base = new URL("/api/", page.url());
      const readState = async () => (await page.request.get(new URL("state", base).href)).json();
      const before = await readState();
      await page.goto(new URL("#/chat?id=" + before.chats[0].id, page.url()).href);
      const actions = page.getByRole("group", {name:"Decide on the experiment files"});
      const batch = page.waitForRequest(req => req.method() === "POST" && req.url().endsWith("/experiment-files"));
      await actions.getByRole("button", {name:apply ? "Apply 2 files to project" : "Decline 2 files"}).click();
      expect((await batch).postDataJSON().approval_ids).toHaveLength(2);
      await expect(actions).toHaveCount(0);
      await expect(page.getByText(apply ? "Applied 2 files to your project." : "Closed the file proposals and left your project unchanged.", {exact:true})).toBeVisible();
      await page.reload();
      for (const name of ["parse.py", "test_parse.py"]) {
        const row = page.getByRole("region", {name:"Create " + name, exact:true});
        await expect(row.getByText(apply ? "Applied" : "Declined", {exact:true})).toBeVisible();
        const content = readFile(join(workspace.dir,"Mail parser",name),"utf8");
        if (apply) expect(await content).toBe("candidate\n");
        else await expect(content).rejects.toThrow(/ENOENT/);
      }
      expect((await readState()).approvals.find((a:{tool?:string}) => a.tool === "propose_rule").status).toBe("pending");
    });
  }
});

test("maintainer experiments link evidence to file decisions, save feedback and survive reload", async ({page,workspace},info) => {
  await page.goto(workspace.url);
  const apiUrl = (path: string) => new URL("/api/" + path, page.url()).href;
  const folder = join(workspace.dir, "Eval suite");
  await mkdir(folder);
  const project = await (await page.request.post(apiUrl("projects"),{data:{path:folder}})).json();
  const addChat = async (title: string) =>
    (await (await page.request.post(apiUrl("chats"),{data:{project_id:project.id,title}})).json()).id;
  const patchChat = await addChat("Cache repeated lookups");
  const reportChat = await addChat("Compare parser modes");
  const noCheckChat = await addChat("Assess available benchmarks");
  const emptyChat = await addChat("Empty project chat");
  const driftChat = await addChat("Check the export format");
  await page.request.patch(apiUrl("preferences"),{data:{morning_digest_enabled:true,availability:"sleeping"}});
  const created_at = new Date().toISOString();
  const checks = [
    {title:"Baseline · pytest -q",outcome:"failed",exit_code:1,phase:"baseline",detail:"1 failed, 2 passed"},
    {title:"Inspect cached input",outcome:"unknown",detail:"Opening the input."},
    {title:"Candidate · pytest -q",outcome:"passed",exit_code:0,phase:"candidate",detail:"3 passed"},
  ];
  const records = [];
  for (const [chat_id, title, files] of [
    [patchChat, "Cache repeated lookups", ["cache.py","cache_notes.md"]],
    [reportChat, "Compare parser modes", []],
    [noCheckChat, "Assess available benchmarks", []],
    [driftChat, "Check the export format", ["export.py"]],
  ] as const) {
    const run_id = "experiment-" + chat_id;
    const blocked = chat_id === noCheckChat;
    const reply = blocked ? "The agent could not start the evaluation." : chat_id === driftChat ? "Exported dates now match the sample format." :
      files.length ? "Repeated lookups now reuse the cached value. The original version fetched it twice." : "Both parser modes handle the sampled requests.";
    const base = {chat_id,project_id:project.id,created_at,updated_at:created_at};
    records.push(["run", {...base,id:run_id,experiment:true,origin:"watch",status:blocked ? "blocked" : "completed",source_run_id:"sensor-" + chat_id,
      title,summary:reply,evidence:[],finished_at:created_at,experiment_result:{workspace:{title:"Private Git worktree",command_access:"isolated"},
        verdict:blocked ? "incomplete" : chat_id === driftChat ? "still_fails" : "improved",
        checks:chat_id === driftChat ? checks.map(c=>c.phase === "candidate" ? {...c,outcome:"failed",exit_code:1,detail:"1 failed, 2 passed"} : c) : files.length ? checks : chat_id === reportChat ? ["baseline","candidate"].map(phase => ({
          title:phase + " · node eval.cjs",phase,outcome:"passed",exit_code:0,detail:"Evaluation completed"
        })) : [],metrics:chat_id === reportChat ? [{name:"accuracy",suite:"node eval.cjs",baseline:0.75,candidate:0.95}] : [],
        changed_files:files},final_message_id:"reply-" + chat_id}]);
    if (!blocked) {
      const examples = chat_id === patchChat ? "\n\n" + Array.from({length:40},(_, i) => "- Input " + (i+1) + " returned the expected value with caching enabled.").join("\n") : "";
      records.push(["message", {...base,id:"reply-" + chat_id,role:"assistant",run_id,content:reply + examples}]);
    }
    for (const path of files) records.push(["approval",{...base,run_id,path,id:"edit-" + path,kind:"file_edit",status:"pending",
      title:"Create " + path,base_sha256:null,content:"cache = True\n",diff:"--- /dev/null\n+++ " + path + "\n@@ -0,0 +1 @@\n+cache = True"}]);
  }
  records.push(["message",{id:"ordinary-followup",chat_id:reportChat,created_at,role:"assistant",content:"Your requested follow-up on parser options."}]);
  // Seed finished work in the isolated fixture. The public host handles every navigation, read receipt, decision and file write.
  execFileSync(python, ["-c",[
    "import json, sqlite3, sys",
    "with sqlite3.connect(sys.argv[1]) as db:",
    "    for kind, row in json.load(sys.stdin.buffer):",
    "        db.execute('INSERT INTO objects(kind,id,data) VALUES(?,?,?)',(kind,row['id'],json.dumps(row)))",
    "        if kind == 'run':",
    "            db.execute(\"UPDATE objects SET data=json_set(data,'$.origin','watch','$.watch_kind','initiative','$.experiment_run_id',?,'$.latest_result_id',?) WHERE kind='chat' AND id=?\",(row['id'],row['id'],row['chat_id']))",
  ].join("\n"),join(workspace.dir,"state","workspace.sqlite3")], {input:JSON.stringify(records)});
  await page.request.patch(apiUrl("chats/"+patchChat), {data:{title:"Cache repeated lookups"}});
  await page.request.patch(apiUrl("preferences"),{data:{availability:"available"}});
  const open = async (id: string) => { await page.goto(new URL("#/chat?id="+id,page.url()).href); };
  await open(emptyChat);
  await expect(page.getByRole("region",{name:"Experiment result"})).toHaveCount(0);
  const sidebar = page.getByLabel("Workspace navigation",{exact:true});
  await expect(sidebar.getByRole("button",{name:"Compare parser modes",exact:true})).toHaveAccessibleDescription("Project experiment · New result");
  const bell = page.getByRole("button",{name:"Recent responses",exact:true});
  const responses = page.getByRole("dialog",{name:"Recent responses"});
  await expect(bell).toHaveAccessibleDescription("4 unread experiment results");
  await bell.click();
  await expect(responses.getByRole("button").filter({hasText:"Cache repeated lookups"})).toContainText("2 changes to review");
  await expect(responses.getByRole("button").filter({hasText:"Your requested follow-up"})).not.toContainText("Experiment");
  await responses.getByRole("button").filter({hasText:"Your requested follow-up"}).click();
  await expect(page.locator('[data-message-id="ordinary-followup"]')).toBeFocused();
  await expect(bell).toHaveAccessibleDescription("4 unread experiment results");
  await bell.click();
  await responses.getByRole("button",{name:"Unread experiments (4)"}).click();
  await expect(responses.getByRole("listitem")).toHaveCount(4);
  await expect(responses.getByText("Your requested follow-up on parser options.")).toHaveCount(0);
  const blockedEntry = responses.getByRole("button").filter({hasText:"Assess available benchmarks"});
  await expect(blockedEntry).toContainText("Blocked");
  await page.screenshot({path:info.outputPath("multiple-maintainer-results.png")});
  await blockedEntry.click();
  await expect(page.getByRole("region",{name:"Experiment result"})).toBeFocused();
  await expect(bell).toHaveAccessibleDescription("3 unread experiment results");
  await sidebar.getByRole("button",{name:"Morning digest"}).click();
  await page.getByRole("button",{name:/Cache repeated lookups.*Project experiment · 2 changes to review.*Open experiment/}).click();
  await expect(page.getByRole("region",{name:"Experiment result"})).toBeFocused();
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  await expect(bell).toBeInViewport();
  await sidebar.getByRole("button",{name:"Eval suite",exact:true}).click();
  const list = page.locator(".project-home");
  await expect(list.getByRole("button",{name:/Cache repeated lookups/})).toContainText("Project experiment");
  await list.getByRole("button",{name:/Cache repeated lookups/}).click();
  const result = page.getByRole("region",{name:"Experiment result"});
  await expect(result).toContainText("Private Git worktree");
  const purpose = page.getByRole("region",{name:"Task purpose"});
  await expect(purpose).toBeInViewport();
  await expect(purpose).toContainText("cache.py");
  await expect(purpose).toContainText("Repeated lookups now reuse the cached value.");
  await expect(purpose).not.toContainText("The original version fetched it twice.");
  await purpose.getByRole("button",{name:"About this task"}).click();
  await expect(purpose).toContainText("File changes and offline commands run automatically in the private copy.");
  await expect(purpose).toContainText("You decide which changes reach your checkout.");
  await page.screenshot({path:info.outputPath("proactive-task-purpose.png")});
  await page.setViewportSize({width:390,height:780});
  await expect(purpose).toBeInViewport();
  expect(await purpose.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await page.screenshot({path:info.outputPath("proactive-task-purpose-mobile.png")});
  await purpose.getByRole("button",{name:"About this task"}).press("Escape");
  await page.setViewportSize({width:1180,height:800});
  await expect(result).toContainText("Candidate checks ran with all 2 files together");
  await expect(page.getByRole("button",{name:"Inspect run",exact:true})).toHaveCount(1);
  const reply = page.locator("article.message").filter({hasText:"Repeated lookups now reuse the cached value."});
  expect(await reply.evaluate(el => Boolean(el.compareDocumentPosition(document.querySelector(".experiment-result")!) & Node.DOCUMENT_POSITION_FOLLOWING))).toBe(true);
  await result.locator("summary").filter({hasText:"Baseline · pytest -q"}).click();
  await expect(result.getByText("1 failed, 2 passed",{exact:true})).toBeVisible();
  await result.locator("summary").filter({hasText:"Candidate · pytest -q"}).click();
  await expect(result.getByText("3 passed",{exact:true})).toBeVisible();
  await expect(result.locator("summary").filter({hasText:"Baseline · pytest -q"})).toContainText("Failed · Exit 1");
  await expect(result.locator("summary").filter({hasText:"Candidate · pytest -q"})).toContainText("Passed · Exit 0");
  await expect(result.getByText("Inspect cached input",{exact:true})).toBeHidden();
  const commandList = result.locator("summary").filter({hasText:"Agent commands ("});
  await commandList.click();
  await expect(result.locator("summary").filter({hasText:"Inspect cached input"})).toContainText("Unverified");
  await commandList.click();
  await expect(result.getByRole("group",{name:"Feedback for future experiments"})).toHaveCount(0);
  const first = page.getByRole("region",{name:"Create cache.py",exact:true});
  await expect(result.getByText("Measured improvement",{exact:true})).toBeVisible();
  await expect(first.getByRole("button",{name:"Apply to project"})).toHaveClass(/primary/);
  await first.getByRole("button",{name:"View diff"}).click();
  await expect(page.getByRole("complementary",{name:"Inspector"}).getByText("+cache = True",{exact:false})).toBeVisible();
  await page.getByRole("button",{name:"Close inspector",exact:true}).click();
  await first.getByRole("button",{name:"Apply to project"}).click();
  await expect(first.getByText("Applied",{exact:true})).toBeVisible();
  expect(await readFile(join(folder,"cache.py"),"utf8")).toBe("cache = True\n");
  const second = page.getByRole("region",{name:"Create cache_notes.md",exact:true});
  await second.getByRole("button",{name:"Decline",exact:true}).click();
  await expect(second.getByText("Declined",{exact:true})).toBeVisible();
  await expect(readFile(join(folder,"cache_notes.md"))).rejects.toThrow(/ENOENT/);
  await page.reload();
  await expect(first.getByText("Applied",{exact:true})).toBeVisible();
  await expect(second.getByText("Declined",{exact:true})).toBeVisible();
  await page.goto(new URL("#/approvals?id=approval-edit-export.py",page.url()).href);
  const inboxPatch = page.getByRole("button",{name:/Experiment result.*1 file to review.*Candidate still fails/});
  await expect(inboxPatch).toBeVisible();
  await expect(page.locator(".attention-form").getByText("Candidate still fails",{exact:true})).toBeVisible();
  await expect(page.getByRole("region",{name:"Create export.py"})).toBeVisible();
  await open(driftChat);
  await writeFile(join(folder,"export.py"),"owner_edit = True\n");
  const drift = page.getByRole("region",{name:"Create export.py",exact:true});
  await expect(result.getByText("Candidate still fails",{exact:true})).toBeVisible();
  await expect(drift.getByRole("button",{name:"Apply to project"})).toHaveClass(/secondary/);
  await drift.getByRole("button",{name:"Apply to project"}).click();
  await expect(drift.getByRole("status")).toHaveText("Checkout changed");
  await result.getByRole("button",{name:"Useful",exact:true}).click();
  await expect(result.getByRole("button",{name:"Useful",exact:true})).toHaveAttribute("aria-pressed","true");
  const note = page.getByRole("textbox",{name:"Message",exact:true});
  await note.fill("Keep my existing note.");
  await drift.getByRole("button",{name:"Draft a follow-up"}).click();
  await expect(note).toBeFocused();
  await expect(note).toHaveValue(/Keep my existing note\.[\s\S]+Recheck "export\.py"/);
  await expect(drift.getByRole("button",{name:"Apply to project"})).toHaveCount(0);
  expect(await readFile(join(folder,"export.py"),"utf8")).toBe("owner_edit = True\n");
  await page.screenshot({path:info.outputPath("checkout-changed-followup.png")});
  await open(reportChat);
  await page.setViewportSize({width:390,height:800});
  const metrics = result.getByRole("table",{name:"Measured evaluation results"});
  await expect(metrics.getByText("0.75",{exact:true})).toBeVisible();
  await expect(metrics.getByText("0.95",{exact:true})).toBeVisible();
  await expect(result.getByText("Exit 0",{exact:true})).toHaveCount(2);
  await expect(result.getByText("Passed · Exit 0",{exact:true})).toHaveCount(2);
  const useful = result.getByRole("button",{name:"Useful",exact:true});
  const skip = result.getByRole("button",{name:"Skip this idea",exact:true});
  await useful.click();
  await expect(useful).toHaveAttribute("aria-pressed","true");
  await skip.click();
  await expect(skip).toHaveAttribute("aria-pressed","true");
  await page.reload();
  await expect(skip).toHaveAttribute("aria-pressed","true");
  await expect(useful).toHaveAttribute("aria-pressed","false");
  expect(await result.evaluate(el => el.scrollWidth <= el.clientWidth+1)).toBe(true);
  await open(noCheckChat);
  await expect(result.getByText("No command results recorded.")).toBeVisible();
  await expect(result.getByText("The agent could not start the evaluation.")).toBeVisible();
  await expect(result.getByRole("group",{name:"Feedback for future experiments"})).toHaveCount(0);
  // A retry could start the signed-in provider. Exercise its failure UI on this fixture without dispatching.
  await page.route("**/api/runs/experiment-" + noCheckChat + "/retry", route => route.fulfill({status:409,json:{detail:"Enable High initiative before retrying."}}));
  await page.getByRole("button",{name:"Retry experiment",exact:true}).click();
  await expect(page.getByText("Enable High initiative before retrying.",{exact:true})).toBeVisible();
});

test.describe("Run memory", () => {
  test.use({fixtureAgent:true});

  test("workspace polling sends only memory references and Settings loads rule contents on demand", async ({page,request,workspace}) => {
    await page.goto(workspace.url);
    const api=new URL("/api/",page.url()).href;
    const memory=await (await page.request.post(api+"memories",{data:{content:"Prefer the new scoped policy.",condition:"When editing the SDK."}})).json();
    const summary=await (await page.request.get(api+"state",{headers:{"X-Chaathans-View":"summary"}})).json();
    expect(summary.memories).toEqual([{id:memory.id,revision:1,active:true,project_id:null,chat_id:null}]);
    for (const path of ["memories","memories/"+memory.id]) expect((await request.get(api+path)).status()).toBe(401);
    let inventoryLoads=0;
    page.on("request",req=>{if(req.url()===api+"memories" && req.method()==="GET") inventoryLoads++;});
    await page.getByRole("button",{name:/^Settings/}).click();
    expect(inventoryLoads).toBe(0);
    await page.getByRole("button",{name:"Memory",exact:true}).click();
    const list=page.getByRole("list",{name:"Saved rules"});
    await expect(list).toContainText(memory.content);
    await expect(list).toContainText("When editing the SDK.");
    expect(inventoryLoads).toBe(1);
    await list.getByRole("button",{name:"Edit",exact:true}).click();
    const edit=page.getByRole("dialog",{name:"Edit rule"});
    await edit.getByRole("textbox",{name:"Rule",exact:true}).fill("Revised SDK policy.");
    await edit.getByRole("button",{name:"Save",exact:true}).click();
    await expect(list).toContainText("Revised SDK policy.");
    await list.getByRole("button",{name:"Forget",exact:true}).click();
    await expect(page.getByText("No saved rules yet.")).toBeVisible();
    const undo = page.getByRole("button",{name:"Undo",exact:true});
    await undo.click();
    await expect(list).toContainText("Revised SDK policy.");
    await expect(list).toContainText("When editing the SDK.");
    await expect(page.getByText("Rule restored.")).toBeVisible();
    await list.getByRole("button",{name:"Forget",exact:true}).click();
    await expect(undo).toBeEnabled();
    const endpoint = api+"memories/"+memory.id;
    const update = await page.request.patch(endpoint,{data:{content:"Edited in another window."}});
    expect(update.ok()).toBeTruthy();
    await undo.click();
    await expect(page.getByRole("alert")).toContainText("This memory has changed");
    await expect(undo).toHaveCount(0);
    expect(await (await page.request.get(endpoint)).json()).toMatchObject({active:false,content:"Edited in another window."});
    for (const content of ["Use tabs in makefiles.", "Prefer named exports."]) {
      await page.request.post(api+"memories",{data:{content}});
      await list.getByRole("button",{name:"Forget",exact:true}).click();
      await expect(list.getByText(content)).toHaveCount(0);
    }
    await expect(undo).toHaveCount(2);
    await undo.first().click();
    await expect(list).toContainText("Use tabs in makefiles.");
    await undo.click();
    await expect(list).toContainText("Prefer named exports.");
  });

  test("the inspector shows supplied revisions and adds a targeted correction to an existing draft", async ({page,workspace}, info) => {
    await page.goto(workspace.url);
    const api = new URL("/api/",page.url()).href;
    const post = async (path:string, data: Record<string,unknown>) => {
      const response = await page.request.post(api+path,{data});
      expect(response.ok()).toBeTruthy();
      return response.json();
    };
    const chat = await post("chats",{title:"Writing review"});
    const other = await post("chats",{title:"Separate project notes"});
    const writing = await post("memories",{content:"Use the editorial skill for external writing.",condition:"For a public blog post.",
      workflows:["interactive"],keywords:["blog"],kind:"preference"});
    const style = await post("memories",{content:"Keep headings short.",chat_id:chat.id});
    await post("memories",{content:"Internal message from another chat",chat_id:other.id});
    await post("memories",{content:"Scope performance checks",keywords:["benchmark"]});
    const {run} = await post("chats/"+chat.id+"/messages",{provider:"test",content:"Draft a blog post."});
    await expect.poll(async () => (await (await page.request.get(api+"runs/"+run.id)).json()).status).toBe("completed");
    expect((await page.request.patch(api+"memories/"+writing.id,{data:{content:"Use the editorial skill on the final draft."}})).ok()).toBeTruthy();
    expect((await page.request.patch(api+"memories/"+style.id,{data:{active:false}})).ok()).toBeTruthy();
    let fetches = 0;
    let currentVersionLoads = 0;
    page.on("request",req=>{if (req.url()===api+"memories/"+writing.id && req.method()==="GET") currentVersionLoads++;});
    await page.route("**/api/runs/"+run.id+"/memories", route => ++fetches === 1
      ? route.fulfill({status:503,json:{detail:"Temporarily unavailable"}}) : route.continue());
    await page.goto(new URL("#/chat?id="+chat.id,page.url()).href);
    const draft = page.getByRole("textbox",{name:"Message",exact:true});
    await draft.fill("My existing notes.");
    await page.getByRole("button",{name:"Inspect run",exact:true}).click();
    const inspector = page.getByRole("complementary",{name:"Inspector"});
    expect(fetches).toBe(0);
    await inspector.getByRole("tab",{name:"Memory",exact:true}).click();
    await inspector.getByRole("button",{name:"Retry",exact:true}).click();
    const panel = inspector.getByRole("tabpanel",{name:"Memory"});
    const entries = panel.getByRole("list",{name:"Memories supplied for this run"}).getByRole("listitem");
    await expect(entries).toHaveCount(2);
    const original = entries.filter({hasText:"Use the editorial skill for external writing."});
    await expect(original).toContainText("All projects and chats · Version 1");
    await expect(original).toContainText("For a public blog post.");
    await expect(original).toContainText("Saved by you");
    expect(currentVersionLoads).toBe(0);
    await original.getByText("Current version 2").click();
    await expect(original.getByText("Use the editorial skill on the final draft.",{exact:true})).toBeVisible();
    expect(currentVersionLoads).toBe(1);
    await page.screenshot({path:info.outputPath("recalled-memory.png")});
    await expect(entries.filter({hasText:"Keep headings short."})).toContainText("Forgotten since this run.");
    await expect(panel).not.toContainText("Internal message from another chat");
    await expect(panel).not.toContainText("Scope performance checks");
    await original.getByRole("button",{name:"Request a change"}).click();
    await original.getByRole("textbox",{name:"How should this memory change?"}).fill("Only use it when I am publishing externally.");
    await original.getByRole("button",{name:"Add to chat draft"}).click();
    await expect(draft).toHaveValue(new RegExp("My existing notes[\\s\\S]+"+writing.id+" \\(revision 2\\)[\\s\\S]+publishing externally"));
    const detail = await (await page.request.get(api+"chats/"+chat.id)).json();
    expect(detail.runs).toHaveLength(1);
    await page.getByRole("button",{name:"Workspace inspector"}).click();
    const tools = page.getByRole("group",{name:"Workspace tools"});
    await tools.getByRole("button",{name:"Activity",exact:true}).click();
    const activity = page.getByRole("region",{name:"Agent activity"});
    const memoryPanel = activity.locator(":scope > .activity-memory");
    await expect(memoryPanel).toHaveCount(1);
    await memoryPanel.locator(":scope > summary").click();
    await expect(activity.getByText("Use the editorial skill for external writing.",{exact:true})).toBeVisible();
  });
});

test.describe("Learned project checks", () => {
  test.use({fixtureAgent:true});
  test("a daytime trial cites both project chats and its routine choice survives reload", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const root = new URL("/api/", page.url()).href;
    const folder = join(workspace.dir,"Eval project");
    await mkdir(folder);
    await writeFile(join(folder,"verify-records.sh"),"printf 'records verified\\n'\n");
    const repo = await (await page.request.post(root+"projects",{data:{path:folder,role:"Maintainer"}})).json();
    const sourceIds = [];
    for (const content of ["Run verify-records.sh","Please rerun verify-records.sh"]) {
      const chat = await (await page.request.post(root+"chats",{data:{project_id:repo.id}})).json();
      sourceIds.push(chat.id);
      const {run} = await (await page.request.post(root+"chats/"+chat.id+"/messages",{data:{content}})).json();
      await expect.poll(async () => (await (await page.request.get(root+"runs/"+run.id)).json()).status).toBe("completed");
    }
    await page.request.patch(root+"preferences",{data:{provider:"test",initiative:"high",auto_suggestions:false,research_releases:false}});
    let report = "";
    await expect.poll(async () => {
      const state = await (await page.request.get(root+"state")).json();
      const experiment = state.runs.find((r: {experiment?:boolean; status:string}) => r.experiment && r.status === "completed");
      report = experiment?.chat_id || "";
      return !!report;
    }).toBe(true);
    await page.goto(new URL("#/chat?id="+report,page.url()).href);
    const region = page.getByRole("region",{name:"Experiment result"});
    await expect(region.getByRole("heading",{name:"Why this ran"})).toBeVisible();
    for (const id of sourceIds) await expect(region.locator('a[href="#/chat?id='+id+'"]')).toHaveCount(1);
    const always = region.getByRole("button",{name:"Always",exact:true});
    await always.click();
    await expect(region.getByText("Routine enabled for this project.")).toBeVisible();
    await page.reload();
    await region.getByRole("button",{name:"Undo",exact:true}).click();
    await region.getByRole("button",{name:"Don’t suggest this again"}).click();
    await expect(region.getByText("Suggestions for this check are muted.")).toBeVisible();
    await region.getByRole("button",{name:"Undo",exact:true}).click();
    await region.getByRole("button",{name:"Just this time"}).click();
    await expect(region.getByText("Kept as a one-time check.")).toBeVisible();
  });
});

test.describe("suggested next prompts", () => {
  test.use({fixtureAgent:true});

  test("only an unresolved candidate check suggests a diagnostic prompt", () => {
    const report = {id:"reply", role:"assistant", content:"The experiment finished.", run_id:"trial", created_at:""};
    const run: Run = {id:"trial", chat_id:"chat", origin:"initiative", status:"completed", title:"Queue trial",
      summary:"", evidence:[], created_at:"", updated_at:"", final_message_id:"reply", experiment_result:{
        changed_files:[], verdict:"regressed", checks:[
          {phase:"baseline", title:"Baseline timeout", outcome:"failed"},
          {phase:"candidate", title:"Cancellation ordering", outcome:"failed"},
        ],
      }};
    expect(suggestedPrompt([report], [run])).toBe("Investigate why “Cancellation ordering” failed on the candidate and rerun the check.");
    const result = run.experiment_result!;
    expect(suggestedPrompt([report], [{...run, experiment_result:{...result, verdict:"improved"}}])).toBeUndefined();
    expect(suggestedPrompt([report], [{...run, experiment_result:{...result, checks:result.checks.slice(0,1)}}])).toBeUndefined();
    expect(suggestedPrompt([report], [{...run, final_message_id:"later"}])).toBeUndefined();
  });

  test("a suggestion fills an editable draft and respects saved preferences and active turns", async ({page, workspace}, info) => {
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    const api = host + "/api/";
    const chat = await (await page.request.post(api+"chats", {data:{title:"Follow-up test"}})).json();
    await page.request.patch(api+"preferences", {data:{provider:"test"}});
    const thread = host + "/#/chat?id=" + chat.id;
    const accept = page.getByRole("button", {name:"Use suggested prompt"});
    const prompt = "Rerun the queue cancellation test.";
    const editor = page.getByRole("textbox", {name:"Message", exact:true});
    let resume!: () => void;
    const restored = new Promise<void>(resolve => { resume = resolve; });
    await page.route(api+"chats/"+chat.id, async route => {
      await restored;
      await route.continue();
    }, {times:1});
    try {
      await page.goto(thread);
      await expect(page.getByText("Opening chat…",{exact:true})).toBeVisible();
      await expect(editor).toHaveCount(0);
    } finally {
      resume();
    }
    await expect(editor).toBeEditable();
    await expect(accept).toHaveCount(0);
    await page.route(api+"chats/"+chat.id, async route => {
      const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
      const data = await response.json();
      for (const message of data.messages) {
        if (message.role === "assistant" && message.content === "hello world") {
          message.content = "The queue test is ready.\n\nWould you like me to rerun the queue cancellation test?";
        }
      }
      await route.fulfill({response, headers:{...response.headers(),etag:""}, json:data});
    });
    await editor.fill("Check the queue cancellation race.");
    await editor.press("Enter");
    await expect(accept).toBeVisible();
    const runCount = async () => (await (await page.request.get(api+"chats/"+chat.id)).json()).runs.length;
    const count = await runCount();
    await expect(editor).toHaveAttribute("placeholder", prompt);
    await expect(editor).toHaveValue("");
    await editor.press("Enter");
    await editor.dispatchEvent("keydown", {key:"Tab", isComposing:true});
    await expect(editor).toHaveValue("");
    await editor.press("Shift+Tab");
    await expect(editor).not.toBeFocused();
    await editor.focus();
    await editor.press("Tab");
    await expect(editor).toHaveValue(prompt);
    await expect(editor).toBeFocused();
    await expect(accept).toHaveCount(0);
    expect(await runCount()).toBe(count);
    await editor.fill("Keep my preferred wording");
    await page.reload();
    await expect(editor).toHaveValue("Keep my preferred wording");
    await expect(accept).toHaveCount(0);
    await editor.fill("");
    await expect(accept).toBeVisible();
    await expect(editor).toHaveAttribute("placeholder",prompt);
    await page.screenshot({path:info.outputPath("next-prompts-desktop.png")});
    await editor.press("Escape");
    await expect(accept).toHaveCount(0);
    await editor.press("Tab");
    await expect(editor).not.toBeFocused();
    await page.setViewportSize({width:390,height:844});
    await page.emulateMedia({colorScheme:"dark"});
    await page.reload();
    await expect(accept).toBeVisible();
    await expect(page.locator(".workbar")).toHaveCount(1);
    await page.screenshot({path:info.outputPath("next-prompts-phone.png"), animations:"disabled"});
    await page.goto(host+"/#/settings");
    const toggle = page.getByRole("switch", {name:"Next prompt suggestions"});
    await expect(toggle).toBeChecked();
    await toggle.uncheck();
    await expect.poll(async () => (await (await page.request.get(api+"state")).json()).preferences.next_prompt_suggestions).toBe(false);
    await page.reload();
    await expect(toggle).not.toBeChecked();
    await page.goto(thread);
    await expect(editor).toBeVisible();
    await expect(accept).toHaveCount(0);
    await page.goto(host+"/#/settings");
    await page.getByRole("switch", {name:"Next prompt suggestions"}).check();
    await expect.poll(async () => (await (await page.request.get(api+"state")).json()).preferences.next_prompt_suggestions).toBe(true);
    await page.goto(thread);
    await expect(accept).toBeVisible();
    await editor.fill("wait here");
    await page.getByRole("button", {name:"Send message"}).click();
    await expect.poll(async () => (await (await page.request.get(api+"chats/"+chat.id)).json()).runs.some((r: {status: string}) => r.status==="running")).toBe(true);
    await expect(accept).toHaveCount(0);
    const active = (await (await page.request.get(api+"chats/"+chat.id)).json()).runs.find((r: {status: string}) => r.status==="running");
    await page.request.post(api+"runs/"+active.id+"/cancel", {data:{}});
  });
});

test.describe("touch prompt suggestions", () => {
  test.use({hasTouch:true, viewport:{width:390,height:844}});
  test("next prompts follow the last imported answer and never suggest quoted examples", async ({page, workspace}, info) => {
    // A passive setup hint must not hide a draft suggestion on a fresh install.
    await page.route("**/api/state", async route => {
      const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
      const state = await response.json();
      state.providers = [{id:"codex", name:"Codex", available:false, status:"unavailable"}];
      await route.fulfill({response, headers:{...response.headers(), etag:""}, json:state});
    });
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    const chat = await (await page.request.post(host+"/api/chats", {data:{title:"Queue isolation"}})).json();
    markImportedChats(workspace.dir, [{id:chat.id, cwd:null}]);
    const sample = [
      "The queue keeps foreground work separate.",
      "```markdown", "## Next steps", "- An example inside a code block.", "```",
      "> ## Next steps", "> - An example from a quotation.",
      "## Next steps", "1. Exercise the `job_queue` cancellation race.", "2. Trace the retry sequence.",
    ].join("\n");
    let latest = {id:"native-last", role:"assistant", content:sample, imported:true};
    await page.route("**/api/chats/"+chat.id, async route => {
      const response = await route.fetch({headers:{...route.request().headers(), "if-none-match":""}});
      const data = await response.json();
      const created_at = "2026-01-02T10:00:00Z";
      await route.fulfill({response, headers:{...response.headers(),etag:""}, json:{...data, messages:[
        {id:"native-first",role:"assistant",content:"## Next steps\n- Use the discarded draft.",imported:true,created_at},
        {id:"native-question",role:"user",content:"Check the queue",imported:true,created_at},
        {...latest, created_at},
      ]}});
    });
    await page.goto(host+"/#/chat?id="+chat.id);
    const accept = page.getByRole("button", {name:"Use suggested prompt"});
    const editor = page.getByRole("textbox", {name:"Message",exact:true});
    const prompt = "Exercise the job_queue cancellation race.";
    await expect(page.getByText("Connect an agent to send. Your draft stays here.")).toBeVisible();
    await expect(editor).toHaveAttribute("placeholder", prompt);
    await expect(accept).toHaveCount(1);
    await expect(accept).toHaveText("Use");
    await page.screenshot({path:info.outputPath("imported-next-steps.png")});
    await accept.tap();
    await expect(editor).toHaveValue(prompt);
    await expect(editor).toBeFocused();
    await editor.fill("");
    await expect(accept).toHaveCount(0);
    for (const answer of [
      "I couldn’t open a browser from this session. [Open the docs](https://example.org).",
      "Use `job_queue` here.\n\n> ## Next steps\n> - Rerun the queue tests.",
      "Would you like me to show an example?",
      "Would you like me to check the source?",
    ]) {
      latest = {...latest, content:answer};
      await page.reload();
      await expect(editor).toBeEditable();
      await expect(accept).toHaveCount(0);
      await expect(editor).toHaveAttribute("placeholder","Message your agent or type / for commands…");
    }
    latest = {...latest, role:"user", content:"A newer question is waiting."};
    await page.reload();
    await expect(page.getByText(latest.content, {exact:true})).toBeVisible();
    await expect(accept).toHaveCount(0);
  });
});

test("Workspace background run limits show unlimited and save custom daily caps", async ({page, workspace}, info) => {
  await page.emulateMedia({colorScheme:"dark"});
  await page.goto(workspace.url + "#/settings");
  const workspaceTab = page.getByRole("navigation", {name:"Settings sections"}).getByRole("button", {name:"Workspace", exact:true});
  await workspaceTab.click();
  const limits = page.getByRole("region", {name:"Background run limits"});
  const concurrent = limits.getByRole("combobox", {name:"At once"});
  const experiments = limits.getByRole("checkbox", {name:"Unlimited concurrent experiments"});
  const daily = limits.getByRole("combobox", {name:"Per day"});
  const editor = limits.getByRole("spinbutton", {name:"Per day"});
  const saved = async () => (await (await page.request.get(new URL("/api/state",page.url()).href)).json()).preferences;
  await expect(concurrent.locator("option:checked")).toHaveText("100 runs");
  await expect(daily.locator("option:checked")).toHaveText("No limit");
  await limits.screenshot({path:info.outputPath("limits-desktop.png")});
  await expect(experiments).not.toBeChecked();
  await experiments.click();
  await expect(experiments).toBeChecked();
  await expect.poll(async () => (await saved()).unlimited_concurrent_experiments).toBe(true);
  await concurrent.selectOption("2");
  await expect.poll(async () => (await saved()).background_concurrency).toBe(2);
  await daily.selectOption("custom");
  await expect(editor).toBeFocused();
  await editor.fill("7");
  await editor.press("Enter");
  await expect(daily.locator("option:checked")).toHaveText("7 runs");
  await page.reload();
  await workspaceTab.click();
  await expect(daily).toHaveValue("7");
  await expect(concurrent).toHaveValue("2");
  await expect(experiments).toBeChecked();
  await concurrent.selectOption("100");
  await expect.poll(async () => (await saved()).background_concurrency).toBe(100);
  await page.setViewportSize({width:360,height:780});
  await daily.selectOption("custom");
  for (const invalid of ["-1", "1.5", "1001", "0", ""]) {
    await editor.fill(invalid);
    await limits.getByRole("button", {name:"Save"}).click();
    await expect(editor).toHaveAttribute("aria-invalid","true");
    await expect(limits.getByRole("alert")).toContainText("1 to 1000");
  }
  expect((await saved()).background_daily_limit).toBe(7);
  await editor.press("Escape");
  await expect(daily).toBeFocused();
  await expect(daily).toHaveValue("7");
  await daily.selectOption("custom");
  await editor.fill("1000");
  await expect(editor).toHaveValue("1000");
  await limits.getByRole("button", {name:"Save"}).click();
  await expect(daily.locator("option:checked")).toHaveText("1000 runs");
  await limits.screenshot({path:info.outputPath("limits-narrow.png")});
  await experiments.click();
  await expect(experiments).not.toBeChecked();
  await expect.poll(async () => (await saved()).unlimited_concurrent_experiments).toBe(false);
  expect(await limits.evaluate(el => el.scrollWidth === el.clientWidth)).toBe(true);
  await daily.selectOption("0");
  await expect(daily.locator("option:checked")).toHaveText("No limit");
  await expect.poll(async () => (await saved()).background_daily_limit).toBe(0);
});

test("Settings keeps initiative help next to its control and refreshes installed clients", async ({page, workspace}) => {
  await page.goto(workspace.url+"#/settings");
  const navigation = page.getByRole("navigation", {name:"Settings sections"});
  await navigation.getByRole("button", {name:"Workspace", exact:true}).click();
  const help = page.getByRole("button", {name:"About workspace initiative"});
  const field = page.getByRole("combobox", {name:"Workspace initiative"});
  await help.focus();
  await help.press("Enter");
  await expect(help).toHaveAttribute("aria-expanded","true");
  await expect(page.locator(".setting-hint:visible")).toContainText("Medium runs scheduled watches");
  await help.press("Escape");
  await expect(help).toHaveAttribute("aria-expanded","false");
  await expect(help).toBeFocused();
  await expect(field).toBeVisible();
  const suggestionHelp = page.getByRole("button", {name:"About suggest follow-up work"});
  await expect(page.getByText(/up to 4 model turns per UTC day/)).toBeVisible();
  await suggestionHelp.click();
  await expect(page.locator(".setting-hint:visible")).toContainText("agent searches for provider releases");
  await suggestionHelp.press("Escape");
  await page.setViewportSize({width:828,height:808});
  const picker = navigation.getByRole("combobox", {name:"Settings section"});
  await expect(picker).toHaveValue("Workspace");
  await picker.selectOption("Agents");
  const response = page.waitForResponse(r=>r.url().endsWith("/api/providers/refresh") && r.request().method()==="POST");
  await page.getByRole("button", {name:"Refresh clients"}).click();
  expect((await response).ok()).toBe(true);
  await expect(page.getByRole("list", {name:"Local coding clients"})).toBeVisible();
});

test.describe("chat navigation", () => {
  test.use({fixtureAgent:true});

  test("opens consecutive conversations while a workspace refresh is pending", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    await page.request.patch(host+"/api/preferences", {data:{provider:"test"}});
    const titles = ["Recent builds", "Schema notes"];
    for (const title of titles) {
      const chat = await (await page.request.post(host+"/api/chats", {data:{title}})).json();
      const response = await page.request.post(host+"/api/chats/"+chat.id+"/messages", {data:{content:title+" question"}});
      expect(response.ok()).toBeTruthy();
    }
    await page.goto(host+"/#/settings");
    await page.reload();
    const nav = page.locator("aside.sidebar");
    await expect(nav.getByRole("button", {name:titles[1], exact:true})).toBeVisible();
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    await page.route("**/api/state", async route => {
      await gate;
      await route.continue();
    });
    try {
      for (const title of titles) {
        await nav.getByRole("button", {name:title, exact:true}).click();
        await expect(page.locator("article[data-message-id]").getByText(title+" question", {exact:true})).toBeVisible();
      }
    } finally {
      release();
    }
    await expect(page.locator("article[data-message-id]").getByText(titles[0]+" question", {exact:true})).toHaveCount(0);
  });
});

test("Watches explains a shared GitHub rate limit and shows the next check in local time", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const host = new URL(page.url()).origin;
  const retry = new Date(Date.now()+45*60_000).toISOString();
  // Install a GitHub reset in the disposable host before a repository is registered.
  // Creating and checking the watch still traverse both real API handlers.
  execFileSync(python, ["-c", [
    "import json, sqlite3, sys",
    "with sqlite3.connect(sys.argv[1]) as db:",
    "    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', ('github-role-retry-at', json.dumps(sys.argv[2])))",
  ].join("\n"), join(workspace.dir, "state", "workspace.sqlite3"), retry]);
  const projectPath = join(workspace.dir, "dashboard-test");
  await mkdir(projectPath);
  const project = await (await page.request.post(host+"/api/projects", {data:{path:projectPath}})).json();
  const response = await page.request.post(host+"/api/watches", {data:{
    kind:"github_notifications", inbox_mode:"contributor", repository:"fixture/dashboard-test",
    project_id:project.id, name:"My pull requests",
  }});
  expect(response.ok()).toBe(true);
  await page.goto(host+"/#/watches");
  await page.getByRole("button",{name:"All watches",exact:true}).click();
  const row = page.locator(".watch-row").filter({hasText:"My pull requests"});
  await expect(row.getByText("GitHub rate limit", {exact:true})).toBeVisible();
  await expect(row.locator("time").last()).toHaveAttribute("datetime", retry);
  const local = await page.evaluate(stamp=>new Date(stamp).toLocaleString(), retry);
  await row.getByRole("button", {name:"Check now"}).click();
  await expect(page.getByRole("status").filter({hasText:"GitHub is limiting requests."})).toContainText("Try again after "+local);
});

const scrollTest = test.extend({page:async ({playwright,browserName},use)=>{
  const browser=await playwright[browserName].launch(browserName === "chromium" ? {
    executablePath:process.env.CHAATHANS_TEST_CHROME, ignoreDefaultArgs:["--hide-scrollbars"],
  } : {});
  try { await use(await browser.newPage()); } finally { await browser.close(); }
}});
scrollTest.describe("chat column alignment", () => {
  scrollTest.use({actionFixture:true, fixtureAgent:true});
  scrollTest("transcript, approval and composer share their edges in a split or scrolling chat", async ({page,workspace,browserName},info) => {
    await page.emulateMedia({colorScheme:"dark"});
    await page.goto(workspace.url);
    const api = new URL("/api/",page.url()).href;
    const state = await (await page.request.get(api+"state")).json();
    const chat = state.approvals[0].chat_id;
    await page.goto(new URL("#/chat?id="+chat,page.url()).href);
    const compose = page.locator(".composer");
    const approval = page.locator(".transcript .approval-review").first();
    await expect(approval).toBeVisible();
    // Exercise classic scrollbars even on machines configured for overlay scrollbars.
    await page.addStyleTag({content:".transcript-scroll::-webkit-scrollbar { width: 16px; }"});
    const edges = (item:Locator) => item.evaluate(el=>{
      const {left,right}=el.getBoundingClientRect();
      return {left,right};
    });
    async function aligned(stage:string, populated:boolean) {
      const column=await edges(compose);
      const card=await edges(approval);
      const diagnostics = {stage,column,card};
      expect(Math.abs(column.left-card.left),JSON.stringify(diagnostics)).toBeLessThanOrEqual(1);
      expect(Math.abs(column.right-card.right),JSON.stringify(diagnostics)).toBeLessThanOrEqual(1);
      if (populated) {
        const answer=await edges(page.locator(".transcript .message.assistant").last());
        const prompt=await edges(page.locator(".transcript .message.user").last());
        expect(Math.abs(answer.left-column.left),stage).toBeLessThanOrEqual(1);
        expect(Math.abs(answer.right-column.right),stage).toBeLessThanOrEqual(1);
        expect(Math.abs(prompt.right-column.right),stage).toBeLessThanOrEqual(1);
      }
      expect(await page.locator(".transcript-scroll").evaluate(el=>el.scrollWidth-el.clientWidth),stage).toBeLessThanOrEqual(1);
    }
    await page.setViewportSize({width:1500,height:820});
    await aligned("short desktop chat",false);
    const checklist=Array.from({length:36},(_,i)=>"- Inventory record "+(i+1)).join("\n");
    expect((await page.request.post(api+"chats/"+chat+"/messages",{data:{provider:"test",content:checklist}})).ok()).toBeTruthy();
    await expect(page.locator(".transcript .message.assistant").last()).toBeVisible();
    await expect.poll(()=>page.locator(".transcript-scroll").evaluate(el=>el.scrollHeight-el.clientHeight)).toBeGreaterThan(0);
    // Only Chromium honors the forced classic scrollbar above. Firefox can
    // use overlay scrollbars, which take no layout space on macOS.
    if (browserName === "chromium") {
      expect(await page.locator(".transcript-scroll").evaluate(el=>el.offsetWidth-el.clientWidth)).toBeGreaterThan(0);
    }
    await aligned("scrolling desktop chat",true);
    await page.setViewportSize({width:1100,height:740});
    await page.getByRole("button",{name:"Workspace inspector",exact:true}).click();
    await expect(page.getByRole("button",{name:"Close inspector",exact:true})).toBeVisible();
    await aligned("split desktop chat",true);
    await approval.scrollIntoViewIfNeeded();
    await page.screenshot({path:info.outputPath("chat-column-inspector.png")});
    await page.getByRole("button",{name:"Close inspector",exact:true}).click();
    await page.setViewportSize({width:390,height:730});
    await page.addStyleTag({content:":root { --chat-size:22px !important; --text-ui:18px !important; }"});
    await aligned("narrow chat at large text size",true);
    await page.screenshot({path:info.outputPath("chat-column-narrow.png")});
  });
});

test.describe("generated project controls", () => {
  test.use({actionFixture:true, fixtureAgent:true});
  test("try notebook controls before approval, open the current diff and prepare an unsent review", async ({page, workspace}, info) => {
    await page.goto(workspace.url);
    const base = new URL("/api/", page.url()).href;
    const state = async () => (await page.request.get(base + "state")).json();
    const {approvals:[approval], projects:[project]} = await state();
    const origin = new URL(page.url()).origin;
    await page.goto(origin + "/#/approvals?id=approval-" + approval.id);
    await page.getByRole("button", {name:"Try preview"}).click();
    const dialog = page.getByRole("dialog", {name:"Preview Field notebook"});
    const frame = page.frameLocator('iframe[title="Field notebook"]');
    const title = frame.getByRole("textbox", {name:"Page title"});
    await expect(title).toHaveValue("Review notes");
    await title.fill("Preview only");
    await title.press("Control+s");
    await frame.getByRole("button", {name:"Open project diff"}).click();
    const actionStatus = frame.getByRole("status").filter({hasText:"After approval"});
    await expect(actionStatus).toHaveText("After approval, this button opens the project diff.");
    await expect(frame.getByRole("status").filter({hasText:"Saved in preview only"})).toBeVisible();
    await page.setViewportSize({width:390,height:780});
    await frame.getByRole("button", {name:"Browse project files"}).click();
    await expect(actionStatus).toHaveText("After approval, this button opens the project’s files.");
    expect(await actionStatus.evaluate(node => {
      const r = node.getBoundingClientRect();
      return r.top >= 0 && r.bottom <= innerHeight && r.right <= innerWidth && node.closest("nav") !== null;
    })).toBe(true);
    await dialog.screenshot({path:info.outputPath("notebook-action-preview-390.png")});
    await page.setViewportSize({width:1180,height:800});
    await dialog.screenshot({path:info.outputPath("notebook-action-preview.png")});
    await dialog.getByRole("button", {name:"Close"}).click();
    expect((await state()).extensions).toHaveLength(0);
    await page.getByRole("button", {name:"Try preview"}).click();
    await expect(title).toHaveValue("Review notes");
    await dialog.getByRole("button", {name:"Close"}).click();
    await page.getByRole("button", {name:"Approve local action"}).click();
    const link = page.getByRole("region",{name:"Views"}).getByRole("button",{name:"Field notebook"});
    await link.click();
    await expect(frame.getByRole("heading",{name:"No pages yet"})).toBeVisible();
    await frame.getByRole("button", {name:"Open project diff"}).click();
    await page.getByRole("dialog",{name:"Choose a project"}).getByRole("button",{name:/Fieldwork/}).click();
    await expect(page.getByRole("heading",{name:"Changes",exact:true})).toBeVisible();
    await expect(page).toHaveURL(new RegExp("changes\\?project=" + project.id));
    await expect(page.getByText("notes.md",{exact:true}).first()).toBeVisible();
    await link.click();
    await frame.getByRole("button", {name:"Browse project files"}).click();
    await expect(page.getByRole("heading",{name:"Files",exact:true})).toBeVisible();
    await link.click();
    await frame.getByRole("button", {name:"Prepare review"}).click();
    await expect(page.locator(".composer textarea")).toHaveValue(/Review the current project changes/);
    await expect(page).toHaveURL(new RegExp("new\\?project=" + project.id));
    expect((await state()).runs).toHaveLength(0);
  });
  test("narrow notebook controls remain reachable and follow current access", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const base = new URL("/api/", page.url()).href;
    const {approvals:[approval], projects:[project]} = await (await page.request.get(base + "state")).json();
    const response = await page.request.post(base + "approvals/" + approval.id + "/approve", {data:{}});
    expect(response.ok()).toBeTruthy();
    const snapshot = await (await page.request.get(base + "state")).json();
    const [book] = snapshot.extensions;
    await page.route("**/api/state", route => route.fulfill({json:snapshot}));
    await page.setViewportSize({width:480,height:860});
    const location = new URL("/#/extension?id=" + book.id + "&project=" + project.id, page.url()).href;
    await page.goto(location);
    await page.reload();
    const frame = page.frameLocator('iframe[title="Field notebook"]');
    const button = frame.getByRole("button",{name:"Open project diff"});
    await expect(button).toBeVisible();
    await frame.getByRole("button",{name:"Create first page"}).click();
    await frame.getByRole("textbox",{name:"Page title"}).fill("Field results");
    // A retained view must check current access before acting, even during a delayed state refresh.
    expect((await page.request.patch(base + "extensions/" + book.id, {data:{enabled:false}})).ok()).toBeTruthy();
    await button.click();
    await expect(frame.getByRole("alert").filter({hasText:"no longer available"})).toBeVisible();
    await expect(page).toHaveURL(location);
    expect((await page.request.get(base + "extensions/" + book.id + "/actions/open_project_diff")).status()).toBe(404);
  });
});

test("a standalone project control can open the project picker in an empty workspace", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const base = new URL("/api/", page.url()).href;
  const response = await page.request.post(base + "extensions", {data:{
    kind:"view", name:"Changes shortcut", scope:"global",
    config:{layout:"document", html:'<button data-chaathans-action="open_project_diff">Show changes</button>', actions:["open_project_diff"]},
  }});
  expect(response.ok()).toBeTruthy();
  await page.reload();
  await page.getByRole("region",{name:"Views"}).getByRole("button",{name:"Changes shortcut"}).click();
  const frame = page.frameLocator('iframe[title="Changes shortcut"]');
  await frame.getByRole("button", {name:"Show changes"}).click();
  const chooser = page.getByRole("dialog", {name:"Choose a project"});
  await expect(chooser).toBeVisible();
  await chooser.getByRole("button", {name:"Open a project"}).click();
  await expect(page.getByRole("listbox", {name:"Project sources"})).toBeVisible();
});

test("the first extension click after reload survives delayed frame focus and ignores scripted clicks", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const origin = new URL(page.url()).origin;
  const created = await page.request.post(origin + "/api/extensions", {data:{
    kind:"view", name:"Changes", scope:"global", config:{layout:"document",
      html:'<button data-chaathans-action="open_project_diff">Show changes</button>', actions:["open_project_diff"]},
  }});
  expect(created.ok()).toBeTruthy();
  const {id} = await created.json();
  await page.addInitScript(() => {
    if (window !== parent) return;
    const activeElement = Object.getOwnPropertyDescriptor(Document.prototype, "activeElement")!.get!;
    let delayedReads = 0;
    // Opaque frames can receive a trusted click before the parent observes their focus.
    Object.defineProperty(document, "activeElement", {get() {
      const active = activeElement.call(document);
      if (active instanceof HTMLIFrameElement && document.documentElement.hasAttribute("data-test-focus-outside-frame"))
        return document.body;
      if (delayedReads < 2 && active instanceof HTMLIFrameElement && navigator.userActivation.isActive) {
        document.documentElement.dataset.testDelayedFrameFocus = String(++delayedReads);
        return document.body;
      }
      return active;
    }});
  });
  let requests = 0;
  page.on("request", request => { if (new URL(request.url()).pathname.endsWith("/actions/open_project_diff")) requests++; });
  const chooser = page.getByRole("dialog",{name:"Choose a project"});
  const button = page.frameLocator('iframe[title="Changes"]').getByRole("button",{name:"Show changes"});
  await page.goto(origin + "/#/extension?id=" + id);
  await page.reload();
  await button.click();
  await expect(chooser).toBeVisible();
  expect(requests).toBe(1);
  await expect(page.locator("html")).toHaveAttribute("data-test-delayed-frame-focus","2");
  await page.reload();
  await expect(button).toBeVisible();
  await button.evaluate(async element => {
    (element as HTMLButtonElement).click();
    await new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done())));
  });
  await expect(chooser).toBeHidden();
  expect(requests).toBe(1);
  await page.locator("html").evaluate(root => root.setAttribute("data-test-focus-outside-frame", ""));
  await button.click();
  await expect(page.frameLocator('iframe[title="Changes"]').getByRole("alert")).toHaveText("Click the control to open its project action.");
  await expect(chooser).toBeHidden();
  expect(requests).toBe(1);
});

test.describe("extension launcher scopes", () => {
  test.use({fixtureAgent:true});

  test("distinguishes same-named views in the toolbar, reply, sidebar and settings", async ({page,workspace}, info) => {
    await page.goto(workspace.url);
    const origin = new URL(page.url()).origin;
    const post = async (path:string, data:unknown) => {
      const response = await page.request.post(origin + "/api/" + path,{data});
      expect(response.ok()).toBeTruthy();
      return response.json();
    };
    const folder = join(workspace.dir,"Fieldwork");
    await mkdir(folder);
    const project = await post("projects", {path:folder});
    const chat = await post("chats", {project_id:project.id, provider:"test", title:"Review field notes"});
    await post("chats/" + chat.id + "/messages", {content:"Read the field notes"});
    const view = (name:string, projectId?:string) => post("extensions", {
      name, kind:"view", scope:projectId ? "project" : "global", project_id:projectId,
      config:{layout:"document", html:"<p>Field notes</p>", placements:["sidebar","toolbar","response","settings"]},
    });
    const global = await view("Notes");
    const local = await view("Notes",project.id);
    await view("Checks");
    const openChat = async () => {
      await page.goto(origin + "/#/chat?id=" + chat.id);
      await expect(page.getByText("hello world", {exact:true}).last()).toBeVisible();
    };
    await openChat();
    await page.reload();
    for (const width of [390,760]) {
      await page.setViewportSize({width,height:800});
      for (const section of [".workbar",".response-actions"]) {
        const area = page.locator(section).last();
        const more = area.getByRole("button",{name:"More toolbar actions"});
        if (section === ".workbar" && (width === 390 || await more.isVisible())) await more.click();
        if (section === ".response-actions") await area.getByLabel("Extension tools",{exact:true}).focus();
        await area.getByLabel("Extension tools",{exact:true}).click();
        const scopedLink = area.getByRole("link",{name:"Notes · Fieldwork",exact:true});
        const workspaceLink = area.getByRole("link",{name:"Notes · Workspace",exact:true});
        await expect(scopedLink).toBeVisible();
        await expect(scopedLink.getByText("Fieldwork",{exact:true})).toBeVisible();
        await expect(workspaceLink.getByText("Workspace",{exact:true})).toBeVisible();
        await expect(scopedLink).toHaveAttribute("href",new RegExp(local.id));
        await expect(workspaceLink).toHaveAttribute("href",new RegExp(global.id));
        await expect(area.getByRole("link",{name:"Checks",exact:true})).toBeVisible();
        const withinViewport = await scopedLink.evaluate(node=>{
          const r = node.getBoundingClientRect();
          return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight &&
            node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
        });
        expect(withinViewport).toBe(true);
        await area.locator(".extension-launch-menu").screenshot({path:info.outputPath(section.slice(1) + "-" + width + ".png")});
        await scopedLink.click();
        await expect(page).toHaveURL(new RegExp(local.id));
        if (section === ".response-actions") {
          await expect(page).toHaveURL(/message=/);
          const query = new URLSearchParams(new URL(page.url()).hash.split("?")[1]);
          const message = query.get("message");
          expect(query.get("chat")).toBe(chat.id);
          await page.reload();
          const back = page.getByRole("link",{name:"Back to chat",exact:true});
          await expect(back).toBeInViewport();
          await back.click();
          await expect(page.locator("[data-message-id='" + message + "']")).toBeInViewport();
          await expect(page).toHaveURL(new RegExp("chat\\?id=" + chat.id + "&message=" + message));
          if (width === 390) {
            const usage = page.getByRole("button", {name:"Usage limits"});
            await usage.click();
            await expect(page.getByRole("region", {name:"Provider quotas"})).toBeVisible();
            await usage.press("Escape");
            await expect(page.getByRole("region", {name:"Provider quotas"})).toHaveCount(0);
          }
        } else {
          await expect(page.getByRole("link",{name:"Back to chat"})).toHaveCount(0);
          await page.goBack();
          await expect(page).toHaveURL(new RegExp("chat\\?id=" + chat.id));
        }
        await openChat();
      }
    }
    await page.setViewportSize({width:1180,height:800});
    const nav = page.getByLabel("Workspace navigation",{exact:true});
    await expect(nav.getByRole("button",{name:"Notes · Workspace",exact:true})).toBeVisible();
    await expect(nav.getByRole("button",{name:"Notes · Fieldwork",exact:true})).toBeVisible();
    await nav.getByRole("button",{name:/^Settings/}).click();
    await page.getByRole("button",{name:"Extensions",exact:true}).click();
    const settings = page.locator(".extension-tools");
    await expect(settings.getByRole("link",{name:"Notes · Workspace",exact:true})).toHaveAttribute("href",new RegExp(global.id));
    await expect(settings.getByRole("link",{name:"Notes · Fieldwork",exact:true})).toHaveAttribute("href",new RegExp(local.id));
    await expect(page.getByRole("switch",{name:"Enable Notes · Workspace",exact:true})).toBeChecked();
    await expect(page.getByRole("switch",{name:"Enable Notes · Fieldwork",exact:true})).toBeChecked();
    await page.getByRole("button",{name:"Remove Notes · Fieldwork",exact:true}).click();
    const confirm = page.getByRole("dialog",{name:"Remove extension"});
    await expect(confirm).toContainText("Remove Notes · Fieldwork?");
    await confirm.getByRole("button",{name:"Cancel"}).click();
  });
});

test.describe("Owner-reviewed follow-up watches", () => {
  test.use({watchFixture:true, fixtureAgent:true});
  test("a follow-up release watch links to its local source, trial evidence and resulting watch", async ({page,workspace},info) => {
    await page.goto(workspace.url);
    const origin = new URL(page.url()).origin;
    const state = async () => (await page.request.get(origin + "/api/state")).json();
    const snapshot = await state();
    const card = snapshot.approvals.find((a: {title:string}) => a.title === "Watch releases from example/envelopes");
    const chat = origin + "/#/chat?id=" + card.chat_id;
    const receipt = page.getByRole("region",{name:card.title,exact:true});
    await page.goto(chat);
    await expect(receipt).toContainText("Every day");
    await receipt.screenshot({path:info.outputPath("followup-watch.png")});
    await receipt.getByRole("link",{name:"README.md:12"}).click();
    const cited = page.getByLabel("Line 12",{exact:true});
    await expect(cited).toHaveText("Upstream: https://github.com/example/envelopes");
    await expect(cited).toBeFocused();
    await page.goto(chat);
    await receipt.getByRole("link",{name:"Candidate envelope check"}).click();
    const measured = page.getByRole("region",{name:"Experiment result"});
    await expect(measured.getByText("13 fixture examples passed.")).toBeVisible();
    await expect(measured.getByText("The original fixture failed.")).toBeHidden();
    await expect(measured.locator('details[data-check-key="candidate/Candidate envelope check"] summary')).toBeFocused();
    await page.goto(origin + "/#/approvals?id=approval-" + card.id);
    await receipt.getByRole("button",{name:"Watch future releases"}).click();
    await expect.poll(async () => (await state()).approvals.find((a:{id:string})=>a.id===card.id)?.status).toBe("approved");
    await page.goto(chat);
    const accepted = (await state()).approvals.find((a:{id:string})=>a.id===card.id);
    await receipt.getByRole("link",{name:"Open watch"}).click();
    await expect(page).toHaveURL(new RegExp(accepted.watch_id));
    await expect(page.getByRole("heading",{name:"Watch envelopes",exact:true})).toBeFocused();

    const ordinary = snapshot.approvals.find((a:{title:string})=>a.title==="Start watch: Weekly release report");
    await page.goto(origin + "/#/chat?id=" + ordinary.chat_id);
    const ordinaryCard = page.getByRole("region",{name:ordinary.title});
    await ordinaryCard.getByRole("button",{name:"Approve local action"}).click();
    await ordinaryCard.getByRole("link",{name:"Open watch"}).click();
    await expect(page.getByRole("heading",{name:"Weekly release report",exact:true})).toBeFocused();
    expect(new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("chat")).toBe(ordinary.chat_id);
  });
  test("changed citations offer an unsent recheck and watch dismissal has two distinct durations", async ({page,workspace}) => {
    await page.goto(workspace.url);
    const origin = new URL(page.url()).origin;
    const state = async () => (await page.request.get(origin + "/api/state")).json();
    const snapshot = await state();
    const runsBefore = snapshot.runs.length;
    const stale = snapshot.approvals.find((a:{title:string})=>a.title === "Watch releases from example/changed");
    await page.goto(origin + "/#/approvals?id=approval-" + stale.id);
    const receipt = page.getByRole("region",{name:stale.title,exact:true});
    await receipt.getByRole("button",{name:"Watch future releases"}).click();
    await expect(page).toHaveURL(new RegExp(stale.chat_id));
    await expect(receipt).toContainText("The cited project file changed");
    const composer = page.getByRole("textbox",{name:"Message",exact:true});
    await composer.fill("Keep my existing note.");
    await receipt.getByRole("button",{name:"Draft a recheck"}).click();
    await expect(composer).toHaveValue(/Keep my existing note\.[\s\S]*Recheck MIGRATION\.md[\s\S]*example\/changed/);
    for (const [repo, status] of [["pause","deferred"],["mute","rejected"]]) {
      const card = snapshot.approvals.find((a:{title:string})=>a.title.endsWith("example/" + repo));
      await page.goto(origin + "/#/chat?id=" + card.chat_id);
      const item = page.getByRole("region",{name:card.title,exact:true});
      if (repo === "mute") await item.getByText("More options",{exact:true}).click();
      await item.getByRole("button",{name:repo==="mute" ? "Don’t suggest this repository again" : "Not now · 1 week"}).click();
      await expect(item).toContainText(repo==="mute" ? "Future suggestions for this repository are muted" : "Eligible for a new suggestion after");
      expect((await state()).approvals.find((a:{id:string})=>a.id===card.id).status).toBe(status);
    }
    const after = await state();
    expect(after.watches.filter((w:{kind:string})=>w.kind==="github_release")).toEqual([]);
    expect(after.runs.length).toBe(runsBefore);
  });
});

test("ordinary feedback learns by default and respects explicit review and off choices after reload", async ({page, workspace}) => {
  await page.goto(workspace.url);
  await page.getByRole("button", {name: /^Settings/}).click();
  await page.getByRole("button", {name: "Memory", exact: true}).click();
  const mode = page.getByRole("combobox", {name: "Learn from feedback"});
  await expect(mode).toHaveValue("auto");
  const changeMode = async (value: "auto" | "off" | "review") => {
    const response = page.waitForResponse(res => res.url().endsWith("/api/preferences") && res.request().method() === "PATCH");
    await mode.selectOption(value);
    const saved = await response;
    expect(saved.ok()).toBe(true);
    const settings = await saved.json();
    expect(settings.auto_save_preferences).toBe(value === "auto");
    expect(settings.suggest_rules).toBe(value !== "off");
    await expect(mode).toHaveValue(value);
  };
  for (const value of ["review", "off", "auto"] as const) {
    await changeMode(value);
    await page.reload();
    await page.getByRole("button", {name: "Memory", exact: true}).click();
    await expect(mode).toHaveValue(value);
  }
});

test("Markdown memory exports, previews an edit, preserves scopes and imports only once", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const api = new URL("/api/", page.url()).href;
  const post = async (route:string, data:Record<string,unknown>) => {
    const response = await page.request.post(api+route, {data});
    expect(response.ok(), await response.text()).toBeTruthy();
    return response.json();
  };
  const chat = await post("chats", {title:"Editorial notes"});
  const original = "In public drafts, write the headline last.";
  const updated = "In public drafts, include a working example before the summary.";
  await post("memories", {content:original, chat_id:chat.id, kind:"preference"});
  await post("memories", {content:"Prepare contributor pull request fixes locally.", workflows:["pull_request"], prepare_pr_fixes:true});
  await page.getByRole("button", {name:/^Settings/}).click();
  await page.getByRole("button", {name:"Memory", exact:true}).click();
  const complete = page.waitForEvent("download");
  await page.getByRole("button", {name:"Export Markdown"}).click();
  const file = await complete;
  expect(file.suggestedFilename()).toMatch(/\.md$/);
  const contents = await readFile((await file.path())!, "utf8");
  expect(contents).toContain(original);
  const dialog = page.getByRole("dialog", {name:"Import Markdown"});
  const open = () => page.getByRole("button", {name:"Import Markdown", exact:true}).click();
  const upload = (markdown:string) => dialog.getByLabel("Memory file").setInputFiles({
    name:"my-rules.md", mimeType:"text/markdown", buffer:Buffer.from(markdown),
  });
  await open();
  await upload(contents.replace("<!-- rule {", "<!-- rule {invalid"));
  await expect(dialog.getByRole("alert")).toContainText(/memory markdown/i);
  await expect(dialog.getByRole("button", {name:"Import rules"})).toBeDisabled();
  const edited = contents.replace(original, updated);
  await upload(edited);
  await expect(dialog).toContainText("0 to add, 1 to update, 1 unchanged.");
  await expect(dialog).toContainText("1 rule authorizes agents to prepare fixes");
  await dialog.getByText("View file contents").click();
  await expect(dialog.locator("pre")).toContainText(updated);
  await dialog.getByRole("button", {name:"Cancel"}).click();
  await expect(page.getByRole("list", {name:"Saved rules"})).toContainText(original);
  await open();
  await upload(edited);
  await dialog.getByRole("button", {name:"Import rules"}).click();
  await expect(page.getByRole("status", {name:"Memory import result"})).toContainText("0 added, 1 updated, 1 unchanged.");
  const rule = page.getByRole("listitem").filter({hasText:updated});
  await expect(rule).toContainText("Editorial notes");
  await open();
  await upload(edited);
  await expect(dialog).toContainText("2 rules already match.");
  await dialog.getByRole("button", {name:"Done"}).click();
  const rows = await (await page.request.get(api+"memories")).json();
  expect(rows).toHaveLength(2);
  expect(rows.find((row:{content:string}) => row.content===updated)).toMatchObject({chat_id:chat.id, revision:2});
});

test("Markdown import maps foreign project and chat rules and gives ordinary notes a scope", async ({page, workspace}) => {
  await page.goto(workspace.url);
  const api = new URL("/api/", page.url()).href;
  const path = join(workspace.dir, "Local package");
  await mkdir(path);
  const project = await (await page.request.post(api+"projects", {data:{path}})).json();
  const chat = await (await page.request.post(api+"chats", {data:{title:"Local triage", project_id:project.id}})).json();
  const markdown = execFileSync(python, ["-c", [
    "from pathlib import Path",
    "import sys",
    "sys.path.insert(0,'tests')",
    "from test_core_api import client, post",
    "root = Path(sys.argv[1])",
    "folder = root / 'Upstream package'",
    "folder.mkdir()",
    "with client(root / 'foreign-state') as http:",
    "    project = post(http, '/projects', {'path': str(folder)})",
    "    chat = post(http, '/chats', {'title':'Upstream triage'})",
    "    post(http, '/memories', {'project_id':project['id'], 'content':'Measure warm package installs.'})",
    "    post(http, '/memories', {'chat_id':chat['id'], 'content':'Use a two-column incident log.'})",
    "    exported = http.get('/api/memories/export')",
    "    exported.raise_for_status()",
    "    print(exported.json()['markdown'])",
  ].join("\n"), workspace.dir], {cwd: root, encoding:"utf8"});
  await page.getByRole("button", {name:/^Settings/}).click();
  await page.getByRole("button", {name:"Memory", exact:true}).click();
  const open = () => page.getByRole("button", {name:"Import Markdown", exact:true}).click();
  await open();
  const dialog = page.getByRole("dialog", {name:"Import Markdown"});
  const apply = dialog.getByRole("button", {name:"Import rules"});
  const upload = (source:string) => dialog.getByLabel("Memory file").setInputFiles({
    name:"rules.md", mimeType:"text/markdown", buffer:Buffer.from(source),
  });
  await upload(markdown);
  await expect(apply).toBeDisabled();
  await dialog.getByLabel("Destination for Upstream package").selectOption(project.id);
  await expect(apply).toBeDisabled();
  await dialog.getByLabel("Destination for Upstream triage").selectOption(chat.id);
  await expect(dialog).toContainText("2 to add");
  await apply.click();
  await expect(page.getByRole("status", {name:"Memory import result"})).toContainText("2 added, 0 updated");
  const rules = page.getByRole("list", {name:"Saved rules"});
  await expect(rules.getByRole("listitem").filter({hasText:"warm package"})).toContainText("Local package");
  await expect(rules.getByRole("listitem").filter({hasText:"incident log"})).toContainText("Local triage");

  const note = "# Benchmarks\n\n- Also measure a fresh install with no caches.";
  await open();
  await upload(note);
  const destination = dialog.getByRole("combobox", {name:/Destination for/});
  await expect(apply).toBeDisabled();
  await destination.selectOption("project:"+project.id);
  await expect(dialog).toContainText("1 to add");
  await apply.click();
  await expect(rules.getByRole("listitem").filter({hasText:"fresh install"})).toContainText("Local package");
  const imported = await (await page.request.get(api+"memories")).json();
  expect(imported).toHaveLength(3);
  expect(imported.find((item:{content:string})=> item.content.includes("incident log"))).toMatchObject({chat_id:chat.id, project_id:project.id});
  expect(imported.find((item:{content:string})=> item.content===note)).toMatchObject({kind:"note", chat_id:null, project_id:project.id});
});

test.describe("Independent feedback receipts", () => {
  test.use({memoryFixture:true});
  test("Undo restores a corrected rule and retires a second save independently", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const api = new URL("/api/", page.url()).href;
    const {chats} = await (await page.request.get(api+"state")).json();
    const chat = chats.find((item:{title:string})=> item.title==="Weekly work log");
    await page.goto(new URL("/#/chat?id=" + chat.id, page.url()).href);
    const change = page.getByRole("button", {name:"Undo rule change"});
    const save = page.getByRole("button", {name:"Undo saved rule"});
    await expect(change.locator("..")).toContainText("group work log entries by week");
    await expect(save.locator("..")).toContainText("public articles");
    await change.click();
    await expect(change).toHaveCount(0);
    await expect(save).toBeVisible();
    let rules = await (await page.request.get(api+"memories")).json();
    expect(rules.find((row:{chat_id?:string})=>row.chat_id===chat.id)).toMatchObject({active:true, content:"Group entries by month."});
    await save.click();
    await expect(save).toHaveCount(0);
    await page.reload();
    await expect(change).toHaveCount(0);
    await expect(save).toHaveCount(0);
    rules = await (await page.request.get(api+"memories")).json();
    expect(rules.filter((row:{active:boolean;chat_id?:string})=>row.active && (row.chat_id===chat.id || !row.chat_id))
      .map((row:{content:string})=>row.content)).toEqual(["Group entries by month."]);
  });

  test("an old Undo receipt can only retire the original rule revision", async ({page, workspace}) => {
    await page.goto(workspace.url);
    const api = new URL("/api/", page.url()).href;
    const {chats} = await (await page.request.get(api+"state")).json();
    const chat = chats.find((item:{title:string})=> item.title==="Historical save");
    const rows = await (await page.request.get(api+"memories")).json();
    const rule = rows.find((item:{chat_id:string})=> item.chat_id===chat.id);
    await page.goto(new URL("/#/chat?id=" + chat.id, page.url()).href);
    const undo = page.getByRole("button", {name:"Undo saved rule"});
    await expect(undo).toBeVisible();
    const endpoint = api+"memories/"+rule.id;
    await page.route(endpoint, async route => {
      if (route.request().method() !== "PATCH") return route.continue();
      expect(route.request().postDataJSON()).toEqual({active:false, expected_revision:1});
      expect((await page.request.patch(endpoint, {data:{content:"Show percentages too.", expected_revision:1}})).ok()).toBe(true);
      await route.continue();
    });
    const stale = page.waitForResponse(r=>r.url()===endpoint && r.request().method()==="PATCH");
    await undo.click();
    expect((await stale).status()).toBe(409);
    expect(await (await page.request.get(endpoint)).json()).toMatchObject({content:"Show percentages too.", active:true, revision:2});
    await page.reload();
    await expect(page.getByText("Save my counts rule.",{exact:true})).toBeVisible();
    await expect(undo).toHaveCount(0);
  });
});

test.describe("Side conversations", () => {
  test.use({fixtureAgent:true});
  test("keeps the compact surface menu inside the side chat", async ({workspace,page}, info) => {
    await page.emulateMedia({colorScheme:"dark"});
    await page.goto(workspace.url);
    const response = await page.request.post(new URL("/api/chats", page.url()).href, {data:{title:"Five-minute Chaathans tour on Windows",provider:"test"}});
    const {id} = await response.json();
    await page.goto(new URL("#/chat?id=" + id, page.url()).href);
    await page.getByRole("button",{name:"Open side chat",exact:true}).click();
    await expect(page.getByRole("textbox",{name:"Side message"})).toBeVisible();
    await page.getByRole("separator",{name:"Inspector width"}).press("Home");
    await expect(page.getByRole("heading",{name:"Side chat",exact:true})).toBeVisible();
    const trigger = page.getByRole("button",{name:"Open a surface"});
    await trigger.click();
    const menu = page.getByRole("menu",{name:"Workspace surfaces"});
    await expect(menu).toBeInViewport({ratio:1});
    await page.locator(".inspector-side").screenshot({path:info.outputPath("side-chat-menu.png")});
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await page.setViewportSize({width:390,height:360});
    await trigger.click();
    await expect(menu).toBeInViewport({ratio:1});
    await expect(menu.getByRole("menuitem",{name:"Side chat"})).toBeFocused();
    await page.getByRole("menuitem",{name:"Activity"}).click();
    await expect(page.getByRole("heading",{name:"Activity",exact:true})).toBeVisible();
  });
  test("slash command opens and reuses the side chat without steering the running main task", async ({workspace,page}) => {
    await page.goto(workspace.url);
    const endpoint = (path:string) => new URL("/api/" + path, page.url()).href;
    const parent = await (await page.request.post(endpoint("chats"), {data:{title:"Trace the regression",provider:"test"}})).json();
    const original = "Trace the regression. wait here";
    const main = await (await page.request.post(endpoint("chats/" + parent.id + "/messages"), {data:{content:original}})).json();
    const parentUrl = new URL("#/chat?id=" + parent.id, page.url()).href;
    await page.goto(parentUrl);
    const composer = page.getByRole("textbox", {name:"Message",exact:true});
    const side = page.getByRole("region", {name:"Side conversation"});
    const sideComposer = side.getByRole("textbox", {name:"Side message"});

    await composer.fill("/");
    const [opened] = await Promise.all([
      page.waitForResponse(r => r.url() === endpoint("chats/" + parent.id + "/side-chat") && r.ok()),
      page.getByRole("listbox", {name:"Chat commands"}).getByRole("option", {name:/^\/side\b.*Chaathans/i}).click(),
    ]);
    const child = await opened.json();
    await expect(sideComposer).toBeFocused();
    await expect(composer).toHaveValue("");
    const readChat = async (id:string) => (await page.request.get(endpoint("chats/" + id))).json();
    const userMessages = async (id:string) => (await readChat(id)).messages
      .filter((m:{role:string}) => m.role === "user").map((m:{content:string}) => m.content);
    expect(child.parent_chat_id).toBe(parent.id);
    expect(await userMessages(child.id)).toEqual([]);
    await sideComposer.fill("A separate unsent draft");
    const close = page.getByRole("button", {name:"Close inspector"});
    await close.click();
    await composer.fill("/side");
    await composer.press("Enter");
    await expect(sideComposer).toBeFocused();
    await expect(sideComposer).toHaveValue("A separate unsent draft");
    await close.click();

    const question = "Which test reproduces this regression?";
    await composer.fill("/side-chat " + question);
    await composer.press("Enter");
    await expect(side.getByText("hello world", {exact:true})).toBeVisible();
    await expect(sideComposer).toHaveValue("A separate unsent draft");
    await expect(composer).toHaveValue("");
    await expect(page).toHaveURL(parentUrl);
    expect(await userMessages(child.id)).toEqual([question]);
    expect(await userMessages(parent.id)).toEqual([original]);
    const parentDetail = await readChat(parent.id);
    expect(parentDetail.runs.map((r:{id:string;status:string}) => [r.id,r.status])).toEqual([[main.run.id,"running"]]);
  });
  test("slash command from a new project chat sends only to its side chat", async ({workspace,page}) => {
    await page.goto(workspace.url);
    const endpoint = (path:string) => new URL("/api/" + path, page.url()).href;
    const folder = join(workspace.dir, "sample-project");
    await mkdir(folder);
    const project = await (await page.request.post(endpoint("projects"), {data:{path:folder}})).json();
    expect((await page.request.patch(endpoint("preferences"), {data:{provider:"test",model:"fixture-small"}})).ok()).toBe(true);
    await page.goto(new URL("#/new?project=" + project.id, page.url()).href);
    await page.reload();

    const question = "What does this project use for packaging?";
    const composer = page.getByRole("textbox", {name:"Message",exact:true});
    await composer.fill("/side " + question);
    const [opened] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname.endsWith("/side-chat") && r.ok()),
      composer.press("Enter"),
    ]);
    const child = await opened.json();
    const pane = page.getByRole("region", {name:"Side conversation"});
    await expect(pane.getByText("hello world", {exact:true})).toBeVisible();
    const parent = await (await page.request.get(endpoint("chats/" + child.parent_chat_id))).json();
    expect(parent).toMatchObject({project_id:project.id,messages:[],runs:[]});
    expect(child).toMatchObject({project_id:parent.project_id,provider:parent.provider,model:parent.model});
    expect(new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id")).toBe(parent.id);

    const detail = await (await page.request.get(endpoint("chats/" + child.id))).json();
    expect(detail.runs).toMatchObject([{provider:"test",model:"fixture-small",status:"completed"}]);
    expect(detail.messages.filter((m:{role:string}) => m.role === "user").map((m:{content:string}) => m.content)).toEqual([question]);
    await pane.getByRole("button", {name:"Open side chat in main view"}).click();
    await composer.fill("/");
    const commands = page.getByRole("listbox", {name:"Chat commands"});
    await expect(commands.getByRole("option", {name:/^\/goal\b.*Chaathans/i})).toBeVisible();
    await expect(commands.getByRole("option", {name:/^\/side\b.*Chaathans/i, disabled:false})).toHaveCount(0);
  });
  test("a rejected side question is saved before a slow parent opens without stealing side focus", async ({workspace,page}) => {
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    await page.request.patch(host+"/api/preferences",{data:{provider:"test"}});
    await page.reload();
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    await page.route("**/api/chats/*/messages", r => r.fulfill({status:503,json:{detail:"Temporary send failure"}}));
    await page.route(/\/api\/chats\/[^/]+$/, async route => {
      const parentId = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id");
      if (parentId && route.request().url().endsWith("/"+parentId)) await pending;
      await route.continue();
    });
    const command = "/side Check the trace";
    const composer = page.getByRole("textbox",{name:"Message",exact:true});
    const side = page.getByRole("textbox",{name:"Side message"});
    try {
      await composer.fill(command);
      await composer.press("Enter");
      await expect(page.getByText("Opening chat…",{exact:true})).toBeVisible();
      const parent = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id");
      expect.soft(await page.evaluate(id => localStorage.getItem("chaathans.draft."+id),parent)).toBe(command);
      await side.fill("Keep typing here");
    } finally { release(); }
    await expect(composer).toHaveValue(command);
    await expect(side).toBeFocused();
  });

  test("a rejected side question in a new chat can be retried once from its saved draft", async ({workspace,page}) => {
    await page.setViewportSize({width:390,height:780});
    await page.goto(workspace.url);
    const endpoint = (path:string) => new URL("/api/" + path, page.url()).href;
    expect((await page.request.patch(endpoint("preferences"), {data:{provider:"test"}})).ok()).toBe(true);
    await page.reload();
    const question = "Which dependency introduced this exception?";
    const command = "/side " + question;
    const attempts:string[] = [];
    await page.route("**/api/chats/*/messages", r => {
      if (r.request().method() !== "POST") return r.continue();
      attempts.push(r.request().url());
      if (attempts.length === 1) return r.fulfill({status:503,json:{detail:"Temporary send failure"}});
      return r.continue();
    });
    const composer = page.getByRole("textbox", {name:"Message",exact:true});
    const pane = page.getByRole("region", {name:"Side conversation"});
    await composer.fill(command);
    await composer.press("Enter");
    await expect(page.getByText("Temporary send failure", {exact:true})).toBeVisible();
    await expect(pane.getByRole("textbox", {name:"Side message"})).toBeVisible();
    await page.getByRole("button", {name:"Close inspector"}).click();
    await expect(composer).toHaveValue(command);
    const parentId = new URLSearchParams(new URL(page.url()).hash.split("?")[1]).get("id");
    expect(parentId).toBeTruthy();
    await page.reload();
    await expect(composer).toHaveValue(command);
    // Saved text can appear while the chat and its attachments are still loading.
    await expect(composer).toBeEditable();
    await composer.press("Enter");
    await expect(pane.getByText("hello world", {exact:true})).toBeVisible();
    expect(attempts).toHaveLength(2);
    expect(attempts[1]).toBe(attempts[0]);
    const child = await (await page.request.get(attempts[1].replace(/\/messages$/, ""))).json();
    expect(child.parent_chat_id).toBe(parentId);
    expect(child.runs).toMatchObject([{status:"completed"}]);
    expect(child.messages.filter((m:{role:string}) => m.role === "user").map((m:{content:string}) => m.content)).toEqual([question]);
    const parent = await (await page.request.get(endpoint("chats/" + parentId))).json();
    expect(parent).toMatchObject({messages:[],runs:[]});
  });
  test("slash question waits behind a busy side turn and leaves the main turn running", async ({workspace,page}) => {
    await page.goto(workspace.url);
    const endpoint = (path:string) => new URL("/api/" + path, page.url()).href;
    const post = async (path:string, data:object) => {
      const response = await page.request.post(endpoint(path), {data});
      expect(response.ok()).toBe(true);
      return response.json();
    };
    const parent = await post("chats", {provider:"test",title:"Main work"});
    const main = await post("chats/" + parent.id + "/messages", {content:"Run main checks. wait here"});
    const child = await post("chats/" + parent.id + "/side-chat", {});
    const first = await post("chats/" + child.id + "/messages", {content:"Inspect the dependency. wait here"});
    const chatDetail = async (id:string) => (await page.request.get(endpoint("chats/" + id))).json();
    await expect.poll(async () => (await chatDetail(child.id)).runs[0].status).toBe("running");
    await page.goto(new URL("#/chat?id=" + parent.id, page.url()).href);
    const composer = page.getByRole("textbox", {name:"Message",exact:true});
    const question = "Summarize the dependency findings.";
    await composer.fill("/side " + question);
    await composer.press("Enter");
    const pane = page.getByRole("region", {name:"Side conversation"});
    await expect(pane.getByRole("textbox", {name:"Side message"})).toBeVisible();
    const statuses = async () => (await chatDetail(child.id)).runs.map((r:{status:string}) => r.status).sort();
    await expect.poll(statuses).toEqual(["queued","running"]);
    const mainDetail = await chatDetail(parent.id);
    expect(mainDetail.runs).toMatchObject([{id:main.run.id,status:"running"}]);
    expect(mainDetail.messages.some((m:{content:string}) => m.content.includes(question))).toBe(false);
    await post("runs/" + first.run.id + "/cancel", {});
    await expect.poll(statuses).toEqual(["cancelled","completed"]);
    await expect(pane.getByText("hello world", {exact:true})).toBeVisible();
    expect((await chatDetail(parent.id)).runs).toMatchObject([{id:main.run.id,status:"running"}]);
  });
  test("keeps the side draft focused while the main chat opens a browser or starts a terminal", async ({workspace,page}) => {
    await page.addInitScript(() => {
      let browser: ((data:unknown)=>void)|undefined, terminal: ((data:unknown)=>void)|undefined;
      const fixture = {ready:"", started:"",
        open:(chat_id:string) => browser?.({chat_id,id:"browse",url:"https://example.org/",action:"open"}),
        run:(chat_id:string) => terminal?.({chat_id,id:"cmd",action:"show_cwd",label:"Working directory",private_input:false})};
      Object.assign(window,{sideTools:fixture,chaathansDesktop:{platform:"linux",
        onBrowserRequest:(cb:typeof browser) => {browser=cb; return ()=>{browser=undefined;};},
        acceptBrowserRequest:async()=>true, website:async()=>{}, browserRequestReady:async(id:string)=>{fixture.ready=id;},
        setTerminalChat:async()=>{}, onTerminalRequest:(cb:typeof terminal)=>{terminal=cb;return ()=>{terminal=undefined;};},
        startAgentTerminal:async(id:string)=>{fixture.started=id;return {id:"fixture-shell"};},
        readShell:async()=>({data:"",ended:true,exitCode:0}),writeShell:async()=>{},closeShell:async()=>{}, detachAgentTerminal:async()=>{},
      }});
    });
    await page.goto(workspace.url);
    const response=await page.request.post(new URL("/api/chats",page.url()).href,{data:{title:"Main task"}});
    const {id}=await response.json();
    await page.goto(new URL("#/chat?id="+id,page.url()).href);
    await page.getByRole("button",{name:"Open side chat",exact:true}).click();
    const draft=page.getByRole("textbox",{name:"Side message"});
    await draft.fill("Keep this question here");
    await page.evaluate(id=>(window as any).sideTools.open(id),id);
    await expect.poll(()=>page.evaluate(()=>(window as any).sideTools.ready)).toBe("browse");
    await page.evaluate(id=>(window as any).sideTools.run(id),id);
    await expect.poll(()=>page.evaluate(()=>(window as any).sideTools.started)).toBe("cmd");
    await expect(draft).toBeFocused();
    await expect(draft).toHaveValue("Keep this question here");
  });
  test("keeps the main turn and draft independent while the side pane resizes and reopens", async ({workspace,page}, info) => {
    await page.goto(workspace.url);
    const endpoint = (path:string) => new URL("/api/" + path, page.url()).href;
    const folder = join(workspace.dir, "sample-sdk");
    await mkdir(folder);
    const project = await (await page.request.post(endpoint("projects"), {data:{path:folder}})).json();
    const parent = await (await page.request.post(endpoint("chats"), {data:{project_id:project.id,title:"Investigate terminal output",provider:"test"}})).json();
    const main = await (await page.request.post(endpoint("chats/"+parent.id+"/messages"), {data:{content:"Trace the output in our sample SDK. wait here"}})).json();
    await page.goto(new URL("#/chat?id=" + parent.id, page.url()).href);
    await page.getByRole("textbox",{name:"Message",exact:true}).fill("Unsent main question");
    async function openSide() {
      await page.getByRole("button",{name:"Open a surface",exact:true}).click();
      await page.getByRole("menuitem",{name:"Side chat",exact:true}).click();
      await expect(page.getByRole("textbox",{name:"Side message"})).toBeVisible();
    }
    await openSide();
    const pane = page.getByRole("region",{name:"Side conversation"});
    const field = pane.getByRole("textbox",{name:"Side message"});
    await field.fill("Why did Click separate byte output from text output?");
    await field.press("Enter");
    await expect(pane.getByText("hello world",{exact:true})).toBeVisible();
    expect((await (await page.request.get(endpoint("runs/"+main.run.id))).json()).status).toBe("running");
    const child = await (await page.request.post(endpoint("chats/"+parent.id+"/side-chat"))).json();
    await field.fill("Study a second detail. wait here");
    await field.press("Enter");
    const stop = pane.getByRole("button",{name:"Stop side turn",exact:true});
    await expect(stop).toBeVisible();
    await field.fill("Answer after this side turn");
    await pane.getByRole("button",{name:"Queue side message",exact:true}).click();
    const sideStatuses = async () => {
      const chat = await (await page.request.get(endpoint("chats/"+child.id))).json();
      return chat.runs.map((r:{status:string}) => r.status).sort();
    };
    await expect.poll(sideStatuses).toEqual(["completed","queued","running"]);
    await stop.click();
    await expect.poll(sideStatuses).toEqual(["cancelled","completed","completed"]);
    expect((await (await page.request.get(endpoint("runs/"+main.run.id))).json()).status).toBe("running");
    await field.fill("Unsent side question");
    await page.getByRole("separator",{name:"Inspector width"}).press("Home");
    await expect(page.getByRole("separator",{name:"Inspector width"})).toHaveAttribute("aria-valuenow","320");
    await field.click();
    await page.screenshot({path:info.outputPath("side-chat-narrow-dock.png")});
    const views = [{width:1680,height:900},{width:900,height:600},{width:879,height:600},{width:390,height:780},{width:320,height:568}];
    for (const size of views) {
      await page.setViewportSize(size);
      await expect(field).toHaveValue("Unsent side question");
      await expect(pane).toBeVisible();
      const title = page.locator(".inspector-heading h2:visible");
      await expect(title).toHaveText("Side chat");
      await expect.poll(() => title.evaluate(el => el.scrollWidth <= el.clientWidth+1)).toBe(true);
      await expect.poll(() => pane.evaluate(el => {
        const rect=el.getBoundingClientRect(), field=el.querySelector("textarea")!.getBoundingClientRect();
        return rect.width > 0 && rect.left >= -1 && rect.right <= window.innerWidth+1 && field.bottom <= window.innerHeight+1 &&
          document.documentElement.scrollWidth <= window.innerWidth+1 && el.scrollWidth <= el.clientWidth+1;
      })).toBe(true);
    }
    await page.screenshot({path:info.outputPath("side-chat-phone.png")});
    await page.setViewportSize({width:1320,height:780});
    await page.getByRole("separator",{name:"Inspector width"}).press("ArrowLeft");
    await page.getByRole("separator",{name:"Inspector width"}).press("ArrowLeft");
    await field.click();
    await page.screenshot({path:info.outputPath("side-chat-desktop.png")});
    await page.getByRole("button",{name:"Close inspector"}).click();
    await expect(page.getByRole("textbox",{name:"Message",exact:true})).toHaveValue("Unsent main question");
    await page.reload();
    await openSide();
    await expect(field).toHaveValue("Unsent side question");
    await expect(pane.getByText("hello world",{exact:true}).last()).toBeVisible();
    await pane.getByRole("button",{name:"Open side chat in main view"}).click();
    await expect(page.getByRole("textbox",{name:"Message",exact:true})).toHaveValue("Unsent side question");
    expect(new URL(page.url()).hash).not.toContain(parent.id);
  });
});

test("Settings search focuses the limit editor and switching sections preserves unsaved personality edits", async ({page,workspace}) => {
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  const search = page.getByRole("combobox",{name:"Find a setting"});
  const textInset = () => search.evaluate(input => {
    const icon = input.parentElement!.querySelector("svg")!;
    return input.getBoundingClientRect().left + parseFloat(getComputedStyle(input).paddingLeft) - icon.getBoundingClientRect().right;
  });
  expect(await textInset()).toBeGreaterThanOrEqual(4);
  async function find(text:string) {
    await search.fill(text);
    await search.press("Enter");
  }
  for (const title of ["Desktop notifications", "Screen Recording", "Read visible text", "Global shortcut"]) {
    await search.fill(title);
    await expect(page.getByText("No matching settings")).toBeVisible();
  }
  await find("daily cap");
  await expect(page.getByRole("combobox",{name:"At once"})).toBeFocused();
  await expect(page.getByRole("combobox",{name:"Per day"})).toHaveValue("0");
  const draft = page.getByRole("textbox",{name:"Agent personality"});
  await draft.fill("Keep each answer short.");
  await page.evaluate(() => location.hash = "#/projects");
  await expect(search).toHaveCount(0);
  await page.evaluate(() => location.hash = "#/settings");
  await find("color mode");
  await expect(draft).toHaveCount(0);
  await page.setViewportSize({width:390,height:740});
  await find("personality");
  await expect(draft).toBeFocused();
  await expect(draft).toHaveValue("Keep each answer short.");
  await expect(search).toBeInViewport();
  expect(await textInset()).toBeGreaterThanOrEqual(4);
  await page.getByRole("button",{name:"Discard",exact:true}).click();
  await expect(draft).toHaveValue("");
  await draft.fill("Show test results.");
  await page.getByRole("button",{name:"Save personality"}).click();
  await expect(page.getByText("Unsaved changes")).toHaveCount(0);
  await draft.press("End");
  await draft.pressSequentially(" Include errors.");
  await expect(draft).toHaveValue("Show test results. Include errors.");
  await page.reload();
  await find("agent personality");
  await expect(draft).toHaveValue("Show test results.");
});

test("built-in palettes follow system mode and custom theme chat previews match applied colors", async ({page,workspace},info) => {
  test.setTimeout(90000);
  await page.goto(workspace.url);
  const root = page.locator("html");
  await page.getByRole("button",{name:/^Settings/}).click();
  const palettes = page.getByRole("group",{name:"Color palette",exact:true});
  async function checkContrast() {
    const failures = await root.evaluate(node => {
      const style = getComputedStyle(node);
      function luminance(key:string) {
        const value = style.getPropertyValue("--"+key).trim();
        const rgb = [1,3,5].map(i => parseInt(value.slice(i,i+2),16)/255);
        return rgb.reduce((l,c,i)=>l+[.2126,.7152,.0722][i]*(c<=.04045?c/12.92:((c+.055)/1.055)**2.4),0);
      }
      const errors:string[] = [];
      function check(a:string,b:string,min=4.5) {
        const x = luminance(a), y = luminance(b);
        if (!((Math.max(x,y)+.05)/(Math.min(x,y)+.05) >= min)) errors.push(a+" on "+b);
      }
      for (const bg of ["bg","sidebar","surface","select","bubble"]) {
        for (const ink of ["text","muted","accent","ok","danger","warning","decline","merged","unread","active"])
          check(ink,bg,["select","bubble"].includes(bg) && !["text","muted"].includes(ink) ? 3 : 4.5);
      }
      check("plus","plusbg"); check("minus","minusbg"); check("accent","hunk"); check("on-accent","accent");
      if (node.getAttribute("data-palette") === "custom") {
        check("bubble","bg",1.08);
        check("select","sidebar",1.16);
      }
      return errors;
    });
    expect(failures).toEqual([]);
  }
  for (const name of ["Iris","Tide","Slate"]) {
    await palettes.getByRole("button",{name,exact:true}).click();
    await expect(root).toHaveAttribute("data-palette",name.toLowerCase());
    for (const mode of ["dark","light"] as const) {
      await page.emulateMedia({colorScheme:mode});
      await expect(root).toHaveAttribute("data-theme",mode);
      await expect(root).toHaveCSS("--warning",mode === "dark" ? "#edbd79" : "#925207");
      await checkContrast();
      await page.screenshot({path:info.outputPath(name+"-"+mode+".png")});
    }
  }
  await page.reload();
  await expect(root).toHaveAttribute("data-palette","slate");
  await page.getByRole("button",{name:"Create in chat"}).click();
  const prompts = [
    "Give Chaathans a graphite theme with a mint accent.",
    "Use a light theme with a white background and a white accent",
    "Make a theme with background #00ff00 and accent #ffff00",
    "Give Chaathans a theme with background #ff00ff and accent #ff00ff",
    "Make a forest theme with a navy accent",
  ];
  for (const [i,prompt] of prompts.entries()) {
    const input = page.getByLabel("Message",{exact:true});
    await input.fill(prompt);
    await page.getByRole("button",{name:"Send message"}).click();
    const apply = page.getByRole("button",{name:"Apply to workspace",exact:true});
    await expect(apply).toBeVisible();
    const preview = page.locator(".action-card").filter({has:apply}).locator(".palette-preview");
    // The optimistic chat row can be replaced by the host response between
    // locating the card and reading it. Sample all colors in one DOM pass.
    let expected: string[] = [];
    await expect.poll(async () => {
      expected = await preview.evaluateAll(cards => cards.flatMap(el => [
        getComputedStyle(el).backgroundColor, getComputedStyle(el.querySelector("strong")!).color,
        ...Array.from(el.querySelectorAll(".palette-selection, .palette-message"), sample => getComputedStyle(sample).backgroundColor),
      ]));
      return expected;
    }).toEqual(Array(4).fill(expect.stringMatching(/^rgb\(/)));
    await apply.click();
    await expect(apply).toHaveCount(0);
    await expect(root).toHaveAttribute("data-palette","custom");
    await expect(root).toHaveCSS("background-color",expected[0]);
    await expect.poll(()=>root.evaluate(el=>{
      const probe = document.createElement("span");
      probe.style.color="var(--accent)";
      el.appendChild(probe);
      const color=getComputedStyle(probe).color;
      probe.remove();
      return color;
    })).toEqual(expected[1]);
    await expect(page.locator('.sidebar .side-row[aria-current="page"]').first()).toHaveCSS("background-color",expected[2]);
    await expect(page.locator(".message.user").last()).toHaveCSS("background-color",expected[3]);
    await checkContrast();
    await page.screenshot({path:info.outputPath("custom-"+i+".png")});
  }
  await page.getByRole("button",{name:/^Settings/}).click();
  await palettes.getByRole("button",{name:"Classic"}).click();
  await expect(root).toHaveAttribute("data-palette","classic");
  await expect(root).toHaveCSS("background-color","rgb(0, 0, 0)");
  await page.getByRole("button",{name:"Restore theme"}).click();
  await expect(root).toHaveAttribute("data-palette","custom");
  await checkContrast();
});

scrollTest("history dots follow a 210-turn chat when the older messages arrive late",async({page,workspace},info)=>{
  await page.goto(workspace.url);
  const api = new URL("/api/",page.url()).href;
  const chat = await (await page.request.post(api+"chats",{data:{title:"Release checks"}})).json();
  const messages = Array.from({length:420},(_,i)=>({
    id:"local-"+i,role:i%2 ? "assistant":"user",created_at:new Date(1700000000000+i*1000).toISOString(),
    content:i%2 ? "Reviewed the changes and ran the checks." : "Review item "+(i/2+1),
  }));
  let fullHistory = false;
  await page.route("**/api/chats/"+chat.id, async route=>{
    if (fullHistory) await new Promise(resolve=>setTimeout(resolve,650));
    await route.fulfill({json:{...chat,messages:fullHistory ? messages : messages.slice(-12),runs:[]}});
  });
  await page.goto(new URL("#/chat?id="+chat.id,page.url()).href);
  const nav = page.getByRole("navigation",{name:"Chat history"});
  await expect(nav.getByRole("button",{name:/Turn 6 of 6/})).toBeVisible();
  fullHistory = true;
  const first = nav.getByRole("button",{name:/Turn 1 of 210/});
  await expect(first).toBeVisible({timeout:15000});
  const idleDot = nav.locator(".history-dot:not([aria-current])").first();
  await expect.poll(()=>idleDot.evaluate(el=>getComputedStyle(el,"::after").backgroundColor)).toMatch(/^rgb\(/);
  if (await page.evaluate(()=>matchMedia("(pointer:coarse), (hover:none), (any-pointer:coarse)").matches)) {
    const box = await first.boundingBox();
    expect(box!.width).toBeGreaterThanOrEqual(44);
    expect(box!.height).toBeGreaterThanOrEqual(44);
  }
  await first.click();
  const earliest = page.locator('[data-message-id="local-0"]');
  await expect(earliest).toBeInViewport();
  await expect(earliest).toBeFocused();
  await expect(nav.locator("[aria-current]")).toHaveCount(1);
  await page.getByRole("button",{name:"Jump to latest"}).click();
  await expect(page.locator('[data-message-id="local-419"]')).toBeInViewport();
  await expect(nav.getByRole("button",{name:/Turn 210 of 210/})).toHaveAttribute("aria-current","location");
  await page.screenshot({path:info.outputPath("live-thread.png")});
});

test.describe("sidebar chat actions on touch screens",()=>{
  test.use({hasTouch:true});
  test("the action target clears chat text and opens with a tap",async({page,workspace})=>{
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    await page.request.post(host+"/api/chats",{data:{title:"Touch meeting notes"}});
    await page.reload();
    const row = page.locator(".sidebar-pin-row").filter({hasText:"Touch meeting notes"});
    const actions = row.getByRole("button",{name:"Chat actions for Touch meeting notes"});
    await expect(actions).toBeVisible();
    const hit = await actions.boundingBox();
    expect(hit!.width).toBeGreaterThanOrEqual(44);
    expect(hit!.height).toBeGreaterThanOrEqual(44);
    const padding = await row.locator(".chat-tree-row").evaluate(el=>parseFloat(getComputedStyle(el).paddingInlineEnd));
    expect(padding).toBeGreaterThanOrEqual(hit!.width+2);
    await actions.tap();
    await expect(page.getByRole("menuitem",{name:/Rename chat/})).toBeVisible();
  });

  test("Compact mode keeps the touchscreen's actions and history dots tappable with a primary mouse",async({page,workspace})=>{
    // Playwright's touch emulation makes touch primary. Simulate a laptop's
    // mouse as primary while keeping the real emulated any-pointer and taps.
    await page.addInitScript(()=>{
      const hybrid = (query:string)=>query
        .replace(/\((pointer:\s*fine|hover:\s*hover)\)/g,"(min-width:0px)")
        .replace(/\((pointer:\s*coarse|hover:\s*none)\)/g,"(width:0px)");
      const media = window.matchMedia.bind(window);
      window.matchMedia = query=>media(hybrid(query));
      function simulateMouse(rules:CSSRuleList) {
        for (const rule of rules) {
          if (rule instanceof CSSMediaRule) rule.media.mediaText = hybrid(rule.media.mediaText);
          if ("cssRules" in rule && rule.cssRules instanceof CSSRuleList) simulateMouse(rule.cssRules);
        }
      }
      window.addEventListener("load",()=>{
        for (const sheet of document.styleSheets) simulateMouse(sheet.cssRules);
      });
    });
    await page.goto(workspace.url);
    const host = new URL(page.url()).origin;
    await page.request.patch(host+"/api/preferences",{data:{interface_density:"compact"}});
    const path = join(workspace.dir,"Hybrid project");
    await mkdir(path);
    const project = await (await page.request.post(host+"/api/projects",{data:{path}})).json();
    const chat = await (await page.request.post(host+"/api/chats",{data:{title:"Hybrid history",project_id:project.id}})).json();
    const messages = Array.from({length:150},(_,i)=>({
      id:"hybrid-"+i, role:i===149 ? "assistant" : "user",
      created_at:new Date(1700000000000+i*1000).toISOString(), content:"Review item "+i,
    }));
    await page.route("**/api/chats/"+chat.id,route=>route.fulfill({json:{...chat,messages,runs:[]}}));
    await page.goto(host+"/#/chat?id="+chat.id);
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-density","compact");
    const add = page.getByRole("button",{name:"New chat in Hybrid project"});
    const close = page.getByRole("button",{name:"Close tab for Hybrid project"});
    const actions = page.getByRole("button",{name:"Chat actions for Hybrid history",exact:true});
    const copy = page.locator('[data-message-id="hybrid-148"]').getByRole("button",{name:"Copy message"});
    const response = page.getByRole("group",{name:"Response actions"});
    const quote = response.getByRole("button",{name:"Quote in reply"});
    await response.scrollIntoViewIfNeeded();
    await expect(response).toBeInViewport();
    for (const target of [add,close,actions,copy,response]) {
      const label = await target.getAttribute("aria-label");
      expect.soft(await target.evaluate(el=>getComputedStyle(el).opacity),label!).toBe("1");
      expect.soft(await target.evaluate(el=>getComputedStyle(el).pointerEvents),label!).toBe("auto");
    }
    for (const button of [add,close,actions,copy,quote]) {
      const box = (await button.boundingBox())!;
      expect.soft(Math.min(box.width,box.height),(await button.getAttribute("aria-label"))!).toBeGreaterThanOrEqual(44);
    }
    await quote.tap({timeout:5000});
    await expect(page.getByRole("textbox",{name:"Message",exact:true})).toHaveValue(/> Review item 149/);
    await actions.tap();
    await expect(page.getByRole("menuitem",{name:/Rename chat/})).toBeVisible();
    await page.keyboard.press("Escape");
    const nav = page.getByRole("navigation",{name:"Chat history"});
    const dots = nav.locator(".history-dot");
    await expect(dots.first()).toBeVisible();
    expect((await dots.first().boundingBox())!.height).toBeGreaterThanOrEqual(44);
    expect((await dots.count()) * 44 + 16).toBeLessThanOrEqual((await nav.boundingBox())!.height);
    await dots.first().tap();
    await expect(page.locator('[data-message-id="hybrid-0"]')).toBeInViewport();
    await close.tap();
    await expect(close).toHaveCount(0);
    await add.tap();
    await expect(page).toHaveURL(/#\/new\?project=/);
  });
});

test("sidebar chat actions target the chosen conversation and ask before deletion",async({page,workspace})=>{
  await page.goto(workspace.url);
  const host = new URL(page.url()).origin;
  const chat = await (await page.request.post(host+"/api/chats",{data:{title:"Release reminders"}})).json();
  const kept = await (await page.request.post(host+"/api/chats",{data:{title:"Notes"}})).json();
  await page.goto(host+"/#/chat?id="+kept.id);
  await page.reload();
  const sidebar = page.locator(".sidebar");
  const row = sidebar.getByRole("button",{name:"Release reminders",exact:true});
  await row.hover();
  await sidebar.locator(".sidebar-pin-row").filter({hasText:"Release reminders"}).getByRole("button",{name:"Chat actions for Release reminders"}).click();
  await page.getByRole("menuitem",{name:/Rename chat/}).click();
  const title = page.getByRole("textbox",{name:"Chat title"});
  await title.fill("SDK milestones");
  await title.press("Enter");
  const renamed = sidebar.getByRole("button",{name:"SDK milestones",exact:true});
  await renamed.click({button:"right"});
  await page.getByRole("menuitem",{name:/Archive chat/}).click();
  await page.getByRole("dialog").getByRole("button",{name:"Archive chat",exact:true}).click();
  await expect(renamed).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(kept.id));
  await sidebar.getByRole("button",{name:"Archived chats"}).click();
  await page.getByRole("button",{name:/Restore SDK milestones/}).click();
  await renamed.press("Shift+F10");
  await page.getByRole("menuitem",{name:/Delete chat/}).click();
  await expect(page.getByRole("button",{name:"Keep chat"})).toBeFocused();
  await page.keyboard.press("Escape");
  expect((await page.request.get(host+"/api/chats/"+chat.id)).ok()).toBeTruthy();
  await renamed.click();
  await expect(page).toHaveURL(new RegExp(chat.id));
  await renamed.click({button:"right"});
  await page.getByRole("menuitem",{name:/Delete chat/}).click();
  let finish!:()=>void;
  const response = new Promise<void>(resolve=>{finish=resolve;});
  let started!:()=>void;
  const deleting = new Promise<void>(resolve=>{started=resolve;});
  await page.route("**/api/chats/"+chat.id+"?confirm=*",async route=>{
    if (route.request().method()==="DELETE") {
      started();
      await response;
    }
    await route.continue();
  });
  await page.getByRole("button",{name:"Archive and delete"}).click();
  await deleting;
  await page.goto(host+"/#/chat?id="+kept.id);
  finish();
  await expect(renamed).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(kept.id));
  expect((await page.request.get(host+"/api/chats/"+chat.id)).status()).toBe(404);
  expect((await page.request.get(host+"/api/chats/"+kept.id)).status()).toBe(200);
});

test("auto-archive timers are opt-in and can be customized independently",async({page,workspace},info)=>{
  await page.goto(workspace.url);
  await page.getByRole("button",{name:/^Settings/}).click();
  await page.getByRole("button",{name:"Auto-archive",exact:true}).click();
  const idle = page.getByRole("switch",{name:"Auto-archive inactive chats"});
  const merged = page.getByRole("switch",{name:"Auto-archive merged pull requests"});
  await expect(idle).not.toBeChecked();
  await expect(merged).not.toBeChecked();
  const days = page.getByRole("spinbutton",{name:"Inactive chats days"});
  await expect(days).toHaveValue("14");
  await idle.check();
  await days.fill("0");
  await expect(page.getByRole("alert")).toContainText("whole number");
  await days.fill("23");
  await page.getByRole("button",{name:"Save days"}).click();
  await merged.check();
  await expect(page.getByText("0 chats match")).toBeVisible();
  await page.route("**/api/auto-archive?details=true",route=>route.fulfill({json:{matches:[],incomplete:true}}));
  await page.screenshot({path:info.outputPath("archive-settings.png")});
  await page.reload();
  await page.getByRole("button",{name:"Auto-archive",exact:true}).click();
  await expect(idle).toBeChecked();
  await expect(merged).toBeChecked();
  await expect(days).toHaveValue("23");
  await expect(page.getByRole("spinbutton",{name:"Merged pull requests days"})).toHaveValue("14");
  await expect(page.getByRole("alert")).toContainText("Preview incomplete");
  await expect(page.getByText("0 chats match")).toHaveCount(0);
  await page.route("**/api/auto-archive?details=true",route=>route.fulfill({status:503,json:{detail:"Offline"}}),{times:1});
  await page.getByRole("button",{name:"Check again",exact:true}).click();
  await expect(page.getByText("Preview unavailable",{exact:true})).toBeVisible();
  await page.route("**/api/auto-archive?details=true",route=>route.fulfill({json:
    route.request().method()==="POST" ? {archived:0,incomplete:true} :
      {matches:[{id:"sample",title:"Waiting for GitHub",reason:"PR merged"}],incomplete:false}
  }));
  const recheck = page.getByRole("button",{name:"Check again",exact:true});
  await recheck.click();
  await page.getByRole("button",{name:/Archive now/}).click();
  await page.getByRole("button",{name:"Archive 1 chat",exact:true}).click();
  await expect(page.getByRole("alert")).toContainText("stayed in place");
  await recheck.click();
  await expect(page.getByText("1 chat matches")).toBeVisible();
});
