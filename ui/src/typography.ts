import type { Typography } from "./types";

export const defaultTypography: Typography = {
  ui_font: "", chat_font: "", code_font: "", ui_size: 13, chat_size: 14, code_size: 12,
};

const system = '-apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif';
const mono = '"Geist Mono", ui-monospace, SFMono-Regular, Consolas, monospace';

export function fontStack(name: string, fallback: string) {
  return name.trim() ? '"' + name.trim().replace(/["\\]/g, "\\$&") + '", ' + fallback : fallback;
}

export function applyTypography(root: HTMLElement, settings = defaultTypography) {
  const ui = fontStack(settings.ui_font, system);
  const vars = {
    "--font-ui": ui,
    "--font-chat": fontStack(settings.chat_font, ui),
    "--font-mono": fontStack(settings.code_font, mono),
    "--text-ui": settings.ui_size + "px",
    "--chat-size": settings.chat_size + "px",
    "--code-size": settings.code_size + "px",
  };
  for (const [key, value] of Object.entries(vars)) {
    if (root.style.getPropertyValue(key) !== value) root.style.setProperty(key, value);
  }
}
