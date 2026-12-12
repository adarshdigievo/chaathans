import { expect, test, type Page } from "@playwright/test";
import { resolve, sep } from "node:path";

const root = resolve(import.meta.dirname, "../../website");
const base = "https://example.github.io/chaathans/";
const repo = "https://github.com/adarshdigievo/chaathans";
const latest = repo + "/releases/latest";

async function checkFooter(page: Page) {
  const footer = page.getByRole("contentinfo");
  await expect(footer.getByRole("link", { name: "GitHub" })).toHaveAttribute("href", repo);
  await expect(footer.getByRole("link", { name: "Download" })).toHaveAttribute("href", latest);
}

test.beforeEach(async ({ page }) => {
  // Exercise the project subpath, including the nested story, without contacting GitHub.
  await page.route("**/*", async (route) => {
    const url = route.request().url();
    if (!url.startsWith(base) || route.request().method() !== "GET") {
      await route.abort();
      throw Error("Unexpected request from static demo: " + url);
    }
    const file = resolve(root, url.slice(base.length) || "index.html");
    if (!file.startsWith(root + sep)) throw Error("Outside static site");
    await route.fulfill({ path: file });
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
});

test("install and repository links work if the site scripts fail to load", async ({ page }) => {
  await page.route("**/*.js", (route) => route.abort());
  await page.route(latest, (route) => route.fulfill({ contentType: "text/plain", body: "Release assets" }));
  await page.goto(base);
  const download = page.getByRole("main").getByRole("link", { name: "Download", exact: true });
  await expect(download).toBeInViewport();
  await expect(download).toHaveAccessibleDescription(/Windows \(alpha\).*Linux \(alpha\)/);
  await checkFooter(page);
  await expect(page.getByRole("link", { name: "Chaathans on GitHub" })).toHaveAttribute("href", repo);
  await page.getByRole("link", { name: "Install", exact: true }).click();
  await expect(page.getByRole("link", { name: "Download Chaathans" })).toBeInViewport();
  await expect(page.getByRole("link", { name: "Download Chaathans" })).toHaveAttribute("href", latest);
  await expect(page.getByRole("link", { name: /View source/ })).toHaveAttribute("href", repo);
  await expect(page.locator("#install")).toContainText("git clone " + repo);
  await download.click();
  await expect(page).toHaveURL(latest);
});

test("a draft decision stays local, moves to results and can be reviewed again", async ({ page }) => {
  await page.goto(base);
  await page.getByRole("button", { name: "Morning", exact: true }).click();
  await page.getByRole("link", { name: "Morning review" }).click();
  await page.getByText("Inspect the patch").click();
  await expect(page.getByText("3 checks passed")).toBeVisible();
  await page.getByRole("button", { name: "Next", exact: true }).click();
  const draft = page.getByLabel("Draft reply to Maya");
  await draft.fill("   ");
  await page.getByRole("button", { name: "Approve reply" }).click();
  await expect(draft).toBeVisible();
  const note = "Looks good, including <strong>Guide.MD</strong>.";
  await draft.fill(note);
  await page.getByRole("button", { name: "Approve reply" }).click();
  await expect(page.getByText(note, { exact: false })).toBeVisible();
  await page.locator("#next").click();
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await page.getByRole("button", { name: "Add board" }).click();
  await expect(page.getByText("All caught up.")).toBeVisible();
  await page.getByRole("button", { name: /Reply to Maya.*Reply approved/ }).click();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(draft).toHaveValue(note);
  await page.getByRole("button", { name: "Decline" }).click();
  await expect(page.getByText("Reply declined in this example.")).toBeVisible();
  await page.getByRole("button", { name: "Reset example" }).click();
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("button", { name: /Review reply to Maya/ })).toBeVisible();
});

test("a chat request previews a filtered board and cancel restores the approved one", async ({ page }) => {
  await page.goto(base + "#workspace");
  const message = page.getByLabel("Message Chaathans");
  const running = page.getByRole("button", { name: /Check the new API client/ });
  await message.fill("Unrelated question");
  await message.press("Enter");
  await expect(page.getByText(/This demo understands/)).toBeVisible();
  await page.getByRole("button", { name: "Just trail-docs" }).click();
  await message.press("Enter");
  await expect(page.getByRole("button", { name: /Review reply to Maya/ })).toBeVisible();
  await expect(running).toBeHidden();
  await page.getByRole("button", { name: "Add board" }).click();
  await page.getByRole("button", { name: "Change in chat" }).click();
  await page.getByRole("button", { name: "All repos" }).click();
  await message.press("Enter");
  await expect(running).toBeVisible();
  await page.getByRole("button", { name: "Cancel preview" }).click();
  await expect(running).toBeHidden();
  await page.getByRole("button", { name: "Change in chat" }).click();
  await page.getByRole("button", { name: "Cancel edit" }).click();
  await expect(page.getByRole("heading", { name: "Kanban · trail-docs" })).toBeVisible();
});

test("schedule changes require approval and the editable sample checks missing fields", async ({ page }) => {
  await page.goto(base + "#workspace");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await page.getByRole("button", { name: /Prepare a team report/ }).click();
  const message = page.getByLabel("Message Chaathans");
  await message.fill('Add a notebook called "QA <b>reports</b>".');
  await message.press("Enter");
  await expect(page.getByRole("heading", { name: "QA <b>reports</b>" })).toBeVisible();
  await expect(page.getByLabel("Run every")).toBeHidden();
  await page.getByLabel("What should the team know?").fill("Release planned");
  await page.getByRole("button", { name: "Add extension" }).click();
  await page.getByLabel("Run every").selectOption("Friday");
  await page.getByRole("button", { name: "Review schedule" }).click();
  await page.getByRole("button", { name: "Watches", exact: true }).click();
  await expect(page.getByText("Mondays at 9 AM · UTC", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Extensions" }).click();
  await expect(page.getByLabel("What should the team know?")).toHaveValue("Release planned");
  await page.getByRole("button", { name: "Approve schedule" }).click();
  await expect(page.getByText("Fridays at 9 AM · UTC", { exact: true })).toBeVisible();
  await expect(page.getByText(/Results go to QA <b>reports<\/b>/)).toBeVisible();
  await page.getByRole("button", { name: "Pause Weekly team report" }).click();
  await expect(page.getByRole("button", { name: "Resume Weekly team report" })).toBeVisible();
  await page.getByRole("button", { name: "Try a check" }).click();
  for (const [input, output] of [
    ["{", /Invalid JSON/],
    ['{"id":0}', /Missing status/],
    ['{"status":"ok","id":0}', /Check passed/],
  ] as const) {
    await page.getByLabel(/Edit the JSON/).fill(input);
    await page.getByRole("button", { name: "Run check" }).click();
    await expect(page.getByText(output)).toBeVisible();
  }
});

test("the phone menu, story and return path work from a nested project site", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 780 });
  await page.goto(base);
  const menu = page.getByRole("button", { name: "Menu", exact: true });
  await menu.click();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await menu.click();
  await page.getByRole("navigation").getByText("The story").click();
  await checkFooter(page);
  const film = page.locator("video");
  await expect(film).toBeInViewport({ ratio: 1 });
  await expect(film).toHaveJSProperty("paused", true);
  await page.getByRole("button", { name: "Play the story" }).click();
  await expect.poll(() => film.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0);
  await expect(film).toHaveJSProperty("controls", true);
  await page.getByText("Transcript and sources").click();
  await expect(page.getByRole("link", { name: "Kerala Museum" })).toBeVisible();
  await expect(page.locator("body")).toHaveJSProperty("scrollWidth", 375);
  await page.getByText("Follow the pull request").click();
  await expect(page.locator("#run-title")).toBeInViewport();
  await expect(page.locator("body")).toHaveJSProperty("scrollWidth", 375);
});

