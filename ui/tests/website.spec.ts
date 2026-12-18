import { expect, test, type Page } from "@playwright/test";
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { preview, type PreviewServer } from "vite";

const root = resolve(import.meta.dirname, "../../website");
let base: string;
let site: PreviewServer;
const repo = "https://github.com/adarshdigievo/chaathans";
const latest = repo + "/releases/latest";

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
  // Exercise the Pages project path without contacting any outside service.
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    // WebKit routes the name page’s local video blob through this handler.
    if (url.protocol === "blob:" && url.origin === new URL(base).origin && request.method() === "GET") {
      return route.continue();
    }
    if (!url.href.startsWith(base) || request.method() !== "GET") {
      await route.abort();
      throw Error("Unexpected request from static demo: " + url);
    }
    await route.continue();
  });
  await page.emulateMedia({ reducedMotion: "reduce" });
});

async function checkHeader(page: Page) {
  const bar = page.getByRole("banner");
  const menu = bar.getByRole("button", { name: "Menu" });
  if (await menu.isVisible() && await menu.getAttribute("aria-expanded") === "false") await menu.click();
  const github = bar.getByRole("link", { name: "GitHub" });
  await expect(github).toHaveAttribute("href", repo);
  for (const name of ["GitHub", "Download"]) {
    const link = bar.getByRole("link", { name });
    await expect(link.locator("span:visible, svg:visible").first()).toBeInViewport();
  }
  await expect(bar.getByRole("link", { name: "The name" })).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
}

test("downloads, source and browser instructions survive script failures", async ({ page }) => {
  await page.route("**/*.js", (route) => route.abort());
  await page.route(latest, (route) => route.fulfill({ contentType: "text/plain", body: "Release assets" }));
  await page.setViewportSize({ width: 375, height: 667 });
  await page.goto(base);
  await checkHeader(page);
  await expect(page.getByRole("heading", { name: "Proactive coding agent" })).toBeInViewport();
  await expect(page.locator(".cap")).toHaveCount(6);
  await expect(page.locator(".cap").last()).toHaveCSS("opacity", "1");
  await expect(page.locator(".panel:visible")).toHaveCount(5);
  await expect(page.locator(".act:visible")).toHaveCount(0);
  await page.getByRole("banner").getByRole("link", { name: "Download" }).click();
  await expect(page.locator("#get")).toBeInViewport();
  for (const platform of [/macOS/, /Windows.*alpha/, /Linux.*alpha/]) {
    await expect(page.locator("#get").getByRole("link", { name: platform })).toHaveAttribute("href", latest);
  }
  await expect(page.locator(".cli pre")).toHaveText("uv tool install chaathans\nchaathans agents install\nchaathans serve");
  await page.getByRole("link", { name: /macOS/ }).click();
  await expect(page).toHaveURL(latest);
});

