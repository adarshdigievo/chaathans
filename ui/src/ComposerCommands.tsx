import { useEffect, useRef, useState } from "react";
import { useComposerPopup } from "./useComposerPopup";
import { api, asText, type Provider, type PermissionMode } from "./types";

export type HostCommand = "goal" | "watch" | "peer-review" | "remember" | "tonight" | "side";
export interface NativeCommand {
  name: string;
  invocation: string;
  description?: string;
  kind: "command" | "skill";
  disabled_reason?: string | null;
}
export interface ComposerCommand {
  invocation: string;
  description: string;
  source: string;
  host?: HostCommand;
  aliases?: string[];
  disabled?: string | null;
}

const actions: [HostCommand, string][] = [
  ["goal", "Start a goal that continues across turns"],
  ["side", "Open a side chat, or add a question after /side"],
  ["watch", "Schedule a task in this chat"],
  ["tonight", "Plan a one-time task and choose what to report back"],
  ["peer-review", "Request a second opinion on a completed run"],
  ["remember", "Save a note for this chat, project or workspace"],
];

export function composerCommands(native: NativeCommand[], provider: string, reviewable: boolean, mainChat: boolean): ComposerCommand[] {
  return [
    ...actions.filter(([host]) => host !== "side" || mainChat).map(([host, description]) => ({host, description, invocation: "/" + host, source:"Chaathans",
      ...(host === "side" && {aliases:["/side-chat"]}),
      disabled: host === "peer-review" && !reviewable ? "Complete a run with a session before requesting a review." : undefined})),
    ...native.map(row => ({invocation:row.invocation, description:row.description || row.name,
      source:row.kind === "skill" ? provider + " skill" : provider, disabled:row.disabled_reason})),
  ];
}

interface Catalog { commands: NativeCommand[]; detail?: string }
export function useCommandCatalog(agent: Provider | undefined, scope: string, project: string | null, mode: PermissionMode,
  model: string | undefined, effort: string | undefined, enabled: boolean) {
  const provider = agent?.id;
  const params = new URLSearchParams();
  if (!scope.startsWith("new-")) params.set("chat_id", scope);
  else if (project) params.set("project_id", project);
  if (model) params.set("model",model);
  if (effort) params.set("effort",effort);
  const path = "/providers/" + encodeURIComponent(provider || "") + "/commands?" + params;
  const key = JSON.stringify([path,mode,agent?.available,agent?.catalog_revision,agent?.allowance_account]);
  const [loaded, setLoaded] = useState<{key:string; report:Catalog}>();
  useEffect(() => {
    if (!enabled || !provider) return;
    let current = true;
    api<Catalog>(path)
      .catch((e): Catalog => ({commands:[],detail:asText(e)}))
      .then(report => { if (current) setLoaded({key,report}); });
    return () => {current = false;};
  }, [path, key, provider, enabled]);
  const value = loaded?.key === key ? loaded.report : undefined;
  return {native:value?.commands ?? [], pending:enabled && !!provider && !value, detail:value?.detail};
}

export function CommandList({id, rows, active, pick, pending, detail}: {
  id:string; rows:ComposerCommand[]; active:number; pick:(row:ComposerCommand)=>void; pending:boolean; detail?:string;
}) {
  const panel = useRef<HTMLDivElement>(null);
  useComposerPopup(panel, true);
  useEffect(() => {
    const menu = panel.current;
    if (!menu) return;
    const reveal = () => document.getElementById(id + "-" + active)?.scrollIntoView({block:"nearest"});
    reveal();
    const observer = new ResizeObserver(reveal);
    observer.observe(menu);
    return () => observer.disconnect();
  }, [id, active]);
  return <div ref={panel} className="composer-command-menu" onMouseDown={event => event.preventDefault()}>
    <div role="listbox" aria-label="Chat commands" id={id}>
      {rows.map((row,index) => <button type="button" role="option" key={row.source + row.invocation} id={id + "-" + index}
        aria-selected={index === active} aria-disabled={!!row.disabled} tabIndex={-1}
        onClick={() => { if (!row.disabled) pick(row); }}>
        <span><strong>{row.invocation}</strong><small>{row.disabled || row.description}</small></span>
        <span className="command-source">{row.source}</span>
      </button>)}
    </div>
    {pending && <p role="status">Checking agent commands…</p>}
    {!pending && (detail || !rows.length) && <p role="status">{detail || "No matching commands"}</p>}
  </div>;
}
