import { useLayoutEffect, useRef, useState } from "react";
import { ExternalLink, X } from "lucide-react";
import { previewNotebook } from "./extensionPreview";
import { Dialog } from "./controls";
import { previewURL } from "./previewUrls";
import { api, asText, RequestError, routeHash, type Approval, type Extension, type Run, type Watch } from "./types";

const operations = new Set(["list", "get", "create", "update", "append", "delete"]);
const themeVariables = ["--bg", "--surface", "--sidebar", "--text", "--muted", "--accent", "--border", "--focus",
  "--on-accent", "--danger", "--text-ui", "--font-ui", "--font-mono", "--chat-size", "--code-size"];

function themeSnapshot() {
  const root = document.documentElement;
  const styles = getComputedStyle(root);
  return {
    type: "theme", mode: root.dataset.theme,
    variables: Object.fromEntries(themeVariables.map(name => [name, styles.getPropertyValue(name)])),
  };
}

type PageSource = { watch_id:string; run_id:string; created_at:string };

const actionPreview = {
  open_project_diff: "After approval, this button opens the project diff.",
  open_project_files: "After approval, this button opens the project’s files.",
  draft_project_review: "After approval, this button opens a new review draft. You choose when to send it.",
};
export type ExtensionAction = keyof typeof actionPreview;

export function ExtensionPreview({approval}: {approval:Approval}) {
  const [open, setOpen] = useState(false);
  const cfg = approval.value?.config;
  if (approval.status !== "pending" || !(approval.tool === "customize_interface" || approval.tool === "propose_view") || cfg?.layout !== "document" || approval.value?.kind !== "view") return null;
  const name = approval.value.name || approval.title;
  return <>
    <button className="secondary" onClick={() => setOpen(true)}>Try preview</button>
    {open && <Dialog title={"Preview " + name} onClose={() => setOpen(false)}>
      <p className="meta">Try the controls with sample data. Closing this preview discards your edits.</p>
      <ExtensionDocument extension={{id:approval.id, name, kind:"view", enabled:false, config:cfg}}
        previewId={approval.id} runs={[]} watches={[]}/>
    </Dialog>}
  </>;
}

