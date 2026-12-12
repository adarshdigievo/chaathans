import "./approval-review.css";
import { approvalStatus } from "./types";
import { ArrowRight,ChevronRight,CircleAlert,CircleCheck,CircleHelp,CircleX,Clock3,FileDiff,History,LoaderCircle,Square,X,type LucideIcon } from "lucide-react";
import { Fragment,useLayoutEffect,useRef,type ReactNode } from "react";
export function StopRunButton({ onClick }: { onClick: () => void }) {
  return <button type="button" className="stop-run" aria-label="Stop run" title="Stop run" onClick={onClick}>
    <Square aria-hidden="true" fill="currentColor" /><span>Stop</span>
  </button>;
}

export function IconButton({
  icon: Icon,
  label,
  onClick,
  disabled = false,
}: {
  icon: LucideIcon;
  label: string;
  onClick: (event: React.MouseEvent<HTMLButtonElement>) => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      className="icon"
      title={label}
      aria-label={label}
      onClick={onClick}
      disabled={disabled}
    >
      <Icon />
    </button>
  );
}
export function Dialog({
  title,
  onClose,
  closeDisabled = false,
  children,
}: {
  title: string;
  onClose: () => void;
  closeDisabled?: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    const opener = document.activeElement;
    dialog.showModal();
    dialog.querySelector<HTMLElement>("[data-dialog-focus]")?.focus();
    return () => {
      dialog.close();
      if (opener instanceof HTMLElement && opener.isConnected && !opener.closest("[inert]")) {
        // Opening a modal dismisses native popovers. Restore focus to the
        // visible trigger when the original action is inside a dismissed one.
        const closed = [...document.querySelectorAll<HTMLElement>("[popover]:not(:popover-open)")]
          .find(popover => popover.contains(opener));
        const trigger = closed?.id && document.querySelector<HTMLElement>(`[popovertarget="${CSS.escape(closed.id)}"]`);
        (trigger || opener).focus({ preventScroll: true });
      }
    };
  }, []);
  return (
    <dialog
      className="dialog"
      ref={ref}
      onCancel={(e) => {
        e.preventDefault();
        if (!closeDisabled) onClose();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          const r = e.currentTarget.getBoundingClientRect();
          if (
            e.clientX < r.left ||
            e.clientX > r.right ||
            e.clientY < r.top ||
            e.clientY > r.bottom
          )
            if (!closeDisabled) onClose();
        }
      }}
      aria-label={title}
    >
      <div className="dialog-head">
        <h2>{title}</h2>
        <IconButton label="Close" icon={X} disabled={closeDisabled} onClick={onClose} />
      </div>
      {children}
    </dialog>
  );
}
export function Empty({
  icon: Icon,
  title,
  children,
  action,
  act,
}: {
  icon: LucideIcon;
  title: string;
  children?: ReactNode;
  action?: string;
  act?: () => void;
}) {
  return (
    <div className="empty">
      <Icon />
      <h2>{title}</h2>
      {children && <p>{children}</p>}
      {action && (
        <button className="secondary" onClick={act}>
          {action}
          <ArrowRight />
        </button>
      )}
    </div>
  );
}
export function Field({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
    </label>
  );
}

export function BrandMark() {
  return <span className="imp-mark" aria-hidden="true" />;
}

/** Keep the original diff intact when a user selects or copies it. */
export function DiffBlock({ text, className = "" }: { text: string; className?: string }) {
  const lines = text.split("\n");
  let oldLine = 0, newLine = 0, oldLeft = 0, newLeft = 0;
  return <pre className={("diff-view " + className).trim()} tabIndex={0} aria-label="Unified diff"><code>{
    lines.map((line,i) => {
      const header = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line);
      let kind = "", before: number | undefined, after: number | undefined;
      if (header) {
        oldLine = Number(header[1]); oldLeft = Number(header[2] ?? 1);
        newLine = Number(header[3]); newLeft = Number(header[4] ?? 1);
        kind = "hunk";
      } else if (line.startsWith("+") && newLeft>0) {
        kind="addition"; after=newLine++; newLeft--;
      } else if (line.startsWith("-") && oldLeft>0) {
        kind="deletion"; before=oldLine++; oldLeft--;
      } else if (line.startsWith(" ") && oldLeft>0 && newLeft>0) {
        before=oldLine++; after=newLine++; oldLeft--; newLeft--;
      } else if (!line.startsWith("\\") && line) kind="header";
      return <Fragment key={i}><span className="diff-row" data-line={kind || undefined}>
        <i className="diff-gutter" aria-hidden="true" data-before={before} data-after={after}/><span>{line}</span>
      </span>{i < lines.length-1 ? "\n" : ""}</Fragment>;
    })
  }</code></pre>;
}

export function DisclosureSummary({ children }: { children: ReactNode }) {
  return <summary><ChevronRight className="disclosure-mark" aria-hidden="true" />{children}</summary>;
}

export function ApprovalStatusTag({ status, label: suppliedLabel }: { status: string; label?: string }) {
  const visualState = suppliedLabel === "Ready to apply" ? "ready" : status;
  const Icon = ({ready: FileDiff, preparing: Clock3, pending: Clock3, deferred: Clock3, approved: CircleCheck, rejected: CircleX, stale: History, superseded: History, unconfirmed: CircleHelp,
    checking: LoaderCircle, applying: LoaderCircle, sending: LoaderCircle, failed: CircleAlert})[visualState] || CircleHelp;
  const label = suppliedLabel || ({checking: "Checking", applying: "Applying", sending: "Sending", failed: "Failed"})[status] || approvalStatus(status);
  return <span className="tag approval-status" data-status={visualState} role="status" aria-atomic="true">
    <Icon aria-hidden="true" />{label}
  </span>;
}
