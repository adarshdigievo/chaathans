import { expect, test, type Page } from "@playwright/test";
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { preview, type PreviewServer } from "vite";

const root = resolve(import.meta.dirname, "../../website");
let base: string;
let site: PreviewServer;
let problems: string[];
const repo = "https://github.com/adarshdigievo/chaathans";
const latest = repo + "/releases/latest";
const stops = ["top", "post", "role", "bench", "check", "level", "race", "paint", "glass", "crowd", "desk", "get"];
const phone = { width: 390, height: 844 };

// WebKit loads video through its media stack, outside page routing. Serve the
// original files with byte ranges on loopback, under the Pages project path.
test.beforeAll(async () => {
  site = await preview({
    configFile: false,
    envFile: false,
    base: "/chaathans/",
    appType: "mpa",
    build: { outDir: root },
    preview: { host: "127.0.0.1", port: 0, cors: false },
    logLevel: "error",
  });
  const address = site.httpServer.address();
  if (!address || typeof address === "string") throw Error("Missing test server address");
  base = "http://127.0.0.1:" + address.port + "/chaathans/";
});
test.afterAll(async () => { await site?.close(); });

test.beforeEach(async ({ page }) => {
  problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("response", (response) => { if (response.status() >= 400) problems.push(response.status() + " " + response.url()); });
  // Exercise the Pages project path without contacting any outside service.
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    // WebKit routes the story page’s local video blob through this handler.
    if (url.protocol === "blob:" && url.origin === new URL(base).origin && request.method() === "GET") {
      return route.continue();
    }
    if (!url.href.startsWith(base) || request.method() !== "GET") {
      await route.abort();
      throw Error("Unexpected request from static site: " + url);
    }
    await route.continue();
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
});
test.afterEach(() => { expect(problems).toEqual([]); });

/** Keep the interactive office layout without drawing a software frame on every scroll.
 * The rendering tests below still load the real scene. */
async function officeLayout(page: Page) {
  await page.route("**/office.js", (route) => route.fulfill({
    contentType: "text/javascript",
    body: "window.Office = { start: () => new Proxy({}, { get: () => () => {} }) };",
  }));
}

/** Turns 3D off, as in a browser or device that cannot draw it. */
async function without3D(page: Page) {
  await page.addInitScript(() => {
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, type: string, ...rest: unknown[]) {
      return /webgl/.test(type) ? null : Reflect.apply(getContext, this, [type, ...rest]);
    } as typeof getContext;
  });
}

const bar = (page: Page) => page.getByRole("banner");
const menuButton = (page: Page) => bar(page).getByRole("button", { name: "Menu" });
const noSidewaysScroll = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);

/** The three links are in reach, in the bar or in its menu. */
async function checkLinks(page: Page) {
  const menu = menuButton(page);
  if (await menu.isVisible() && await menu.getAttribute("aria-expanded") === "false") await menu.click();
  const links = bar(page).getByRole("navigation").getByRole("link");
  await expect(links).toHaveText(["Download", "GitHub", "About the name"]);
  for (const link of await links.all()) await expect(link).toBeInViewport({ ratio: 0.9 });
  await expect(links.nth(1)).toHaveAttribute("href", repo);
  await noSidewaysScroll(page);
}

test("downloads, source and browser instructions survive script failures", async ({ page }) => {
  await page.route("**/*.js", (route) => route.abort());
  await page.route(latest, (route) => route.fulfill({ contentType: "text/plain", body: "Release assets" }));
  await page.setViewportSize({ width: 375, height: 667 });
  await page.goto(base);
  await checkLinks(page);
  await expect(page.getByRole("heading", { name: "A proactive coding workspace." })).toBeInViewport();
  await expect(page.locator("main > section")).toHaveCount(stops.length);
  await expect(page.locator(".panel:visible")).toHaveCount(stops.length - 1);
  await expect(page.locator(".act:visible")).toHaveCount(0);
  await expect(page.locator("#level-say p:visible")).toHaveCount(3);
  await bar(page).getByRole("link", { name: "Download" }).click();
  await expect(page.locator("#get h2")).toBeInViewport();
  for (const platform of [/macOS/, /Windows.*alpha/, /Linux.*alpha/]) {
    await expect(page.locator("#get").getByRole("link", { name: platform })).toHaveAttribute("href", latest);
  }
  await page.getByText("Run it in a browser instead").click();
  await expect(page.locator(".cli pre")).toHaveText("uv tool install chaathans\nchaathans agents install\nchaathans serve");
  await page.getByRole("link", { name: /macOS/ }).click();
  await expect(page).toHaveURL(latest);
});

