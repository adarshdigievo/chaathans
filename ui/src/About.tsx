import { useState } from "react";
import license from "../../LICENSE?raw";
import { asText } from "./types";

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
  return <div className="about-workspace">
    <h3>Chaathans</h3>
    <p>Copyright © 2026 Chaathans contributors. <a target="_blank" rel="noreferrer" href="https://github.com/adarshdigievo/chaathans">Project on GitHub</a></p>
    <h3>Open-source licenses</h3>
    <details className="license-notice"><summary>Chaathans · MIT</summary><pre>{license}</pre></details>
    <LicenseNotice name="Web client dependencies" path="/licenses/frontend.txt"/>
    <LicenseNotice name="Provider icons · MIT" path="/licenses/Lobe-Icons-MIT.txt"/>
    <LicenseNotice name="Editor icons · SVGL (MIT)" path="/licenses/SVGL-MIT.txt"/>
    <LicenseNotice name="Geist Mono · SIL Open Font License" path="/licenses/Geist-Mono-OFL.txt"/>
  </div>;
}