test("scene controls, decision and replay work with a keyboard", async ({ page }) => {
  await page.goto(base);
  const cues = page.getByRole("group", { name: "Scenes" }).getByRole("button");
  const captions = page.locator(".cap");
  await expect(cues).toHaveCount(6);
  for (let i = 0; i < 6; ++i) {
    await cues.nth(i).press("Enter");
    await expect(cues.nth(i)).toHaveAttribute("aria-current", "true");
    await expect(captions.nth(i)).toHaveCSS("opacity", "1");
    await expect(captions.nth(i).locator("p").first()).toBeInViewport({ ratio: 1 });
  }
  await page.keyboard.press("Tab");
  await expect(page.locator("#ok")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#line")).toContainText("Applied.");
  const branch = page.locator("#fresh");
  await expect(branch).toHaveAttribute("transform", /scale\(1\.000\)/);
  await cues.first().click();
  await expect(branch).toHaveAttribute("transform", /scale\(0\.000\)/);
  await cues.last().click();
  await expect(branch).toHaveAttribute("transform", /scale\(1\.000\)/);
  await page.getByRole("button", { name: "Play it again" }).click();
  await expect(cues.first()).toHaveAttribute("aria-current", "true");
  await cues.last().click();
  await page.locator("#no").click();
  await expect(page.locator("#line")).toContainText("Declined.");
  await expect(page.locator("#ok")).toBeFocused();
});

test("scrolling a focused caption away keeps keyboard navigation in the play", async ({ page }) => {
  await page.goto(base);
  await page.locator(".cap.on a").first().focus();
  await page.evaluate(() => window.scrollTo(0, innerHeight * 1.3));
  const cues = page.getByRole("group", { name: "Scenes" }).getByRole("button");
  await expect(cues.nth(1)).toHaveAttribute("aria-current", "true");
  await expect(cues.nth(1)).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(cues.nth(2)).toBeFocused();
});

test("Tab continues in Downloads after following the link or scrolling past the play", async ({ page }) => {
  await page.goto(base);
  const download = page.locator(".cap a").first();
  const installer = page.locator("#get .os a").first();
  await download.press("Enter");
  await expect(page.locator("#get")).toBeInViewport();
  await page.keyboard.press("Tab");
  await expect(installer).toBeFocused();
  await page.goto(base);
  await download.focus();
  await page.evaluate(() => window.scrollTo(0, innerHeight * 1.3));
  await expect(page.getByRole("button", { name: "A review comes in" })).toBeFocused();
  await page.locator("#get").evaluate(section => section.scrollIntoView());
  await page.keyboard.press("Tab");
  await expect(installer).toBeFocused();
  await expect(installer).toBeInViewport();
});

test("a focused scene cue hands off to its caption in a short window", async ({ page }) => {
  await page.goto(base);
  const cue = page.getByRole("button", { name: "A second check" });
  await cue.press("Enter");
  await expect(cue).toBeFocused();
  await page.setViewportSize({ width: 568, height: 320 });
  const caption = page.locator(".cap").nth(4);
  await expect(caption).toBeFocused();
  await expect(caption).toBeInViewport();
  await page.keyboard.press("Tab");
  await expect(page.locator("#ok")).toBeFocused();
});

test("header focus follows the visible controls across the menu breakpoint", async ({ page }) => {
  for (const path of ["", "name/index.html"]) {
    await page.setViewportSize({ width: 1000, height: 720 });
    await page.goto(base + path);
    const bar = page.getByRole("banner");
    const link = bar.getByRole("link", { name: "The name" });
    const menu = bar.getByRole("button", { name: "Menu" });
    await link.focus();
    await page.setViewportSize({ width: 860, height: 720 });
    await expect(menu).toBeFocused();
    await page.setViewportSize({ width: 861, height: 720 });
    await expect(link).toBeFocused();
    const home = bar.getByRole("link", { name: "Chaathans" });
    await home.focus();
    await page.setViewportSize({ width: 390, height: 720 });
    await expect(menu).toBeVisible();
    await expect(home).toBeFocused();
  }
});

test.describe("touchscreen scenes across browser engines", () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test("each touch sequence moves one scene and the cue buttons still work", async ({ page }) => {
    await page.goto(base);
    const cues = page.locator("#cues button");
    await expect(page.locator("#play")).toHaveCSS("touch-action", "pinch-zoom");
    // Simulate the same input sequence in engines without a native swipe API.
    // The Chromium tests below also exercise real scrolling and momentum.
    for (const direction of [1, -1]) {
      for (let i = 1; i <= 5; i++) {
        await page.locator("#stage").evaluate((stage, sign) => {
          function send(type: string, distance: number) {
            const event = new Event(type, { bubbles: true, cancelable: true });
            const point = { clientX: 160, clientY: 350 - sign * distance };
            Object.defineProperty(event, "touches", { value: type === "touchend" ? [] : [point] });
            Object.defineProperty(event, "changedTouches", { value: [point] });
            stage.dispatchEvent(event);
          }
          send("touchstart", 0);
          for (const d of [3, 18, 40, 125, 260]) send("touchmove", d);
          send("touchend", 260);
        }, direction);
        await expect(cues.nth(direction === 1 ? i : 5 - i)).toHaveAttribute("aria-current", "true");
      }
    }
    await cues.last().tap();
    await expect(page.locator("#ok")).toBeInViewport();
    await expect(page.locator("#play")).toHaveCSS("touch-action", "auto");
  });
});

