import { useId, useState } from "react";
import { LockOpen, ShieldCheck, ShieldQuestionMark } from "lucide-react";
import { Dialog } from "./controls";
import { asText, sameRegistryMode, type PermissionMode, type Provider, type RegistryMode } from "./types";
import { useProviderOptions } from "./useProviderOptions";

const labels = { auto: "Auto", ask: "Ask", full: "Full access" } as const;
const icons = { auto: ShieldCheck, ask: ShieldQuestionMark, full: LockOpen };
const modes: PermissionMode[] = ["auto", "ask", "full"];

interface Props {
  mode: PermissionMode;
  savedMode: PermissionMode;
  supported: readonly PermissionMode[];
  agentName: string;
  fixedDefault?: boolean;
  activeDescription?: string;
  autoDescription?: string;
  reviewEdits: boolean;
  activeMode?: PermissionMode;
  disabled: boolean;
  apply: (mode: PermissionMode) => Promise<void>;
}

export function ChatPermissions({ disabled, ...props }: Props) {
  const {mode, agentName, activeMode} = props;
  const [open, setOpen] = useState(false);
  const Icon = icons[mode];
  const label = "Chat permissions: " + (props.fixedDefault ? "Agent default" : labels[mode]);
  return <>
    <button type="button" className="command-access" data-mode={mode} disabled={disabled}
      aria-label={label} title={activeMode && !props.fixedDefault ? `Next turn permissions: ${labels[mode]}` : label} aria-haspopup="dialog" aria-expanded={open}
      onClick={() => setOpen(true)}>
      <Icon aria-hidden="true"/>
    </button>
    {open && (props.fixedDefault ? <Dialog title="Chat permissions" onClose={() => setOpen(false)}>
      <p>{agentName} uses its native default. It can ask you to approve tool requests in this chat.</p>
      <div className="dialog-actions"><button type="button" onClick={() => setOpen(false)}>Done</button></div>
    </Dialog> : <PermissionDialog key={agentName} {...props} close={() => setOpen(false)} />)}
  </>;
}

function PermissionDialog({ mode, savedMode, supported, agentName, activeMode, activeDescription, autoDescription, reviewEdits, apply, close }: Omit<Props, "disabled"> & { close: () => void }) {
  const group = useId();
  const [choice, setChoice] = useState(mode);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    if (saving || !supported.includes(choice)) return;
    setSaving(true);
    setError("");
    try {
      await apply(choice);
      close();
    } catch (e) {
      setError(asText(e));
      setSaving(false);
    }
  }
  const descriptions = {
    auto: autoDescription ?? "Use this chat’s standard agent permissions. Some actions still ask for approval.",
    ask: "Approve or decline individual tool requests. Routine reads can proceed.",
    full: "Let the agent work without pausing for tool permissions.",
  };
  return <Dialog title="Chat permissions" onClose={close} closeDisabled={saving}>
    {activeMode && <p>The current turn uses {activeDescription ?? labels[activeMode]}. Changes apply to the next turn.</p>}
    {savedMode !== mode && <p>This chat uses Auto because the saved mode is unavailable. Apply Auto to clear the saved choice.</p>}
    <fieldset className="chat-permission-options" disabled={saving}>
      <legend>{agentName}</legend>
      {modes.filter(value => supported.includes(value) || (value === "full" && reviewEdits)).map(value => {
        const Icon = icons[value];
        return <label key={value}>
          <input type="radio" name={group} checked={choice === value} disabled={!supported.includes(value)}
            aria-label={labels[value]} aria-describedby={group + value} onChange={() => setChoice(value)}/>
          <span><strong><Icon aria-hidden="true"/>{labels[value]}</strong><small id={group + value}>
            {supported.includes(value) ? descriptions[value] : "Choose Native permissions under Project file edits to enable full access."}
          </small></span>
        </label>;
      })}
    </fieldset>
    {choice === "full" && supported.includes("full") && <p className="chat-permission-confirm">
      {agentName} can run commands, change your files, and use signed-in tools such as Git. Direct shell actions can bypass the approval inbox. This applies to your messages in this chat.
    </p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
    <div className="dialog-actions">
      <button type="button" disabled={saving} onClick={close}>Cancel</button>
      <button type="button" className="primary" disabled={saving || (choice === mode && savedMode === mode) || !supported.includes(choice)}
        onClick={() => void save()}>{choice === "full" ? "Allow full access" : "Apply"}</button>
    </div>
  </Dialog>;
}

