import { useRef, useState } from "react";
import { Copy, Download, ExternalLink, FolderOpen, Globe, Puzzle, Upload } from "lucide-react";
import { Dialog } from "./controls";
import { asText, type Preferences } from "./types";
import "./browser-setup.css";

const browsers = {
  chrome: {label:"Chrome", address:"chrome://extensions/"},
  edge: {label:"Edge", address:"edge://extensions/"},
  brave: {label:"Brave", address:"brave://extensions/"},
} as const;

export function BrowserSetup({preferences, save, onOpenBrowser}: {
  preferences:Preferences; save:(patch:Partial<Preferences>)=>Promise<void>; onOpenBrowser?:()=>void;
}) {
  const desktop = window.chaathansDesktop;
  const [browser,setBrowser] = useState<keyof typeof browsers>("chrome");
  const [folder,setFolder] = useState("");
  const [busy,setBusy] = useState(false);
  const [clear,setClear] = useState(false);
  const [error,setError] = useState("");
  const [notice,setNotice] = useState("");
  const [install,setInstall] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const pathField = useRef<HTMLInputElement>(null);
  const info = browsers[browser];

  async function act(action:()=>Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { await action(); } catch (cause) { setError(asText(cause)); }
    finally { setBusy(false); }
  }
  async function prepare() {
    if (desktop?.prepareTabExtension) setFolder(await desktop.prepareTabExtension());
  }
  async function copy(value:string, message:string) {
    try { await navigator.clipboard.writeText(value); setNotice(message); }
    catch {
      if (value === folder) pathField.current?.select();
      throw new Error("Copy the displayed text with your keyboard.");
    }
  }
  return <section className="browser-setup" aria-label="Browser setup">
    <div className="settings-row"><div><strong>Workspace browser</strong>
      <p>{desktop?.website ? "Open a website or a local development server in the inspector." :
        "Preview a local development server or open a website in your browser."}</p></div>
      {onOpenBrowser && <button type="button" className="secondary" onClick={onOpenBrowser}><Globe/>Open browser</button>}
    </div>
    {desktop?.website && <>
      <div className="settings-row"><div><label htmlFor="browser-default-profile"><strong>Website sessions</strong></label>
        <p>Private sessions clear site data when closed. Saved sessions keep sign-ins on this device.</p></div>
        <select id="browser-default-profile" value={preferences.browser_profile || "private"} disabled={busy}
          onChange={e=>{const profile=e.target.value==="saved"?"saved":"private";void act(()=>save({browser_profile:profile}));}}>
          <option value="private">Private by default</option><option value="saved">Saved by default</option>
        </select>
      </div>
      <div className="settings-row"><div><strong>Saved site data</strong><p>Cookies and sign-ins in the saved workspace browser.</p></div>
        <button type="button" className="secondary" disabled={busy} onClick={()=>setClear(true)}>Clear site data…</button>
      </div>
    </>}
    <div className="settings-row"><div><strong>Tab sharing extension</strong>
      <p>Bring a snapshot and selected text from Chrome, Edge or Brave into a chat.</p></div>
      <button type="button" className="secondary" disabled={busy} aria-expanded={install} aria-controls="tab-sharing-install" onClick={()=>{
        setInstall(!install);
        if (!install && !folder && desktop?.prepareTabExtension) void act(prepare);
      }}><Puzzle/>Set up extension</button>
    </div>
    {install && <div id="tab-sharing-install" className="tab-sharing-install">
      {desktop?.prepareTabExtension ? <div className="extension-folder-step">
        <strong>Extension folder</strong>
        {folder ? <><input aria-label="Extension folder path" ref={pathField} readOnly value={folder} onFocus={e=>e.target.select()}/>
          <div className="actions"><button type="button" className="secondary" disabled={busy} onClick={()=>void act(()=>copy(folder,"Folder path copied."))}><Copy/>Copy path</button>
            {desktop.showTabExtensionFolder && <button type="button" disabled={busy} onClick={()=>void act(()=>desktop.showTabExtensionFolder!())}><FolderOpen/>Show folder</button>}</div></> :
          busy ? <p role="status">Preparing extension folder…</p> : <button type="button" className="secondary" onClick={()=>void act(prepare)}>Prepare folder</button>}
      </div> : <p><a href="/api/browser-extension/download" download="chaathans-tab-share.zip"><Download/>Download extension</a> and unzip it into a folder you can keep.</p>}
      <div className="extension-manager"><label>Browser <select aria-label="Browser for tab sharing" value={browser} onChange={e=>setBrowser(e.target.value as keyof typeof browsers)}>
        {Object.entries(browsers).map(([id,b])=><option key={id} value={id}>{b.label}</option>)}
      </select></label>
        {desktop?.openSetupBrowser ? <button type="button" className="secondary" disabled={busy} onClick={()=>void act(async()=>{
          await copy(info.address,"Extensions address copied.");
          await desktop.openSetupBrowser!(browser);
        })}><ExternalLink/>Copy address and open {info.label}</button> :
          <button type="button" className="secondary" disabled={busy} onClick={()=>void act(()=>copy(info.address,"Extensions address copied."))}><Copy/>Copy extensions address</button>}
      </div>
      <ol><li>Paste <code>{info.address}</code> in the {info.label} address bar and press Enter. Turn on <strong>Developer mode</strong>.</li>
        <li>Choose <strong>Load unpacked</strong> and select the folder containing <code>manifest.json</code>.</li>
        <li>On a website, open <strong>Share tab to Chaathans</strong>. Review the image and any selected text, then choose <strong>Save tab capture</strong>.</li></ol>
    </div>}
    <div className="settings-row"><div><strong>Import a shared tab</strong><p>Review the saved capture and attach it to a chat draft.</p></div>
      <button type="button" className="secondary" onClick={()=>picker.current?.click()}><Upload/>Choose capture file…</button>
      <input ref={picker} hidden type="file" accept=".json" aria-label="Choose shared tab capture file" onChange={e=>{
        const file=e.target.files?.[0]; e.target.value="";
        if (file) window.dispatchEvent(new CustomEvent("chaathans:import-shared-tab",{detail:{file}}));
      }}/>
    </div>
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
    {clear && <Dialog title="Clear saved site data?" onClose={()=>{if(!busy)setClear(false);}}>
      <p>Clear cookies, sign-ins and site data from the saved Chaathans browser on this device?</p>
      <div className="actions"><button type="button" className="secondary" disabled={busy} data-dialog-focus onClick={()=>setClear(false)}>Cancel</button>
        <button type="button" className="danger" disabled={busy} onClick={()=>void act(async()=>{
          try { await desktop!.website!({action:"clear-profile"}); setNotice("Saved site data cleared."); }
          finally { setClear(false); }
        })}>Clear site data</button></div>
    </Dialog>}
  </section>;
}
