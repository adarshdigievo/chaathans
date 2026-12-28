import { useEffect, useState } from "react";
import type { ChatFile, DesktopDraftFile } from "./types";
import { draftStorage } from "./draftStorage";
import { composeReviewed, editableProse, replaceFileMarker, reviewedBlocks } from "./reviewedAttachments";

export interface DraftFile { key: string; file: File }
export interface AgentSelection { model?: string; effort?: string; native_options?: Record<string,string> }
const memory = new Map<string, DraftFile[]>();
let opening: Promise<IDBDatabase> | undefined;
function database() {
  return opening ??= new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open("chaathans-chat-drafts", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("files");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  }).catch(error => {
    opening = undefined;
    throw error;
  });
}
async function write(scope: string, files: DraftFile[]) {
  memory.set(scope, files);
  // A page reload can abort an IndexedDB transaction. Retain the user's removals
  // synchronously so the older database record cannot restore deleted chips.
  const desktop = window.chaathansDesktop;
  const manifest = "chaathans.draft-file-keys." + scope;
  let stale: string | null = null;
  if (!desktop?.writeDraftFiles) {
    try {
      draftStorage.setItem(manifest, JSON.stringify(files.map(f => f.key)));
    } catch {
      // Quota can block the new list while IndexedDB still accepts the files.
      // Keep the old deletion guard until the replacement actually commits.
      stale = draftStorage.getItem(manifest);
    }
  }
  // WebKit can reject File objects in IndexedDB while accepting their bytes.
  const entries = await Promise.all(files.map(async ({key,file})=>({
    key, name:file.name, type:file.type, lastModified:file.lastModified, bytes:new Uint8Array(await file.arrayBuffer()),
  })));
  if (memory.get(scope) !== files) return;
  if (desktop?.writeDraftFiles) {
    await desktop.writeDraftFiles(scope, entries);
    return;
  }
  const db = await database();
  if (memory.get(scope) !== files) return;
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction("files", "readwrite");
    const store = tx.objectStore("files");
    if (entries.length) store.put(entries, scope); else store.delete(scope);
    tx.oncomplete = () => resolve();
    tx.onabort = tx.onerror = () => reject(tx.error);
  });
  if (stale !== null && memory.get(scope) === files && draftStorage.getItem(manifest) === stale) {
    // Without a manifest the reader restores the entire committed record.
    draftStorage.removeItem(manifest);
  }
}
function restoreDraft(entry: DesktopDraftFile | DraftFile): DraftFile {
  if (!entry || typeof entry.key !== "string" || !entry.key) throw Error("Invalid draft attachment");
  if ("file" in entry) {
    // Earlier web clients stored File directly.
    if (!(entry.file instanceof File)) throw Error("Invalid draft file");
    return entry;
  }
  const {key, name, type, lastModified, bytes} = entry;
  if (typeof name !== "string" || typeof type !== "string" || !Number.isFinite(lastModified)
    || !(bytes instanceof Uint8Array)) throw Error("Invalid draft file data");
  return {key, file:new File([bytes],name,{type,lastModified})};
}
async function read(scope: string) {
  const cached = memory.get(scope);
  if (cached) return cached;
  if (window.chaathansDesktop?.readDraftFiles) {
    const entries = await window.chaathansDesktop.readDraftFiles(scope);
    return memory.get(scope) ?? entries.map(restoreDraft);
  }
  // An explicit removal supersedes any older database record, even when the
  // browser blocks IndexedDB. A missing list can still mean a legacy draft.
  const manifestKey = "chaathans.draft-file-keys." + scope;
  if (draftStorage.getItem(manifestKey) === "[]") return [];
  const db = await database();
  const entries = await new Promise<(DesktopDraftFile | DraftFile)[]>((resolve, reject) => {
    const request = db.transaction("files").objectStore("files").get(scope);
    request.onsuccess = () => resolve(request.result ?? []);
    request.onerror = () => reject(request.error);
  });
  const active = memory.get(scope);
  if (active) return active;
  // Convert outside the event callback so corrupt records reject the read.
  const manifest = draftStorage.getItem(manifestKey);
  if (manifest === null) return entries.map(restoreDraft); // Older clients had no manifest.
  const keys: unknown = JSON.parse(manifest);
  if (!Array.isArray(keys) || keys.some(key => typeof key !== "string" || !key) || new Set(keys).size !== keys.length) {
    throw Error("Invalid draft attachment list");
  }
  // A reload can interrupt the write after the manifest was saved. Never
  // silently send a partial draft or resurrect files removed in the meantime.
  return keys.map(key => {
    const item = entries.find(file => file?.key === key);
    if (!item) throw Error("Draft attachment missing");
    return restoreDraft(item);
  });
}
export async function copyDraftFiles(scope: string, files: DraftFile[]) {
  try { await write(scope, files); } catch { /* The active client retains its draft in memory. */ }
}
export async function appendCapturedFile(scope: string, file: File) {
  const files = await read(scope).catch(() => {
    throw Error("Could not load all draft attachments. Open the draft to retry or discard them before adding this capture.");
  });
  const error = checkFiles([...files.map(item => item.file), file]);
  if (error) throw Error(error);
  const key=crypto.randomUUID();
  await copyDraftFiles(scope, [...files, {key, file}]);
  return key;
}
export function useDraftFiles(scope: string) {
  const [files, setFiles] = useState<DraftFile[]>(() => memory.get(scope) ?? []);
  const [ready,setReady]=useState(false);
  const [restoreFailed,setRestoreFailed]=useState(false);
  const [attempt,setAttempt]=useState(0);
  const [storageError,setStorageError]=useState("");
  useEffect(() => {
    let live=true;
    setReady(false);
    setRestoreFailed(false);
    read(scope).then(list => {
      if (live) setFiles(list);
    }).catch(() => {
      if (live) setRestoreFailed(true);
    }).finally(() => { if (live) setReady(true); });
    return ()=>{live=false;};
  },[scope,attempt]);
  function retryRestore() {
    // Hide the old retry action in the click's commit, before starting the next read.
    setReady(false);
    setRestoreFailed(false);
    setAttempt(value => value + 1);
  }
  async function replace(next: DraftFile[]) {
    setFiles(next);
    try { await write(scope,next); }
    catch { setStorageError("These files will stay in this tab until you send them. Your browser could not save them for later."); }
  }
  function discardAttachments() {
    void replace([]);
    setRestoreFailed(false);
  }
  return {files, ready: ready && !restoreFailed, replace, storageError, restoreFailed, retryRestore, discardAttachments};
}
export function fileSize(size:number) {
  return size<1024 ? size+" B" : size<1024*1024 ? Math.ceil(size/1024)+" KB" : (size/1024/1024).toFixed(1)+" MB";
}
export function checkFiles(files: File[]) {
  if(files.length>8) return "Attach up to 8 files to a message.";
  let binarySize=0, textSize=0, images=0;
  for(const file of files){
    const image=/\.(png|jpe?g|webp)$/i.test(file.name) || ["image/png","image/jpeg","image/webp"].includes(file.type);
    const pdf=/\.pdf$/i.test(file.name) || file.type==="application/pdf";
    if(image||pdf){
      if(file.size>3*1024*1024)return file.name+" exceeds the 3 MB limit.";
      if(image) images++;
      binarySize+=file.size;
    }else{
      if(file.size>3*1024*1024)return file.name+" exceeds the 3 MB text file limit.";
      textSize+=file.size;
    }
  }
  if(images>4)return "Attach up to 4 images to a message.";
  if(binarySize>6*1024*1024)return "Images and PDFs together must be at most 6 MB.";
  if(textSize>6*1024*1024)return "Text files together must be at most 6 MB.";
  return "";
}
export async function sendWithFiles(chatId:string, drafts: DraftFile[], content:string, send:(ids:string[],content:string)=>Promise<unknown>) {
  const files: ChatFile[]=[];
  const blocks=reviewedBlocks(content);
  const captures=new Map<string,string>();
  const uploadedImages=new Set<string>();
  const endpoint="/api/chats/"+encodeURIComponent(chatId)+"/files";
  try{
    for(const {key,file} of drafts){
      // Reviewed images use the same chat-owned attachment references as captures in existing chats.
      if(blocks.some(block=>block.fileKey===key)){
        const response=await fetch("/api/chats/"+encodeURIComponent(chatId)+"/attachments",{method:"POST",headers:{"Content-Type":file.type},body:await file.arrayBuffer()});
        const image=await response.json();
        if(!response.ok) throw Error(image.detail || "The reviewed capture could not be attached.");
        captures.set(key,image.marker);
        if (image.created) uploadedImages.add(image.digest);
        continue;
      }
      const response=await fetch(endpoint+"?name="+encodeURIComponent(file.name),{method:"POST",headers:{"Content-Type":"application/octet-stream"},body:file});
      if(!response.ok){
        const body=await response.json().catch(()=>({}));
        throw new Error(file.name+" — "+(typeof body.detail==="string"?body.detail:"Upload failed ("+response.status+")."));
      }
      files.push(await response.json() as ChatFile);
    }
    const message=blocks.some(block=>block.fileKey) ? composeReviewed(editableProse(content),blocks.map(block=>{
      if(!block.fileKey) return block.raw;
      const marker=captures.get(block.fileKey);
      if(!marker) throw Error("This draft could not reload a capture. Remove it and attach the image again.");
      return replaceFileMarker(block.raw,marker);
    })) : content;
    await send(files.map(file=>file.id),message);
  } catch(error){
    // The host refuses deletion after a message has claimed its attachment.
    await Promise.allSettled(files.map(file=>fetch(endpoint+"/"+encodeURIComponent(file.id),{method:"DELETE"})));
    await Promise.allSettled([...uploadedImages].map(digest=>fetch("/api/chats/"+encodeURIComponent(chatId)+"/attachments/"+digest,{method:"DELETE"})));
    throw error;
  }
}
