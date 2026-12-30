import { ArrowLeft, ArrowRight, Camera, Check, CornerDownLeft, Ellipsis, ExternalLink, Globe, LockKeyhole, Monitor, MousePointer2, RotateCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { CaptureReview, type CaptureDestination } from "./Appshot";
import { LocalPreviewRecovery } from "./LocalPreviewRecovery";
import { DesktopPreview } from "./DesktopPreview";
import { localHost, previewURL } from "./previewUrls";
import { asText, type BrowserRequest, type CaptureImage, type WebsiteState, type PreviewResult } from "./types";
import { WebsiteViewport } from "./WebsiteBrowser";
import "./workspace-browser.css";

const blank:WebsiteState={url:"",back:false,forward:false,loading:false,error:""};
type Mode="local"|"website";
type Entry={url:string; mode:Mode};
function externalAddress(url:URL) {
  const out=new URL(url);
  // Loopback session cookies ignore the port. A distinct loopback hostname isolates an OS-browser visit.
  if (!window.chaathansDesktop && localHost(out.hostname) && out.hostname===location.hostname) {
    out.hostname=out.hostname==="localhost" || out.hostname==="localhost." ? "127.0.0.1" : "localhost";
  }
  return out.href;
}

function WebLocalFrame({url}:{url:string}) {
  const loads=useRef(0);
  const [navigated,setNavigated]=useState(false);
  // A cross-origin credentialless frame cannot expose its new address. Retire it if it navigates.
  if(navigated) return <p className="browser-empty">The embedded page navigated. Open the entered address in your browser to continue browsing.</p>;
  return <iframe title={"Local preview of "+new URL(url).host} {...{credentialless:""}} sandbox="allow-scripts" referrerPolicy="no-referrer"
    src={url} onLoad={()=>{if(++loads.current>1) setNavigated(true);}}/>;
}

export function WorkspaceBrowser({destination, defaultProfile = "private", request, openProjectTerminal}: {openProjectTerminal?:(button:HTMLButtonElement)=>void; request?:BrowserRequest|null; destination:CaptureDestination; defaultProfile?:"private"|"saved"}) {
  const api=window.chaathansDesktop;
  const addressRef=useRef<HTMLInputElement>(null), moreRef=useRef<HTMLButtonElement>(null), popup=useRef<HTMLDivElement>(null);
  const mode=useRef<Mode|null>(null), editing=useRef(false), history=useRef<{entries:Entry[];index:number}>({entries:[],index:-1});
  const commandRef=useRef<(action:"back"|"forward"|"reload")=>void>(()=>{});
  const [address,setAddress]=useState(""), [entry,setEntry]=useState<Entry|null>(null), [current,setCurrent]=useState<URL|null>(null);
  const [nav,setNav]=useState(blank), [error,setError]=useState(""), [reloadKey,setReloadKey]=useState(0);
  const [previewResult,setPreviewResult]=useState<{url:string;result:PreviewResult}>();
  const reportPreview=useCallback((url:string,result:PreviewResult)=>setPreviewResult({url,result}),[]);
  const retryPreview=useCallback(()=>setReloadKey(value=>value+1),[]);
  const [more,setMore]=useState(false), [profile,setProfile]=useState<"saved"|"private">(defaultProfile), [confirm,setConfirm]=useState(false);
  const [loginOptions,setLoginOptions]=useState(false), [loginNotice,setLoginNotice]=useState("");
  const handledRequest=useRef("");
  const [clearing,setClearing]=useState(false);
  const clearInFlight=useRef(false), mounted=useRef(true);
  const [image,setImage]=useState<CaptureImage|null>(null), [elements,setElements]=useState<{id:string;role:string;name:string}[]|null>(null), [selected,setSelected]=useState("");
  function remember(item:Entry) {
    const h=history.current;
    if(h.entries[h.index]?.url!==item.url) { h.entries.splice(h.index+1); h.entries.push(item); h.index=h.entries.length-1; }
  }
  function committed(next:WebsiteState, expected:Mode) {
    if(mode.current!==expected) return;
    const url=previewURL(next.url);
    if(!url){setNav(next);setCurrent(null);return;}
    if((localHost(url.hostname)? "local":"website")!==expected) return;
    setNav(next); setCurrent(url);
    if(!editing.current) setAddress(url.href);
    // Loading notifications can refer to the previous document.
    if(!next.loading && !next.error) remember({url:url.href,mode:expected});
  }
  useEffect(()=>{
    mounted.current=true;
    const offSite=api?.onWebsiteState?.(s=>committed(s,"website"));
    const offLocal=api?.onPreviewState?.(s=>committed(s,"local"));
    const offFocus=api?.onWebsiteAddress?.(()=>addressRef.current?.focus());
    const offCommand=api?.onBrowserShortcut?.((scope,action)=>{if(scope===mode.current)commandRef.current(action);});
    return ()=>{mounted.current=false;offSite?.();offLocal?.();offFocus?.();offCommand?.();void api?.website?.({action:"close"}).catch(()=>{});};
  },[api]);
  useEffect(()=>{
    if(!more) return;
    const outside=(event:PointerEvent)=>{if(!popup.current?.contains(event.target as Node) && !moreRef.current?.contains(event.target as Node)) setMore(false);};
    const key=(event:KeyboardEvent)=>{if(event.key==="Escape"){event.preventDefault();setMore(false);moreRef.current?.focus();}};
    document.addEventListener("pointerdown",outside); document.addEventListener("keydown",key);
    Array.from(popup.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") || []).find(b=>b.getClientRects().length)?.focus();
    return ()=>{document.removeEventListener("pointerdown",outside);document.removeEventListener("keydown",key);};
  },[more]);
  async function open(text:string, nextProfile=profile, record=true) {
    const guess=/^[a-z][a-z\d+.-]*:\/\//i.test(text) ? text : "https://"+text;
    const next=previewURL(guess);
    if(!next){setError("Enter an HTTP or HTTPS address outside the Chaathans host, without embedded credentials."); return;}
    const nextMode=localHost(next.hostname)?"local":"website";
    if(nextMode==="website" && api?.website && (next.protocol!=="https:" || next.port)){setError("Use a public HTTPS website on its standard port.");return;}
    const item={url:next.href,mode:nextMode} as Entry;
    editing.current=false; setPreviewResult(undefined); setLoginOptions(false);setLoginNotice("");setMore(false);setConfirm(false);setError("");setElements(null);setImage(null);
    if(mode.current==="website" && nextMode!=="website") await api?.website?.({action:"close"});
    const isNative=nextMode==="local" ? !!api?.setPreview : !!api?.website;
    if (mode.current!==nextMode || nextMode==="local" || nextProfile!==profile) setCurrent(null);
    mode.current=nextMode;
    if(!isNative || !api?.onPreviewState) {
      if(record) remember(item);
      setCurrent(next);setNav({...blank,url:next.href});
    }
    setEntry(item);setAddress(next.href);
    if(nextMode==="local") setReloadKey(k=>k+1);
    if(nextMode==="website" && api?.website) {
      try {await api.website({action:"open",url:next.href,profile:nextProfile}); setReloadKey(k=>k+1);}
      catch(e){setError(asText(e));}
    }
  }
  useEffect(()=>{
    if (!request || handledRequest.current === request.id || !api?.browserRequestReady) return;
    handledRequest.current = request.id;
    // Keep the current document for inspection and a sign-in already in progress.
    const requested = new URL(request.url);
    const present = entry && current && (nav.status ?? 0) < 400 && (entry.mode === "local" || profile === "private") &&
      !nav.error && !error && (current.href === requested.href ||
        (request.action === "inspect" && entry.url === requested.href && current.origin === requested.origin));
    void (async()=>{
      if (!await api.acceptBrowserRequest?.(request.id) || !mounted.current || handledRequest.current !== request.id) return;
      // Interactions apply to the guest that Electron already bound to this request.
      // Reopening here would erase form state and could repeat an action on a fresh page.
      const interact = request.action === "click" || request.action === "fill";
      if (!interact && !request.preserve && !(present && request.action !== "open")) {
        if (!localHost(new URL(request.url).hostname)) setProfile("private");
        await open(request.url, "private");
      }
      if (mounted.current) await api.browserRequestReady!(request.id);
    })().catch(e=>{if(mounted.current) setError(asText(e));});
  },[request]);
  async function travel(step:number) {
    const h=history.current;
    const next=h.entries[h.index+step]; const action=step<0?"back":"forward";
    if(next && next.mode!==mode.current) {h.index+=step; await open(next.url,profile,false);return;}
    const native=mode.current==="website" ? api?.website : api?.navigatePreview;
    if(native && (step<0?nav.back:nav.forward)) {
      if(next) h.index+=step;
      editing.current=false;setElements(null);setImage(null);
      try {if(mode.current==="local") await api!.navigatePreview!(action); else await api!.website!({action});}
      catch(e){setError(asText(e));}
    } else if(next) {h.index+=step;await open(next.url,profile,false);}
  }
  async function reload() {
    if(!entry) return;
    setError(""); setImage(null); setElements(null);
    try {
      if(entry.mode==="website" && api?.website) await api.website({action:"reload"});
      else if(entry.mode==="local" && api?.navigatePreview) await api.navigatePreview("reload");
      else setReloadKey(k=>k+1);
    } catch(e) {setError(asText(e));}
  }
  async function clearSavedProfile() {
    if (!api?.website || clearInFlight.current) return;
    clearInFlight.current=true;
    setClearing(true);
    try {
      await api.website({action:"clear-profile"});
      if (!mounted.current) return;
      setProfile("private");
      setConfirm(false);
      history.current={entries:[],index:-1};
      if (current && mode.current==="website") await open(current.href,"private");
    } catch(e) {
      if (mounted.current) setError(asText(e));
    } finally {
      clearInFlight.current=false;
      if (mounted.current) setClearing(false);
    }
  }
  function afterPopup(task:()=>Promise<void>) {
    setMore(false); setError("");
    // The native view resumes after the DOM popover disappears.
    requestAnimationFrame(()=>requestAnimationFrame(()=>void task().catch(e=>setError(asText(e)))));
  }
  async function snapshot(element?:string) {
    if(!entry) return;
    if(entry.mode==="website") {setImage(await api!.website!({action:"snapshot"}));return;}
    if(element) {setImage(await api!.inspectPreview!(entry.url,element));return;}
    const shot=await api!.capturePreview!(entry.url); setImage({src:shot.src,title:"Local page",source:shot.url,capturedAt:new Date().toISOString()});
  }
  const h=history.current, outside=current && externalAddress(current);
  const local=entry?.mode==="local", native=local ? !!api?.setPreview : !!api?.website;
  const framed=entry && local && !api && "credentialless" in HTMLIFrameElement.prototype;
  const barIcon=local ? Monitor : current?.protocol==="https:" ? LockKeyhole : Globe;
  const AddressIcon=barIcon;
  commandRef.current=action=>{if(clearInFlight.current)return;if(action==="reload") void reload();else void travel(action==="back"?-1:1);};
  function shortcut(e:React.KeyboardEvent<HTMLElement>) {
    const command=e.ctrlKey || e.metaKey;
    const key=e.key.toLowerCase();
    let action:"address"|"back"|"forward"|"reload"|undefined;
    if(command && key==="l") action="address";
    if(command && key==="r") action="reload";
    if((command && key==="[") || (e.altKey && key==="arrowleft")) action="back";
    if((command && key==="]") || (e.altKey && key==="arrowright")) action="forward";
    if(!action) return;
    e.preventDefault();e.stopPropagation();
    if(action==="address"){addressRef.current?.focus();addressRef.current?.select();}
    else commandRef.current(action);
  }
  return <div className="workspace-browser" onKeyDown={shortcut}>
    <div className="browser-toolbar" role="toolbar" aria-label="Browser navigation" inert={clearing}>
      <button aria-label="Back" title="Back" disabled={!nav.back && h.index<=0} onClick={()=>travel(-1)}><ArrowLeft/></button>
      <button className="browser-forward" aria-label="Forward" title="Forward" disabled={!nav.forward && h.index+1>=h.entries.length} onClick={()=>travel(1)}><ArrowRight/></button>
      <button aria-label="Reload website" title="Reload" disabled={!entry} onClick={reload}><RotateCw className={nav.loading?"browser-loading":""}/></button>
      <form className="browser-address" data-profile={profile} data-loaded={!!current} title={profile==="saved"?"Dedicated sign-in profile":"Private session"} onSubmit={e=>{e.preventDefault();void open(address.trim());addressRef.current?.blur();}}>
        <AddressIcon aria-hidden="true"/>
        {current && <span className="browser-address-display" aria-hidden="true"><strong>{current.host}</strong><span>{current.pathname === "/" && !current.search && !current.hash ? "" : current.pathname+current.search+current.hash}</span></span>}
        <input ref={addressRef} id="inspector-url" aria-label="Preview URL" placeholder="Enter address" autoComplete="off" spellCheck={false} value={address}
          onFocus={e=>{editing.current=true;if(current){e.currentTarget.value=current.href;setAddress(current.href);}e.currentTarget.select();}} onChange={e=>setAddress(e.target.value)}
          onBlur={()=>{editing.current=false;}} onKeyDown={e=>{if(e.key==="Escape"){e.preventDefault();e.stopPropagation();setAddress(current?.href || "");e.currentTarget.blur();}}}/>
        <button type="submit" className="browser-go" aria-label="Preview" title="Go to address" disabled={!address.trim()}
          onMouseDown={e=>e.preventDefault()}><CornerDownLeft/></button>
      </form>
      {outside ? <a href={outside} aria-label="Open in browser" title="Open current page in default browser" rel="noopener noreferrer" referrerPolicy="no-referrer" target="_blank"
        onClick={e=>{if(api?.openBrowserPage && entry){e.preventDefault();void api.openBrowserPage(entry.mode).catch(err=>setError(asText(err)));}}}><ExternalLink/></a>
        : <button disabled aria-label="Open in browser" title="Open current page in default browser"><ExternalLink/></button>}
      <button ref={moreRef} aria-label="Browser options" title="Browser options" aria-expanded={more} aria-haspopup="menu" onClick={()=>setMore(x=>!x)}><Ellipsis/></button>
    </div>
    {more && <div className="browser-options" role="menu" aria-label="Browser options" ref={popup} onKeyDown={e=>{
      if(e.key==="Escape"){e.preventDefault();e.stopPropagation();setMore(false);moreRef.current?.focus();}
      const buttons=Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)")).filter(b=>b.getClientRects().length>0);
      if(e.key==="ArrowDown" || e.key==="ArrowUp"){e.preventDefault();const at=buttons.indexOf(document.activeElement as HTMLButtonElement);buttons[(at+(e.key==="ArrowDown"?1:-1)+buttons.length)%buttons.length]?.focus();}
    }}>
      <button role="menuitem" className="browser-menu-forward" disabled={!nav.forward && h.index+1>=h.entries.length}
        onClick={()=>{setMore(false);void travel(1);}}><ArrowRight/>Forward</button>
      {api?.website && <><div className="browser-menu-label">Website profile</div>{(["private","saved"] as const).map(p=>
        <button key={p} role="menuitemradio" aria-checked={profile===p} onClick={()=>{
          setProfile(p);setMore(false);setConfirm(false);
          if(entry?.mode==="website" && current && p!==profile){history.current={entries:[],index:-1};void open(current.href,p);}
        }}><span>{p==="private"?"Private session":"Dedicated sign-in profile"}</span>{profile===p && <Check/>}</button>)}
        {profile==="saved" && <button role="menuitem" onClick={()=>{setMore(false);setConfirm(true);}}><Trash2/>Clear saved profile…</button>}</>}
      {local && current && destination.projectId && api?.setLocalLogin && <button role="menuitem" onClick={()=>{setMore(false);setLoginOptions(true);setLoginNotice("");}}>Local sign-in…</button>}
      {native && entry && <button role="menuitem" onClick={()=>afterPopup(()=>snapshot())}><Camera/>Annotate page</button>}
      {local && api?.inspectPreview && <button role="menuitem" onClick={()=>afterPopup(async()=>{setElements(await api.inspectPreview!(entry!.url));setSelected("");})}><MousePointer2/>Inspect elements</button>}
      {!api?.website && <button role="menuitem" disabled={!current} onClick={()=>afterPopup(async()=>{await navigator.clipboard.writeText(current!.href);})}>Copy current address</button>}
    </div>}
    {loginOptions && current && destination.projectId && <form className="browser-detail local-login" onSubmit={async e=>{
      e.preventDefault(); const form=e.currentTarget, values=new FormData(form);
      try {
        await api!.setLocalLogin!(destination.projectId!,current.href,{username:String(values.get("username")),password:String(values.get("password"))},values.has("remember"));
        form.reset();setLoginOptions(false);setLoginNotice("Local sign-in is ready.");
      } catch(err){setLoginNotice(asText(err));}
    }}>
      <strong>Local sign-in</strong><small>For {current.origin} in this project.</small>
      <label>Username or email<input name="username" autoComplete="off" required/></label>
      <label>Password<input name="password" type="password" autoComplete="off" required/></label>
      <label><input name="remember" type="checkbox"/> Remember after restart</label>
      <div className="actions"><button type="submit">Save sign-in</button><button type="button" onClick={()=>setLoginOptions(false)}>Cancel</button>
        <button type="button" onClick={async()=>{try{await api!.setLocalLogin!(destination.projectId!,current.href,null,false);setLoginOptions(false);setLoginNotice("Local sign-in removed.");}catch(err){setLoginNotice(asText(err));}}}>Forget</button></div>
    </form>}
    {loginNotice && <p role="status" className="browser-detail">{loginNotice}</p>}
    {confirm && <div className="browser-detail" aria-busy={clearing}><p>Clear cookies, saved sign-ins and site data from the dedicated profile?</p>
      <div className="actions"><button disabled={clearing} onClick={()=>void clearSavedProfile()}>{clearing ? "Clearing saved data…" : "Clear saved sign-ins and site data"}</button>
        <button disabled={clearing} onClick={()=>setConfirm(false)}>Cancel</button></div></div>}
    {(error || nav.error) && <p className="inline-error browser-detail" role="alert">{error || nav.error}</p>}
    {elements && !image && <div className="browser-detail">{elements.length ? <>
      <label className="field">Page element<select value={selected} onChange={e=>setSelected(e.target.value)}><option value="">Choose an element</option>{elements.map(e=><option key={e.id} value={e.id}>{e.role} · {e.name}</option>)}</select></label>
      <div className="actions"><button disabled={!selected} onClick={()=>void snapshot(selected).catch(e=>setError(asText(e)))}>Annotate element</button><button onClick={()=>setElements(null)}>Done</button></div>
    </> : <button onClick={()=>setElements(null)}>No named elements found · Close</button>}</div>}
    {image && <div className="browser-detail browser-review"><CaptureReview image={image} destination={destination} close={()=>setImage(null)}/></div>}
    {destination.projectId && openProjectTerminal && <LocalPreviewRecovery key={destination.worktreeChatId || destination.projectId} projectId={destination.projectId} worktreeChatId={destination.worktreeChatId}
      url={local ? entry!.url : undefined} result={local && previewResult?.url === entry?.url ? previewResult?.result : undefined}
      retry={retryPreview} openTerminal={openProjectTerminal}/>}
    <div className="browser-page" hidden={!!image || !!nav.error || !!error}>
      {!entry ? <p className="browser-empty">Enter a website or local development address.</p> :
        local && api?.setPreview ? <DesktopPreview url={entry.url} revision={reloadKey} onResult={destination.projectId && openProjectTerminal ? reportPreview : undefined}/> :
        !local && api?.website ? <WebsiteViewport key={reloadKey}/> :
        framed ? <WebLocalFrame key={entry.url+reloadKey} url={entry.url}/> :
        <p className="browser-empty">Use Open in browser to visit this page.</p>}
    </div>
  </div>;
}
