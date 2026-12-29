import { customTokens } from "./theme";
import type { Approval, ThemeColors } from "./types";
import { editors } from "./types";
import { groupNames, sortNames } from "./ListOrder";

const labels: Record<string, string> = {
  button_accent: "Action buttons",
  color_palette: "Color palette", interface_density: "Interface density",
  theme: "Appearance", show_top_tabs: "Top tabs", ide_pinned: "Editor shortcut", editor: "Preferred editor",
  projects_group: "Group projects by", chats_group: "Group chats by", projects_sort: "Sort projects by", chats_sort: "Sort chats by",
  sidebar_recent_chats: "Recent chats in sidebar", sidebar_chats_first: "Sidebar order", sidebar_chat_page_size: "Chats per page",
  "custom_theme.name": "Palette", "custom_theme.mode": "Palette mode", "custom_theme.background": "Background", "custom_theme.accent": "Accent",
  "typography.ui_font": "Interface font", "typography.chat_font": "Chat font", "typography.code_font": "Code and terminal font",
  "typography.ui_size": "Interface font size", "typography.chat_size": "Chat font size", "typography.code_size": "Code and terminal font size",
};

function settingValue(path: string, value: unknown) {
  if (path === "sidebar_chats_first") return value ? "One-off chats first" : "Projects first";
  if (path === "sidebar_chat_page_size") return value == null ? "Default" : String(value);
  if (typeof value === "boolean") return value ? "Shown" : "Hidden";
  if (typeof value === "number" && path.endsWith("_size")) return value + " px";
  if (value == null) return "Not set";
  const text = String(value);
  if (path.endsWith("_font")) return text || (path === "typography.chat_font" ? "Same as interface" : path === "typography.code_font" ? "Geist Mono" : "System font");
  if (path === "editor" && Object.hasOwn(editors, text)) return editors[text as keyof typeof editors];
  if (path.endsWith("_group") && Object.hasOwn(groupNames, text)) return groupNames[text as keyof typeof groupNames];
  if (path.endsWith("_sort") && Object.hasOwn(sortNames, text)) return sortNames[text as keyof typeof sortNames];
  if (["button_accent", "custom_theme.accent", "custom_theme.background"].includes(path) && /^#[\da-f]{6}$/i.test(text)) {
    return <><span aria-hidden="true" className="proposal-color" style={{backgroundColor:text}}/>{text}</>;
  }
  if (path === "custom_theme.name") return text;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function appearanceConfig({tool, value}: Approval): Record<string, unknown> | undefined {
  if (!value || !(tool === "customize_interface" || tool === "propose_theme" || tool === "propose_ide_shortcut")) return;
  if (value.kind === "style" && typeof value.config?.button_accent === "string" && !value.config.css)
    return {button_accent: value.config.button_accent};
  if (value.kind === "settings") return value.config;
  // Saved palette and editor proposals predate the shared settings format.
  if (tool === "propose_theme" && value.name && value.mode && value.background && value.accent) {
    const {name, mode, background, accent} = value;
    return {theme: "custom", custom_theme: {name, mode, background, accent}};
  }
  if (tool === "propose_ide_shortcut" && typeof value.enabled === "boolean") {
    return {ide_pinned: value.enabled, ...(value.editor && {editor: value.editor})};
  }
}

export function PalettePreview({palette}: {palette: ThemeColors}) {
  const colors = customTokens(palette);
  if (!colors["--bg"]) return null;
  const adjusted = colors["--bg"] !== palette.background.toLowerCase() || colors["--accent"] !== palette.accent.toLowerCase();
  return <>
    <div className="palette-preview" style={{backgroundColor:colors["--bg"], color:colors["--text"]}}>
      <strong style={{color:colors["--accent"]}}>New chat</strong>
      <b className="palette-selection" style={{backgroundColor:colors["--select"]}}>Selected chat</b>
      <div className="palette-message" style={{backgroundColor:colors["--bubble"]}}>Your message</div>
    </div>
    {adjusted && <small className="meta">Adjusted for readability · Background {colors["--bg"]} · Accent {colors["--accent"]}</small>}
  </>;
}

/** Render the recorded proposal, including older ones without a baseline. */
export function appearancePreview(approval: Approval) {
  const config = appearanceConfig(approval);
  if (!config) return null;
  const baseline = approval.value?.based_on;
  const before = typeof baseline === "object" ? baseline : null;
  const fields: [string, unknown][] = [];
  for (const [key, setting] of Object.entries(config)) {
    if (setting && typeof setting === "object" && !Array.isArray(setting)) {
      for (const [field, next] of Object.entries(setting)) fields.push([key + "." + field, next]);
    } else fields.push([key, setting]);
  }
  if (!fields.length) return null;
  const changed = fields.filter(([path, next]) => !before || !Object.hasOwn(before, path) || before[path] !== next);
  return <>
    {config.custom_theme != null && <PalettePreview palette={config.custom_theme as ThemeColors}/>}
    <dl className="appearance-proposal" aria-label="Appearance settings">
    {(changed.length ? changed : fields).map(([path, next]) => <div key={path}>
      <dt>{labels[path] ?? path.replace(/[_.]/g, " ")}</dt>
      <dd>{before && Object.hasOwn(before, path) && before[path] !== next && <>
        <span className="appearance-before"><span className="sr-only">Previously </span>{settingValue(path, before[path])}</span>
        <span className="appearance-arrow" aria-hidden="true">→</span>
      </>}<span><span className="sr-only">Requested </span>{settingValue(path, next)}</span></dd>
    </div>)}
  </dl></>;
}
