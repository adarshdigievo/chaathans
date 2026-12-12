import { useLayoutEffect } from "react";
import type { Preferences,ThemeColors } from "./types";
import { applyTypography } from "./typography";
const hex = /^#[0-9a-f]{6}$/i;
const channels = (s: string) =>
  [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16));
const luminance = (s: string) =>
  channels(s)
    .map((c) => c / 255)
    .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
    .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
function ratio(a: string, b: string) {
  const x = luminance(a),
    y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
function mix(a: string, b: string, t: number) {
  const first = channels(a),
    last = channels(b);
  return (
    "#" +
    first
      .map((x, i) =>
        Math.round(x + (last[i] - x) * t)
          .toString(16)
          .padStart(2, "0"),
      )
      .join("")
  );
}
function readable(fg: string, bg: string, minimum: number) {
  const end =
    ratio("#ffffff", bg) > ratio("#000000", bg) ? "#ffffff" : "#000000";
  for (let i = 0; i <= 20; i++) {
    const color = mix(fg, end, i / 20);
    if (ratio(color, bg) >= minimum) return color;
  }
  return end;
}
export function customTokens(t: ThemeColors): Record<string, string> {
  if (!t || !hex.test(t.background) || !hex.test(t.accent)) return {};
  const dark = t.mode === "dark",
    bg = t.background,
    ink = dark ? "#f1f1ed" : "#232321",
    edge = dark ? "#ffffff" : "#000000";
  const accent = readable(t.accent, bg, 4.5);
  return {
    "--bg": bg,
    "--sidebar": mix(bg, "#000000", dark ? 0.15 : 0.035),
    "--surface": mix(bg, "#ffffff", dark ? 0.055 : 0.55),
    "--text": readable(ink, bg, 7),
    "--muted": readable(mix(bg, ink, 0.62), bg, 4.7),
    "--border": mix(bg, edge, dark ? 0.19 : 0.16),
    "--accent": accent,
    "--on-accent":
      ratio("#ffffff", accent) > ratio("#000000", accent)
        ? "#ffffff"
        : "#000000",
    "--focus": readable(accent, bg, 4.5),
    "--ok": readable("#429168", bg, 4.5),
    "--warning": readable(dark ? "#e3b269" : "#86540b", bg, 4.5),
    "--danger": readable("#c4554d", bg, 4.5),
  };
}
function applyTheme(p: Pick<Preferences, "theme" | "custom_theme">, systemDark: boolean) {
  const root = document.documentElement;
  for (const k of [
    "--bg",
    "--sidebar",
    "--surface",
    "--border",
    "--text",
    "--muted",
    "--accent",
    "--on-accent",
    "--focus",
    "--ok",
    "--warning",
    "--danger",
  ])
    root.style.removeProperty(k);
  const custom = p.theme === "custom" && p.custom_theme ? p.custom_theme : null;
  root.dataset.theme = custom
    ? custom.mode
    : p.theme === "system"
      ? systemDark
        ? "dark"
        : "light"
      : p.theme;
  if (custom)
    for (const [k, v] of Object.entries(customTokens(custom)))
      root.style.setProperty(k, v);
}

export function useAppearance(preferences?: Pick<Preferences, "theme" | "custom_theme" | "typography">) {
  const fonts = preferences?.typography;
  useLayoutEffect(() => { applyTypography(document.documentElement, fonts); }, [fonts]);
  const mode = preferences?.theme;
  const palette = preferences?.custom_theme;
  useLayoutEffect(() => {
    if (!mode) return;
    const media = matchMedia("(prefers-color-scheme: dark)");
    const update = () => applyTheme({theme:mode, custom_theme:palette ?? null}, media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [mode, palette?.mode, palette?.accent, palette?.background]);
}
