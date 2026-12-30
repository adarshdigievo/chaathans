import { createContext, useEffect, useRef, useState } from "react";
import { ExternalLink } from "lucide-react";
import type { AgentTerminalRequest, CommandAction, ProjectDevScript, Project } from "./types";
import "./project-shell.css";

export type TerminalPhase = "idle" | "starting" | "active" | "closed" | "error";

export function supportsProjectShell() {
  const bridge = window.chaathansDesktop;
  return !!(bridge?.startShell && bridge.readShell && bridge.writeShell && bridge.closeShell);
}
export const ProjectTerminalLauncher = createContext<{projectId:string;open:()=>void} | null>(null);

export function ProjectShell({ project }: { project?: Project }) {
  return project ? <InteractiveTerminal key={project.id} project={project} /> :
    <p className="meta">Select a project to open its shell.</p>;
}

type TerminalProps = (
  | { project: Project; action?: never; onFinish?: never; devScript?: never; request?: never }
  | { project?: never; action: CommandAction; onFinish: (exitCode?: number | null, stopped?: boolean) => void; devScript?: never; request?: never }
  | { project?: never; action?: never; onFinish?: never; devScript: ProjectDevScript & {projectId:string}; request?: never }
  | { project?: never; action?: never; onFinish?: never; devScript?: never; request: AgentTerminalRequest }
) & {autoFocus?: boolean; onPhase?: (phase:TerminalPhase)=>void};

