import { useEffect, useRef } from "react";
import { visibleBounds } from "./DesktopPreview";

/** The Electron child view paints directly over this DOM rectangle. */
export function WebsiteViewport() {
  const surface=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const api=window.chaathansDesktop!;
    let frame=0;
    const bounds=()=>{ frame=0; void api.website!({action:"bounds", bounds:surface.current && visibleBounds(surface.current)}).catch(()=>{}); };
    const update=()=>{if(!frame) frame=requestAnimationFrame(bounds);};
    const resize=new ResizeObserver(update);
    if(surface.current) resize.observe(surface.current);
    resize.observe(document.documentElement);
    const changes=new MutationObserver(update);
    changes.observe(document.body,{subtree:true,attributes:true,childList:true,attributeFilter:["open","class","style","hidden","aria-modal","data-resizing"]});
    window.addEventListener("scroll",update,true); window.addEventListener("resize",update);
    document.addEventListener("toggle",update,true); document.addEventListener("visibilitychange",update);
    bounds();
    return ()=>{cancelAnimationFrame(frame);resize.disconnect();changes.disconnect();
      window.removeEventListener("scroll",update,true);window.removeEventListener("resize",update);
      document.removeEventListener("toggle",update,true);document.removeEventListener("visibilitychange",update);
      void api.website!({action:"bounds",bounds:null}).catch(()=>{});};
  },[]);
  return <div ref={surface} className="website-viewport" aria-label="Isolated website"/>;
}
