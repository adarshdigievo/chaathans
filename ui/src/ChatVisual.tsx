import { ChevronDown, ChevronRight, RotateCcw } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import { IconButton } from "./controls";
import "./chat-visual.css";

function VisualFrame({messageId, title}: {messageId: string; title: string}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState<number>();
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const firstLoad = useRef(true);

  function sendTheme() {
    const root = document.documentElement;
    const theme = root.dataset.theme === "dark" ? "dark" : "light";
    const colors = Object.fromEntries(["--text","--surface","--border","--accent","--muted"]
      .map(key => [key, root.style.getPropertyValue(key)]));
    frame.current?.contentWindow?.postMessage({type:"chaathans.visual.theme", theme, colors}, "*");
  }

  function onLoad() {
    if (!firstLoad.current) {
      setFailed(true);
      return;
    }
    firstLoad.current = false;
    setLoaded(true);
    sendTheme();
  }

  useLayoutEffect(() => {
    // Only this opaque frame can request its palette or report size and failure.
    function receive(event: MessageEvent) {
      if (!frame.current || event.source !== frame.current.contentWindow || event.origin !== "null" ||
          event.data?.type !== "chaathans.visual") return;
      if (event.data.ready) return sendTheme();
      const value = event.data.height;
      if (value === null) setFailed(true);
      else if (Number.isFinite(value) && value > 0) setHeight(Math.max(48, Math.min(value, 640)));
    }
    window.addEventListener("message", receive);
    const root = document.documentElement;
    const observer = new MutationObserver(sendTheme);
    observer.observe(root, {attributes:true, attributeFilter:["data-theme","style"]});
    return () => {
      observer.disconnect();
      window.removeEventListener("message", receive);
    };
  }, []);
  useLayoutEffect(() => {
    // A missing or disabled document can still fire the iframe load event.
    if (!loaded || height || failed) return;
    const timer = window.setTimeout(() => setFailed(true), 3000);
    return () => window.clearTimeout(timer);
  }, [loaded, height, failed]);

  return failed ? <p role="status">This visual couldn’t load. The written answer is still available.</p> :
    <iframe ref={frame} title={title} src={"/api/messages/" + encodeURIComponent(messageId) + "/visual"}
      sandbox="allow-scripts" referrerPolicy="no-referrer" loading="lazy" onLoad={onLoad}
      style={{height:height ?? 180}}/>;
}

export function ChatVisual({messageId, title}: {messageId: string; title: string}) {
  const [open, setOpen] = useState(true);
  const [revision, reset] = useState(0);
  const Chevron = open ? ChevronDown : ChevronRight;
  return <section className="chat-visual" aria-label={"Visual · " + title}>
    <div className="chat-visual-heading">
      <button type="button" aria-expanded={open} onClick={() => setOpen(value => !value)}>
        <Chevron aria-hidden="true"/>{title}
      </button>
      {open && <IconButton icon={RotateCcw} label="Reset visual" onClick={() => reset(n => n + 1)}/>}
    </div>
    {open && <VisualFrame key={revision} messageId={messageId} title={title}/>}
  </section>;
}