test("the phone menu opens, closes and holds Download, GitHub and About the name", async ({ page }) => {
  await page.setViewportSize(phone);
  await page.goto(base);
  const menu = menuButton(page);
  const name = bar(page).getByRole("link", { name: "About the name" });
  await expect(name).toBeHidden();
  await checkLinks(page);
  await expect(menu).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Escape");
  await expect(name).toBeHidden();
  await expect(menu).toBeFocused();

  // A tap beside the menu only closes it, also on top of a button in the page.
  await menu.click();
  const look = (await page.getByRole("link", { name: "Look around" }).boundingBox())!;
  await page.mouse.click(look.x + look.width / 2, look.y + look.height / 2);
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(page).toHaveURL(base);

  await menu.click();
  await bar(page).getByRole("link", { name: "Download" }).click();
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("#get h2")).toBeInViewport({ ratio: 1 });

  await menu.click();
  await name.click();
  await page.waitForURL(base + "name/index.html", { waitUntil: "domcontentloaded" });
  await checkLinks(page);
  await expect(name).toHaveAttribute("aria-current", "page");
});

test.describe("ambient motion", () => {
  test.use({ hasTouch: true, viewport: { width: 280, height: 600 } });

  test("narrow phones keep all three header tap targets separate", async ({ page }) => {
    // Check the real header without competing with software rendering on CI.
    // The 3D tests separately exercise pausing and resuming both scenes.
    await without3D(page);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    for (const path of ["", "name/index.html"]) {
      await page.goto(base + path);
      await page.evaluate(() => document.fonts.ready);
      const gaps = await bar(page).evaluate(header => {
        const box = (selector: string) => header.querySelector(selector)!.getBoundingClientRect();
        const pause = box(".motion-btn");
        return [pause.left - box(".home").right, box(".menu-btn").left - pause.right];
      });
      expect(Math.min(...gaps)).toBeGreaterThanOrEqual(0);
      await bar(page).getByRole("button", { name: "Pause animations" }).tap();
      await bar(page).getByRole("button", { name: "Resume animations" }).tap();
      await menuButton(page).tap();
      await expect(menuButton(page)).toHaveAttribute("aria-expanded", "true");
      await checkLinks(page);
    }
  });

  test("the pause button stops job spinners and respects reduced motion", async ({ page }) => {
    await without3D(page);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto(base);
    const spinner = page.locator(".jobs .i:last-child").first();
    await expect(spinner).toHaveCSS("animation-name", "spin");
    const pause = bar(page).getByRole("button", { name: "Pause animations" });
    await pause.tap();
    await expect(spinner).toHaveCSS("animation-name", "none");
    const resume = bar(page).getByRole("button", { name: "Resume animations" });
    await resume.press("Enter");
    await expect(spinner).toHaveCSS("animation-name", "spin");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(spinner).toHaveCSS("animation-name", "none");
    await expect(pause).toBeHidden();
    await checkLinks(page);
  });
});

test("the night header keeps contrast on desktop and phone", async ({ page }) => {
  await without3D(page);
  await page.goto(base);
  await page.evaluate(() => document.body.classList.add("night"));
  await expect(bar(page)).toHaveCSS("color", "rgb(255, 255, 255)");
  await page.setViewportSize(phone);
  await expect(bar(page)).toHaveCSS("color", "rgb(34, 48, 74)");
  await expect(page.locator(".cli")).toContainText("Node.js 22");
});

test("reopening the menu gives it a fresh scroll allowance", async ({ page }) => {
  await without3D(page);
  await page.setViewportSize(phone);
  await page.goto(base);
  const menu = menuButton(page);
  await menu.click();
  await page.evaluate(() => scrollTo({top: 130, behavior: "instant"}));
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await menu.click();
  await page.evaluate(() => new Promise<void>(resolve => {
    addEventListener("scroll", () => requestAnimationFrame(() => resolve()), { once: true });
    scrollBy({top: 4, behavior: "instant"});
  }));
  await expect(menu).toHaveAttribute("aria-expanded", "true");
});

test("landscape scene playback stays below the fixed header", async ({ page }) => {
  await without3D(page);
  await page.addInitScript(() => { HTMLMediaElement.prototype.play = async () => {}; });
  for (const viewport of [{ width: 844, height: 390 }, { width: 667, height: 320 }, { width: 568, height: 320 }]) {
    await page.setViewportSize(viewport);
    await page.goto(base + "name/index.html");
    await page.locator("[data-time]").last().click();
    const bottom = await bar(page).evaluate(el => el.getBoundingClientRect().bottom);
    const film = page.locator(".film");
    await expect.poll(() => film.evaluate(el => el.getBoundingClientRect().top)).toBeGreaterThanOrEqual(bottom);
    expect(await film.evaluate(el => el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(viewport.height);
  }
});

test("tabbing out of the phone menu closes it", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 600 });
  await page.goto(base);
  const menu = menuButton(page);
  await menu.press("Enter");
  for (let i = 0; i < 4; i++) await page.keyboard.press("Tab");
  await expect(page.locator(".hero .btn").first()).toBeFocused();
  await expect(menu).toHaveAttribute("aria-expanded", "false");
});