test.describe("touch navigation in the hero", () => {
  test.skip(({ browserName }) => browserName !== "chromium", "Touch input uses the Chrome DevTools Protocol.");
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

  // Drive actual touch input so the browser also generates native fling momentum.
  async function swipe(page: Page, distance: number, flick = false, firstMove?: { x: number; y: number }, horizontal = 0) {
    const session = await page.context().newCDPSession(page);
    const y = distance > 0 ? 585 : 160;
    const duration = flick ? 0.06 : 0.36;
    const start = Date.now() / 1000 - duration;
    try {
      for (let i = 0; i <= 4; i++) {
        await session.send("Input.dispatchTouchEvent", {
          type: i ? "touchMove" : "touchStart",
          touchPoints: [i === 1 && firstMove ? firstMove : { x: 196 + horizontal * i / 4, y: y - distance * i / 4 }],
          timestamp: start + duration * i / 4,
        });
      }
      await session.send("Input.dispatchTouchEvent", {
        type: "touchEnd", touchPoints: [], timestamp: start + duration + (flick ? 0.002 : 0.14),
      });
    } finally {
      await session.detach();
    }
  }

  test("a short swipe advances immediately and each new swipe moves one scene", async ({ page }) => {
    await page.goto(base);
    const cues = page.locator("#cues button");
    await swipe(page, 128);
    await expect(cues.nth(1)).toHaveAttribute("aria-current", "true");
    for (const i of [2, 3, 4, 5]) {
      await swipe(page, 160);
      await expect(cues.nth(i)).toHaveAttribute("aria-current", "true");
    }
    await swipe(page, -150);
    await expect(cues.nth(4)).toHaveAttribute("aria-current", "true");
    await swipe(page, 140);
    await expect(cues.last()).toHaveAttribute("aria-current", "true");
    await swipe(page, 200);
    await expect(page.locator("#needs")).toBeInViewport();
  });

  test("a fast flick cannot skip scenes or keep scrolling after release", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto(base);
    await swipe(page, 438, true);
    await expect(page.locator(".cap").nth(1)).toHaveCSS("opacity", "1");
    await expect(page.locator("#cues [aria-current]")).toHaveAttribute("aria-label", "A review comes in");
    await swipe(page, -438, true);
    await expect(page.locator(".cap").first()).toHaveCSS("opacity", "1");
    await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
  });

  test("a flick starting slightly sideways still advances just one scene", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto(base);
    // The first movement is 20px across and 10px down, then the swipe turns vertical.
    await swipe(page, 390, true, { x: 216, y: 595 });
    await expect(page.locator(".cap").nth(1)).toHaveCSS("opacity", "1");
    await swipe(page, 390, true, { x: 213, y: 570 });
    await expect(page.locator(".cap").nth(2)).toHaveCSS("opacity", "1");
  });

  test("a mostly sideways flick cannot scroll a middle scene out of view", async ({ page }) => {
    await page.goto(base);
    const current = page.getByRole("button", { name: "Trying an idea" });
    await current.tap();
    await swipe(page, 60, true, undefined, 70);
    await expect(current).toHaveAttribute("aria-current", "true");
    expect(await page.evaluate(() => scrollY)).toBe(0);
    await swipe(page, 120);
    await expect(page.getByRole("button", { name: "A second check" })).toHaveAttribute("aria-current", "true");
    expect(await page.evaluate(() => scrollY)).toBe(0);
  });

  test("a swipe in the partly visible hero restores it and advances one scene", async ({ page }) => {
    await page.goto(base);
    await page.getByRole("button", { name: "A second check" }).tap();
    await page.evaluate(() => scrollTo(0, 200));
    await swipe(page, 135);
    await expect(page.getByRole("button", { name: "You decide" })).toHaveAttribute("aria-current", "true");
    expect(await page.evaluate(() => scrollY)).toBe(0);
  });

  test("curved swipes on the final scene can go back or continue down the page", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await page.goto(base);
    const last = page.getByRole("button", { name: "You decide" });
    await last.tap();
    await swipe(page, -200, true, { x: 200, y: 141 });
    await expect(page.getByRole("button", { name: "A second check" })).toHaveAttribute("aria-current", "true");
    await last.tap();
    await swipe(page, 200, true, { x: 216, y: 589 });
    await expect(page.locator("#needs")).toBeInViewport();
  });

  test("a slightly drifting tap activates the cue and rotation preserves its scene", async ({ page }) => {
    await page.goto(base);
    const cue = page.getByRole("button", { name: "Trying an idea" });
    const box = (await cue.boundingBox())!;
    const session = await page.context().newCDPSession(page);
    try {
      for (const offset of [0, 5]) {
        await session.send("Input.dispatchTouchEvent", {
          type: offset ? "touchMove" : "touchStart",
          touchPoints: [{ x: box.x + box.width / 2 + offset, y: box.y + box.height / 2 + offset }],
        });
      }
      await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    } finally {
      await session.detach();
    }
    await expect(cue).toHaveAttribute("aria-current", "true");
    await page.setViewportSize({ width: 844, height: 390 });
    await expect(cue).toBeHidden();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(cue).toHaveAttribute("aria-current", "true");
    await expect(page.locator(".cap.on")).toBeInViewport();
  });

  test("rotation follows the scene after swipes and the caption read in landscape", async ({ page }) => {
    await page.goto(base);
    for (let i = 0; i < 4; i++) await swipe(page, 130);
    await expect(page.getByRole("button", { name: "A second check" })).toHaveAttribute("aria-current", "true");
    await page.setViewportSize({ width: 844, height: 390 });
    await expect(page.locator("#cues")).toBeHidden();
    await expect(page.locator(".cap").nth(4)).toBeInViewport({ ratio: 0.9 });
    await page.locator(".cap").last().evaluate(caption => caption.scrollIntoView({ block: "center" }));
    await expect(page.locator("#ok")).toBeInViewport();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole("button", { name: "You decide" })).toHaveAttribute("aria-current", "true");
    await expect(page.locator("#ok")).toBeInViewport();
  });

  test("the hero reserves single-finger swipes until the final scene", async ({ page }) => {
    await page.goto(base);
    const play = page.locator("#play");
    await expect(play).toHaveCSS("touch-action", "pinch-zoom");
    await expect(play.locator(".house")).toHaveCSS("touch-action", "pinch-zoom");
    await swipe(page, 40);
    await expect(page.getByRole("button", { name: "A review comes in" })).toHaveAttribute("aria-current", "true");
    await page.getByRole("button", { name: "You decide" }).tap();
    await expect(play).toHaveCSS("touch-action", "auto");
  });

  test("a sideways start on a partly scrolled final scene can still turn back", async ({ page }) => {
    await page.goto(base);
    await page.getByRole("button", { name: "You decide" }).tap();
    await page.evaluate(() => scrollTo(0, 100));
    await swipe(page, -180, true, { x: 211, y: 165 });
    await expect(page.getByRole("button", { name: "A second check" })).toHaveAttribute("aria-current", "true");
    expect(await page.evaluate(() => scrollY)).toBe(0);
  });

  test("rotating in Needs you keeps the reader beyond the captions", async ({ page }) => {
    await page.goto(base);
    await page.getByRole("button", { name: "You decide" }).tap();
    await page.locator("#needs").evaluate(section => scrollTo(0, section.offsetTop - 40));
    await expect(page.locator("#needs")).toBeInViewport();
    await page.setViewportSize({ width: 844, height: 390 });
    await expect(page.locator("#cues")).toBeHidden();
    await expect(page.locator("#needs")).toBeInViewport();
  });

  test("dragging down in the partly visible opening scene returns to the top", async ({ page }) => {
    await page.goto(base);
    await page.evaluate(() => scrollTo(0, 110));
    await swipe(page, -160, true);
    await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
    await expect(page.locator("#cues button").first()).toHaveAttribute("aria-current", "true");
  });

  test("the same item stays in view when rotating below the hero in either direction", async ({ page }) => {
    await page.goto(base);
    const item = page.locator("#needs .item").nth(2);
    await item.evaluate(el => scrollBy(0, el.getBoundingClientRect().top - 90));
    await expect(item).toBeInViewport();
    for (const [width, height] of [[844, 390], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await expect(page.locator("#cues")).toBeVisible({ visible: height >= 600 });
      await expect(item).toBeInViewport();
      await expect.poll(() => item.evaluate(el => Math.abs(el.getBoundingClientRect().top - 90))).toBeLessThan(3);
    }
  });

  test("a native pan cannot snap a partly scrolled page to the hero", async ({ page }) => {
    await page.goto(base);
    await page.getByRole("button", { name: "You decide" }).tap();
    await page.evaluate(() => scrollTo(0, 100));
    // Start a native exit, then reverse while still below the top.
    await swipe(page, -60, false, { x: 196, y: 141 });
    await expect(page.getByRole("button", { name: "You decide" })).toHaveAttribute("aria-current", "true");
    expect(await page.evaluate(() => scrollY)).toBeGreaterThan(0);
  });

  test("a slow exit from the last scene scrolls only the dragged distance", async ({ page }) => {
    await page.goto(base);
    await page.getByRole("button", { name: "You decide" }).tap();
    await swipe(page, 80);
    await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(10);
    expect(await page.evaluate(() => scrollY)).toBeLessThan(150);
  });

  test("tapping a cue while zoomed keeps the caption in view", async ({ page }) => {
    await page.goto(base);
    const session = await page.context().newCDPSession(page);
    try {
      await session.send("Emulation.setPageScaleFactor", { pageScaleFactor: 2 });
      await expect(page.locator("#play")).toHaveCSS("touch-action", "auto");
      const top = () => page.evaluate(() => visualViewport!.pageTop);
      await swipe(page, 210);
      await expect.poll(top).toBeGreaterThan(100);
      const before = await top();
      const cue = page.getByRole("button", { name: "A review comes in" });
      const box = (await cue.boundingBox())!;
      await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
      await expect(cue).toHaveAttribute("aria-current", "true");
      expect(await top()).toBeCloseTo(before, 0);
    } finally {
      await session.detach();
    }
  });

  test("tapping the last cue lets the next swipe leave the hero", async ({ page }) => {
    await page.goto(base);
    await page.getByRole("button", { name: "You decide" }).tap();
    await expect(page.locator("#ok")).toBeInViewport();
    await swipe(page, 120);
    await expect(page.locator("#needs")).toBeInViewport();
  });

  test("scrolling back from below the hero preserves the last scene", async ({ page }) => {
    await page.goto(base);
    const last = page.getByRole("button", { name: "You decide" });
    await last.tap();
    await expect(last).toHaveAttribute("aria-current", "true");
    await page.locator("#needs").evaluate(section => scrollTo(0, section.offsetTop + 100));
    await swipe(page, -425, true);
    await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
    await expect(last).toBeInViewport();
    await expect(last).toHaveAttribute("aria-current", "true");
    await swipe(page, -135);
    await expect(page.getByRole("button", { name: "A second check" })).toHaveAttribute("aria-current", "true");
  });

  test("a shorter stage with mobile browser bars still handles a reverse swipe", async ({ page }) => {
    await page.goto(base);
    await page.addStyleTag({ content: ".staged .house { height: 744px; }" });
    await page.getByRole("button", { name: "You decide" }).tap();
    await page.evaluate(() => {
      const house = document.querySelector(".house")!;
      const play = document.querySelector("#play")!;
      scrollTo(0, play.clientHeight - house.clientHeight);
    });
    await swipe(page, -438, true);
    await expect(page.getByRole("button", { name: "A second check" })).toHaveAttribute("aria-current", "true");
    await expect(page.locator(".house")).toBeInViewport({ ratio: 1 });
    expect(await page.evaluate(() => scrollY)).toBe(0);
  });

  test("taps, small adjustments and swipes on a short screen keep their usual behavior", async ({ page }) => {
    await page.goto(base);
    await swipe(page, 18);
    await expect(page.locator("#cues button").first()).toHaveAttribute("aria-current", "true");
    await page.getByRole("button", { name: "A second check" }).tap();
    await expect(page.locator(".cap.on")).toContainText("Another agent");
    await page.setViewportSize({ width: 780, height: 590 });
    await page.evaluate(() => scrollTo(0, 0));
    await expect(page.locator("#cues")).toBeHidden();
    await swipe(page, 180);
    await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(40);
  });
});

