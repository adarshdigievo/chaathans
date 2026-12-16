import type { PreviewResult } from "./types";
import { useEffect, useRef, useState } from "react";

export function visibleBounds(node: HTMLElement) {
  if (!node.isConnected || document.hidden || node.closest(".inspector-layout[data-resizing]") || !node.getClientRects().length) return null;
  const overlays = document.querySelectorAll<HTMLElement>('dialog[open], [aria-modal="true"], [role="menu"], :popover-open');
  if (Array.from(overlays).some(overlay => overlay.getClientRects().length && !overlay.contains(node))) return null;
  const rect = node.getBoundingClientRect();
  let left = Math.max(0, rect.left);
  let top = Math.max(0, rect.top);
  let right = Math.min(innerWidth, rect.right);
  let bottom = Math.min(innerHeight, rect.bottom);
  for (let element = node.parentElement; element; element = element.parentElement) {
    const style = getComputedStyle(element);
    const clip = element.getBoundingClientRect();
    if (style.overflowX !== "visible") {
      left = Math.max(left, clip.left);
      right = Math.min(right, clip.right);
    }
    if (style.overflowY !== "visible") {
      top = Math.max(top, clip.top);
      bottom = Math.min(bottom, clip.bottom);
    }
  }
  if (right - left < 4 || bottom - top < 4) return null;
  const points = [[left + 2, top + 2], [right - 2, top + 2], [left + 2, bottom - 2],
    [right - 2, bottom - 2], [(left + right) / 2, (top + bottom) / 2]];
  if (points.some(([x, y]) => !node.contains(document.elementFromPoint(x, y)))) return null;
  return { x: left, y: top, width: right - left, height: bottom - top };
}

export function DesktopPreview({ url, revision = 0, onResult }: { url: string; revision?:number; onResult?: (url:string, result:PreviewResult)=>void }) {
  const surface = useRef<HTMLDivElement>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);

  useEffect(() => () => { void window.chaathansDesktop?.setPreview?.(null).catch(() => {}); }, []);
  useEffect(() => {
    const setPreview = window.chaathansDesktop?.setPreview;
    const node = surface.current;
    if (!node || !setPreview) return;
    let active = true;
    let queued = 0;
    let last = "";
    setError("");
    function sync() {
      queued = 0;
      const bounds = visibleBounds(node!);
      const signature = JSON.stringify(bounds);
      if (signature === last) return;
      last = signature;
      void setPreview!({ url, bounds, revision: revision + retry }).then(reply => {
        if (!active || last !== signature || !bounds) return;
        if (onResult) onResult(url, reply);
        else setError(reply.ok ? "" : reply.message || "Could not load this local site.");
      }, () => {
        if (!active || last !== signature || !bounds) return;
        const message = "The desktop preview is unavailable.";
        if (onResult) onResult(url, {ok:false,message});
        else setError(message);
      });
    }
    function schedule() { if (!queued) queued = requestAnimationFrame(sync); }
    const resize = new ResizeObserver(schedule);
    resize.observe(node);
    resize.observe(document.documentElement);
    const changes = new MutationObserver(schedule);
    changes.observe(document.body, { subtree: true, childList: true, attributes: true,
      attributeFilter: ["open", "hidden", "aria-hidden", "aria-modal", "class", "style", "data-resizing"] });
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    document.addEventListener("visibilitychange", schedule);
    document.addEventListener("toggle", schedule, true);
    const disconnect = window.chaathansDesktop?.onPreviewReturn?.(()=>{
      if (node.getClientRects().length) node.focus({preventScroll:true});
    });
    sync();
    return () => {
      disconnect?.();
      active = false;
      cancelAnimationFrame(queued);
      changes.disconnect();
      resize.disconnect();
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
      document.removeEventListener("visibilitychange", schedule);
      document.removeEventListener("toggle", schedule, true);
    };
  }, [url, retry, revision, onResult]);
  return <div ref={surface} tabIndex={-1} aria-label="Local site preview" className="desktop-preview-surface"
    style={{ height: "clamp(200px, 54dvh, 700px)", width: "100%", background: "var(--surface)", border: "1px solid var(--border)" }}>
    {error && <div><p className="inline-error" role="alert">{error}</p>
      <button type="button" onClick={() => setRetry(value => value + 1)}>Retry preview</button></div>}
  </div>;
}
