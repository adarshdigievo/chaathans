import { Ellipsis, Folder, MessageSquare, PanelTop, Pin } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, type ComponentPropsWithoutRef, type ReactNode } from "react";
import { type Project, type Route, type State } from "./types";
import { ChatPullRequestIcon, type usePullRequests } from "./PullRequestLink";
import { ChatSignal } from "./ChatSignal";
import type { chatSignals } from "./attention";
import "./sidebar-pins.css";

export type PinItem = {kind:"chat"|"project";id:string;name:string;sidebar_pinned?:boolean;top_pinned?:boolean};
export type MenuAnchor = {trigger:HTMLElement;x:number;y:number};
export type PinMenuTarget<Item = PinItem> = MenuAnchor & {item:Item};
type OpenMenu = (target:PinMenuTarget)=>void;

export function ItemContextRow<Item extends {kind:string;id:string;name?:string}>({item,open,...props}: ComponentPropsWithoutRef<"div"> & {item:Item;open:(target:PinMenuTarget<Item>)=>void}) {
  const press = useRef<{timer:number;pointerId:number;x:number;y:number} | null>(null);
  const held = useRef(false);
  function cancelPress() {
    if (press.current) window.clearTimeout(press.current.timer);
    press.current = null;
  }
  useEffect(() => cancelPress, [item.id, item.kind]);
  function show(row:HTMLElement, target:EventTarget | null, x?:number, y?:number) {
    const trigger = (target instanceof Element && target.closest("button")) || row.querySelector("button");
    if (!trigger) return;
    const box = trigger.getBoundingClientRect();
    open({item,trigger,x:x ?? box.left,y:y ?? box.bottom});
  }
  return <div {...props}
    onContextMenu={event=>{
      event.preventDefault();
      if (held.current) return;
      held.current = press.current !== null;
      cancelPress();
      if (event.clientX || event.clientY) show(event.currentTarget,event.target,event.clientX,event.clientY);
      else show(event.currentTarget,event.target);
    }}
    onKeyDown={event=>{
      if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
      event.preventDefault();
      event.stopPropagation();
      show(event.currentTarget,event.target);
    }}
    onPointerDown={event=>{
      cancelPress();
      held.current = false;
      if (event.pointerType !== "touch" || !event.isPrimary) return;
      const {currentTarget:row,target,pointerId,clientX:x,clientY:y} = event;
      const timer = window.setTimeout(()=>{
        held.current = true;
        press.current = null;
        show(row,target,x,y);
      },550);
      press.current = {timer,pointerId,x,y};
    }}
    onPointerMove={event=>{
      const start=press.current;
      if (start?.pointerId === event.pointerId && Math.hypot(event.clientX-start.x,event.clientY-start.y)>8) cancelPress();
    }}
    onPointerCancel={cancelPress} onPointerUp={cancelPress}
    onMouseDownCapture={event=>{
      // Touch release can synthesize a mouse press and move focus out of the menu.
      if (held.current) event.preventDefault();
    }}
    onClickCapture={event=>{
      if (held.current && event.detail !== 0) { event.preventDefault(); event.stopPropagation(); }
    }}
  >
    {props.children}
    {item.kind === "chat" && props.className === "sidebar-pin-row" &&
      <button className="chat-more" type="button" aria-haspopup="menu" aria-label={"Chat actions for "+item.name}
        onClick={e => show(e.currentTarget.parentElement!,e.currentTarget)}><Ellipsis aria-hidden="true"/></button>}
  </div>;
}