test("reduced motion stops parallax, including when changed during the play", async ({ page }) => {
  await page.goto(base);
  const cue = page.getByRole("button", { name: "A review comes in" });
  await cue.hover();
  expect(await cue.evaluate(button => getComputedStyle(button, "::after").transitionDuration)).toBe("0s");
  await cue.click();
  expect(await page.evaluate(() => document.getAnimations().length)).toBe(0);
  const far = page.locator("#far");
  const nextFrame = () => page.evaluate(() => new Promise<void>(done =>
    requestAnimationFrame(() => requestAnimationFrame(() => done()))));
  await page.mouse.move(5, 5);
  await nextFrame();
  await expect(far).toHaveAttribute("transform", "translate(0 0)");
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await nextFrame();
  await page.mouse.move(1100, 5);
  await expect(far).not.toHaveAttribute("transform", "translate(0 0)");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(far).toHaveAttribute("transform", "translate(0 0)");
});

test("the play settles on its own and still responds to scene controls", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.setViewportSize({ width: 375, height: 667 });
  await page.goto(base);
  await expect(page.getByRole("button", { name: /pause|resume/i })).toHaveCount(0);
  await expect.poll(() => page.locator("#play").evaluate(play =>
    play.getAnimations({ subtree: true }).length), { timeout: 9000 }).toBe(0);
  const imp = page.locator("#imp");
  const pose = await imp.getAttribute("transform");
  await page.evaluate(() => new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
  expect(await imp.getAttribute("transform")).toBe(pose);
  const wing = page.locator("#wing");
  const restingWing = await wing.getAttribute("transform");
  await page.mouse.move(230, 600, { steps: 6 });
  await page.evaluate(() => new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
  expect(await wing.getAttribute("transform")).toBe(restingWing);
  await page.getByRole("button", { name: "A second check" }).click();
  await expect(page.locator(".cap.on")).toContainText("Another agent");
  await expect(imp).not.toHaveAttribute("transform", pose!);
});

test("short windows keep every caption reachable across rotation", async ({ page }) => {
  await page.goto(base);
  for (const [width, height] of [[568, 320], [844, 390], [1280, 480]]) {
    await page.setViewportSize({ width, height });
    await expect(page.locator("#cues")).toBeHidden();
    for (const caption of await page.locator(".cap").all()) {
      const paragraph = caption.locator("p").first();
      await paragraph.evaluate(node => node.scrollIntoView({ block: "center", behavior: "instant" }));
      await expect(paragraph).toBeInViewport({ ratio: 1 });
      await expect(caption).toHaveCSS("opacity", "1");
    }
    await page.locator("#ok").scrollIntoViewIfNeeded();
    await expect(page.locator("#ok")).toBeInViewport({ ratio: 1 });
    await page.locator("#ok").press("Enter");
    await page.getByRole("button", { name: "Play it again" }).press("Enter");
    const download = page.locator(".cap a").first();
    await expect(download).toBeFocused();
    await expect(download).toBeInViewport({ ratio: 1 });
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.locator(".cap .btn").first()).toBeInViewport({ ratio: 1 });
});

test("sample decisions stay local, update the count and reset all five rows", async ({ page }) => {
  await page.setViewportSize({ width: 568, height: 320 });
  await page.goto(base + "#needs");
  const rows = page.locator(".item");
  await expect(rows).toHaveCount(5);
  await rows.last().locator(".row").click();
  await expect(rows.first().locator(".row")).toHaveAttribute("aria-expanded", "false");
  let remaining = 5;
  for (const [i, choice, result] of [
    [4, "no", "Dismissed."], [0, "yes", "Applied."], [1, "no", "Declined."],
    [2, "yes", "Posted."], [3, "yes", "Applied to 2 files."],
  ] as const) {
    const row = rows.nth(i);
    await expect(row.locator(".row")).toHaveAttribute("aria-expanded", "true");
    await row.locator(`[data-d="${choice}"]`).click();
    await expect(row.locator(".out")).toContainText(result);
    await expect(page.getByRole("status")).toContainText(result);
    await expect(page.locator("#count")).toHaveText(String(--remaining));
  }
  await expect(page.locator("#num")).toContainText(/Nothing\s*needs you/);
  await expect(page.locator("#reset")).toBeFocused();
  await expect(page.locator("#reset")).toBeInViewport();
  await page.locator("#reset").click();
  await expect(page.locator("#count")).toHaveText("5");
  await expect(page.getByRole("status")).toContainText("Sample list reset. 5 remaining.");
  await expect(rows.first().locator(".row")).toBeFocused();
  await expect(page.locator(".done")).toHaveCount(0);
});

test("a second click during the closing transition cannot undo a sample decision", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto(base + "#needs");
  const first = page.locator(".item").first();
  await first.locator(".act").evaluateAll(buttons => {
    for (const button of buttons) (button as HTMLButtonElement).click();
  });
  await expect(first.locator(".out")).toContainText("Applied.");
  await expect(page.locator("#count")).toHaveText("4");
});