test("the phone bar stays on screen and its logo returns to the top", async ({ page }) => {
  await officeLayout(page);
  for (const viewport of [phone, { width: 320, height: 568 }, { width: 844, height: 390 }]) {
    await page.setViewportSize(viewport);
    await page.goto(base);
    const logo = bar(page).getByRole("link", { name: "Chaathans" });
    for (const id of ["race", "get"]) {
      await page.locator("#" + id).evaluate((section) => section.scrollIntoView());
      await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(300);
      await expect(logo).toBeInViewport({ ratio: 1 });
      await expect(menuButton(page)).toBeInViewport({ ratio: 1 });
      await logo.click();
      await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
    }
    await page.goto(base + "name/index.html");
    await page.locator(".words").evaluate((words) => words.scrollIntoView());
    await expect(logo).toBeInViewport({ ratio: 1 });
    await logo.click();
    await expect(page).toHaveURL(base + "index.html");
  }
});

test("header focus follows the visible controls across the menu breakpoint", async ({ page }) => {
  for (const path of ["", "name/index.html"]) {
    await page.setViewportSize({ width: 1000, height: 720 });
    await page.goto(base + path);
    await expect(menuButton(page)).toBeHidden();
    await checkLinks(page);
    await bar(page).getByRole("link", { name: "About the name" }).focus();
    await page.setViewportSize({ width: 860, height: 720 });
    await expect(menuButton(page)).toBeFocused();
    await page.setViewportSize({ width: 861, height: 720 });
    await expect(bar(page).getByRole("link", { name: "Download" })).toBeFocused();
    const home = bar(page).getByRole("link", { name: "Chaathans" });
    await home.focus();
    await page.setViewportSize({ width: 390, height: 720 });
    await expect(menuButton(page)).toBeVisible();
    await expect(home).toBeFocused();
  }
});

for (const file of ["menu.js", "site.js", "office.js", "three.js"]) {
  test(`both pages stay usable when only ${file} fails`, async ({ page }) => {
    if (file === "menu.js") await officeLayout(page);
    await page.route("**/" + file, (route) => route.abort());
    for (const path of ["", "name/index.html"]) {
      await page.setViewportSize({ width: 320, height: 600 });
      await page.goto(base + path);
      await expect(menuButton(page)).toBeVisible({ visible: file !== "menu.js" });
      if (!path) {
        await expect(page.locator("#c")).toBeHidden();
        await expect(page.locator(".hero")).toHaveCSS("background-image", /office-phone[.]jpg/);
        if (file === "site.js") {
          const summary = page.locator("#role .role-summary");
          await expect(summary).toBeVisible();
          await expect(summary).toContainText("Contributors");
          await expect(summary).toContainText("Maintainers");
        }
      }
      for (const width of [320, 280]) {
        await page.setViewportSize({ width, height: 600 });
        await expect(bar(page).getByRole("link", { name: "Chaathans" })).toBeInViewport();
        await checkLinks(page);
      }
      await page.getByRole("heading", { level: 1 }).scrollIntoViewIfNeeded();
      await expect(page.getByRole("heading", { level: 1 })).toBeInViewport();
    }
  });
}

test("phone section links clear the fixed bar when site.js fails", async ({ page }) => {
  await page.route("**/site.js", route => route.abort());
  await page.setViewportSize(phone);
  await page.goto(base);
  await page.evaluate(() => document.fonts.ready);
  await page.getByRole("link", { name: "Look around" }).click();
  await expect(page).toHaveURL(base + "#post");
  const heading = page.locator("#post h2");
  await expect(heading).toBeInViewport();
  const bottom = await bar(page).evaluate(el => el.getBoundingClientRect().bottom);
  expect(await heading.evaluate(el => el.getBoundingClientRect().top)).toBeGreaterThanOrEqual(bottom);
});

for (const viewport of [phone, { width: 320, height: 568 }, { width: 844, height: 390 }, { width: 1280, height: 720 }]) {
  test(`every link to a section shows its heading below the bar at ${viewport.width}px`, async ({ page }) => {
    await officeLayout(page);
    await page.setViewportSize(viewport);
    await page.goto(base);
    await page.evaluate(() => document.fonts.ready);
    for (const id of stops.slice(1)) {
      await page.evaluate((hash) => { location.hash = hash; }, id);
      const heading = page.locator(`#${id} h2`);
      await expect(heading).toBeInViewport({ ratio: 1 });
      const covered = await heading.evaluate((element) => {
        const box = element.getBoundingClientRect();
        return document.querySelector(".bar")!.contains(document.elementFromPoint(box.left + 5, box.top + 5));
      });
      expect(covered, id + " at " + viewport.width).toBe(false);
    }
  });
}

