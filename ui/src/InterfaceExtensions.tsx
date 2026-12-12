import { PanelsTopLeft } from "lucide-react";
import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { folderQualifiers } from "./projectTree";
import { routeHash, type Extension, type Project } from "./types";
import "./interface-extensions.css";

type Placement = "sidebar" | "toolbar" | "settings" | "response";
export function hasPlacement(ext: Extension, place: Placement) {
  const places = ext.config?.placements;
  return Array.isArray(places) ? places.includes(place) : place === "sidebar";
}

export function InterfaceStyles({extensions, project, recovery, onRecover}: {
  extensions: Extension[]; project?:string; recovery:boolean; onRecover:()=>void;
}) {
  const [hiddenNavigation, setHiddenNavigation] = useState(false);
  const sheets = recovery ? "" : extensions.filter(e => e.enabled && e.kind === "style" && (!e.project_id || e.project_id === project))
    .sort((a,b) => Number(!!a.project_id) - Number(!!b.project_id))
    .map(e => "/api/extensions/" + encodeURIComponent(e.id) + "/style.css?v=" + encodeURIComponent(e.updated_at || "")).join("\n");
  useLayoutEffect(() => {
    if (!sheets) { setHiddenNavigation(false); return; }
    let frame = 0;
    function visible(selector:string) {
      const element = document.querySelector<HTMLElement>(selector);
      if (!element || element.checkVisibility?.({opacityProperty:true, visibilityProperty:true}) === false) return false;
      const style = getComputedStyle(element);
      if (style.visibility !== "visible" || style.opacity === "0") return false;
      const box = element.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0
        && box.left < window.innerWidth && box.top < window.innerHeight;
    }
    function checkLayout() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (document.hidden) return;
        const blank = !visible(".shell") || !visible(".workspace-content");
        const noNavigation = !visible(".sidebar") && !visible(".workbar");
        if (blank || noNavigation) {
          // A responsive layout or the inspector can deliberately hide these surfaces.
          // Compare with the base layout before offering recovery.
          const styles = links.flatMap(link => link.sheet && !link.sheet.disabled ? [link.sheet] : []);
          for (const style of styles) style.disabled = true;
          const readableWithoutStyles = visible(".shell") && visible(".workspace-content");
          const navigationWithoutStyles = visible(".sidebar") || visible(".workbar");
          for (const style of styles) style.disabled = false;
          if (blank && readableWithoutStyles) { onRecover(); return; }
          setHiddenNavigation(noNavigation && navigationWithoutStyles);
        } else {
          setHiddenNavigation(false);
        }
      });
    }
    const links = sheets.split("\n").filter(Boolean).map(url => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = url;
      link.addEventListener("load", checkLayout);
      document.head.append(link);
      return link;
    });
    window.addEventListener("resize", checkLayout);
    document.addEventListener("visibilitychange", checkLayout);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("resize", checkLayout);
      document.removeEventListener("visibilitychange", checkLayout);
      links.forEach(link => { link.removeEventListener("load", checkLayout); link.remove(); });
    };
  }, [sheets, onRecover]);
  return !recovery && hiddenNavigation ? createPortal(
    <button type="button" className="secondary style-recovery-link" onClick={onRecover}>Manage interface styles</button>,
    document.body) : null;
}

/** Only names shared by multiple launchers on this surface need a scope. */
export function extensionScopes(extensions:Extension[], projects:Project[]) {
  const counts = new Map<string,number>();
  for (const e of extensions) {
    const key = e.name.toLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const colliding = extensions.filter(e => (counts.get(e.name.toLowerCase()) || 0) > 1);
  const scopes = new Map<string,string>();
  if (!colliding.length) return scopes;
  const folders = new Map(projects.map(p => [p.id,p]));
  const inUse = new Set(colliding.map(e => e.project_id));
  const qualifiers = folderQualifiers(projects.filter(p => inUse.has(p.id)));
  for (const e of colliding) {
    const p = e.project_id && folders.get(e.project_id);
    const path = p && qualifiers.get(p.id);
    const scope = p ? (p.name.toLowerCase() === "workspace" ? p.name + " (project)" : p.name) + (path ? " · " + path : "")
      : e.project_id ? "Project" : "Workspace";
    scopes.set(e.id,scope);
  }
  return scopes;
}

export function ExtensionLaunchers({extensions, projects, placement, project, message, chat}: {
  extensions: Extension[]; projects:Project[]; placement: Exclude<Placement,"sidebar">; project?: string | null; message?: string; chat?:string;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const tools = useMemo(() => extensions.filter(e => e.enabled && e.kind === "view" && hasPlacement(e,placement)
    && (placement === "settings" || !e.project_id || e.project_id === project)), [extensions, placement, project]);
  const labels = useMemo(() => extensionScopes(tools,projects),[tools,projects]);
  if (!tools.length) return null;
  const link = (e:Extension) => {
    const scope = labels.get(e.id);
    const label = scope ? e.name + " · " + scope : e.name;
    return <a key={e.id} className="extension-launch" title={label} aria-label={label} onClick={() => panel.current?.hidePopover()}
      href={routeHash({view:"extension", id:e.id, project:e.project_id || project || undefined, message, chat})}>
      <PanelsTopLeft aria-hidden="true"/><span>{e.name}</span>{scope && <small>{scope}</small>}
    </a>;
  };
  if (placement === "settings" || tools.length === 1) return <>{tools.map(link)}</>;
  return <>
    <button className="icon extension-launch-trigger" ref={trigger} type="button" popoverTarget={id}
      aria-label="Extension tools" title="Extension tools"><PanelsTopLeft aria-hidden="true"/></button>
    <div className="extension-launch-menu" id={id} popover="auto" ref={panel}
      onBeforeToggle={event => {
        if (event.newState !== "open" || !trigger.current) return;
        const bounds = trigger.current.getBoundingClientRect();
        const above = bounds.top - 8;
        const below = window.innerHeight - bounds.bottom - 8;
        const roomAbove = below < Math.min(220, above);
        const menu = event.currentTarget.style;
        menu.setProperty("--launcher-right", bounds.right + "px");
        menu.top = roomAbove ? "auto" : bounds.bottom + 3 + "px";
        menu.bottom = roomAbove ? window.innerHeight - bounds.top + 3 + "px" : "auto";
        menu.maxHeight = Math.max(44,(roomAbove ? above : below) - 3) + "px";
      }}>
      {tools.map(link)}
    </div>
  </>;
}