test("the smallest header, labels and name page work at the project path", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto(base);
  await checkHeader(page);
  await expect(page.locator("#grid article svg")).toHaveCount(8);
  await page.getByRole("link", { name: "The name", exact: true }).click();
  await page.waitForURL(base + "name/index.html", { waitUntil: "domcontentloaded" });
  const menu = page.getByRole("banner").getByRole("button", { name: "Menu" });
  await expect(menu).toBeVisible();
  await checkHeader(page);
  await page.keyboard.press("Escape");
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await page.getByRole("button", { name: "Play the story" }).click();
  await expect.poll(() => page.locator("video").evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0);
  await menu.click();
  await page.getByRole("banner").getByRole("link", { name: "Download" }).click();
  await expect(page.locator("#get")).toBeInViewport();
});

test("Download from the name page leaves the heading in view on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto(base + "name/index.html");
  const bar = page.getByRole("banner");
  await bar.getByRole("button", { name: "Menu" }).click();
  await bar.getByRole("link", { name: "Download" }).click();
  await expect(page).toHaveURL(base + "index.html#get");
  await page.evaluate(async () => {
    await document.fonts.ready;
    // Wait for fragment navigation to settle before checking the final position.
    let previous = -1;
    while (previous !== window.scrollY) {
      previous = window.scrollY;
      await new Promise(requestAnimationFrame);
    }
  });
  await expect(page.locator("#get h2")).toBeInViewport({ ratio: 1 });
});

