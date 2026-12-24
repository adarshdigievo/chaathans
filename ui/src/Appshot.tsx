import { DestinationField } from "./DestinationField";
import { useEffect, useRef, useState } from "react";
import { AppWindow, Camera, FileImage, Settings } from "lucide-react";
import { VisualAnnotation } from "./VisualAnnotation";
import { Dialog } from "./controls";
import { readSharedTab, SharedTabImport } from "./SharedTabImport";
import { api, asText, type CaptureImage, type Chat } from "./types";
import "./capture.css";

export type CaptureDestination = {chatId?:string; worktreeChatId?:string; chats:Chat[]; projectId?:string; newDraft?:boolean; readWindowText?:boolean; stageNewDraft?:(file:File|undefined,text:string)=>Promise<void>; afterAttach?:()=>void; refresh:()=>Promise<void>};

export function CaptureReview({image, destination, close, onSaving, quickAttach = false}: {image:CaptureImage; destination:CaptureDestination; close:()=>void; onSaving?:(value:boolean)=>void; quickAttach?:boolean}) {
  const [picked, setPicked] = useState(destination.chatId || "");
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [accepted, setAccepted] = useState(Boolean(destination.chatId));
  function added() {close();destination.afterAttach?.();}
  if (destination.newDraft && !destination.chatId) return <VisualAnnotation image={image} quickAttach={quickAttach} onClose={close} onSaving={onSaving}
    stageDraft={async (file, text) => {
      if (destination.stageNewDraft) {
        await destination.stageNewDraft(file, text);
        added();
        return;
      }
      let error:string | undefined = "Open this capture from its original chat draft.";
      window.dispatchEvent(new CustomEvent("chaathans:captured-draft", {detail:{file,text,scope:"new-"+(destination.projectId || "general"),respond:(reason?:string)=>{error=reason;}}}));
      if (error) throw Error(error);
      added();
    }}/>;
  if (accepted && picked) return <VisualAnnotation chatId={picked} image={{...image, accessibleText:image.accessibleText ?? ""}} quickAttach={quickAttach} onClose={close} onDraft={added} onSaving={onSaving}/>;
  const visible = destination.chats.filter(chat => !chat.archived);
  return <div className="capture-chooser">
    <img className="capture-thumb" src={image.src} alt="Captured image to review"/>
    <DestinationField label="Send to chat" value={picked} change={setPicked} groups={[{choices:[{id:"",name:"Choose a chat"}]},
      {label:"Chats",choices:visible.map(c=>({id:c.id,name:c.title}))}]}/>
    <div className="actions"><button disabled={!picked} className="primary" onClick={()=>setAccepted(true)}>Review image</button>
      <button disabled={creating} onClick={async()=>{
        setCreating(true);
        try {
          const chat = await api<Chat>("/chats","POST",{title:"Window review",project_id:destination.projectId || null});
          await destination.refresh(); setPicked(chat.id); setAccepted(true);
        } catch(e) { setError(asText(e)); } finally {setCreating(false);}
      }}>Create a chat</button><button onClick={close}>Discard</button></div>
    {error && <p role="alert" className="inline-error">{error}</p>}
  </div>;
}

function encodeCanvas(canvas:HTMLCanvasElement) {
  const src = canvas.toDataURL("image/jpeg", .83);
  if (src.length > 2.7 * 1024 * 1024) throw Error("Choose a smaller window or screenshot.");
  return src;
}

function canvasFor(width:number, height:number) {
  if (!width || !height || width * height > 64000000) throw Error("Choose a smaller window or screenshot.");
  const canvas = document.createElement("canvas");
  const scale = Math.min(1,1800/Math.max(width,height));
  canvas.width = Math.max(1,Math.round(width*scale)); canvas.height = Math.max(1,Math.round(height*scale));
  return canvas;
}

async function fileShot(file:File):Promise<CaptureImage> {
  if (!["image/png","image/jpeg","image/webp"].includes(file.type) || !file.size || file.size > 16*1024*1024) throw Error("Choose a PNG, JPEG or WebP screenshot under 16 MB.");
  const bitmap = await createImageBitmap(file);
  try {
    const canvas = canvasFor(bitmap.width,bitmap.height);
    const context = canvas.getContext("2d")!;
    context.fillStyle="#fff"; context.fillRect(0,0,canvas.width,canvas.height);
    context.drawImage(bitmap,0,0,canvas.width,canvas.height);
    return {src:encodeCanvas(canvas), title:file.name, source:"Screenshot file", capturedAt:new Date().toISOString()};
  } finally { bitmap.close(); }
}

