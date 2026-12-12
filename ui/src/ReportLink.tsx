import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type { Route } from "./types";

/** Restore the report row when Back returns to its list, even after reloading the chat. */
export function ReportLink({source, target, go, children, className, onError}: {
  source: string; target: Route | (() => Promise<Route>); onError?: (reason: unknown) => void; go: (route: Route) => void; children: ReactNode; className?: string;
}) {
  const button = useRef<HTMLButtonElement>(null);
  const [opening, setOpening] = useState(false);
  useLayoutEffect(() => {
    if (history.state?.reportOpener !== source) return;
    const {reportOpener: _, ...rest} = history.state;
    history.replaceState(rest, "");
    button.current?.focus();
  }, [source]);
  return <button type="button" className={className} ref={button} aria-busy={opening || undefined} onClick={async () => {
    if (opening) return;
    try {
      if (typeof target === "function") setOpening(true);
      const route = typeof target === "function" ? await target() : target;
    history.replaceState({...history.state, reportOpener: source}, "");
      go(route);
    } catch (cause) { onError?.(cause); } finally { setOpening(false); }
  }}>{children}</button>;
}
