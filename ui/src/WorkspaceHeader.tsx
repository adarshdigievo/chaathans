import { Ellipsis, PanelTop, Settings, Settings2 } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode, type RefObject } from "react";
import { ContextMenu, type MenuAnchor } from "./SidebarPins";

type HeaderMenu = MenuAnchor & { tabsVisible:boolean };

export function HeaderActions({children, recent, routeKey, collapsed}: {children: ReactNode; recent: ReactNode; routeKey: string; collapsed?:boolean}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<"wide"|"compact"|"small">("wide");
  const compact = collapsed || size !== "wide";
  const [open, setOpen] = useState(false);
  const restoreFocus = useRef(false);

  function place() {
    if (!panel.current || !trigger.current) return;
    const bounds = trigger.current.getBoundingClientRect();
    panel.current.style.right = Math.max(8, Math.min(innerWidth - panel.current.offsetWidth - 8, innerWidth - bounds.right)) + "px";
    panel.current.style.top = bounds.bottom + 4 + "px";
  }
  useLayoutEffect(() => {
    const header = panel.current?.closest(".workspace-heading");
    if (!header) return;
    const measure = () => {
      const width = header.getBoundingClientRect().width;
      const next = width <= 380 ? "small" : width <= 620 ? "compact" : "wide";
      if (next !== size) {
        restoreFocus.current = trigger.current === document.activeElement || !!panel.current?.contains(document.activeElement);
        panel.current?.querySelectorAll<HTMLElement>(":popover-open").forEach(popover => popover.hidePopover());
        if (panel.current?.matches(":popover-open")) panel.current.hidePopover();
        setSize(next);
      } else if (panel.current?.matches(":popover-open")) place();
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(header);
    return () => observer.disconnect();
  }, [size]);
  useLayoutEffect(() => {
    if (!restoreFocus.current) return;
    restoreFocus.current = false;
    const inlineAction = panel.current?.parentElement?.querySelector<HTMLButtonElement>(".responses-trigger");
    (compact ? trigger.current : inlineAction)?.focus({preventScroll:true});
  }, [size, compact]);
  useEffect(() => {
    if (panel.current?.matches(":popover-open")) panel.current.hidePopover();
  }, [routeKey]);

  return <>
    {size !== "small" && recent}
    <button ref={trigger} className="header-actions-trigger icon" type="button" hidden={!compact} popoverTarget={compact ? id : undefined}
      aria-label="More toolbar actions" title="More toolbar actions" aria-haspopup="dialog" aria-expanded={open}>
      <Ellipsis aria-hidden="true"/>
    </button>
    <div ref={panel} id={id} className="header-actions" popover={compact ? "auto" : undefined}
      role={compact ? "dialog" : undefined} aria-label={compact ? "More toolbar actions" : undefined}
      onToggle={e => {
        if (e.target !== e.currentTarget) return;
        const expanded = e.newState === "open";
        setOpen(expanded);
        if (expanded) {
          place();
          if (!e.currentTarget.contains(document.activeElement)) {
            panel.current?.querySelector<HTMLElement>("button:not(:disabled), a[href]")?.focus({preventScroll:true});
          }
        }
      }}>
      {size === "small" && recent}
      {children}
    </div>
  </>;
}

export function WorkspaceHeader({children,headerRef,routeKey,tabsEnabled,changeTabs,chatSettings,appSettings,report}: {
  children:ReactNode; headerRef:RefObject<HTMLElement|null>; routeKey:string;
  tabsEnabled:boolean; changeTabs:(visible:boolean)=>void; chatSettings?:()=>void; appSettings:()=>void; report:(error:string)=>void;
}) {
  const [menu,setMenu] = useState<HeaderMenu|null>(null);
  const timer = useRef(0);
  const down = useRef<{x:number;y:number;dragged:boolean}|null>(null);
  const cancelClick = ()=>window.clearTimeout(timer.current);
  useEffect(()=>{
    setMenu(null);
    document.addEventListener("pointerdown",cancelClick,true);
    window.addEventListener("blur",cancelClick);
    return ()=>{
      cancelClick();
      document.removeEventListener("pointerdown",cancelClick,true);
      window.removeEventListener("blur",cancelClick);
    };
  },[routeKey]);
  function show(trigger:HTMLElement,x:number,y:number) {
    const tabs=headerRef.current?.querySelector('[role="tablist"]');
    setMenu({trigger,x,y,tabsVisible:!!tabs?.getClientRects().length});
  }
  function background(target:EventTarget|null) {
    return target instanceof Element && headerRef.current?.contains(target) && target.closest(".workbar") &&
      !target.closest('button,a,input,textarea,select,summary,[role="button"],[role="menu"],[popover],[contenteditable=true]');
  }
  function click(event:MouseEvent<HTMLElement>) {
    if (event.defaultPrevented || event.button!==0 || !background(event.target) || down.current?.dragged) return;
    cancelClick();
    if (event.detail>1) return;
    const header=event.currentTarget, x=event.clientX;
    const bottom=event.target instanceof Element ? event.target.closest(".workbar")!.getBoundingClientRect().bottom : event.clientY;
    timer.current=window.setTimeout(()=>show(header,x,bottom),350);
  }
  function choose(action:()=>void) {setMenu(null);action();}
  return <header className="workspace-heading" ref={headerRef} tabIndex={-1} aria-label="Workspace header"
    onPointerDown={e=>{down.current=e.button===0 && background(e.target) ? {x:e.clientX,y:e.clientY,dragged:false} : null;}}
    onPointerMove={e=>{if (e.buttons && down.current && Math.hypot(e.clientX-down.current.x,e.clientY-down.current.y)>4) down.current.dragged=true;}}
    onPointerCancel={()=>{if(down.current) down.current.dragged=true;cancelClick();}}
    onClick={click}
    onDoubleClick={e=>{
      if(e.button!==0 || !background(e.target) || down.current?.dragged) return;
      cancelClick();setMenu(null);
      void window.chaathansDesktop?.toggleWindowMaximized?.().catch(()=>report("Could not resize this window."));
    }}
    onContextMenu={e=>{
      if(e.defaultPrevented || !(e.target instanceof Element) || !e.currentTarget.contains(e.target) ||
        e.target.closest('[role="menu"],[popover],input,textarea')) return;
      e.preventDefault();cancelClick();
      const trigger=e.target.closest("button") || e.currentTarget, box=trigger.getBoundingClientRect();
      show(trigger,e.clientX || box.left,e.clientY || box.bottom);
    }}
    onKeyDown={e=>{
      if(e.key!=="ContextMenu" && !(e.shiftKey && e.key==="F10")) return;
      if(e.defaultPrevented || !(e.target instanceof HTMLElement) || !e.currentTarget.contains(e.target) ||
        e.target.closest('[role="menu"],[popover],input,textarea')) return;
      e.preventDefault();cancelClick();
      const box=e.target.getBoundingClientRect();
      show(e.target,box.left,box.bottom);
    }}>
    {children}
    {menu && <ContextMenu target={menu} label="Workspace header" close={()=>setMenu(null)}>
      {(!tabsEnabled || menu.tabsVisible) && <button role="menuitem" onClick={()=>choose(()=>changeTabs(!tabsEnabled))}>
        <PanelTop aria-hidden="true"/>{tabsEnabled ? "Hide tab bar" : "Show tab bar"}</button>}
      {chatSettings && <button role="menuitem" onClick={()=>choose(chatSettings)}><Settings2 aria-hidden="true"/>Chat settings</button>}
      <button role="menuitem" onClick={()=>choose(appSettings)}><Settings aria-hidden="true"/>Chaathans settings</button>
    </ContextMenu>}
  </header>;
}