export function ExtensionDocument({ extension, message, runs, watches, previewId, onAction }: {
  extension: Extension; message?: string; runs:Run[]; watches:Watch[]; previewId?:string; onAction?:(action:ExtensionAction)=>Promise<void>;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [key] = useState(() => Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, "0")).join(""));
  const [sources, setSources] = useState<PageSource[]>([]);
  const [link,setLink] = useState<URL | null>(null);
  const dispatcher = useRef(onAction);
  useLayoutEffect(() => { dispatcher.current = onAction; }, [onAction]);
  const declaredActions = JSON.stringify(Array.isArray(extension.config?.actions) ? extension.config.actions : []);
  const hasPages = extension.config?.pages === true;
  const isNotebook = extension.config?.template === "notebook";
  const base = "/extensions/" + encodeURIComponent(extension.id);
  useLayoutEffect(() => {
    const actions = new Set<string>(JSON.parse(declaredActions));
    if (!hasPages && !actions.size) return;
    const controller = new AbortController();
    let port: MessagePort | undefined;
    let renderer: Worker | undefined;
    const observer = new MutationObserver(() => port?.postMessage(themeSnapshot()));

    function connect(event: MessageEvent) {
      if (event.source !== frame.current?.contentWindow || event.origin !== "null" ||
          event.data?.type !== "chaathans.pages.connect" || event.data?.key !== key || event.ports.length !== 1) return;
      port?.close();
      renderer?.terminate();
      renderer = undefined;
      const channel = event.ports[0];
      port = channel;
      const source = event.source;
      const currentFrame = () => !controller.signal.aborted && channel === port && frame.current?.contentWindow === source;
      const frameHasGesture = () => document.activeElement === frame.current && navigator.userActivation.isActive;
      let checkingGesture = false;
      const samplePages = previewId ? previewNotebook() : null;
      let pending = 0;
      const previews = new Set<number>();
      let selectedPage: string | null = null;
      const pageSources = new Map<string, { revision: number; sources: PageSource[] }>();
      setSources([]);
      channel.onmessage = async ({ data }: MessageEvent) => {
        if (!data || !Number.isSafeInteger(data.id)) return;
        const { id, request } = data;
        if (channel !== port || controller.signal.aborted) return;
        if (request?.operation === "hostAction") {
          const action = request.action;
          try {
            if (!actions.has(action) || !Object.hasOwn(actionPreview, action) || Object.keys(request).length !== 2)
              throw new Error("This action was not approved for this view.");
            if (!frameHasGesture()) {
              if (checkingGesture || !navigator.userActivation.isActive)
                throw new Error("Click the control to open its project action.");
              // Chromium can deliver the child message before it updates the focused frame in its parent.
              checkingGesture = true;
              try {
                const deadline = performance.now() + 250;
                do {
                  await new Promise(resolve => window.setTimeout(resolve, 16));
                  if (!currentFrame()) return;
                  if (!navigator.userActivation.isActive || performance.now() > deadline)
                    throw new Error("Click the control to open its project action.");
                } while (!frameHasGesture());
              } finally {
                checkingGesture = false;
              }
            }
            if (previewId) {
              channel.postMessage({id, result:{preview:actionPreview[action as ExtensionAction]}});
              return;
            }
            if (dispatcher.current) await dispatcher.current(action as ExtensionAction);
            else throw new Error("This view has no project action handler.");
            channel.postMessage({id, result:null});
          } catch (error) { channel.postMessage({id, error:asText(error)}); }
          return;
        }
        if (!hasPages) {
          channel.postMessage({id, error:"Page access was not approved for this view."});
          return;
        }
        if (samplePages && request?.operation !== "renderMarkdown") {
          try {
            if (request?.operation === "requestLink") {
              channel.postMessage({id, result:{preview:"After approval, this link lets you open the site in your browser."}});
            } else channel.postMessage({id, result:samplePages(request)});
          } catch (error) { channel.postMessage({id, error:asText(error)}); }
          return;
        }
        if (request?.operation === "requestLink") {
          const target = typeof request.url === "string" && previewURL(request.url);
          if (!target) channel.postMessage({ id, error: "This link needs a full HTTP or HTTPS address." });
          else {
            setLink(target);
            channel.postMessage({ id, result: null });
          }
          return;
        }
        if (request?.operation === "getSelection" || request?.operation === "setSelection") {
          try {
            const storageKey = "chaathans:page-selection:" + extension.id;
            if (request.operation === "setSelection") {
              setLink(null);
              if (request.page_id == null) sessionStorage.removeItem(storageKey);
              else if (typeof request.page_id === "string" && request.page_id.length <= 128) sessionStorage.setItem(storageKey, request.page_id);
              else throw new Error("Invalid page selection.");
              selectedPage = request.page_id ?? null;
              setSources(selectedPage ? pageSources.get(selectedPage)?.sources || [] : []);
            }
            channel.postMessage({ id, result: sessionStorage.getItem(storageKey) });
          } catch (error) { channel.postMessage({ id, error: asText(error) }); }
          return;
        }
        if (request?.operation === "getDraft" || request?.operation === "setDraft") {
          try {
            const storageKey = "chaathans:page-draft:" + extension.id;
            if (request.operation === "setDraft") {
              const draft = request.draft;
              if (draft == null) sessionStorage.removeItem(storageKey);
              else if (typeof draft.title === "string" && typeof draft.markdown === "string" &&
                       typeof draft.page_id === "string" && Number.isSafeInteger(draft.revision) &&
                       draft.title.length <= 400 && draft.markdown.length <= 4_000_000) {
                sessionStorage.setItem(storageKey, JSON.stringify({page_id:draft.page_id, revision:draft.revision,
                  title:draft.title, markdown:draft.markdown}));
              } else throw new Error("Could not retain this page draft.");
            }
            const result = request.operation === "getDraft" ? JSON.parse(sessionStorage.getItem(storageKey) || "null") : null;
            channel.postMessage({ id, result });
          } catch (error) { channel.postMessage({ id, error: asText(error) }); }
          return;
        }
        if (pending >= 20) {
          channel.postMessage({ id, error: "Too many notebook requests. Try again.", status: 429 });
          return;
        }
        if (request?.operation === "renderMarkdown" && typeof request.markdown === "string" && request.markdown.length <= 4_000_000) {
          try {
            if (!renderer) {
              renderer = new Worker(new URL("./notebookMarkdown.ts", import.meta.url), { type: "module" });
              renderer.onmessage = ({ data }) => {
                if (previews.delete(data.id)) { pending--; channel.postMessage(data); }
              };
              renderer.onerror = () => {
                for (const id of previews) channel.postMessage({ id, error: "Could not load the Markdown preview. Your page is saved separately." });
                pending -= previews.size;
                previews.clear();
                renderer?.terminate();
                renderer = undefined;
              };
            }
            renderer.postMessage({ id, markdown: request.markdown });
            previews.add(id);
            pending++;
          } catch (error) {
            channel.postMessage({ id, error: asText(error) });
          }
          return;
        }
        if (!operations.has(request?.operation)) {
          channel.postMessage({ id, error: "Unsupported notebook request.", status: 422 });
          return;
        }
        pending++;
        try {
          const result = await api<{page?:{id:string;revision:number;sources?:PageSource[]}}>(base + "/pages", "POST", request, controller.signal);
          if (isNotebook && !controller.signal.aborted && channel === port) {
            const page = result.page;
            if (page && (page.revision ?? 0) >= (pageSources.get(page.id)?.revision ?? 0)) {
              const sources = page.sources || [];
              pageSources.set(page.id, { revision: page.revision ?? 0, sources });
              if (page.id === selectedPage) setSources(sources);
            } else if (request.operation === "delete") {
              pageSources.delete(request.page_id);
              if (request.page_id === selectedPage) setSources([]);
            }
          }
          channel.postMessage({ id, result });
        } catch (error) {
          if (!controller.signal.aborted) channel.postMessage({ id, error: asText(error), status: error instanceof RequestError ? error.status : 0 });
        } finally {
          pending--;
        }
      };
      channel.postMessage(themeSnapshot());
    }
    window.addEventListener("message", connect);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "style"] });
    return () => {
      window.removeEventListener("message", connect);
      controller.abort();
      observer.disconnect();
      renderer?.terminate();
      port?.close();
    };
  }, [base, extension.id, hasPages, isNotebook, key, previewId, declaredActions]);
  const query = message ? "?message=" + encodeURIComponent(message) : "";
  const source = previewId ? "/api/approvals/" + encodeURIComponent(previewId) + "/interface-preview" : "/api" + base + "/document" + query;
  return <><iframe ref={frame} className="extension-document" title={extension.name} sandbox="allow-scripts"
    referrerPolicy="no-referrer" src={source + (hasPages || declaredActions !== "[]" ? "#bridge=" + key : "")} />
    {link && <div className="notebook-link" aria-label="Notebook link">
      <a href={link.href} target="_blank" rel="noopener noreferrer" title={link.href}>
        <ExternalLink size={14} aria-hidden="true" /> Open {link.host} in browser
      </a>
      <button type="button" aria-label="Dismiss notebook link" onClick={()=>setLink(null)}><X size={14}/></button>
    </div>}
    {!!sources.length && <details className="notebook-sources">
      <summary>Scheduled results ({sources.length})</summary>
      <ul>{sources.map(source=>{
        const run=runs.find(r=>r.id===source.run_id);
        const title=watches.find(w=>w.id===source.watch_id)?.name || run?.title || "Scheduled result";
        return <li key={source.run_id}>{run ? <a href={routeHash({view:"chat", id:run.chat_id, run:run.id})}>{title}</a> : <span>{title}</span>}
          <time dateTime={source.created_at}>{new Date(source.created_at).toLocaleString()}</time></li>;
      })}</ul>
    </details>}
  </>;
}
