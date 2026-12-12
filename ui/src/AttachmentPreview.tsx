import { createContext, useContext, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Image as ImageIcon } from "lucide-react";
import { Dialog } from "./controls";

export const ShowImagePreviews = createContext(true);

export function AttachmentPreview({src, title}: {src:string; title:string}) {
  const showThumbnail = useContext(ShowImagePreviews);
  const [zoomed, setZoomed] = useState(false);
  const [failedSrc, setFailedSrc] = useState("");
  if (failedSrc === src) return <ImageIcon aria-label="Preview unavailable"/>;
  return <>
    <button type="button" className="attachment-preview" aria-label={"Preview " + title}
      onClick={event => {
        event.currentTarget.focus({ preventScroll: true });
        setZoomed(true);
      }}>
      {showThumbnail ? <img src={src} alt="" loading="lazy" decoding="async" onError={() => setFailedSrc(src)}/>
        : <ImageIcon aria-hidden="true"/>}
    </button>
    {zoomed && createPortal(<Dialog title={title} onClose={() => setZoomed(false)}>
      <img className="attachment-full-image" src={src} alt={title}/>
    </Dialog>, document.body)}
  </>;
}

export function DraftImagePreview({file}: {file: File}) {
  const [src, setSrc] = useState("");
  useEffect(() => {
    const reader = new FileReader();
    reader.onload = () => { if (typeof reader.result === "string") setSrc(reader.result); };
    reader.readAsDataURL(file);
    return () => {
      reader.onload = null;
      if (reader.readyState === FileReader.LOADING) reader.abort();
    };
  }, [file]);
  return src ? <AttachmentPreview src={src} title={file.name}/> : <ImageIcon aria-hidden="true"/>;
}