test("the phone menu opens, closes with Escape and stays out of the way on wide screens", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(base);
  const bar = page.getByRole("banner");
  const menu = bar.getByRole("button", { name: "Menu" });
  const name = bar.getByRole("link", { name: "The name" });
  await expect(name).toBeHidden();
  await menu.click();
  await expect(menu).toHaveAttribute("aria-expanded", "true");
  for (const link of ["The name", "GitHub", "Download"]) {
    await expect(bar.getByRole("link", { name: link })).toBeInViewport({ ratio: 1 });
  }
  await page.keyboard.press("Escape");
  await expect(name).toBeHidden();
  await expect(menu).toBeFocused();
  await menu.click();
  await bar.getByRole("link", { name: "Download" }).click();
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("#get")).toBeInViewport();
  await page.setViewportSize({ width: 1180, height: 800 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(menu).toBeHidden();
  await expect(name).toBeInViewport();
  await expect(bar.getByRole("link")).toHaveCount(4);
});

test("tabbing out of the phone menu reveals the focused play control", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.setViewportSize({ width: 320, height: 600 });
  await page.goto(base);
  const menu = page.getByRole("button", { name: "Menu" });
  await menu.press("Enter");
  for (let i = 0; i < 4; i++) await page.keyboard.press("Tab");
  const start = page.getByRole("button", { name: "Start", exact: true });
  await expect(start).toBeFocused();
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await start.click({ trial: true });
});

