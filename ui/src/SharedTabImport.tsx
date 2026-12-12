import { useState } from "react";
import { Upload } from "lucide-react";
import { asText, type CaptureImage } from "./types";

export async function readSharedTab(file: File): Promise<CaptureImage> {
  if (file.size > 4 * 1024 * 1024) throw new Error("Choose a shared tab file smaller than 4 MiB.");
  let data;
  try { data = JSON.parse(await file.text()); }
  catch { throw new Error("Choose a .chaathans-tab.json file saved by Share tab to Chaathans."); }
  if (data?.format !== "chaathans.tab.v1" || typeof data.image !== "string" ||
    !/^data:image\/jpeg;base64,[A-Za-z0-9+/]+=*$/.test(data.image) ||
    typeof data.url !== "string" || data.url.length > 4096) throw new Error("Choose a file saved by Share tab to Chaathans.");
  let url: URL;
  try { url = new URL(data.url); }
  catch { throw new Error("The capture contains an invalid tab address."); }
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) throw new Error("The capture contains an unsupported tab address.");
  let bitmap: ImageBitmap;
  try {
    const bytes = Uint8Array.from(atob(data.image.slice(data.image.indexOf(",") + 1)), char => char.charCodeAt(0));
    if (bytes[0] !== 255 || bytes[1] !== 216) throw new Error();
    bitmap = await createImageBitmap(new Blob([bytes], {type:"image/jpeg"}));
  } catch { throw new Error("The shared tab image could not be read."); }
  const valid = bitmap.width > 0 && bitmap.height > 0 && bitmap.width * bitmap.height <= 24000000;
  bitmap.close();
  if (!valid) throw new Error("The shared tab image is too large.");
  return {src:data.image, title:String(data.title || "Shared tab").slice(0,240), source:url.origin+url.pathname,
    capturedAt:typeof data.capturedAt === "string" ? data.capturedAt.slice(0,40) : undefined,
    accessibleText:typeof data.selection === "string" ? data.selection.slice(0,8000) : undefined};
}

export function SharedTabImport({onCapture}: {onCapture:(capture:CaptureImage)=>void}) {
  const [error,setError] = useState("");
  return <div>
    <label className="secondary"><Upload size={14}/> Import shared tab
      <input type="file" accept=".json" aria-label="Import shared tab" onChange={e => {
        const file=e.target.files?.[0]; e.target.value=""; setError("");
        if (file) void readSharedTab(file).then(onCapture).catch(cause=>setError(asText(cause)));
      }}/>
    </label>
    {error && <p role="alert">{error}</p>}
  </div>;
}
