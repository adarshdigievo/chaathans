import type { Page } from "@playwright/test";

// On macOS WebKit, Option-Tab includes buttons, links and radio groups in the native focus order.
export function tabKey(page: Page, backwards = false) {
  const macWebKit = process.platform === "darwin" &&
    page.context().browser()?.browserType().name() === "webkit";
  return (backwards ? "Shift+" : "") + (macWebKit ? "Alt+" : "") + "Tab";
}