async function pickedFrame(start:()=>Promise<MediaStream>, name:string, signal:AbortSignal):Promise<CaptureImage> {
  const stream = await start();
  const stop = ()=> stream.getTracks().forEach(track=>track.stop());
  signal.addEventListener("abort",stop,{once:true});
  const video = document.createElement("video");
  const timeout = AbortSignal.timeout(12000);
  try {
    if (signal.aborted) throw Error("Capture cancelled.");
    const track = stream.getVideoTracks()[0];
    if (!track || track.getSettings().displaySurface !== "window") throw Error("Choose a single window in the system picker.");
    video.muted=true; video.playsInline=true; video.srcObject=stream;
    const firstFrame = new Promise<void>((resolve,reject)=>{
      video.requestVideoFrameCallback(()=>resolve());
      const cancel = ()=> reject(Error("The window did not return a frame. Choose a screenshot file instead."));
      timeout.addEventListener("abort", cancel, {once:true});
      signal.addEventListener("abort", cancel, {once:true});
    });
    await Promise.all([video.play(), firstFrame]);
    const canvas = canvasFor(video.videoWidth,video.videoHeight);
    canvas.getContext("2d")!.drawImage(video,0,0,canvas.width,canvas.height);
    return {src:encodeCanvas(canvas),title:name,source:"Selected window",capturedAt:new Date().toISOString()};
  } finally {stop(); video.srcObject=null; signal.removeEventListener("abort",stop);}
}

type CaptureMode = "window" | "tab";
type WindowChoice = {id:string; name:string};

function screenStream() {
  return navigator.mediaDevices.getDisplayMedia({video:{displaySurface:"window"}, audio:false});
}

function ScreenRecordingNotice({restricted,openSettings}:{restricted:boolean;openSettings?:()=>Promise<void>}) {
  const [failed,setFailed] = useState(false);
  return <div className="capture-permission">
    <div role="alert">
      <strong>Screen Recording access is unavailable</strong>
      <p className="meta">{restricted
        ? "This Mac restricts screen recording. Check System Settings or choose a screenshot file."
        : "Turn on Screen Recording for Chaathans, then try again. If macOS asks, quit and reopen Chaathans."}</p>
    </div>
    {openSettings && <button type="button" className="primary" onClick={async () => {
      setFailed(false);
      try { await openSettings(); } catch { setFailed(true); }
    }}><Settings/>Open System Settings</button>}
    {(failed || !openSettings) && <p role="status" className="meta">
      {failed && "Couldn’t open System Settings. "}Go to System Settings → Privacy &amp; Security → Screen &amp; System Audio Recording.
    </p>}
  </div>;
}

