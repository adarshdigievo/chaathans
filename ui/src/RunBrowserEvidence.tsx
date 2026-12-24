import { useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { VisualAnnotation } from "./VisualAnnotation";
import { DesktopPreview } from "./DesktopPreview";
import { EvidenceDraftContext, safeField } from "./EvidenceDraft";
import { evidenceURL, localHost } from "./previewUrls";
import { displayText, type PageReport, type BrowserReport, type Screenshot } from "./browserReport";
export { assetPath, browserReport } from "./browserReport";
import type { Run } from "./types";
import "./browser-evidence.css";

type ImageView = { capturedAt?:string; itemKey?:string; marker?: string; src: string; title: string; reference: string; url?: string; width?: number; height?: number };

function Markup({ children, reference, source, chatId, width, height, close, onDraft, marker, active }: {
  children: ReactNode; active:boolean; reference:string; source:string; chatId?:string; width?:number; height?:number; marker?:string; close:()=>void; onDraft?:()=>void;
}) {
  const compose = useContext(EvidenceDraftContext);
  const [point,setPoint] = useState<{x:number;y:number;w:number;h:number} | null>(null);
  const [note,setNote] = useState("");
  const target = useRef<HTMLButtonElement>(null);
  const noteId = useId();
  useEffect(() => {
    if (active) { setPoint(null); setNote(""); target.current?.focus(); }
  }, [active]);
  function mark(x:number,y:number) {
    const rect = target.current!.getBoundingClientRect();
    setPoint({x:Math.max(0,Math.min(1,x)), y:Math.max(0,Math.min(1,y)), w:width || Math.round(rect.width), h:height || Math.round(rect.height)});
  }
  function draft() {
    if (!point || !note.trim() || !chatId || !compose) return;
    const x = Math.round(point.x * (point.w - 1)), y = Math.round(point.y * (point.h - 1));
    const position = `Point: (${x}, ${y}) in ${point.w} × ${point.h}, top-left origin (${Math.round(point.x*100)}%, ${Math.round(point.y*100)}%).`;
    onDraft?.();
    compose(chatId, ["[Reviewed attachment]", "Browser frame location", safeField(note), "Reference: " + safeField(reference), "Source: " + safeField(source), "Reviewed: "+new Date().toISOString(), position, ...(marker ? [marker] : []), "[/Reviewed attachment]"].join("\n"));
  }
  return <div className="evidence-markup">
    <div className="evidence-canvas">{children}
      {active && <button className="evidence-hit" type="button" ref={target} aria-label="Mark a point on the preview"
        onClick={e => {
          if (e.detail === 0) { if (!point) mark(.5,.5); return; }
          const r = e.currentTarget.getBoundingClientRect(); mark((e.clientX-r.left)/r.width,(e.clientY-r.top)/r.height);
        }} onKeyDown={e => {
          const moves: Record<string,[number,number]> = {ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
          const move=moves[e.key]; if (!move) return;
          e.preventDefault(); const step = e.shiftKey ? .01 : .05;
          mark((point?.x ?? .5)+move[0]*step,(point?.y ?? .5)+move[1]*step);
        }}>
        {point && <span className="evidence-pin" style={{left:point.x*100+"%",top:point.y*100+"%"}}/>}
      </button>}
    </div>
    {active && <><small className="meta" role="status">{point ? `Marked at ${Math.round(point.x*100)}%, ${Math.round(point.y*100)}%.` : "Click a point, or focus the preview and use the arrow keys."}</small>
    <label htmlFor={noteId}>What should change?</label>
    <textarea id={noteId} value={note} onChange={e=>setNote(e.target.value)} maxLength={2400} rows={2}/>
    <div className="actions"><button type="button" className="primary" disabled={!point || !note.trim() || !compose} onClick={draft}>Add to chat draft</button>
      <button type="button" onClick={close}>Cancel</button></div></>}
  </div>;
}

export function projectImageUrl(project:string, path:string, worktreeChatId?:string) {
  return "/api/projects/" + encodeURIComponent(project) + "/screenshot?path=" + encodeURIComponent(path)
    + (worktreeChatId ? "&chat_id=" + encodeURIComponent(worktreeChatId) : "");
}

export function RunBrowserEvidence({ report, run, chatId, projectId, messageId, worktreeChatId, close }: {
  report:BrowserReport; worktreeChatId?:string; run?:Run; chatId?:string; projectId?:string; messageId?:string; close?:()=>void;
}) {
  const compose = useContext(EvidenceDraftContext);
  const [page,setPage] = useState<PageReport | null>(null);
  const [image,setImage] = useState<ImageView | null>(null);
  const [loaded,setLoaded] = useState(false);
  const [marking,setMarking] = useState(false);
  const [error,setError] = useState("");
  const [dimensions,setDimensions] = useState({width:0,height:0});
  const [busy,setBusy] = useState(false);
  const serial = useRef(0);
  const choseSource = useRef(false);
  const entryButton = useRef<HTMLButtonElement>(null);
  const newest = report.images.at(-1);
  const newestKey = newest?.id || newest?.path;
  const writable = !!(compose && (chatId || run?.chat_id));
  const selected = page && evidenceURL(page.url);
  const native = selected && localHost(selected.hostname) && !!window.chaathansDesktop?.setPreview;
  const frame = selected && ["localhost","127.0.0.1"].includes(selected.hostname) && !window.chaathansDesktop && "credentialless" in HTMLIFrameElement.prototype;
  const source = run ? `Run ${run.id} · ${run.title}` : messageId ? "Chat message " + messageId : "Reported link";
  function reset() { serial.current++; setImage(null);setPage(null);setLoaded(false);setMarking(false);setError("");setBusy(false); }
  async function showImage(item:Screenshot) {
    reset();
    const project = projectId || run?.project_id;
    const src = item.id && run ? `/api/runs/${encodeURIComponent(run.id)}/screenshots/${item.id}` :
      item.path && project ? projectImageUrl(project, item.path, worktreeChatId || (run?.worktree ? run.chat_id || undefined : undefined)) : null;
    if (!src) {setError("This screenshot is unavailable in this project.");return false;}
    const token = serial.current;
    setBusy(true);
    try {
      const response = await fetch(src,{credentials:"same-origin",cache:"no-store"});
      if (!response.ok) throw new Error();
      const blob = await response.blob();
      if (!["image/png","image/jpeg","image/webp"].includes(blob.type) || blob.size > 3*1024*1024) throw new Error();
      const data = await new Promise<string>((resolve,reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = reject; reader.readAsDataURL(blob);
      });
      if (serial.current !== token) return;
      setImage({src:data,itemKey:item.id || item.path,title:displayText(item.title),reference:item.id ? "Recorded screenshot · " + displayText(item.title) : "Project image " + item.path,
        marker:item.id && run ? `[Chaathans image: ${run.id}/${item.id}]` : undefined});
      return true;
    } catch { if(serial.current===token)setError("The reported screenshot is unavailable or exceeds the 3 MiB limit."); }
    finally { if(serial.current===token)setBusy(false); }
  }
  useEffect(() => {
    let current = true;
    if (!choseSource.current && newestKey) {
      void (async () => {
        for (const candidate of [...report.images].reverse()) {
          if (!current || choseSource.current || await showImage(candidate)) break;
        }
      })();
    }
    return () => {current=false; serial.current++;};
  }, [run?.id, projectId, newestKey]);
  async function startMark() {
    choseSource.current = true;
    const token=serial.current;
    if (native && selected && !image && window.chaathansDesktop?.capturePreview) {
      setBusy(true);
      try {
        const shot=await window.chaathansDesktop.capturePreview(selected.href);
        if (token!==serial.current) return;
        const safe=evidenceURL(shot.url);
        if (!safe || safe.origin!==selected.origin) throw new Error();
        setLoaded(false); setImage({...shot,capturedAt:new Date().toISOString(),title:"Captured local preview",reference:safe.href});
      } catch { if(token===serial.current)setError("The local page could not be captured. Wait for it to load and try again."); return; }
      finally { if(token===serial.current)setBusy(false); }
    }
    setMarking(true);
  }
  const imageElement = image && <img src={image.src} alt={image.title}
    onLoad={e=>{setDimensions({width:image.width||e.currentTarget.naturalWidth,height:image.height||e.currentTarget.naturalHeight});setLoaded(true);}}
    onError={()=>{setLoaded(false);setMarking(false);setError("The recorded image could not be opened.");}} />;
  const iframe = frame && selected && <iframe title={"Reported local page " + selected.host}
    {...{credentialless:""}} sandbox="allow-scripts" referrerPolicy="no-referrer" src={selected.href}
    onLoad={()=>setLoaded(true)} tabIndex={marking ? -1 : 0} />;
  return <div className="run-browser-evidence">
    {(page || image) && <section className="evidence-preview">
      <h3>{image?.title || "Reported page"}</h3>
      {image && image.reference !== image.title && <small className="meta">{image.reference}</small>}
      {selected && !image && <code>{selected.href}</code>}
      {writable && !marking && (image && loaded || !image && (frame && loaded || native && window.chaathansDesktop?.capturePreview)) &&
        <button type="button" ref={entryButton} className="secondary" disabled={busy} onClick={startMark}>{busy ? "Capturing…" : "Point and ask"}</button>}
      {marking && image && (chatId || run?.chat_id) ? <VisualAnnotation key={image.src.slice(-96)} chatId={(chatId || run?.chat_id)!}
        image={{...image,source:displayText(source) + (page ? " · " + page.source : "")}} onDraft={close}
        onClose={()=>{setMarking(false);requestAnimationFrame(()=>entryButton.current?.focus());}}/> :
       (imageElement || iframe) ? <Markup active={marking} reference={image?.reference || ("Frame opened from " + selected!.href)}
        source={displayText(source) + (page ? " · " + page.source : "")} chatId={chatId || run?.chat_id}
        width={image ? dimensions.width : undefined} height={image ? dimensions.height : undefined}
        marker={image?.marker} close={()=>{setMarking(false);requestAnimationFrame(()=>entryButton.current?.focus());}} onDraft={close}>{imageElement || iframe}</Markup>
        : native && selected ? <DesktopPreview url={selected.href}/> : null}
      {selected && !native && !frame && !image &&
        (localHost(selected.hostname) && selected.hostname===location.hostname && !window.chaathansDesktop
          ? <p className="meta">Open this address in a separate browser profile.</p>
          : <a href={selected.href} target="_blank" rel="noopener noreferrer">Open reported page</a>)}
      {selected && !localHost(selected.hostname) && !image && <p className="meta">Use a screenshot reported by the agent to mark a point on a remote page.</p>}
      {marking && frame && !image && <small className="meta">Coordinates describe the visible frame. Its reference is the address the agent reported.</small>}
      {marking && !image && <small className="meta">Browser frames provide coordinates only. Choose a screenshot to attach pixels.</small>}
    </section>}
    {report.images.length>0 && <section><h3>Reported screenshots</h3>{report.images.map((item,i)=><button className="evidence-source" key={i} aria-pressed={!!image?.itemKey && image.itemKey === (item.id || item.path)}
      onClick={()=>{choseSource.current=true;void showImage(item);}}>{displayText(item.title)}{item.path && <small>{item.path}</small>}{image?.itemKey && image.itemKey === (item.id || item.path) && <small>Selected</small>}</button>)}</section>}
    {report.pages.length>0 && <section><h3>Reported pages</h3>{report.pages.map(p=><div key={p.url}>
      <button className="evidence-source" aria-pressed={page?.url === p.url}
        onClick={()=>{choseSource.current=true;reset();setPage(p);}}>{p.url}<small>{p.source}{page?.url === p.url && " · Selected"}</small></button>
      {p.traces?.map((frames,i)=><details className="preview-stack" key={i}>
        <summary>Error at <code>{frames[0].source}:{frames[0].line}:{frames[0].column}</code></summary>
        <ol>{frames.map((f,j)=><li key={j}><code>{typeof f.function === "string" && f.function+" · "}{f.source}:{f.line}:{f.column}</code>
          {!f.mapped && <small className="meta"> · Generated</small>}</li>)}</ol>
      </details>)}</div>)}</section>}
    {!report.pages.length && !report.images.length && <p className="meta">No pages or screenshots for this run.</p>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </div>;
}
