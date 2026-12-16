import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Camera, Keyboard, Monitor, Plug } from "lucide-react";
import { BrowserSetup } from "./BrowserSetup";
import type { ToolPreset } from "./Extensions";
import { asText, type AppshotSettings, type Preferences } from "./types";
import "./computer-browser-settings.css";

const screenStatus: Record<AppshotSettings["screenPermission"], string> = {
  granted: "Allowed", denied: "Access denied", restricted: "Restricted by this Mac",
  "not-determined": "Permission needed on first capture", unknown: "Status unavailable", unavailable: "Status unavailable",
};

function shortcutKey(event: KeyboardEvent<HTMLButtonElement>, mac: boolean) {
  const functionKey = /^F(?:[1-9]|1[0-9]|2[0-4])$/.test(event.key);
  const letterOrDigit = /^[A-Za-z0-9]$/.test(event.key) ? event.key.toUpperCase()
    : /^(Key[A-Z]|Digit[0-9])$/.test(event.code) ? event.code.slice(-1) : null;
  const key = functionKey ? event.key : letterOrDigit;
  if (!key || (!functionKey && !(event.ctrlKey || event.altKey || event.metaKey))) return null;
  const keys = [];
  if (event.metaKey) keys.push(mac ? "Command" : "Super");
  if (event.ctrlKey) keys.push("Control");
  if (event.altKey) keys.push("Alt");
  if (event.shiftKey) keys.push("Shift");
  return [...keys, key].join("+");
}

function shortcutLabel(value: string, mac: boolean) {
  const labels: Record<string, string> = mac
    ? {Command:"⌘", Control:"⌃", Alt:"⌥", Shift:"⇧", CommandOrControl:"⌘"}
    : {Control:"Ctrl", Super:"Super", CommandOrControl:"Ctrl"};
  return value.split("+").map(key => labels[key] || key).join(mac ? " " : " + ");
}

type Props = {
  preferences: Preferences;
  save: (changes: Partial<Preferences>) => Promise<void>;
  busy: boolean;
  configureTools: (preset: ToolPreset) => void;
};

export function appshotControls() {
  const bridge = window.chaathansDesktop;
  const mac = bridge?.platform === "darwin";
  return {
    screenRecording: mac && !!bridge.getAppshotSettings,
    shortcut: !!bridge?.setAppshotShortcut,
    visibleText: mac && !!bridge.captureWindow,
  };
}

