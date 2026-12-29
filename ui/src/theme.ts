import { useLayoutEffect } from "react";
import { builtins } from "./palettes";
import type { Preferences, ThemeColors } from "./types";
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
// Keep the requested hue, but pull bright or saturated canvas colors toward
// a quiet surface in the selected mode. Normal paper and ink colors pass through.
function canvas(color: string, dark: boolean) {
  for (let i = 0; i <= 24; i++) {
    const candidate = mix(color, dark ? "#17181c" : "#fafafa", i / 24);
    const rgb = channels(candidate);
    const low = Math.min(...rgb), high = Math.max(...rgb);
    if (high - low <= (dark ? 30 : 20) && (dark ? high <= 65 : low >= 224)) return candidate;
  }
  return dark ? "#17181c" : "#fafafa";
}

export function customTokens(t: ThemeColors): Record<string, string> {
  if (!t || typeof t.background !== "string" || typeof t.accent !== "string" ||
    !hex.test(t.background) || !hex.test(t.accent) || !["dark","light"].includes(t.mode)) return {};
  const dark = t.mode === "dark";
  const bg = canvas(t.background, dark);
  const edge = dark ? "#ffffff" : "#000000";
  const sidebar = mix(bg, "#000000", dark ? 0.15 : 0.035);
  const surface = mix(bg, "#ffffff", dark ? 0.055 : 0.55);
  const rgb = channels(t.accent);
  const chroma = Math.max(...rgb) - Math.min(...rgb);
  const accentSeed = chroma > 135
    ? mix(t.accent, dark ? "#dfdfe4" : "#363640", 1 - 135 / chroma)
    : t.accent;
  // White-on-white and very dark accents otherwise erase the user bubble
  // and the active chat highlight even when the text itself is legible.
  function tint(surface: string, amount: number, min: number) {
    const wash = mix(surface, accentSeed, amount);
    for (let i = 0; i < 25; i++) {
      const candidate = mix(wash, edge, i / 100);
      if (ratio(candidate, surface) >= min && ratio(candidate, edge) < ratio(surface, edge)) return candidate;
    }
    return mix(surface, edge, 0.15);
  }
  const selected = tint(sidebar, 0.12, 1.16);
  const bubble = tint(bg, 0.08, 1.08);
  const base = builtins.slate[t.mode];
  const surfaces = [bg, sidebar, surface, selected, bubble, base["--plusbg"], base["--minusbg"], base["--hunk"]];
  // The lightest dark surface (or darkest light one) is the limiting case.
  const limit = surfaces.reduce((a,b) => ratio(edge,a) < ratio(edge,b) ? a : b);
  function readable(seed: string, min = 4.5) {
    for (let i = 0; i < 40; i++) {
      const candidate = mix(seed, edge, i / 40);
      if (ratio(candidate, limit) >= min) return candidate;
    }
    return edge;
  }
  const accent = readable(accentSeed);
  return {
    ...base, "--bg": bg, "--sidebar": sidebar, "--surface": surface,
    "--text": readable(base["--text"], 7), "--muted": readable(base["--muted"]),
    "--border": mix(bg, edge, dark ? 0.19 : 0.16),
    "--select": selected, "--bubble": bubble, "--accent": accent,
    "--on-accent": ratio("#ffffff", accent) > ratio("#000000", accent) ? "#ffffff" : "#000000",
    "--active": accent, "--unread": accent,
    "--ok": readable(base["--ok"]), "--warning": readable(base["--warning"]),
    "--danger": readable(base["--danger"]), "--decline": readable(base["--decline"]),
    "--merged": readable(base["--merged"]), "--plus": readable(base["--plus"]),
    "--minus": readable(base["--minus"]),
  };
}

type Appearance = Pick<Preferences, "theme" | "custom_theme" | "color_palette" | "interface_density" | "typography">;

export function useAppearance(preferences?: Appearance) {
  const fonts = preferences?.typography;
  useLayoutEffect(() => { applyTypography(document.documentElement, fonts); }, [fonts]);
  const mode = preferences?.theme;
  const custom = mode === "custom" ? preferences?.custom_theme : null;
  const palette = preferences?.color_palette ?? "classic";
  const density = preferences?.interface_density ?? "full";
  useLayoutEffect(() => { document.documentElement.dataset.density = density; }, [density]);
  useLayoutEffect(() => {
    if (!mode) return;
    const root = document.documentElement;
    const media = matchMedia("(prefers-color-scheme: dark)");
    let applied: string[] = [];
    function clear() {
      for (const key of applied) root.style.removeProperty(key);
    }
    function update() {
      clear();
      const scheme = custom?.mode ?? (mode === "dark" || mode === "light" ? mode : media.matches ? "dark" : "light");
      root.dataset.theme = scheme;
      root.dataset.palette = custom ? "custom" : palette;
      const tokens = custom ? customTokens(custom) : palette === "classic" ? {} : builtins[palette]?.[scheme] ?? {};
      applied = Object.keys(tokens);
      for (const [key, value] of Object.entries(tokens)) root.style.setProperty(key, String(value));
    }
    update();
    media.addEventListener("change", update);
    return () => { clear(); media.removeEventListener("change", update); };
  }, [mode, palette, custom?.mode, custom?.accent, custom?.background]);
}