for (const file of ["icons.js", "menu.js"]) {
  test(`phone navigation stays visible when only ${file} fails`, async ({ page }) => {
    await page.route("**/" + file, route => route.abort());
    await page.setViewportSize({ width: 320, height: 600 });
    for (const path of ["", "name/index.html"]) {
      await page.goto(base + path);
      await page.evaluate(() => document.fonts.ready);
      await expect(page.locator(".menu-btn")).toBeHidden();
      for (const width of [320, 280]) {
        await page.setViewportSize({ width, height: 600 });
        await expect(page.getByRole("banner").getByRole("link", { name: "Chaathans" })).toBeInViewport();
        await checkHeader(page);
      }
    }
  });
}

test("search engines and link previews get a title, description, image and canonical address", async ({ page }) => {
  for (const [path, title] of [["", "Chaathans | Proactive coding agent"], ["name/", "How Chaathans got its name | Chaathans"]]) {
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

test("the story has native playback and a transcript when scripts fail", async ({ page, browserName }) => {
  await page.route("**/*.js", (route) => route.abort());
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto(base);
  await checkHeader(page);
  await page.getByRole("link", { name: "The name", exact: true }).click();
  await checkHeader(page);
  const film = page.locator("video");
  await expect(film).toHaveJSProperty("controls", true);
  if (browserName === "webkit") await film.click();
  else await film.press("Space");
  await expect.poll(() => film.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0);
  await page.getByText("Transcript and sources").click();
  await expect(page.locator("details p").first()).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Proactive coding agent" })).toBeVisible();
});