export function InteractiveTerminal({ project, action, devScript, request, onFinish, onPhase, autoFocus = true }: TerminalProps) {
  const bridge = window.chaathansDesktop;
  const command = request?.label || devScript?.command || action?.command;
  const launch = request ? bridge?.startAgentTerminal : devScript ? bridge?.startProjectDevShell : bridge?.startActionTerminal;
  const available = project ? supportsProjectShell() : !!(launch && bridge?.readShell && bridge.writeShell && bridge.closeShell);
  const area = useRef<HTMLDivElement>(null);
  const session = useRef<string | null>(null);
  const stopped = useRef(false);
  const endButton = useRef<HTMLButtonElement>(null);
  const [attempt, setAttempt] = useState(command ? 1 : 0);
  const [outcome, setOutcome] = useState("");
  const [phase, setPhase] = useState<TerminalPhase>("idle");
  const [error, setError] = useState("");
  const [opening, setOpening] = useState(false);

  useEffect(() => { onPhase?.(phase); }, [phase, onPhase]);

  useEffect(() => {
    if (!attempt || !available || !bridge?.readShell || !bridge.writeShell || !bridge.closeShell) return;
    const { readShell, writeShell, closeShell } = bridge;
    const release = request && !request.private_input && bridge.detachAgentTerminal ? bridge.detachAgentTerminal : closeShell;
    let alive = true;
    let id: string | undefined;
    let cleanup: (() => void) | undefined;
    setPhase("starting");
    setError("");
    stopped.current = false;
    async function connect() {
      const [{ Terminal }, { FitAddon }] = await Promise.all([
        import("@xterm/xterm"), import("@xterm/addon-fit"),
      ]);
      if (!alive || !area.current) return;
      const term = new Terminal({
        cursorBlink: true, scrollback: 2000, lineHeight: 1.2,
        screenReaderMode: true, disableStdin: true, allowProposedApi: false,
        minimumContrastRatio: 4.5,
      });
      const panel = area.current;
      const color = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
      function hex(cssColor: string, fallback: string) {
        if (!color) return fallback;
        color.fillStyle = cssColor;
        color.fillRect(0, 0, 1, 1);
        return "#" + Array.from(color.getImageData(0, 0, 1, 1).data.slice(0, 3), value => value.toString(16).padStart(2, "0")).join("");
      }
      function updateTheme() {
        const dark = document.documentElement.dataset.theme === "dark";
        const styles = getComputedStyle(panel);
        const foreground = hex(styles.color, dark ? "#e5efec" : "#202924");
        const font = styles.getPropertyValue("--font-mono").trim();
        const size = Number.parseFloat(styles.getPropertyValue("--code-size"));
        if (font && term.options.fontFamily !== font) term.options.fontFamily = font;
        if (size && term.options.fontSize !== size) term.options.fontSize = size;
        term.options.theme = {
          foreground, cursor: foreground,
          background: hex(styles.backgroundColor, dark ? "#17201e" : "#f7faf8"),
          selectionBackground: dark ? "#374567" : "#c3d4ff",
        };
      }
      updateTheme();
      const theme = new MutationObserver(() => { updateTheme(); fitToPanel(); });
      theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "style"] });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(area.current);
      function fitToPanel() {
        if (!area.current?.clientWidth || !area.current.clientHeight) return;
        const proposed = fit.proposeDimensions();
        if (proposed) term.resize(Math.min(500, Math.max(2, proposed.cols)), Math.min(250, Math.max(1, proposed.rows)));
      }
      fitToPanel();
      const resize = new ResizeObserver(fitToPanel);
      resize.observe(area.current);
      cleanup = () => { resize.disconnect(); theme.disconnect(); term.dispose(); };
      const opened = request
        ? await bridge!.startAgentTerminal!(request.id, request.chat_id, term.cols, term.rows)
        : devScript
        ? await bridge!.startProjectDevShell!(devScript.projectId, devScript.revision, term.cols, term.rows, devScript.worktreeChatId)
        : action
        ? await bridge!.startActionTerminal!(action.id, term.cols, term.rows, action.command!)
        : await bridge!.startShell!(project!.id, term.cols, term.rows, project!.worktree_chat_id);
      id = opened.id;
      if (!alive) { await release(id); return; }
      session.current = id;
      setPhase("active");
      term.options.disableStdin = false;
      function reportInputError() { if (alive) setError("The shell could not accept that input."); }
      term.onData(text => {
        if (!session.current) return;
        // Send one whole input or paste so oversize input never runs a partial command.
        void writeShell(opened.id, { type: "input", data: text }).catch(reportInputError);
      });
      term.onResize(({cols, rows}) => {
        if (session.current) void writeShell(opened.id, { type: "size", cols, rows }).catch(reportInputError);
      });
      term.attachCustomKeyEventHandler(event => {
        if (event.key !== "Escape") return true;
        event.preventDefault();
        event.stopPropagation();
        if (event.type === "keydown") {
          if (event.shiftKey) endButton.current?.focus();
          else if (session.current) void writeShell(opened.id, { type: "input", data: "\x1b" }).catch(reportInputError);
        }
        return false;
      });
      if (autoFocus && !devScript && !request) term.focus();
      while (alive) {
        const frame = await readShell(opened.id);
        if (!alive) return;
        if (frame.data) {
          const bytes = Uint8Array.from(atob(frame.data), character => character.charCodeAt(0));
          await new Promise<void>(done => term.write(bytes, done));
        }
        if (frame.ended) {
          if (command) {
            setOutcome(stopped.current ? "Command stopped." : frame.exitCode === 0 ? "Command completed."
              : frame.exitCode != null ? "Command exited with code " + frame.exitCode + "." : "Terminal closed.");
            onFinish?.(stopped.current ? null : frame.exitCode, stopped.current);
          }
          break;
        }
      }
      if (alive) { session.current = null; term.options.disableStdin = true; setPhase("closed"); }
    }
    void connect().catch((cause:unknown) => {
      if (!alive) return;
      if (id) void closeShell(id).catch(() => {});
      session.current = null;
      setPhase("error");
      if (command) {
        setError(cause instanceof Error ? cause.message.replace(/^Error invoking remote method '[^']+': (Error: )?/, "") : "Could not start the command.");
        onFinish?.(undefined, stopped.current);
      } else setError("Could not connect to the project shell. Check that the project folder still exists.");
    });
    return () => {
      alive = false;
      session.current = null;
      if (id) void release(id).catch(() => {});
      cleanup?.();
    };
  }, [attempt, available, bridge, project?.id, project?.worktree_chat_id, action, devScript, request, command, onFinish, autoFocus]);

  async function close() {
    if (!session.current || !bridge?.closeShell) return;
    stopped.current = true;
    try { await bridge.closeShell(session.current); }
    catch { stopped.current = false; setError("Could not close the terminal."); }
  }
  return <section className="project-shell" aria-label={request ? "System terminal" : devScript ? "Development server terminal" : action ? "Command terminal" : "Project shell"}>
    <div className="project-shell-toolbar">
      <code className={command ? "shell-command" : undefined}>{command || project?.path}</code>
      {project && bridge?.openSystemTerminal && <button className="secondary" disabled={opening} onClick={async () => {
        setOpening(true); setError("");
        try { await bridge.openSystemTerminal!(project.id, project.worktree_chat_id); }
        catch { setError("Could not open the system terminal. You can use Start shell here."); }
        finally { setOpening(false); }
      }}><ExternalLink size={14}/>Open in Terminal</button>}
      {available && (phase === "active" ? <button ref={endButton} className="secondary" onClick={close}>{command ? "Stop command" : "End shell"}</button> :
        command ? null : <button className="secondary" disabled={phase === "starting"} onClick={() => setAttempt(value => value + 1)}>
          {phase === "starting" ? "Starting…" : phase === "idle" ? "Start shell" : "Restart shell"}
        </button>)}
    </div>
    {!available ? <p className="meta">Open this project in the desktop app to use an interactive shell.</p> :
      <>{request?.private_input && phase === "active" && <p className="meta">Click the terminal to enter the value privately at the prompt.</p>}
        <div className="project-shell-screen" hidden={!attempt} ref={area} />
        {phase === "starting" && command && <p className="meta" role="status">Starting terminal…</p>}
        {phase === "active" && <p className="meta">Shift+Escape returns focus to {command ? "Stop command" : "End shell"}.</p>}
        {phase === "closed" && <p className="meta" role="status">{command ? outcome : "Shell closed."}</p>}
      </>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </section>;
}
