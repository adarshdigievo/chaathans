import { useContext, useEffect, useRef, useState, type PointerEvent } from "react";
import { PencilLine, SquareDashed } from "lucide-react";
import { EvidenceDraftContext, safeField } from "./EvidenceDraft";
import { api, asText } from "./types";
import "./browser-evidence.css";

export type VisualImage = {src:string; title:string; source:string; capturedAt?:string; reference?:string; marker?:string; accessibleText?:string};
type Point = {x:number;y:number};
type Rect = Point & {w:number;h:number};
type Mode = "Point" | "Region" | "Redact";
const clamp = (v:number) => Math.max(0,Math.min(1,v));
const rectangle = (a:Point,b:Point):Rect => ({x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),w:Math.abs(a.x-b.x),h:Math.abs(a.y-b.y)});
const rectStyle = (r:Rect) => ({left:r.x*100+"%",top:r.y*100+"%",width:r.w*100+"%",height:r.h*100+"%"});
const limit = 3 * 1024 * 1024;
function safeSrc(src:string) {
  return /^data:image\/(?:png|jpeg|webp);base64,/i.test(src) && src.length < 20*1024*1024 ||
    /^\/api\/(?:runs|projects|chats)\/[\w-]+\/(?:screenshots?\b|attachments\/)/.test(src);
}

async function encode(img:HTMLImageElement, masks:Rect[]):Promise<Blob> {
  const w=img.naturalWidth, h=img.naturalHeight;
  if (!w || !h || w*h>24000000 || Math.max(w,h)>12000) throw Error("Choose a smaller image.");
  const canvas=document.createElement("canvas");
  canvas.width=w; canvas.height=h;
  const ctx=canvas.getContext("2d");
  if (!ctx) throw Error("Image editing is unavailable.");
  try {
    ctx.drawImage(img,0,0);
    ctx.fillStyle="#000";
    for (const r of masks) {
      const x=Math.floor(r.x*w),y=Math.floor(r.y*h);
      ctx.fillRect(x,y,Math.ceil((r.x+r.w)*w)-x,Math.ceil((r.y+r.h)*h)-y);
    }
    const blob=(mime:string,quality?:number)=>new Promise<Blob>((resolve,reject)=>canvas.toBlob(
      value=>value ? resolve(value) : reject(Error("The reviewed image could not be encoded.")),mime,quality));
    const png=await blob("image/png");
    if (png.size<=limit) return png;
    for (const quality of [.85,.65,.45]) {
      const jpeg=await blob("image/jpeg",quality);
      if (jpeg.size<=limit) return jpeg;
    }
    throw Error("This image exceeds 3 MiB after compression. Choose a smaller capture.");
  } finally {canvas.width=0;canvas.height=0;}
}

