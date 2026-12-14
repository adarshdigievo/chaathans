import { useState, useEffect } from "react";
import license from "../../LICENSE?raw";
import { api, asText } from "./types";

function LicenseNotice({name, path}: {name: string; path: string}) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  async function read() {
    if (text || loading) return;
    setLoading(true);
    setError("");
    try {
      const response = await fetch(path);
      if (!response.ok || response.headers.get("Content-Type")?.includes("text/html")) throw new Error("The license text is unavailable.");
      setText(await response.text());
    } catch (cause) { setError(asText(cause)); }
    finally { setLoading(false); }
  }
  return <details className="license-notice" onToggle={e => { if (e.currentTarget.open) void read(); }}>
    <summary>{name}</summary>
    {loading && <p role="status">Loading license…</p>}
    {error && <p role="alert">{error} <button type="button" onClick={() => void read()}>Retry</button></p>}
    {text && <pre>{text}</pre>}
  </details>;
}

export function About() {
  const [installed, setInstalled] = useState("");
  const [copy, setCopy] = useState("");
  useEffect(() => {
    let live = true;
    const desktop = window.chaathansDesktop;
    const version = desktop?.getUpdateState
      ? desktop.getUpdateState().then(state => "Chaathans desktop " + state.version)
      : api<{version:string}>("/health").then(host => "Chaathans host " + host.version);
    void version.then(label => { if (live) setInstalled(label); }).catch(() => {});
    return () => { live = false; };
  }, []);
  return <div className="about-workspace">
    <h3>Chaathans</h3>
    {installed && <div className="about-version"><span>{installed}</span>
      <button type="button" className="text-button" onClick={async()=>{
        try {await navigator.clipboard.writeText(installed);setCopy("Copied");}
        catch {setCopy("Select the version to copy it manually.");}
      }}>Copy version</button><small role="status">{copy}</small>
    </div>}
    <p>Copyright © 2026 Chaathans contributors. <a target="_blank" rel="noreferrer" href="https://github.com/adarshdigievo/chaathans">Project on GitHub</a></p>
    <h3>Open-source licenses</h3>
    <details className="license-notice"><summary>Chaathans · MIT</summary><pre>{license}</pre></details>
    <LicenseNotice name="Web client dependencies" path="/licenses/frontend.txt"/>
    <LicenseNotice name="Provider icons · MIT" path="/licenses/Lobe-Icons-MIT.txt"/>
    <LicenseNotice name="Editor icons · SVGL (MIT)" path="/licenses/SVGL-MIT.txt"/>
    <LicenseNotice name="Geist Mono · SIL Open Font License" path="/licenses/Geist-Mono-OFL.txt"/>
  </div>;
}
