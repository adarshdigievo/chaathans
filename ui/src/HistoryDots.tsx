import { useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import { ContextMenu, type MenuAnchor } from "./SidebarPins";
import type { Message } from "./types";
import "./history-dots.css";

// Keep the first and last prompt a single click away, even for very long imports.
function groups(count: number, capacity: number) {
  if (count <= capacity) return Array.from({length:count}, (_,i) => ({start:i, end:i+1}));
  const step = Math.ceil((count - 2) / (capacity - 2));
  const ranges = [{start:0, end:1}];
  for (let i = 1; i < count-1; i += step) ranges.push({start:i, end:Math.min(i+step,count-1)});
  ranges.push({start:count-1, end:count});
  return ranges;
}

const excerpt = (prompt: Message) => prompt.content.slice(0,240).replace(/\s+/g," ").trim() || "Attachment";

export function HistoryDots({viewport, prompts, reveal, transcriptId, start, end}: {
  viewport:RefObject<HTMLDivElement | null>; prompts:Message[]; reveal:(id:string)=>void;
  transcriptId:string; start:number; end:number;
}) {
  const [height,setHeight] = useState(0);
  const [active,setActive] = useState(0);
  const [preview,setPreview] = useState<string | null>(null);
  const [menu,setMenu] = useState<{anchor:MenuAnchor; items:Message[]; offset:number} | null>(null);
  const nav = useRef<HTMLElement>(null);
  const focused = useRef<{button:HTMLButtonElement; id:string} | null>(null);
  const chosen = useRef<{id:string; top?:number} | null>(null);
  useLayoutEffect(() => {
    if (preview === null || menu) return;
    function dismiss(event:KeyboardEvent) {
      if (event.key === "Escape") setPreview(null);
    }
    document.addEventListener("keydown",dismiss);
    return () => document.removeEventListener("keydown",dismiss);
  },[preview,menu]);
  const touch = useMemo(() => matchMedia("(pointer:coarse), (hover:none), (any-pointer:coarse)"), []);
  const [row,setRow] = useState(touch.matches ? 44 : 32);
  useLayoutEffect(() => {
    const update = () => setRow(touch.matches ? 44 : 32);
    touch.addEventListener("change",update);
    return () => touch.removeEventListener("change",update);
  },[touch]);
  const ranges = useMemo(() => groups(prompts.length, Math.max(3,Math.floor((height-16)/row))), [height,prompts.length,row]);

  useLayoutEffect(() => {
    // On regrouping, a focused dot or the trigger of an open menu can vanish.
    const anchor = menu?.items[0]?.id ?? focused.current?.id;
    if (anchor === undefined) return;
    const offset = prompts.findIndex(m => m.id === anchor);
    const index = ranges.findIndex(r => offset >= r.start && offset < r.end);
    const range = ranges[index];
    if (menu) {
      if (menu.anchor.trigger.isConnected && menu.offset === offset && range?.start === offset &&
          range.end === offset+menu.items.length && menu.items.every((m,i)=>prompts[offset+i]?.id === m.id)) return;
      setMenu(null);
    } else if (focused.current?.button.isConnected || document.activeElement !== document.body) return;
    focused.current = null;
    setPreview(null);
    const replacement = nav.current?.querySelectorAll<HTMLButtonElement>(".history-dot")[index];
    (replacement ?? viewport.current)?.focus({preventScroll:true});
  },[menu,prompts,ranges,viewport,height]);

  // The scroll pane is our parent. Wait for React to attach its ref on mount.
  useEffect(() => {
    const pane = viewport.current;
    if (!pane || prompts.length < 2) return;
    const byId = new Map(prompts.map((m,i) => [m.id,i]));
    // Only the mounted page contributes geometry. Index every prompt so a jump
    // to an unmounted page goes directly through the existing message reveal.
    const rows = Array.from(pane.querySelectorAll<HTMLElement>(".message.user[data-message-id]"))
      .filter(row => byId.has(row.dataset.messageId!));
    function track() {
      if (!pane || !rows.length) return;
      // A jump near the end can clamp several turns to the same scroll position.
      const jump = chosen.current;
      if (jump && byId.has(jump.id)) {
        if (jump.top === undefined || jump.top === pane.scrollTop) {
          setActive(byId.get(jump.id)!);
          return;
        }
        chosen.current = null;
      }
      const boundary = pane.getBoundingClientRect().top + Math.min(94,pane.clientHeight*0.19);
      let low = 0, high = rows.length;
      while (low < high) {
        const mid = (low + high) >>> 1;
        if (rows[mid].getBoundingClientRect().top <= boundary) low = mid + 1;
        else high = mid;
      }
      const last = pane.scrollHeight - pane.clientHeight - pane.scrollTop < 3;
      const row = last ? rows[rows.length - 1] : rows[Math.max(0,low-1)];
      setActive(byId.get(row.dataset.messageId!)!);
    }
    function resize() {
      if (!pane) return;
      setHeight(pane.scrollHeight > pane.clientHeight + 1 ? pane.clientHeight : 0);
      track();
    }
    const observer = new ResizeObserver(resize);
    observer.observe(pane);
    const transcript = pane.querySelector(".transcript");
    if (transcript) observer.observe(transcript);
    pane.addEventListener("scroll", track, {passive:true});
    resize();
    return () => { observer.disconnect(); pane.removeEventListener("scroll",track); };
  }, [prompts,viewport,start,end]);

  if (prompts.length < 2 || height < 16 + row * Math.min(prompts.length,3)) return null;
  const selected = ranges.findIndex(r => active >= r.start && active < r.end);
  const previewIndex = ranges.findIndex(r => prompts[r.start].id === preview);
  const tip = ranges[previewIndex];
  function jump(id:string) {
    setMenu(null);
    setPreview(null);
    const target:{id:string; top?:number} = {id};
    chosen.current = target;
    setActive(prompts.findIndex(p=>p.id===id));
    reveal(id);
    // A paged import mounts and focuses the destination in a layout effect.
    requestAnimationFrame(() => { target.top = viewport.current?.scrollTop; });
  }
  return <nav ref={nav} className="history-dots" aria-label="Chat history" style={{height}}
    onPointerLeave={() => {
      // WebKit can deliver a late pointer exit after closing the turn menu.
      // Restore the focused preview unless Escape already dismissed it.
      const dot = focused.current;
      const fallback = dot && dot.button === document.activeElement ? dot.id : null;
      setPreview(shown => shown === null ? null : fallback);
    }}
    onKeyDown={event => {
      if (menu) return;
      const buttons = Array.from(nav.current!.querySelectorAll<HTMLButtonElement>(".history-dot"));
      const i = buttons.indexOf(event.target as HTMLButtonElement);
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        if (tip) setPreview(null);
        else viewport.current?.focus({preventScroll:true});
        return;
      }
      const next = {ArrowDown:i+1, ArrowUp:i-1, Home:0, End:buttons.length-1}[event.key];
      if (next === undefined) return;
      event.preventDefault();
      buttons[Math.min(buttons.length-1,Math.max(0,next))]?.focus({preventScroll:true});
    }}>
    {ranges.map(({start:first,end:after},i) => {
      const single = first+1 === after;
      const label = single ? "Turn "+(first+1)+" of "+prompts.length+" · "+excerpt(prompts[first])
        : "Turns "+(first+1)+"–"+after+" of "+prompts.length;
      const id = prompts[first].id;
      return <button key={id} type="button" className="history-dot" aria-label={label}
        aria-controls={transcriptId} aria-current={i === selected ? "location" : undefined}
        aria-haspopup={single ? undefined : "menu"} aria-expanded={single ? undefined : menu?.items[0]?.id === id}
        tabIndex={i === Math.max(0,selected) ? 0 : -1}
        onPointerEnter={e => { if (e.pointerType !== "touch") setPreview(id); }}
        onFocus={e => { focused.current = {button:e.currentTarget,id}; setPreview(id); }}
        onBlur={e => { if (e.currentTarget.isConnected) focused.current = null; setPreview(null); }}
        onClick={e => {
          if (single) { jump(prompts[first].id); return; }
          const trigger = e.currentTarget, box = trigger.getBoundingClientRect();
          setMenu({anchor:{trigger,x:box.left-324,y:box.top-100},items:prompts.slice(first,after),offset:first});
        }}/>;
    })}
    {tip && !menu && <div className="history-preview" role="tooltip"
      style={{top:Math.max(58,Math.min(height-58,height/2+(previewIndex-(ranges.length-1)/2)*Math.min(row,(height-16)/ranges.length)))}}>
      <strong>{tip.start+1 === tip.end ? "Turn "+tip.end : "Turns "+(tip.start+1)+"–"+tip.end} of {prompts.length}</strong>
      <span>{excerpt(prompts[tip.start])}</span>
      {tip.start+1 < tip.end && <small>Choose a turn…</small>}
    </div>}
    {menu && <ContextMenu target={menu.anchor} close={() => setMenu(null)} label="Choose a turn">
      <div className="history-choices">
        {menu.items.map((m,i) => <button type="button" key={m.id} role="menuitem" tabIndex={-1} onClick={() => jump(m.id)}>
          <small>{menu.offset+i+1}</small><span>{excerpt(m)}</span>
        </button>)}
      </div>
    </ContextMenu>}
  </nav>;
}