export function AppshotLauncher({destination}: {destination:CaptureDestination}) {
  const bridge = window.chaathansDesktop;
  const macPicker = bridge?.platform === "darwin" && bridge.captureWindow;
  const session = useRef<AbortController | null>(null);
  const target = useRef(destination);
  const [mode,setMode] = useState<CaptureMode | null>(null);
  const [image,setImage] = useState<CaptureImage | null>(null);
  const [windows,setWindows] = useState<WindowChoice[] | null>(null);
  const [windowId,setWindowId] = useState("");
  const [includeText,setIncludeText] = useState(false);
  const [busy,setBusy] = useState(false);
  const [saving,setSaving] = useState(false);
  const [error,setError] = useState("");
  const [permission,setPermission] = useState<"denied"|"restricted"|null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  function close() {
    session.current?.abort();
    session.current = null;
    void bridge?.cancelCapture?.().catch(()=>{});
    setMode(null);
    setImage(null);
  }

  async function run(task:(signal:AbortSignal)=>Promise<void>) {
    const controller = session.current;
    if (!controller) return;
    setBusy(true);
    setError("");
    setPermission(null);
    try { await task(controller.signal); }
    catch (e) {
      if (controller.signal.aborted) return;
      const message = asText(e).replace(/^Error invoking remote method 'appshot:[^']+': (?:Error: )?/, "");
      if (macPicker && message.startsWith("Screen Recording access is unavailable")) {
        const settings = await bridge.getAppshotSettings?.().catch(()=>null);
        if (controller.signal.aborted) return;
        // macOS window choices are single-use, even when capture fails.
        setWindows(null);
        setWindowId("");
        setPermission(settings?.screenPermission === "restricted" ? "restricted" : "denied");
      } else setError(message);
    }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }

  function capture(task:(signal:AbortSignal)=>Promise<CaptureImage | null>) {
    void run(async signal => {
      const result = await task(signal);
      if (signal.aborted) return;
      if (result) setImage(result);
      else close();
    });
  }

  function chooseByName() {
    if (!bridge?.listWindows) return;
    void run(async signal => {
      const choices = await bridge.listWindows!();
      if (!signal.aborted) {
        setWindows(choices);
        setWindowId("");
      }
    });
  }

  function chooseWindow(withText:boolean) {
    if (macPicker) capture(()=>macPicker(withText));
    else if (bridge?.listWindows && bridge.armWindow) chooseByName();
    else if (typeof navigator.mediaDevices?.getDisplayMedia === "function") {
      capture(signal=>pickedFrame(screenStream,"Selected window",signal));
    }
  }

  function open(kind:CaptureMode, shared?:File) {
    if (session.current) return;
    session.current = new AbortController();
    target.current = destination;
    setMode(kind);
    setImage(null);
    setWindows(null);
    setWindowId("");
    setError("");
    setPermission(null);
    setBusy(false);
    setSaving(false);
    setIncludeText(!!destination.readWindowText);
    // Keep display-media calls in the original click's user-activation window.
    if (shared) capture(()=>readSharedTab(shared));
    else if (kind === "window") chooseWindow(!!destination.readWindowText);
  }
  const openRef = useRef(open);
  openRef.current = open;
  useEffect(()=>{
    const take = () => openRef.current("window");
    const receive = (event:Event) => openRef.current("tab", (event as CustomEvent<{file?:File}>).detail?.file);
    window.addEventListener("chaathans:open-appshot",take);
    window.addEventListener("chaathans:import-shared-tab",receive);
    const off = bridge?.onAppshotShortcut?.(take);
    return () => {
      window.removeEventListener("chaathans:open-appshot",take);
      window.removeEventListener("chaathans:import-shared-tab",receive);
      off?.();
      if (session.current) {
        session.current.abort();
        void bridge?.cancelCapture?.().catch(()=>{});
      }
    };
  },[bridge]);

  if (!mode) return null;
  const hasPicker = !!macPicker || !!bridge?.listWindows || typeof navigator.mediaDevices?.getDisplayMedia === "function";
  const destinationName = target.current.chatId ? target.current.chats.find(c=>c.id===target.current.chatId)?.title : "";
  return <Dialog title={mode === "window" ? "Appshot" : "Import shared tab"} onClose={close} closeDisabled={saving}>
    <div className="appshot-dialog">
      {image ? <CaptureReview image={image} destination={target.current} close={close} onSaving={setSaving} quickAttach={mode === "window"}/>
        : mode === "tab" ? <SharedTabImport onCapture={setImage}/>
        : <section className="capture-chooser">
          <p className="meta">{destinationName ? "Add a reviewed capture to “"+destinationName+"”." : "Add a reviewed capture to a new chat draft."}</p>
          {permission && <ScreenRecordingNotice restricted={permission === "restricted"} openSettings={bridge?.openScreenRecordingSettings}/>}
          {macPicker && <label className="capture-checkbox"><input type="checkbox" checked={includeText} disabled={busy} onChange={e=>setIncludeText(e.target.checked)}/>Read visible text from the image</label>}
          {hasPicker && (!windows || macPicker) && <button type="button" className={permission ? "secondary" : "primary"} disabled={busy} onClick={()=>chooseWindow(includeText)}><Camera/>Choose a window…</button>}
          {macPicker && bridge?.listWindows && <button type="button" disabled={busy} className="secondary" onClick={chooseByName}><AppWindow/>Select window by name…</button>}
          {windows && (windows.length ? <>
            <label className="field">Window<select value={windowId} disabled={busy} onChange={e=>setWindowId(e.target.value)}><option value="">Choose a window</option>
              {windows.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</select></label>
            <button type="button" className="primary" disabled={busy || !windowId} onClick={()=>capture(async signal=>{
              if (macPicker) return macPicker(includeText,windowId);
              const name = windows.find(w=>w.id===windowId)?.name || "Window";
              await bridge!.armWindow!(windowId);
              if (signal.aborted) return null;
              return pickedFrame(screenStream,name,signal);
            })}><Camera/>Capture selected window</button></> : <p className="meta">No windows available. Choose a screenshot file.</p>)}
          {windows && !macPicker && <button type="button" className="secondary" disabled={busy} onClick={chooseByName}>Refresh windows</button>}
          <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={e=>{
            const file = e.target.files?.[0]; e.target.value=""; if(file) capture(()=>fileShot(file));
          }}/>
          <button type="button" className="secondary" disabled={busy} onClick={()=>fileInput.current?.click()}><FileImage/>Choose screenshot file…</button>
        </section>}
      {busy && <p role="status">{mode === "tab" ? "Opening shared tab…" : "Waiting for the selected window…"}</p>}
      {error && <p role="alert" className="inline-error">{error}</p>}
    </div>
  </Dialog>;
}
