import { useEffect, useRef, useState } from "react";
import { useSavedPreference } from "./useSavedPreference";

export type PaneWidth = "sidebar_width" | "inspector_width";
export type SavePaneWidth = (pane: PaneWidth, width: number) => Promise<void>;

export function clampWidth(width: number, min: number, max: number) {
  return Math.min(max, Math.max(min, Math.round(width)));
}

export function usePaneWidth(key: PaneWidth, saved: number | null | undefined, fallback: number, save?: SavePaneWidth) {
  const [preview, setPreview] = useState<number | null>(null);
  const [width, persist] = useSavedPreference(saved ?? fallback, save && (value => save(key, value)));
  function commit(width: number) {
    setPreview(null);
    persist(width);
  }
  return { width: preview ?? width, setPreview, commit };
}

export function PaneDivider({side, controls, width, min, max, preview, commit, onDrag}: {
  side: "sidebar" | "inspector"; controls: string; width: number; min: number; max: number;
  preview: (width: number | null) => void; commit: (width: number) => void; onDrag: (active: boolean) => void;
}) {
  const drag = useRef<{ pointer: number; x: number; width: number } | null>(null);
  const direction = side === "sidebar" ? 1 : -1;
  const label = side === "sidebar" ? "Sidebar width" : "Inspector width";
  const finish = useRef(() => {});
  finish.current = () => { drag.current = null; preview(null); onDrag(false); };
  useEffect(() => () => { if (drag.current) finish.current(); }, []);
  function next(x: number) {
    const start = drag.current!;
    return clampWidth(start.width + direction * (x - start.x), min, max);
  }
  return <div className={"pane-divider " + side + "-divider"} role="separator" tabIndex={0}
    aria-orientation="vertical" aria-label={label} aria-controls={controls}
    aria-valuemin={min} aria-valuemax={max} aria-valuenow={width} aria-valuetext={width + " pixels"}
    onPointerDown={e => {
      if (!e.isPrimary || e.button !== 0) return;
      e.currentTarget.focus({ preventScroll: true });
      e.currentTarget.setPointerCapture(e.pointerId);
      drag.current = { pointer: e.pointerId, x: e.clientX, width };
      onDrag(true);
    }}
    onPointerMove={e => { if (drag.current?.pointer === e.pointerId) preview(next(e.clientX)); }}
    onPointerUp={e => {
      if (drag.current?.pointer !== e.pointerId) return;
      const initial = drag.current.width;
      const result = next(e.clientX);
      finish.current();
      if (result !== initial) commit(result);
      e.currentTarget.releasePointerCapture(e.pointerId);
    }}
    onLostPointerCapture={e => { if (drag.current?.pointer === e.pointerId) finish.current(); }}
    onPointerCancel={e => { if (drag.current?.pointer === e.pointerId) finish.current(); }}
    onKeyDown={e => {
      const value = { ArrowLeft: width - direction * 24, ArrowRight: width + direction * 24, Home: min, End: max }[e.key];
      if (value === undefined) return;
      e.preventDefault();
      const result = clampWidth(value, min, max);
      if (result !== width) commit(result);
    }}
  />;
}