export function SidebarPins({data,hiddenProjects,route,go,open,chatPullRequest,signalFor}: {data:State;hiddenProjects:Project[];route:Route;go:(route:Route)=>void;open:OpenMenu;chatPullRequest:ReturnType<typeof usePullRequests>["forChat"];signalFor:ReturnType<typeof chatSignals>}) {
  const hiddenIds=useMemo(()=>new Set(hiddenProjects.map(p=>p.id)),[hiddenProjects]);
  const projects=data.projects.filter(p=>p.sidebar_pinned && !p.sidebar_hidden);
  const chats=data.chats.filter(c=>c.sidebar_pinned && !c.archived && !(c.project_id && hiddenIds.has(c.project_id)));
  if (!projects.length && !chats.length) return null;
  const items=[...projects.map(p=>({...p,kind:"project" as const})),...chats.map(c=>({...c,kind:"chat" as const,name:c.title}))];
  return <section className="side-group" aria-label="Pinned"><div className="side-heading">Pinned</div>
    {items.map(item=>{
      const project=item.kind==="project";
      const signal=item.kind==="chat" ? signalFor(item.id) : undefined;
      const Icon=project ? Folder : MessageSquare;
      const target:Route=project ? {view:"project",project:item.id} : {view:"chat",id:item.id};
      return <ItemContextRow className="sidebar-pin-row" key={item.kind+item.id} item={item} open={open}>
        <button type="button" className="side-row chat-tree-row" title={item.name} aria-label={item.name} aria-keyshortcuts="Shift+F10"
          aria-description={signal?.label}
          aria-current={route.view===target.view && route.id===target.id && route.project===target.project ? "page" : undefined}
          onClick={()=>go(target)}>
          <Icon aria-hidden="true"/><span className="ellipsis">{item.name}</span>
          {item.kind === "chat" && <ChatPullRequestIcon pr={chatPullRequest(item.id, item.project_id)}/>}
          {signal && <ChatSignal signal={signal}/>}
        </button>
      </ItemContextRow>;
    })}
  </section>;
}

export function ContextMenu({target,label,close,children}: {target:MenuAnchor;label:string;close:()=>void;children:ReactNode}) {
  const menu=useRef<HTMLDivElement>(null);
  useLayoutEffect(()=>{
    const el=menu.current;
    if(!el) return;
    el.showPopover();
    const box=el.getBoundingClientRect();
    el.style.left=Math.max(4,Math.min(innerWidth-box.width-4,target.x))+"px";
    el.style.top=Math.max(4,Math.min(innerHeight-box.height-4,target.y))+"px";
    el.querySelector("button")?.focus();
    return ()=>{if(el.matches(":popover-open"))el.hidePopover();};
  },[target]);
  // Firefox sends contextmenu before the opening pointer is released. Dismiss on
  // the next outside press so that release cannot close the menu it just opened.
  useEffect(()=>{
    const dismiss=(event:PointerEvent)=>{
      if(event.target instanceof Node && !menu.current?.contains(event.target)) close();
    };
    document.addEventListener("pointerdown",dismiss,true);
    return ()=>document.removeEventListener("pointerdown",dismiss,true);
  },[close]);
  return <div ref={menu} className="sidebar-pin-menu" popover="manual" role="menu" aria-label={label}
    // WebKit can focus the header on mouse down, dismissing its menu before the click.
    onMouseDown={e=>{if(e.button === 0) e.preventDefault();}}
    onBlur={e=>{if(e.relatedTarget instanceof Node && !e.currentTarget.contains(e.relatedTarget))close();}}
    onKeyDown={e=>{
      if(e.key==="Escape"){e.preventDefault();close();target.trigger.focus();return;}
      const buttons=Array.from(menu.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") || []);
      const i=buttons.indexOf(document.activeElement as HTMLButtonElement);
      const next={ArrowDown:(i+1)%buttons.length,ArrowUp:(i+buttons.length-1)%buttons.length,Home:0,End:buttons.length-1}[e.key];
      if(next!==undefined){e.preventDefault();buttons[next]?.focus();}
    }}>
    {children}
  </div>;
}

export function SidebarPinMenu({target,close,choose,children,showTopTabs=true}: {target:PinMenuTarget<Pick<PinItem,"name"|"sidebar_pinned"|"top_pinned">>;close:()=>void;choose?:(field:"sidebar_pinned"|"top_pinned")=>void;children?:ReactNode;showTopTabs?:boolean}) {
  return <ContextMenu target={target} label={"Actions for "+target.item.name} close={close}>
    {choose && <button role="menuitem" onClick={()=>choose("sidebar_pinned")}><Pin aria-hidden="true"/>{target.item.sidebar_pinned ? "Unpin from sidebar" : "Pin to sidebar"}</button>}
    {choose && showTopTabs && <button role="menuitem" onClick={()=>choose("top_pinned")}><PanelTop aria-hidden="true"/>{target.item.top_pinned ? "Unpin from top bar" : "Pin to top bar"}</button>}
    {children}
  </ContextMenu>;
}