for (const [before, after] of [
  [{ width: 1280, height: 900 }, { width: 1280, height: 600 }],
  [{ width: 820, height: 1180 }, { width: 1180, height: 820 }],
  [phone, { width: 844, height: 390 }],
]) {
  test(`resizing from ${before.width}px keeps the reader at the same stop in both directions`, async ({ page }) => {
    await officeLayout(page);
    await page.setViewportSize(before);
    await page.goto(base);
    await page.evaluate(() => document.fonts.ready);
    await page.locator("#glass").evaluate(section => section.scrollIntoView({ behavior: "instant" }));
    const heading = page.locator("#glass h2");
    await expect(heading).toBeInViewport({ ratio: 1 });
    for (const size of [after, before]) {
      await page.setViewportSize(size);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      await expect(heading).toBeInViewport({ ratio: 1, timeout: 1500 });
    }
  });
}

test("reloading after scrolling away from Download respects the restored position", async ({ page }) => {
  await officeLayout(page);
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto(base + "#get");
  await page.evaluate(() => document.fonts.ready);
  await expect(page.locator("#get h2")).toBeInViewport();
  await page.locator("#glass").evaluate(section => section.scrollIntoView({ behavior: "instant" }));
  await expect(page.locator("#glass h2")).toBeInViewport();
  await expect(page).toHaveURL(base + "#glass");
  await page.reload();
  await page.evaluate(() => document.fonts.ready);
  await expect(page.locator("#glass h2")).toBeInViewport();
  await page.setViewportSize({ width: 1280, height: 600 });
  await expect(page.locator("#glass h2")).toBeInViewport();
  await page.locator("#c").dispatchEvent("webglcontextlost", { cancelable: true });
  await expect(page.locator("#glass h2")).toBeInViewport();
});

test("reloading the static layout keeps the visible section after leaving Download", async ({ page }) => {
  await without3D(page);
  await page.setViewportSize(phone);
  await page.goto(base + "#get");
  await page.evaluate(() => document.fonts.ready);
  await expect(page.locator("#get h2")).toBeInViewport();
  await page.locator("#glass").evaluate(section => section.scrollIntoView({ behavior: "instant" }));
  await expect(page.locator("#glass h2")).toBeInViewport();
  await expect(page).toHaveURL(base + "#glass");
  await page.reload();
  await expect(page.locator("#glass h2")).toBeInViewport();
});

