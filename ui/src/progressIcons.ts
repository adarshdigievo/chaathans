import {
  Brain, FilePenLine, FileText, FolderInput, Globe, Search, Settings2, Terminal,
  Trash2, Wrench, type LucideIcon,
} from "lucide-react";

type ToolPresentation = {Icon: LucideIcon; label: string};
const tools = new Map<string, ToolPresentation>([
  ["read", {Icon: FileText, label: "Read file"}],
  ["edit", {Icon: FilePenLine, label: "Edit file"}],
  ["delete", {Icon: Trash2, label: "Delete file"}],
  ["move", {Icon: FolderInput, label: "Move file"}],
  ["search", {Icon: Search, label: "Search"}],
  ["execute", {Icon: Terminal, label: "Run command"}],
  ["fetch", {Icon: Globe, label: "Fetch resource"}],
  ["think", {Icon: Brain, label: "Thinking"}],
  ["switch_mode", {Icon: Settings2, label: "Switch mode"}],
]);

export function progressTool(kind?: string, terminal = false): ToolPresentation {
  const key = terminal ? "execute" : kind === "execute" ? "other" : kind ?? "";
  return tools.get(key) ?? {Icon: Wrench, label: "Tool call"};
}