export function ComputerBrowserSettings({preferences, save, busy, configureTools}: Props) {
  const bridge = window.chaathansDesktop;
  const mac = bridge?.platform === "darwin";
  const controls = appshotControls();
  const [settings, setSettings] = useState<AppshotSettings | null>(null);
  const [recording, setRecording] = useState(false);
  const [savingKey, setSavingKey] = useState(false);
  const [error, setError] = useState("");
  const [hint, setHint] = useState("");
  const revision = useRef(0);
  const read = useCallback(async () => {
    if (!bridge?.getAppshotSettings) return;
    const request = ++revision.current;
    try {
      const snapshot = await bridge.getAppshotSettings();
      if (request === revision.current) { setSettings(snapshot); setError(""); }
    } catch (cause) {
      if (request === revision.current) setError(asText(cause));
    }
  }, [bridge]);
  useEffect(() => {
    void read();
    window.addEventListener("focus", read);
    return () => { ++revision.current; window.removeEventListener("focus", read); };
  }, [read]);

  async function assign(value: string | null) {
    if (!bridge?.setAppshotShortcut) return;
    ++revision.current;
    setSavingKey(true);
    setRecording(false);
    setHint("");
    setError("");
    try {
      const updated = await bridge.setAppshotShortcut(value);
      ++revision.current;
      setSettings(updated);
    } catch (cause) { setError(asText(cause)); }
    finally { setSavingKey(false); }
  }

  function record(event: KeyboardEvent<HTMLButtonElement>) {
    if (!recording) return;
    if (event.key === "Tab") { setRecording(false); setHint(""); return; }
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Escape") { setRecording(false); setHint(""); return; }
    if (event.repeat || ["Control","Shift","Alt","Meta"].includes(event.key)) return;
    const accelerator = shortcutKey(event, mac);
    if (accelerator) void assign(accelerator);
    else setHint("Hold Ctrl, Alt or "+(mac ? "Command" : "the system key")+" and press a letter or number, or use a function key.");
  }

  return <div className="computer-browser-settings">
    <section aria-labelledby="appshot-heading">
      <header className="setup-section-head">
        <div><h3 id="appshot-heading"><Monitor aria-hidden="true"/>Appshot</h3>
          <p>Capture a window and review the image before adding it to a chat.</p></div>
        <button type="button" className="secondary" onClick={() => window.dispatchEvent(new Event("chaathans:open-appshot"))}>
          <Camera aria-hidden="true"/>Capture a window
        </button>
      </header>
      {controls.screenRecording && <div className="settings-row">
        <div><strong>Screen Recording</strong><p>{settings?.screenPermission === "denied" ? "Access denied. Allow Chaathans in System Settings, then try capturing again." : settings ? screenStatus[settings.screenPermission] : "Checking macOS permission…"}</p></div>
        {bridge?.openScreenRecordingSettings && <button type="button" className="secondary" onClick={() => {
          void bridge.openScreenRecordingSettings!().catch(cause => setError(asText(cause)));
        }}>Open System Settings</button>}
      </div>}
      <div className="settings-row">
        <label htmlFor="chat-image-previews"><strong>Show image previews in chat</strong></label>
        <input id="chat-image-previews" type="checkbox" role="switch" disabled={busy}
          checked={preferences.chat_image_previews !== false}
          onChange={event => void save({chat_image_previews:event.target.checked})}/>
      </div>
      {controls.shortcut && <div className="settings-row">
        <div><strong>Global shortcut</strong>
          <p>{recording ? "Press a key combination. Esc cancels." : "Works while Chaathans is running, even in another app."}</p>
        </div>
        <div className="shortcut-controls">
          <button type="button" className="secondary" disabled={savingKey || !settings}
            aria-label={recording ? "Press shortcut keys" : settings?.shortcut ? "Change appshot shortcut" : "Set appshot shortcut"}
            aria-pressed={recording} onKeyDown={record} onBlur={() => { setRecording(false); setHint(""); }}
            onClick={event => { event.currentTarget.focus(); setRecording(!recording); setError(""); setHint(""); }}>
            <Keyboard aria-hidden="true"/>{recording ? "Listening…" : settings?.shortcut ? shortcutLabel(settings.shortcut, mac) : "Set shortcut"}
          </button>
          {settings?.shortcut && <button type="button" disabled={savingKey} onClick={() => void assign(null)}>Clear</button>}
        </div>
      </div>}
      {hint && <p role="status" className="meta">{hint}</p>}
      {(settings?.shortcutError || (settings?.shortcut && !settings.shortcutActive)) && <p role="status" className="inline-error">{settings.shortcutError || "Shortcut inactive. Choose a different combination."}</p>}
      {controls.visibleText && <div className="settings-row">
        <div><strong>Read visible text</strong><p>Include editable text recognized in the captured image.</p></div>
        <input type="checkbox" role="switch" aria-label="Include visible text in Appshots" disabled={busy}
          checked={preferences.appshot_read_text === true} onChange={event => void save({appshot_read_text:event.target.checked})}/>
      </div>}
      {!bridge && <p className="meta">Use the desktop app to set a system-wide capture shortcut.</p>}
      {error && <p role="alert" className="inline-error">{error} {bridge?.getAppshotSettings && !settings && <button type="button" onClick={() => void read()}>Retry</button>}</p>}
    </section>
    <BrowserSetup preferences={preferences} save={save} onOpenBrowser={() => window.dispatchEvent(new Event("chaathans:open-browser"))}/>
    <section aria-labelledby="agent-control-heading">
      <header className="setup-section-head"><div><h3 id="agent-control-heading"><Plug aria-hidden="true"/>Agent control</h3>
        <p>Connect an MCP server to give foreground Claude Code or Codex chats tools for interacting with apps or websites.</p></div></header>
      <div className="settings-row"><div><strong>Computer use</strong>
        <p>{mac ? "Use Peekaboo on macOS 15 or later, or connect your own server." : "Connect a computer-control server for this operating system."}</p>
      </div><button type="button" className="secondary" onClick={() => configureTools(mac ? "Peekaboo" : "Custom")}>Set up computer tools</button></div>
      <div className="settings-row"><div><strong>Browser use</strong>
        <p>Let an agent navigate and test websites in a separate Playwright browser session.</p>
      </div><button type="button" className="secondary" onClick={() => configureTools("Playwright")}>Set up browser tools</button></div>
    </section>
  </div>;
}
