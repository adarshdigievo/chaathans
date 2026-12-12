import { useEffect, useState } from "react";
import { api } from "./types";

type Status = { state: "off" | "setting_up" | "ready" | "update"; engine?: "apple" | "local" | "managed"; error?: string };

export function ReviewWorkerSettings() {
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const settingUp = status?.state === "setting_up";
  useEffect(() => {
    let active = true;
    const refresh = () => api<Status>("/review-worker").then(value => {
      if (active) { setStatus(value); setError(""); }
    }).catch(e => { if (active) setError(String(e.message || e)); });
    void refresh();
    const timer = settingUp ? window.setInterval(refresh, 2500) : undefined;
    return () => { active = false; clearInterval(timer); };
  }, [settingUp]);
  async function change(disable: boolean) {
    setBusy(true);
    setError("");
    try { setStatus(await api<Status>(disable ? "/review-worker" : "/review-worker/setup", disable ? "DELETE" : "POST")); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }
  const ready = status?.state === "ready";
  return <div className="settings-row">
    <div><strong>Isolated PR workspace</strong>
      <p className="section-description">Run PR tests in a fresh Linux workspace. On Mac, Chaathans downloads a guest image and runs it with Apple virtualization. Linux and Windows can use a local container engine.</p>
      <span role="status" className="meta">{settingUp ? "Setting up the workspace…" : ready ? (status.engine === "apple" ? "Ready · Apple virtualization" : status.engine === "managed" ? "Ready · Private Linux VM" : "Ready · Local Docker") : status?.state === "update" ? "Update available" : ""}</span>
      {(error || status?.error) && <p role="alert">{error || status?.error}</p>}
    </div>
    <button type="button" className="secondary" disabled={busy || settingUp} onClick={() => void change(ready)}>
      {ready ? "Turn off" : status?.state === "update" ? "Update workspace" : "Set up workspace"}
    </button>
  </div>;
}
