import { useEffect, useId, useState } from "react";
import { Check } from "lucide-react";
import { defaultTypography, fontStack } from "./typography";
import type { Preferences, Typography } from "./types";
import { builtins } from "./palettes";
import { customTokens } from "./theme";
import "./appearance-choices.css";

type Save = (value: Partial<Preferences>) => Promise<void>;
const rows = [
  {id: "ui", name: "Interface", placeholder: "System font", min: 12, max: 20},
  {id: "chat", name: "Chat", placeholder: "Same as interface", min: 12, max: 28},
  {id: "code", name: "Code and terminal", placeholder: "Geist Mono", min: 10, max: 24},
] as const;

function sameFonts(first: Typography, second: Typography) {
  return rows.every(({id}) => first[`${id}_font`] === second[`${id}_font`] && first[`${id}_size`] === second[`${id}_size`]);
}

function TypographySettings({value, save, busy}: {value: Typography; save: Save; busy: boolean}) {
  const [draft, setDraft] = useState(value);
  const listId = useId();
  const ui = fontStack(draft.ui_font, "system-ui, sans-serif");
  const changed = !sameFonts(draft, value);
  const canReset = changed || !sameFonts(value, defaultTypography);
  useEffect(() => {
    setDraft(value);
  }, [value.ui_font, value.ui_size, value.chat_font, value.chat_size, value.code_font, value.code_size]);
  function reset() {
    setDraft(defaultTypography);
    if (!sameFonts(value, defaultTypography)) void save({typography:defaultTypography});
  }
  return <fieldset className="typography-settings" disabled={busy}><legend>Fonts</legend>
    <datalist id={listId}>{["Arial", "Atkinson Hyperlegible", "Georgia", "Helvetica Neue", "Inter", "Geist Mono", "Menlo", "Consolas"].map(name => <option key={name} value={name}/>)}</datalist>
    {rows.map(({id, name, placeholder, min, max}) => <div key={id} className="type-row">
      <label htmlFor={listId+id}>{name}</label>
      <input id={listId+id} aria-label={name+" font"} list={listId} maxLength={100} value={draft[`${id}_font`]}
        placeholder={placeholder} onChange={e => setDraft({...draft, [`${id}_font`]: e.target.value})}/>
      <select aria-label={name+" font size"} value={draft[`${id}_size`]}
        onChange={e => setDraft({...draft, [`${id}_size`]: Number(e.target.value)})}>
        {Array.from({length: max-min+1}, (_, i) => min+i).map(n => <option key={n} value={n}>{n} px</option>)}
      </select>
    </div>)}
    <div className="type-sample" role="group" aria-label="Font preview">
      <small className="meta">Font preview</small>
      <strong style={{fontFamily:ui,fontSize:draft.ui_size}}>Interface · Project activity</strong>
      <span style={{fontFamily:fontStack(draft.chat_font,ui),fontSize:draft.chat_size}}>Chat · All checks passed.</span>
      <code style={{fontFamily:fontStack(draft.code_font,'"Geist Mono", monospace'),fontSize:draft.code_size}}>Code · git status --short</code>
    </div>
    <div className="type-actions"><button type="button" className="primary" disabled={!changed} onClick={() => void save({typography:draft})}>Apply fonts</button>
      <button type="button" disabled={!canReset} onClick={reset}>Reset fonts</button></div>
  </fieldset>;
}

function DisplaySwitch({label, hint, checked, busy, change}: {
  label:string; hint:string; checked:boolean; busy:boolean; change:(value:boolean) => Promise<void>;
}) {
  const [pending, setPending] = useState<boolean | null>(null);
  return <label className="settings-row top-tabs-setting">
    <span><strong>{label}</strong><small>{hint}</small></span>
    <input type="checkbox" role="switch" aria-label={label} checked={pending ?? checked} disabled={busy || pending !== null}
      onChange={e => {
        const value = e.target.checked;
        setPending(value);
        void change(value).finally(() => setPending(null));
      }}/>
  </label>;
}

export function AppearanceChoices({preferences, save, busy = false}: {preferences: Preferences; save: Save; busy?: boolean}) {
  const modes = ["system", "light", "dark", ...(preferences.custom_theme ? ["custom"] : [])] as Preferences["theme"][];
  const type = preferences.typography ?? defaultTypography;
  const custom = preferences.custom_theme && customTokens(preferences.custom_theme);
  const density = preferences.interface_density ?? "full";
  return <div className="appearance-choices">
    <fieldset><legend>Color mode</legend>
      <div className="appearance-grid">
        {modes.map(mode => <button type="button" key={mode} className="theme-choice" aria-pressed={preferences.theme === mode}
          disabled={busy} onClick={() => void save({theme: mode})}>
          <span aria-hidden="true" className={"theme-art " + mode} style={mode === "custom" && preferences.custom_theme
            ? {backgroundColor: custom?.["--bg"]} : undefined}><i/><b/><b/><b/></span>
          <span>{mode === "custom" ? preferences.custom_theme?.name : mode[0].toUpperCase() + mode.slice(1)}
            {preferences.theme === mode && <Check size={14} aria-hidden="true"/>}</span>
        </button>)}
      </div>
    </fieldset>
    <fieldset><legend>Color palette</legend>
      <div className="palette-choices">
        {(["classic","slate","iris","tide"] as const).map(id => {
          const selected = preferences.theme !== "custom" && (preferences.color_palette ?? "classic") === id;
          const colors = id === "classic"
            ? ["light-dark(#315acb,#88a8ff)", "light-dark(#86540b,#e3b269)", "light-dark(#0b7643,#5ccb89)", "light-dark(#ba2b28,#f9786c)"]
            : (["--accent","--warning","--plus","--minus"] as const).map(key =>
              "light-dark("+builtins[id].light[key]+","+builtins[id].dark[key]+")");
          return <button type="button" key={id} aria-pressed={selected} disabled={busy}
            onClick={() => void save({color_palette:id, ...(preferences.theme === "custom" && {theme:preferences.custom_theme?.mode ?? "system"})})}>
            <span aria-hidden="true">{colors.map(color => <i key={color} style={{backgroundColor:color}}/>)}</span>
            {id[0].toUpperCase() + id.slice(1)}{selected && <Check size={14} aria-hidden="true"/>}
          </button>;
        })}
      </div>
    </fieldset>
    <fieldset><legend>Interface density</legend>
      <div className="density-choices">
        {(["full","compact"] as const).map(id => <button type="button" key={id} aria-pressed={density === id}
          disabled={busy} onClick={() => void save({interface_density:id})}>{id === "full" ? "Full" : "Compact"}</button>)}
      </div>
      <small className="meta">Compact reveals extra actions on hover or keyboard focus.</small>
    </fieldset>
    <DisplaySwitch label="Show top tabs" hint="Switch between open projects and pinned chats above the workspace."
      checked={preferences.show_top_tabs !== false} busy={busy} change={value => save({show_top_tabs:value})}/>
    <DisplaySwitch label="Next prompt suggestions" hint="Show a suggested message in the composer when the chat has a clear next step."
      checked={preferences.next_prompt_suggestions !== false} busy={busy} change={value => save({next_prompt_suggestions:value})}/>
    <TypographySettings value={type} save={save} busy={busy}/>
  </div>;
}
