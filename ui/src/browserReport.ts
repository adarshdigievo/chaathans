import { agentActions, toolCallKey } from "./agentObservations";
import { evidenceURL, localHost, sourceURLs } from "./previewUrls";
import type { Run, RunEvent } from "./types";

type Frame = {source:string; line:number; column:number; mapped:boolean; function?:string};
export type PageReport = { url: string; source: string; traces?:Frame[][] };
export type Screenshot = { path?: string; id?: string; title: string };
export type BrowserReport = { pages: PageReport[]; images: Screenshot[] };
export const assetPath = (text: string, {decode = false} = {}) => {
  // Only raw URL delimiters are special. Encoded ones belong to the filename.
  if (/[?#]/.test(text)) return;
  if (decode) {
    try { text = decodeURIComponent(text); } catch { return; }
  }
  const name = (decode ? text : text.trim()).replace(/^\.\//, "");
  if (name.length > 800 || !/\.(png|jpe?g|webp)$/i.test(name) || /[:\\\0]/.test(name) ||
      name.split("/").some(part => !part || part.startsWith("."))) return;
  return name;
};
export function displayText(text: string) {
  return text.replace(/https?:\/\/[^\s<>"'`]+/g, value => evidenceURL(value)?.href || "[private URL]");
}

function isWorkspaceBrowserInput(input: unknown): boolean {
  if (typeof input === "string") {
    if (!input.includes('"workspace_browser"')) return false;
    try { input = JSON.parse(input); } catch { return false; }
  }
  return !!input && typeof input === "object" && "server" in input && "tool" in input
    && input.server === "chaathans-workspace" && input.tool === "workspace_browser";
}

export function browserReport(run?: Pick<Run, "evidence" | "summary">, events: RunEvent[] = [], links: string[] = []): BrowserReport {
  const pages = new Map<string, PageReport>();
  const images = new Map<string, Screenshot>();
  function addPage(raw: string, source: string, traces?:unknown) {
    const url = evidenceURL(raw);
    if (url && !pages.has(url.href) && pages.size < 12) pages.set(url.href,{url:url.href, source:displayText(source)});
    if (url && localHost(url.hostname) && Array.isArray(traces)) {
      const page = pages.get(url.href);
      if (page) page.traces = traces.flatMap(t=>Array.isArray(t?.frames) ? [t.frames.filter((f:Frame)=>
        f && typeof f.source === "string" && Number.isInteger(f.line) && Number.isInteger(f.column) && typeof f.mapped === "boolean"
      )] : []).filter(frames=>frames.length);
    }
  }
  function observe(text: string, source: string) {
    for (const raw of sourceURLs(text)) addPage(raw, source);
    for (const match of text.matchAll(/!\[([^\]\n]*)\]\((?:<([^>\n]+)>|([^\s)]+))\)/g)) {
      const path = assetPath(match[2] || match[3]);
      if (path && !images.has(path) && images.size < 12) images.set(path,{path,title:match[1] || path});
    }
  }
  // Older hosts stored the browser's acknowledgement only as an ACP tool result.
  const browserCalls = new Set<string>();
  for (const event of events) {
    if (event.type === "evidence" && event.kind === "page" && typeof event.url === "string") {
      addPage(event.url, "Opened in Chaathans", event.error_traces);
    }
    if (event.type === "tool" && event.id && isWorkspaceBrowserInput(event.input)) {
      browserCalls.add(toolCallKey(event));
    }
  }
  if (browserCalls.size) {
    const updates = events.filter(e => e.type === "tool" && browserCalls.has(toolCallKey(e)));
    for (const action of agentActions(updates)) {
      if (action.terminal || !action.result || action.status === "failed") continue;
      try {
        const reply = JSON.parse(action.result);
        if (reply?.ok === true && typeof reply.url === "string") addPage(reply.url, "Opened in Chaathans");
      } catch { /* Partial ACP updates need not contain a complete result. */ }
    }
  }
  for (const e of run?.evidence || []) {
    if (["source", "page", "link", "url"].includes(e.kind)) observe(e.content, e.title);
    if (!["screenshot", "image"].includes(e.kind)) continue;
    const id = e.image_id && /^[a-f0-9]{64}$/.test(e.image_id) ? e.image_id : undefined;
    const path = e.path && assetPath(e.path);
    if (id || path) images.set(id || path!, {id,path: path || undefined,title:e.title});
    if (!path && !id) {
      const file = assetPath(e.content);
      if (file) images.set(file,{path:file,title:e.title});
    }
  }
  if (run?.summary) observe(run.summary, "Run summary");
  for (const url of links) observe(url,"Reported link");
  return { pages:[...pages.values()], images:[...images.values()].slice(0,12) };
}
