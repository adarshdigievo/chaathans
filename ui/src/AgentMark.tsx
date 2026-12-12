import { Bot } from "lucide-react";
import "./agent-mark.css";

export function AgentMark({ id, name }: { id: string; name?: string }) {
  const accessibility = name ? { role: "img", "aria-label": name } : { "aria-hidden": true as const };
  if (id === "codex" || id === "claude" || id === "copilot") {
    return <span className={"agent-mark agent-mark-" + id} title={name} {...accessibility} />;
  }
  return <Bot className="agent-mark" size={16} {...accessibility} />;
}