export function VisualAnnotation({chatId,image,onClose,onDraft,stageDraft,onSaving,quickAttach = false}:{
  chatId?:string; image:VisualImage; onClose:()=>void; onDraft?:()=>void;
  stageDraft?:(file:File|undefined,text:string)=>void | Promise<void>;
  onSaving?:(value:boolean)=>void; quickAttach?:boolean;
}) {
  const compose=useContext(EvidenceDraftContext), img=useRef<HTMLImageElement>(null), hit=useRef<HTMLButtonElement>(null);
  const [details,setDetails]=useState(!quickAttach);
  const [mode,setMode]=useState<Mode|null>(quickAttach ? null : "Point"), [point,setPoint]=useState<Point|null>(null), [region,setRegion]=useState<Rect|null>(null);
  const [masks,setMasks]=useState<Rect[]>([]), [start,setStart]=useState<Point|null>(null), [cursor,setCursor]=useState<Point>({x:.5,y:.5});
  const [title,setTitle]=useState(image.title.slice(0,160));
  const [note,setNote]=useState(""), [caption,setCaption]=useState(image.accessibleText?.slice(0,6000)||"");
  const [pixels,setPixels]=useState(true), [remind,setRemind]=useState(false), [due,setDue]=useState("");
  const [ready,setReady]=useState(false),[saving,setSaving]=useState(false),[error,setError]=useState("");
  const drag=useRef<Point|null>(null);
  const current=useRef(true);
  const [reviewedAt]=useState(()=>new Date().toISOString());
  useEffect(()=>{current.current=true;if (!quickAttach) hit.current?.focus({preventScroll:true});return ()=>{current.current=false;};},[quickAttach]);
  function locate(e:PointerEvent<HTMLButtonElement>):Point {
    const box=e.currentTarget.getBoundingClientRect();
    return {x:clamp((e.clientX-box.left)/box.width),y:clamp((e.clientY-box.top)/box.height)};
  }
  function choose(at:Point,anchor=start) {
    if (!mode) return;
    setCursor(at);
    if (mode==="Point") {setPoint(at);setRegion(null);return;}
    if (!anchor) {setStart(at);return;}
    const r=rectangle(anchor,at);
    if (r.w===0 || r.h===0) {setStart(at);return;}
    if (mode==="Redact") {setMasks([...masks,r]);setCaption("");}
    else {setRegion(r);setPoint(null);}
    setStart(null);
  }
  const size=()=>({w:img.current?.naturalWidth||0,h:img.current?.naturalHeight||0});
  function position() {
    const {w,h}=size();
    if (region) {
      const x=Math.floor(region.x*w), y=Math.floor(region.y*h);
      return `Region: (${x}, ${y}), ${Math.ceil((region.x+region.w)*w)-x} × ${Math.ceil((region.y+region.h)*h)-y} pixels in ${w} × ${h}, top-left origin.`;
    }
    if (point) return `Point: (${Math.round(point.x*(w-1))}, ${Math.round(point.y*(h-1))}) in ${w} × ${h}, top-left origin (${Math.round(point.x*100)}%, ${Math.round(point.y*100)}%).`;
    return "";
  }
  async function submit() {
    if (saving || !compose || !img.current || !ready) return;
    setError("");setSaving(true);onSaving?.(true);
    const url=chatId ? "/chats/"+encodeURIComponent(chatId) : "";
    let draftFile:File|undefined;
    try {
      let deadline="";
      if (remind) {
        const date=new Date(due);
        if (!Number.isFinite(date.valueOf()) || date.valueOf()<=Date.now()) throw Error("Choose a future date and time for the reminder.");
        deadline=date.toISOString();
      }
      let marker=pixels && !masks.length && /^\[Chaathans image: [\w-]+\/[a-f0-9]{64}\]$/.test(image.marker||"") ? image.marker : "";
      if (pixels && !marker) {
        const blob=await encode(img.current,masks);
        if (!current.current) return;
        if (stageDraft) {
          const filename = (title.trim().replace(/\.(png|jpe?g|webp)$/i,"").replace(/[<>:"/\\|?*\u0000-\u001f]/g," ").slice(0,80) || "Appshot") + (blob.type==="image/jpeg" ? ".jpg" : ".png");
          draftFile=new File([blob],filename,{type:blob.type});
        } else {
          if (!chatId) throw Error("Choose a chat for this capture.");
          const response=await fetch("/api"+url+"/attachments",{method:"POST",headers:{"Content-Type":blob.type},body:await blob.arrayBuffer(),credentials:"same-origin"});
          const data=await response.json();
          if (!response.ok) throw Error(data.detail||"The reviewed image could not be attached.");
          marker=data.marker;
        }
      }
      if (!current.current) return;
      const content=["[Reviewed attachment]",safeField(title) || "Reviewed image",safeField(note),
        image.reference && "Reference: "+safeField(image.reference).slice(0,1200),"Source: "+safeField(image.source).slice(0,500),
        image.capturedAt && Number.isFinite(Date.parse(image.capturedAt)) && "Captured: "+new Date(image.capturedAt).toISOString(),
        "Reviewed: "+reviewedAt,!pixels && "Image omitted.",position(),caption.trim() && "Captured text: "+safeField(caption),marker,"[/Reviewed attachment]"].filter(Boolean).join("\n");
      if (remind) {
        await api(url+"/reminders","POST",{title:safeField(title) || "Reviewed image",content,due_at:deadline});
      }
      if (!current.current) return;
      if (stageDraft) {await stageDraft(draftFile,content);return;}
      if (!chatId) throw Error("Choose a chat for this capture.");
      compose(chatId,content);
      (onDraft || onClose)();
    } catch (e) {if(current.current)setError(asText(e));}
    finally {
      if(current.current){setSaving(false);onSaving?.(false);}
    }
  }
  function selectTool(tool:Mode | null) {
    setMode(tool);
    setStart(null);
    drag.current=null;
    if(tool) requestAnimationFrame(()=>hit.current?.focus({preventScroll:true}));
  }
  return <div className={"visual-annotation evidence-markup"+(quickAttach ? " appshot-quick" : "")}>
    {details && <>
    <label>Attachment title<input value={title} maxLength={160} disabled={saving} onChange={e=>setTitle(e.target.value)}/></label>
    <small className="meta">{image.source}{image.reference && " · "+image.reference} · {image.capturedAt && Number.isFinite(Date.parse(image.capturedAt)) ?
      "Captured "+new Date(image.capturedAt).toLocaleString() : "Reviewed "+new Date(reviewedAt).toLocaleString()}</small>
    <div role="group" aria-label="Annotation tool" className="annotation-tools">{((quickAttach ? ["Point","Region"] : ["Point","Region","Redact"]) as Mode[]).map(m=><button type="button" key={m} aria-pressed={mode===m} disabled={saving} onClick={()=>selectTool(m)}>{m}</button>)}</div>
    </>}
    <div className="evidence-canvas">
      {safeSrc(image.src) && <img ref={img} src={image.src} alt={image.title} onLoad={e=>{
        const {naturalWidth:w,naturalHeight:h}=e.currentTarget;
        if (w*h>24000000 || Math.max(w,h)>12000) setError("Choose a smaller capture.");else setReady(true);
      }} onError={()=>setError("This image could not be opened.")}/>}
      <button type="button" ref={hit} className="evidence-hit" disabled={saving || !mode} aria-hidden={!mode || undefined}
        aria-label={mode==="Point" ? "Mark a point on the preview" : "Select two corners on the preview"}
        onPointerDown={e=>{if(e.button!==0)return;e.currentTarget.setPointerCapture(e.pointerId);drag.current=locate(e);setCursor(drag.current);}}
        onPointerMove={e=>{if(drag.current || start)setCursor(locate(e));}}
        onPointerCancel={()=>{drag.current=null;}}
        onPointerUp={e=>{if(!drag.current)return;const a=drag.current,b=locate(e);drag.current=null;
          choose(b,mode!=="Point" && Math.hypot(a.x-b.x,a.y-b.y)>.012 ? a : start);}}
        onClick={e=>{if(e.detail===0)choose(cursor);}}
        onKeyDown={e=>{
          const step=e.shiftKey?.01:.05, direction:Record<string,[number,number]>={ArrowUp:[0,-1],ArrowDown:[0,1],ArrowLeft:[-1,0],ArrowRight:[1,0]};
          const d=direction[e.key];if(!d)return;e.preventDefault();const at={x:clamp(cursor.x+step*d[0]),y:clamp(cursor.y+step*d[1])};
          setCursor(at);if(mode==="Point")choose(at);
        }}>
        {masks.map((r,i)=><span key={i} className="evidence-mask" style={rectStyle(r)}/>)}
        {region && <span className="evidence-region" style={rectStyle(region)}/>}
        {mode!=="Point" && (start||drag.current) && <span className="evidence-region" style={rectStyle(rectangle((start||drag.current)!,cursor))}/>}
        {mode && (point || mode!=="Point") && <span className="evidence-pin" style={{left:100*(mode==="Point" ? point! : cursor).x+"%",top:100*(mode==="Point" ? point! : cursor).y+"%"}}/>}
      </button>
    </div>
    {mode && <small className="meta" aria-live="polite">{mode==="Point" ? point ? position() : "Click a point or use the arrow keys." : "Drag a rectangle, or use arrow keys and Enter to select two corners."}</small>}
    {masks.length>0 && <button type="button" disabled={saving} onClick={()=>setMasks(masks.slice(0,-1))}>Undo last redaction</button>}
    {details && <><label>What should change?<textarea value={note} maxLength={2400} rows={2} disabled={saving} onChange={e=>setNote(e.target.value)}/></label>
    {(image.accessibleText!==undefined || masks.length>0) && <label>Captured text<textarea value={caption} maxLength={6000} rows={2} disabled={saving} onChange={e=>setCaption(e.target.value)}/></label>}
    <label className="annotation-check"><input type="checkbox" checked={pixels} disabled={saving} onChange={e=>setPixels(e.target.checked)}/> Include reviewed image</label>
    <small className="meta">Image-capable agents receive the reviewed pixels. Text-only agents receive your note and location.</small>
    {chatId && <label className="annotation-check"><input type="checkbox" checked={remind} disabled={saving} onChange={e=>setRemind(e.target.checked)}/> Remind me to follow up</label>}
    {remind && <><label>Follow up at (local time)<input type="datetime-local" value={due} disabled={saving} onChange={e=>setDue(e.target.value)}/></label>
      <small className="meta">Adding the draft schedules a reminder in this chat.</small></>}</>}
    <div className={quickAttach ? "appshot-footer" : "actions"}>{quickAttach && <div className="appshot-edit-tools">
      <button type="button" aria-pressed={mode==="Redact"} disabled={saving} onClick={()=>selectTool(mode==="Redact" ? null : "Redact")}><SquareDashed/>Redact</button>
      <button type="button" aria-expanded={details} disabled={saving} onClick={()=>{setDetails(!details);if (details) selectTool(null);}}><PencilLine/>{details ? "Hide details" : "Edit details"}</button>
    </div>}
      {quickAttach && <button type="button" disabled={saving} onClick={onClose}>Cancel</button>}
      <button type="button" className="primary" disabled={saving || !ready || !compose || !(pixels || note.trim() || caption.trim() || point || region)} onClick={submit}>{saving?"Adding…":quickAttach?"Attach":"Add to chat draft"}</button>
      {!quickAttach && <button type="button" disabled={saving} onClick={onClose}>Cancel</button>}</div>
    {error && <p className="inline-error" role="alert">{error}</p>}
  </div>;
}
