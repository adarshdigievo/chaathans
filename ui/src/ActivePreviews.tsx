import { useState } from "react";
import { MonitorPlay, Square } from "lucide-react";
import { api, asText, type ChatDetail } from "./types";

export function ActivePreviews({chat, changed}: {chat: ChatDetail; changed: () => void}) {
  const [stopping, setStopping] = useState("");
  const [error, setError] = useState("");
  if (!chat.previews?.length) return null;

  async function stop(id: string) {
    setStopping(id);
    setError("");
    try {
      await api("/chats/" + chat.id + "/previews/" + id + "/stop", "POST");
      changed();
    } catch (e) {
      setError(asText(e));
    } finally {
      setStopping("");
    }
  }
  return <section className="active-previews" aria-label="Active previews">
    {chat.previews.map(p => <div className="preview-service" key={p.id}>
      <MonitorPlay aria-hidden="true" size={16}/>
      <div><strong>{p.name}</strong>
        <small>{p.status === "retrying" && p.next_retry
          ? "Exited" + (p.exit_code == null ? "" : " (" + p.exit_code + ")") + " · Retry at " + new Date(p.next_retry * 1000).toLocaleTimeString()
          : {starting: "Starting", running: "Running", stopping: "Stopping", retrying: "Retrying"}[p.status]}
          {p.reported_origin && " · " + p.reported_origin}
          {p.until ? " · Until " + new Date(p.until).toLocaleString() : " · Until stopped"}
          {p.restarts > 0 && " · " + p.restarts + (p.restarts === 1 ? " restart" : " restarts")}
        </small>
      </div>
      <button className="ghost" type="button" disabled={stopping === p.id || p.status === "stopping"}
        onClick={() => void stop(p.id)} aria-label={"Stop " + p.name}><Square size={12} aria-hidden="true"/> Stop</button>
    </div>)}
    {error && <p role="alert">{error}</p>}
  </section>;
}