test("the story plays from the project subpath without site scripts", async ({ page }) => {
  await page.route("**/*.js", (route) => route.abort());
  await page.goto(base);
  await page.getByRole("link", { name: "Watch the story" }).click();
  const film = page.locator("video");
  await expect(film).toHaveJSProperty("controls", true);
  await film.press("Space");
  await expect.poll(() => film.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0);
  await page.getByRole("link", { name: "Back home" }).click();
  await expect(page.getByRole("link", { name: "Watch the story" })).toBeVisible();
});

test("initiative, workspace appearance and per-watch settings keep independent state", async ({ page }) => {
  await page.goto(base + "#workspace");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await page.getByRole("button", { name: /Check every required field/ }).click();
  await expect(page.getByText(/All four passed after/)).toBeVisible();
  await page.getByRole("button", { name: "Medium", exact: true }).click();
  await expect(page.getByText(/suggestion from two recent chats/)).toBeVisible();
  await page.getByRole("button", { name: "Off", exact: true }).click();
  await page.getByRole("button", { name: "Watches", exact: true }).click();
  await expect(page.getByText(/Automatic checks are paused/)).toBeVisible();
  await page.getByRole("button", { name: "Appearance", exact: true }).click();
  await page.getByRole("button", { name: "Teal", exact: true }).click();
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.locator(".workbench")).toHaveAttribute("data-palette", "lagoon");
  await page.getByRole("button", { name: "Paper", exact: true }).click();
  await page.getByRole("button", { name: "Keep theme", exact: true }).click();
  await page.getByRole("button", { name: "Watches", exact: true }).click();
  await expect(page.getByText(/Automatic checks are paused/)).toBeVisible();
  await expect(page.locator(".workbench")).toHaveAttribute("data-palette", "paper");
  await page.getByRole("button", { name: "Reset example" }).click();
  await page.getByRole("button", { name: "Watches", exact: true }).click();
  await expect(page.getByText(/Automatic checks are paused/)).toBeHidden();
  await expect(page.locator(".workbench")).toHaveAttribute("data-palette", "midnight");
});
