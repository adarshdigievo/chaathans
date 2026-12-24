import { useEffect, useRef, useState } from "react";
import { InteractiveTerminal, type TerminalPhase } from "./ProjectShell";
import { asText, type PreviewResult, type ProjectDevScript } from "./types";

type DevSession = {script: ProjectDevScript & {projectId:string}; url:string; started:number};

export function LocalPreviewRecovery({projectId, worktreeChatId, url, result, retry, openTerminal}: {
  projectId:string; worktreeChatId?:string; url?:string; result?:PreviewResult; retry:()=>void; openTerminal:(button:HTMLButtonElement)=>void;
}) {
  const bridge = window.chaathansDesktop;
  const [script, setScript] = useState<ProjectDevScript | null>(null);
  const [session, setSession] = useState<DevSession>();
  const [expanded, setExpanded] = useState(false);
  const [phase, setPhase] = useState<TerminalPhase>("idle");
  const [lookupError, setLookupError] = useState("");
  const starting = useRef(false);
  const ended = phase === "closed" || phase === "error";
  const failed = result?.ok === false;
  const canStart = !!(failed && result.unreachable && bridge?.startProjectDevShell && bridge.readShell && bridge.writeShell && bridge.closeShell);
  useEffect(() => {
    let active = true;
    setScript(null); setLookupError("");
    if (canStart && bridge?.projectDevScript) {
      void bridge.projectDevScript(projectId,worktreeChatId).then(found => { if (active) setScript(found); },
        cause => { if (active) setLookupError(asText(cause)); });
    }
    return () => { active = false; };
  }, [bridge, projectId, worktreeChatId, canStart, url, ended]);
  useEffect(() => {
    if (ended) {
      starting.current = false;
      setExpanded(true);
    }
  }, [ended]);
  // Each failed native navigation schedules one more attempt. Stop on the first
  // successful load, after a minute, or when the user navigates elsewhere.
  useEffect(() => {
    if (!result?.unreachable || !session || session.url !== url || phase !== "active") return;
    const elapsed = Date.now() - session.started;
    if (elapsed >= 60000) return;
    const timer = window.setTimeout(retry, Math.min(4000, Math.max(900, elapsed / 4)));
    return () => clearTimeout(timer);
  }, [result, session, url, phase, retry]);

  function start() {
    if (!script || !url || !canStart || starting.current || (session && !ended)) return;
    starting.current = true;
    setPhase("starting"); setExpanded(false);
    setSession({script:{...script, projectId, worktreeChatId},url,started:Date.now()});
  }
  if (!failed && !session) return null;
  return <div className="preview-recovery browser-detail">
    {failed && <p role="alert">{result.message || "Could not load this local site."}</p>}
    {canStart && script && (!session || ended) && <>
      <pre className="dev-script-detail">{script.detail}</pre>
      <button className="secondary" type="button" onClick={start}>Run {script.command} in project terminal</button>
    </>}
    {lookupError && <p role="alert">{lookupError}</p>}
    {session && <div className="dev-server-terminal">
      <button type="button" className="dev-server-output" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
        {expanded ? "Hide terminal output" : "Show terminal output"}
      </button>
      <div hidden={!expanded}><InteractiveTerminal key={session.started} devScript={session.script} onPhase={setPhase}/></div>
    </div>}
    {failed && <div className="actions">
      <button type="button" onClick={retry}>Retry preview</button>
      <button type="button" onClick={e=>openTerminal(e.currentTarget)}>Open project terminal</button>
    </div>}
  </div>;
}
