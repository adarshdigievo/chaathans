import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ListChecks, MoreHorizontal, Plus } from "lucide-react";
import { Dialog, Field } from "./controls";
import { api, asText, type Project } from "./types";
import "./project-cues.css";

type Cue = { id:string; name:string; instruction:string; sources:string[] };

export function ProjectCues({project, onDraft, refresh}: {
  project:Project; onDraft?:(text:string)=>void; refresh:()=>void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [open,setOpen] = useState(false);
  const [cues,setCues] = useState<Cue[] | null>(null);
  const [retry,setRetry] = useState(0);
  const [loadError,setLoadError] = useState("");
  const [dialog,setDialog] = useState<"edit" | "schedule" | "draft" | null>(null);
  const [cue,setCue] = useState<Cue | null>(null);
  const [name,setName] = useState("");
  const [instruction,setInstruction] = useState("");
  const [sources,setSources] = useState("");
  const [cron,setCron] = useState("0 9 * * 1-5");
  const [zone,setZone] = useState(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
  const [min,setMin] = useState(1);
  const [more,setMore] = useState<string | null>(null);
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  const [notice,setNotice] = useState("");
  const base = "/projects/" + project.id + "/cues";

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setCues(null);
    setLoadError("");
    api<Cue[]>(base,"GET",undefined,controller.signal).then(rows => {
      if (!controller.signal.aborted) setCues(rows);
    }).catch(cause => { if (!controller.signal.aborted) setLoadError(asText(cause)); });
    return () => controller.abort();
  },[base,open,retry]);

  useLayoutEffect(() => {
    const popup = panel.current, button = trigger.current;
    if (!open || !popup || !button) return;
    const place = () => {
      const bounds = button.getBoundingClientRect();
      const width = popup.offsetWidth, height = popup.offsetHeight;
      popup.style.left = Math.max(8,Math.min(innerWidth-width-8,bounds.right-width))+"px";
      popup.style.top = Math.max(8,Math.min(innerHeight-height-8,bounds.bottom+5))+"px";
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(popup);
    window.addEventListener("resize",place);
    window.addEventListener("scroll",place,true);
    return () => { observer.disconnect(); window.removeEventListener("resize",place); window.removeEventListener("scroll",place,true); };
  },[open]);

  async function act(action:()=>Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { await action(); } catch (cause) { setError(asText(cause)); } finally { setBusy(false); }
  }
  function edit(item:Cue | null) {
    setCue(item); setName(item?.name || ""); setInstruction(item?.instruction || "");
    setSources(item?.sources.join("\n") || ""); setError(""); setDialog("edit");
  }
  function close() { if (!busy) { setDialog(null); setError(""); } }
  const errorText = error && <p className="inline-error" role="alert">{error}</p>;

  return <>
    <button className="secondary" type="button" ref={trigger} popoverTarget={id}
      aria-label="Project cues" aria-haspopup="dialog" title="Project cues"><ListChecks aria-hidden="true"/> Cues</button>
    <div ref={panel} id={id} popover="auto" role="dialog" aria-labelledby={id+"-title"} className="project-cues-panel"
      onToggle={e=>{
        const visible=e.newState==="open"; setOpen(visible);
        if (!visible) { setMore(null); setNotice(""); setError(""); }
      }}>
      <header><h2 id={id+"-title"}>Project cues</h2><button type="button" className="secondary" disabled={busy || !cues}
        onClick={()=>edit(null)}><Plus aria-hidden="true"/> New cue</button></header>
      {loadError ? <p className="inline-error" role="alert">{loadError} <button onClick={()=>setRetry(retry+1)}>Retry</button></p>
        : !cues ? <p role="status">Loading cues…</p>
        : cues.length===0 ? <p>Save a prompt to use again in this project.</p>
        : <ul>{cues.map(item => <li key={item.id}>
          <div className="cue-row"><button type="button" className="cue-draft" disabled={busy}
            aria-label={"Open draft: "+item.name} title={"Open draft: "+item.name}
            onClick={()=>void act(async()=>{
              const draft=await api<{text:string}>(base+"/"+item.id+"/draft");
              if (onDraft) { panel.current?.hidePopover(); onDraft(draft.text); }
              else { setInstruction(draft.text); setDialog("draft"); }
            })}><strong>{item.name}</strong><span>{item.instruction}</span></button>
            <button type="button" className="icon" aria-label={"More actions for "+item.name}
              aria-controls={more===item.id ? id+"-"+item.id : undefined} aria-expanded={more===item.id}
              onClick={()=>setMore(more===item.id ? null : item.id)}><MoreHorizontal aria-hidden="true"/></button></div>
          {more===item.id && <div className="cue-actions" id={id+"-"+item.id}>
            {!!item.sources.length && <p>Sources: {item.sources.join(", ")}</p>}
            <button type="button" className="secondary" disabled={busy} onClick={()=>edit(item)}>Edit</button>
            <button type="button" className="secondary" disabled={busy} onClick={()=>{
              setCue(item); setMin(1); setError(""); setDialog("schedule");
            }}>Schedule</button></div>}
        </li>)}</ul>}
      {!dialog && errorText}
      {notice && <p role="status">{notice}</p>}
      {dialog === "draft" && (
        <Dialog title="Cue draft" onClose={close} closeDisabled={busy}>
          <textarea readOnly aria-label="Draft" value={instruction} />
        </Dialog>
      )}
      {dialog === "edit" && (
        <Dialog title={cue ? "Edit cue" : "New cue"} onClose={close} closeDisabled={busy}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void act(async () => {
                const saved=await api<Cue>(
                  base + (cue ? "/" + cue.id : ""),
                  cue ? "PUT" : "POST",
                  {
                    name,
                    instruction,
                    sources: sources
                      .split("\n")
                      .map((v) => v.trim())
                      .filter(Boolean),
                  },
                );
                setCues(items => cue ? (items || []).map(item => item.id === saved.id ? saved : item) : [...(items || []),saved]);
                setDialog(null);
              });
            }}
          >
            <Field label="Cue name">
              <input
                data-dialog-focus
                required
                maxLength={240}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Field label="Instruction">
              <textarea
                required
                rows={3}
                maxLength={8000}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
              />
            </Field>
            <Field label="Project sources (one relative path per line, optional)">
              <textarea
                rows={3}
                placeholder="research/findings.md"
                value={sources}
                onChange={(e) => setSources(e.target.value)}
              />
            </Field>
            {errorText}
            <div className="dialog-actions">
              {cue && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      await api(base + "/" + cue.id, "DELETE");
                      setCues((items) => (items || []).filter((c) => c.id !== cue.id));
                      setMore(null);
                      setDialog(null);
                    })
                  }
                >
                  Delete cue
                </button>
              )}
              <button type="button" onClick={close}>
                Cancel
              </button>
              <button className="primary" disabled={busy}>
                Save cue
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {dialog === "schedule" && cue && (
        <Dialog title={"Schedule " + cue.name} onClose={close} closeDisabled={busy}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void act(async () => {
                await api(base + "/" + cue.id + "/schedules", "POST", {
                  cron,
                  timezone: zone,
                  minimum_changed: min,
                });
                setDialog(null);
                setNotice("Scheduled in project Watches.");
                refresh();
              });
            }}
          >
            <p className="meta">
              The watch uses this version of the cue.
              {cue.sources.length
                ? " It compares each source with its last reported observation."
                : ""}
            </p>
            <Field label="Cron schedule">
              <input
                required
                data-dialog-focus
                value={cron}
                onChange={(e) => setCron(e.target.value)}
              />
            </Field>
            <Field label="Timezone">
              <input
                required
                value={zone}
                onChange={(e) => setZone(e.target.value)}
              />
            </Field>
            {cue.sources.length > 0 && (
              <Field label="Changed sources needed for a report">
                <input
                  required
                  type="number"
                  min={1}
                  max={cue.sources.length}
                  value={min}
                  onChange={(e) => setMin(Number(e.target.value))}
                />
              </Field>
            )}
            {errorText}
            <div className="dialog-actions">
              <button type="button" onClick={close}>
                Cancel
              </button>
              <button className="primary" disabled={busy}>
                Schedule watch
              </button>
            </div>
          </form>
        </Dialog>
      )}
    </div>
  </>;
}
