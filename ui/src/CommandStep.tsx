import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { ChevronRight, Play } from "lucide-react";
import { Dialog } from "./controls";
import { InteractiveTerminal } from "./ProjectShell";
import { CopyMessageButton } from "./ResponseActions";
import type { CommandAction } from "./types";
import "./command-step.css";

type Session = { action: CommandAction; title: string; onSuccess?: () => void };
const OpenTerminal = createContext<((session: Session) => void) | null>(null);

// The originating request can disappear as soon as its native client signs in.
export function CommandTerminalHost({children}: {children: ReactNode}) {
  const [session, setSession] = useState<Session | null>(null);
  const [ended, setEnded] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const open = useCallback((next: Session) => {
    setEnded(false);
    setConfirmClose(false);
    setSession(next);
  }, []);
  const finish = useCallback((code?: number | null) => {
    setEnded(true);
    setConfirmClose(false);
    if (code === 0) session?.onSuccess?.();
  }, [session]);
  return <OpenTerminal.Provider value={open}>
    {children}
    {session && <Dialog title={session.title} onClose={() => ended ? setSession(null) : setConfirmClose(true)}>
      <InteractiveTerminal action={session.action} onFinish={finish}/>
      {confirmClose && <div className="command-close">
        <p>Stop this command and close the terminal?</p>
        <button type="button" className="secondary" onClick={() => setConfirmClose(false)}>Keep running</button>
        <button type="button" onClick={() => setSession(null)}>Stop and close</button>
      </div>}
      {ended && <div className="dialog-actions"><button type="button" className="secondary" onClick={() => setSession(null)}>Done</button></div>}
    </Dialog>}
  </OpenTerminal.Provider>;
}

export function CommandStep({action, title = "Chaathans terminal", onSuccess, launch, children}: {
  action?: CommandAction | null; title?: string; onSuccess?: () => void; children?: ReactNode;
  launch?: {label:string; disabled:boolean; run:(action:CommandAction)=>void};
}) {
  const open = useContext(OpenTerminal);
  const bridge = window.chaathansDesktop;
  const runnable = action?.runnable && open && bridge?.startActionTerminal && bridge.readShell && bridge.writeShell && bridge.closeShell;
  if (!action) return children ? <div className="command-step-actions">{children}</div> : null;
  return <div className="command-step">
    {action.detail && <p className="meta">{action.detail}</p>}
    {action.command && <div className="command-line">
      <ChevronRight aria-hidden="true"/><code>{action.command}</code>
      <CopyMessageButton content={action.command} label="Copy command"/>
    </div>}
    {(runnable || children) && <div className="command-step-actions">
      {runnable && action.command && <button type="button" className="secondary command-launch" disabled={launch?.disabled}
        onClick={() => launch ? launch.run(action) : open({action, title, onSuccess})}>
        <Play aria-hidden="true"/>{launch?.label ?? "Run in terminal"}
      </button>}
      {children}
    </div>}
  </div>;
}