export function RegistryPermissions({agent, model, mode, running, activeMode, disabled, apply}: {
  agent: Provider; model: string; mode: RegistryMode | null; running: boolean; activeMode?: RegistryMode | null;
  disabled: boolean; apply: (mode: RegistryMode | null) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState<RegistryMode | null>(mode);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const group = useId();
  const catalog = useProviderOptions(agent, model, false, open);
  const settings = catalog.modeSettings;
  const findChoice = (selection?: RegistryMode | null) => settings.find(s => s.id === selection?.config_id)
    ?.choices.find(c => c.value === selection?.value);
  const name = (selection?: RegistryMode | null) => selection ? findChoice(selection)?.name ?? selection.value : "Agent default";
  const label = "Chat permissions: " + name(mode);
  const editable = settings.length > 0 || !!mode;
  const defaults = settings.map(s => s.current).filter(Boolean).join(" · ");
  const missing = !!mode && !catalog.loading && !catalog.unavailable && !findChoice(mode);
  const unsaved = !sameRegistryMode(mode, choice);
  async function save() {
    if (!unsaved || saving || (choice && !findChoice(choice))) return;
    setSaving(true);
    setError("");
    try { await apply(choice); setOpen(false); }
    catch (e) { setError(asText(e)); }
    finally { setSaving(false); }
  }
  return <>
    <button type="button" className="command-access" aria-label={label} title={label}
      aria-haspopup="dialog" aria-expanded={open} disabled={disabled}
      onClick={() => {setChoice(mode); setError(""); setOpen(true);}}>
      <ShieldCheck aria-hidden="true"/>
    </button>
    {open && <Dialog title="Chat permissions" closeDisabled={saving} onClose={() => setOpen(false)}>
      <p>{agent.name || agent.id} uses its own permissions for tools, commands, and local files.</p>
      {running && <p>The current turn uses {name(activeMode)}. Changes apply to the next turn.</p>}
      {catalog.loading && <p role="status">Checking the agent’s available modes…</p>}
      {catalog.unavailable && <p role="status">Couldn’t load the agent’s modes. {catalog.detail}</p>}
      {!editable && !catalog.loading && !catalog.unavailable && <p>This agent hasn’t advertised a switchable mode.</p>}
      {mode && missing && <p role="status">
        The agent no longer offers the saved mode “{mode.value}”. Choose another mode or restore Agent default.
      </p>}
      {editable && <fieldset className="chat-permission-options" disabled={saving}>
        <legend>Mode for this chat</legend>
        <label><input type="radio" name={group} checked={!choice} onChange={() => setChoice(null)}/>
          <span><strong>Agent default</strong>{defaults && <small>{defaults}</small>}</span></label>
        {mode && missing && <label><input type="radio" name={group} disabled checked={sameRegistryMode(choice,mode)} readOnly/>
          <span>{mode.value} (unavailable)</span></label>}
        {settings.map(setting => <fieldset className="chat-permission-options" key={setting.id}>
          <legend>{setting.name}</legend>
          {setting.description && <small>{setting.description}</small>}
          {setting.choices.map(item => <label key={item.value}>
            <input type="radio" name={group} aria-label={item.name} checked={choice?.config_id === setting.id && choice.value === item.value}
              onChange={() => setChoice({config_id:setting.id, value:item.value})}/>
            <span>{item.group && <small>{item.group}</small>}<strong>{item.name}</strong>{item.description && <small>{item.description}</small>}</span>
          </label>)}
        </fieldset>)}
      </fieldset>}
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="dialog-actions">
        <button type="button" disabled={saving} onClick={() => setOpen(false)}>{editable ? "Cancel" : "Done"}</button>
        {editable && <button type="button" className="primary" disabled={saving || !unsaved || (!!choice && !findChoice(choice))}
          onClick={() => void save()}>Apply</button>}
      </div>
    </Dialog>}
  </>;
}