test("static phone links track adjacent panels when scrolling back from Download", async ({ page }) => {
  await without3D(page);
  await page.setViewportSize({ width: 390, height: 960 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto(base);
  await page.evaluate(() => document.fonts.ready);
  await menuButton(page).click();
  await bar(page).getByRole("link", { name: "Download" }).click();
  await expect(page.locator("#get h2")).toBeInViewport();
  await expect(page).toHaveURL(base + "#get");
  await page.locator("#desk").evaluate(section => section.scrollIntoView({ behavior: "smooth" }));
  await expect(page.locator("#desk h2")).toBeInViewport({ ratio: 1 });
  await expect(page.locator("#get")).toBeInViewport();
  await expect(page).toHaveURL(base + "#desk");
  await page.reload();
  await expect(page.locator("#desk h2")).toBeInViewport({ ratio: 1 });
});

test("context loss at the end of a tall phone panel keeps the text being read", async ({ page }) => {
  await officeLayout(page);
  await page.setViewportSize({ width: 280, height: 320 });
  await page.goto(base);
  await page.evaluate(() => document.fonts.ready);
  await page.locator("#role").evaluate(section => section.scrollIntoView({ behavior: "instant", block: "end" }));
  await expect(page.locator("#watches li").last()).toBeInViewport();
  await page.locator("#c").dispatchEvent("webglcontextlost", { cancelable: true });
  await expect(page.locator("#role h2")).toBeInViewport({ timeout: 1500 });
});

test("losing the cinema canvas preserves the position of the story below it", async ({ page }) => {
  await page.route("**/office.js", route => route.fulfill({
    contentType: "text/javascript", body: "window.Office = { cinema: () => ({}) };",
  }));
  await page.setViewportSize(phone);
  await page.goto(base + "name/index.html");
  await page.evaluate(() => document.fonts.ready);
  const story = page.locator(".scenes li").nth(4);
  await story.evaluate(element => element.scrollIntoView({ behavior: "instant", block: "center" }));
  const top = () => story.evaluate(element => element.getBoundingClientRect().top);
  const before = await top();
  await page.locator("#c").dispatchEvent("webglcontextlost", { cancelable: true });
  await expect.poll(async () => Math.abs(await top() - before), { timeout: 1500 }).toBeLessThan(2);
});

test("Download from the story page leaves the heading in view on a phone", async ({ page }) => {
  await page.setViewportSize(phone);
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto(base + "name/index.html");
  await menuButton(page).click();
  await bar(page).getByRole("link", { name: "Download" }).click();
  await expect(page).toHaveURL(base + "index.html#get");
  // The homepage settles the fragment on load, after the URL has already changed.
  await page.waitForLoadState("load");
  await expect(page.locator("#get h2")).toBeInViewport({ ratio: 1 });
  await expect(page.locator("#os a").last()).toBeInViewport({ ratio: 1 });
});

test("the switches explain roles, files and initiative levels", async ({ page }) => {
  await without3D(page);
  await page.goto(base);
  const press = async (name: string) => {
    const button = page.getByRole("button", { name, exact: true });
    await button.press("Enter");
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(button.locator("xpath=..").locator('[aria-pressed="true"]')).toHaveCount(1);
  };
  const watches = page.locator("#watches");
  await expect(watches.getByText("Not watched").locator("visible=true")).toHaveCount(0);
  await press("Contributor");
  await expect(page.getByText("You send changes. It watches:")).toBeVisible();
  await expect(watches.getByText("Not watched").locator("visible=true")).toHaveCount(2);
  await press("Maintainer");
  await expect(watches.getByText("It finds the cause.")).toBeVisible();

  await expect(page.getByText("89 tests pass")).toBeVisible();
  await press("Your files");
  await expect(page.getByText("Nothing changes here until you agree")).toBeVisible();
  await expect(page.getByText("89 tests pass")).toBeHidden();

  for (const [name, text] of [["Off", "Automatic work stops."], ["High", "after 10 quiet minutes"], ["Medium", "After 30 quiet minutes"]]) {
    await press(name);
    await expect(page.locator("#level-say p:visible")).toHaveCount(1);
    await expect(page.locator("#level-say p:visible")).toContainText(text);
    if (name === "High") await expect(page.locator("#level-say p:visible")).toContainText("macOS and Linux");
  }
});

test("sample decisions stay local and keep keyboard focus", async ({ page }) => {
  await without3D(page);
  for (const [keep, kept, approve, approved] of [
    ["Keep it", "Kept.", "Approve both", "Done."],
    ["Skip it", "Skipped.", "Not today", "OK."],
  ]) {
    await page.goto(base);
    await expect(page.locator("#race")).toContainText("macOS or Linux with Bubblewrap");
    await page.getByRole("button", { name: keep }).press("Enter");
    await expect(page.locator("#keep-say")).toContainText(kept);
    await expect(page.locator("#keep-say")).toBeFocused();
    await expect(page.getByRole("button", { name: "Keep it" })).toBeHidden();
    await page.getByRole("button", { name: approve }).press("Enter");
    await expect(page.locator("#approve-say")).toContainText(approved);
    await expect(page.locator("#approve-say")).toBeFocused();
  }
});

test("jobs can be added up to a limit", async ({ page }) => {
  await without3D(page);
  await page.goto(base);
  const count = page.locator("#n");
  const status = page.locator("#jobs-status");
  await page.getByRole("button", { name: "Add a job" }).click();
  await expect(count).toHaveText("7");
  await expect(status).toHaveRole("status");
  await expect(status).toHaveText("7 chats running at once");
  const announcements = await status.evaluateHandle((node) => {
    const changes: string[] = [];
    new MutationObserver(() => changes.push(node.textContent ?? "")).observe(node, { childList: true, subtree: true, characterData: true });
    return changes;
  });
  const ten = page.getByRole("button", { name: "Add ten" });
  await ten.click();
  await expect(count).toHaveText("17");
  await expect(status).toHaveText("17 chats running at once");
  expect(await announcements.jsonValue()).toEqual(["17 chats running at once"]);
  for (let i = 0; i < 6; i++) await ten.click();
  await expect(count).toHaveText("70");
  await expect(status).toHaveText("70 chats running at once");
  await expect(ten).toHaveAttribute("aria-disabled", "true");
  await expect(page.locator("#jobs > div")).toHaveCount(6);
});

test("a picture replaces the office when a browser cannot draw 3D", async ({ page }) => {
  await without3D(page);
  for (const [viewport, picture] of [[phone, "office-phone.jpg"], [{ width: 1280, height: 800 }, "office.jpg"]] as const) {
    await page.setViewportSize(viewport);
    await page.goto(base);
    await expect(page.locator("html")).not.toHaveClass(/room/);
    await expect(page.locator("#c")).toBeHidden();
    await expect(page.locator(".hero")).toHaveCSS("background-image", new RegExp("/" + picture));
    await expect(page.getByRole("heading", { level: 1 })).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("button", { name: "Bin the box" })).toBeHidden();
    await expect(page.locator(".panel:visible")).toHaveCount(stops.length - 1);
    await noSidewaysScroll(page);
  }
  await page.goto(base + "name/index.html");
  await expect(page.locator("#c")).toBeHidden();
  await expect(page.getByRole("button", { name: "Play the story" })).toBeVisible();
});

test("no page scrolls sideways at any common width", async ({ page }) => {
  for (const path of ["", "name/index.html"]) {
    await page.goto(base + path);
    await page.evaluate(() => document.fonts.ready);
    for (const width of [280, 320, 375, 414, 600, 768, 820, 1024, 1440, 1920]) {
      await page.setViewportSize({ width, height: 800 });
      await noSidewaysScroll(page);
    }
  }
});

test.describe("the 3D office", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "The other engines may have no graphics support on a test machine.");
  test.use({ viewport: { width: 420, height: 640 } });

  test.beforeEach(async ({ page }) => {
    // Test machines draw in software, which is slow and which the page normally answers with its picture.
    test.slow();
    // Allow it here, and count what is drawn.
    await page.addInitScript(() => {
      const getContext = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, type: string, options?: object) {
        return Reflect.apply(getContext, this, [type, { ...options, failIfMajorPerformanceCaveat: false }]);
      } as typeof getContext;
      const drawn = window as unknown as { draws: number };
      drawn.draws = 0;
      const draw = WebGL2RenderingContext.prototype.drawElements;
      WebGL2RenderingContext.prototype.drawElements = function (...args) { drawn.draws++; return draw.apply(this, args); };
    });
  });
  const draws = (page: Page) => page.evaluate(() => (window as unknown as { draws: number }).draws);
  async function still(page: Page) {
    let last = -1;
    await expect.poll(async () => { const now = await draws(page), same = now === last; last = now; return same && now > 0; }, { intervals: [400] }).toBe(true);
    return last;
  }

  for (const path of ["", "name/index.html"]) {
    test(`losing WebGL restores the static layout on ${path || "the homepage"}`, async ({ page }) => {
      await page.goto(base + path);
      const canvas = page.locator("#c");
      await canvas.scrollIntoViewIfNeeded();
      await expect.poll(() => draws(page)).toBeGreaterThan(0);
      const heading = page.locator("#level h2");
      if (!path) {
        await page.locator("#level").evaluate(section => section.scrollIntoView({behavior:"instant"}));
        await expect(heading).toBeInViewport();
      }
      await canvas.evaluate((element: HTMLCanvasElement) => {
        const loss = element.getContext("webgl2")?.getExtension("WEBGL_lose_context");
        if (loss) loss.loseContext();
        else element.dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
      });
      await expect(canvas).toBeHidden();
      await expect(page.locator("html")).not.toHaveClass(/room/);
      if (path) {
        await expect(page.getByRole("button", { name: "Play the story" })).toBeVisible();
      } else {
        await expect(page.locator(".hero")).toHaveCSS("background-image", /office-phone\.jpg/);
        await expect(page.locator(".panel:visible")).toHaveCount(stops.length - 1);
        await expect(heading).toBeInViewport();
      }
      await noSidewaysScroll(page);
    });

    test(`pause and resume ambient motion on ${path || "the homepage"}`, async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "no-preference" });
      await page.goto(base + path);
      await page.locator("#c").scrollIntoViewIfNeeded();
      await expect.poll(() => draws(page)).toBeGreaterThan(0);
      await bar(page).getByRole("button", { name: "Pause animations" }).press("Space");
      const count = await still(page);
      await page.mouse.move(180, 250);
      await expect.poll(() => draws(page)).toBe(count);
      await bar(page).getByRole("button", { name: "Resume animations" }).press("Enter");
      await expect.poll(() => draws(page)).toBeGreaterThan(count);
    });
  }

  test("with reduced motion it draws only after a change", async ({ page }) => {
    await page.goto(base + "#paint");
    await expect(page.locator("#c")).toHaveCSS("opacity", "1");
    const before = await still(page);
    const blue = page.getByRole("button", { name: "Paint the walls blue." });
    await blue.click();
    await expect(blue).toHaveAttribute("aria-pressed", "true");
    await expect.poll(() => draws(page)).toBeGreaterThan(before);
    await still(page);
    await page.getByRole("button", { name: "Give everyone a hat." }).click();
    await page.getByRole("button", { name: "Undo all" }).click();
    await expect(page.locator('#says [aria-pressed="true"]')).toHaveCount(0);
  });

  test("reduced motion skips flying confetti", async ({ page }) => {
    await page.goto(base + "#desk");
    await expect(page.locator("#c")).toHaveCSS("opacity", "1");
    const before = await still(page);
    await page.getByRole("button", { name: "Approve both" }).click();
    await expect(page.locator("#approve-say")).toContainText("Done.");
    await expect.poll(() => draws(page)).toBeGreaterThan(before);
    let previous = -1;
    await expect.poll(async () => {
      const count = await draws(page);
      const stopped = count === previous;
      previous = count;
      return stopped;
    }, { intervals: [750], timeout: 30000 }).toBe(true);
  });

  test("the cinema audience stays seated after the film with reduced motion", async ({ page }) => {
    await page.goto(base + "name/index.html");
    const canvas = page.locator("#c");
    await canvas.scrollIntoViewIfNeeded();
    await still(page);
    const frames = await page.evaluate(async () => {
      type Child = {isGroup?: boolean; isPointLight?: boolean; isDirectionalLight?: boolean;
        position: {y:number}; intensity: number};
      type Scene = {children: Child[]; onAfterRender: () => void};
      const proto = (window as unknown as {THREE:{Scene:{prototype: Scene}}}).THREE.Scene.prototype;
      const original = proto.onAfterRender;
      const frame = (event: string) => new Promise<{heights:number[]; glow?:number; sun?:number}>(resolve => {
        proto.onAfterRender = function () {
          proto.onAfterRender = original;
          resolve({
            heights: this.children.filter(child => child.isGroup).map(child => child.position.y),
            glow: this.children.find(child => child.isPointLight)?.intensity,
            sun: this.children.find(child => child.isDirectionalLight)?.intensity,
          });
        };
        document.querySelector("video")!.dispatchEvent(new Event(event));
      });
      return {playing: await frame("play"), ended: await frame("ended")};
    });
    expect(frames.playing).toMatchObject({glow:90, sun:0.55});
    expect(frames.ended).toEqual({heights:Array(9).fill(0.02), glow:26, sun:2.1});
  });

  for (const mode of ["reduce", "pause"] as const) {
    test(`office actions settle immediately with ${mode}`, async ({ page }) => {
      if (mode === "pause") await page.emulateMedia({ reducedMotion: "no-preference" });
      await page.goto(base + "#glass");
      await expect(page.locator("#c")).toHaveCSS("opacity", "1");
      const state = await page.evaluate(async pause => {
        const button = (selector: string) => document.querySelector<HTMLButtonElement>(selector)!;
        const frame = () => new Promise(requestAnimationFrame);
        button("#toss").click();
        if (pause) {
          await frame();
          button(".motion-btn").click();
        }
        button("#approve [value=yes]").click();
        button("#more [value='10']").click();
        await frame();
        await frame();
        return [button("#toss").getAttribute("aria-disabled"), button("#toss-say").textContent];
      }, mode === "pause");
      expect(state).toEqual([null, "Here is a new one."]);
      await expect(page.locator("#n")).toHaveText("16");
      await expect(page.locator("#jobs > div").first()).toHaveCSS("animation-name", "none");
      await expect(page.locator("#approve-say")).toContainText("Done.");
      await still(page);
    });
  }

  test("the glass box is thrown away and a new one arrives", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto(base + "#glass");
    await expect(page.locator("#c")).toHaveCSS("opacity", "1");
    const toss = page.getByRole("button", { name: "Bin the box" });
    await toss.click();
    await expect(page.locator("#toss-say")).toHaveText("The box is gone.");
    await expect(page.locator("#toss-say")).toHaveText("Here is a new one.", { timeout: 30000 });
    await expect(toss).toBeFocused();
    await expect(toss).not.toHaveAttribute("aria-disabled", "true");
  });

  test("labels in the wide view lead to each part of the office", async ({ page }) => {
    await page.setViewportSize({ width: 1180, height: 700 });
    await page.goto(base);
    const labels = page.getByRole("navigation", { name: "Around the office" }).getByRole("link");
    await expect(labels).toHaveCount(8);
    await expect(labels.first()).toBeInViewport({ ratio: 1 });
    await page.getByRole("link", { name: "Racetrack" }).click();
    await expect(page.getByRole("heading", { name: "It also tests improvements." })).toBeInViewport({ ratio: 1 });
    await expect(labels).toHaveCount(0);
  });

  test.describe("on a touchscreen", () => {
    test.use({ hasTouch: true, isMobile: true, viewport: phone });

    test("landscape touchscreens keep a scroll stop at each section", async ({ page }) => {
      await officeLayout(page);
      await page.goto(base);
      for (const [width, height] of [[844, 390], [915, 412]]) {
        await page.setViewportSize({ width, height });
        await expect(page.locator("html")).toHaveCSS("scroll-snap-type", "y mandatory");
        await expect(page.locator("#post")).toHaveCSS("scroll-snap-align", "start");
        await expect(page.locator("#post")).toHaveCSS("scroll-snap-stop", "always");
      }
    });

    async function swipe(page: Page, distance: number, seconds: number) {
      const session = await page.context().newCDPSession(page);
      const y = distance > 0 ? 640 : 300;
      const start = Date.now() / 1000 - seconds;
      for (let i = 0; i <= 8; i++) {
        await session.send("Input.dispatchTouchEvent", {
          type: i ? "touchMove" : "touchStart",
          touchPoints: [{ x: 376, y: y - distance * i / 8 }],
          timestamp: start + seconds * i / 8,
        });
      }
      await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [], timestamp: start + seconds + 0.004 });
      await session.detach();
    }

    for (const reducedMotion of ["reduce", "no-preference"] as const) test(`a quick swipe and a slow drag each move one stop (motion: ${reducedMotion})`, async ({ page }) => {
      await page.emulateMedia({ reducedMotion });
      // Only the scrolling matters here, so leave out the drawing.
      await officeLayout(page);
      await page.goto(base);
      const at = (id: string) => expect.poll(() => page.locator("#" + id).evaluate(async (section) => {
        const top = section.getBoundingClientRect().top;
        await new Promise((done) => setTimeout(done, 300));
        return top === section.getBoundingClientRect().top ? Math.round(top) : "moving";
      })).toBe(0);
      await swipe(page, 260, 0.2);
      await at("post");
      await swipe(page, 240, 0.5);
      await at("role");
      await swipe(page, 400, 0.1);
      await at("bench");
      await swipe(page, -240, 0.5);
      await at("role");
      await swipe(page, -260, 0.2);
      await at("post");
    });
  });
});

test("search engines and link previews get a title, description, image and canonical address", async ({ page }) => {
  for (const [path, title] of [["", "Chaathans | Proactive coding workspace"], ["name/", "How Chaathans got its name | Chaathans"]]) {
    await page.goto(base + path + (path ? "index.html" : ""));
    await expect(page).toHaveTitle(title);
    const site = "https://adarshdigievo.github.io/chaathans/";
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute("href", site + path);
    await expect(page.locator('meta[property="og:url"]')).toHaveAttribute("content", site + path);
    const description = await page.locator('meta[name="description"]').getAttribute("content");
    expect(description!.length).toBeGreaterThan(70);
    expect(description!.length).toBeLessThan(190);
    await expect(page.locator('meta[property="og:description"]')).toHaveAttribute("content", description!);
    const image = await page.locator('meta[property="og:image"]').getAttribute("content");
    expect(image!.startsWith(site + "assets/")).toBe(true);
    expect(existsSync(resolve(root, image!.slice(site.length)))).toBe(true);
    const data = JSON.parse(await page.locator('script[type="application/ld+json"]').textContent() ?? "");
    expect(data["@type"]).toBe(path ? "VideoObject" : "SoftwareApplication");
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  }
});

test("the film loads only when asked, and scenes jump to their part", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => { if (/\.mp4/.test(request.url())) requested.push(request.url()); });
  await page.setViewportSize(phone);
  await page.goto(base + "name/index.html");
  const film = page.locator("video");
  const time = () => film.evaluate((video: HTMLVideoElement) => video.currentTime);
  await expect(film).toHaveJSProperty("controls", false);
  expect(requested).toEqual([]);
  await page.getByRole("button", { name: "Play the story" }).click();
  await expect(film).toHaveJSProperty("controls", true);
  await expect.poll(time).toBeGreaterThan(0);
  const scenes = page.getByRole("list", { name: "Scenes in the story" }).getByRole("link");
  await expect(scenes).toHaveCount(6);
  await scenes.filter({ hasText: "Watch my pull request tonight" }).click();
  await expect.poll(time).toBeGreaterThanOrEqual(50);
  await expect(scenes.nth(4)).toHaveAttribute("aria-current", "true");
  await expect(film).toBeInViewport({ ratio: 1 });
  await expect(page).toHaveURL(base + "name/index.html");
});

test("the story has native playback and a transcript when scripts fail", async ({ page, browserName }) => {
  await page.route("**/*.js", (route) => route.abort());
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto(base);
  await bar(page).getByRole("link", { name: "About the name" }).click();
  // Wait for the deferred menu script's error handler before inspecting navigation.
  await page.waitForURL(base + "name/index.html", { waitUntil: "load" });
  await expect(page.locator("html")).not.toHaveClass(/\bfolds\b/);
  await expect(menuButton(page)).toBeHidden();
  await checkLinks(page);
  const film = page.locator("video");
  await expect(film).toHaveJSProperty("controls", true);
  if (browserName === "webkit") await film.click();
  else await film.press("Space");
  await expect.poll(() => film.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0);
  await page.getByText("Transcript and sources").click();
  await expect(page.locator("details p").first()).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await expect(page.getByRole("heading", { name: "A proactive coding workspace." })).toBeVisible();
});
