import { createContext, useContext, useId, useState } from "react";
import { BookOpen } from "lucide-react";
import { DisclosureSummary } from "./controls";
import { EvidenceDraftContext } from "./EvidenceDraft";
import { api, asText, routeHash, type Approval, type LearnedMemoryReceipt, type Memory, type MemorySummary, type Message, type ProposedMemory, type Run, type RunMemoryEntry, type State } from "./types";
import { useMemoryResource } from "./useMemoryResource";

export const CurrentMemories = createContext<Pick<State,"chats"|"memories">>({chats:[],memories:[]});

export function FeedbackReceipts({message, memories, changed}: {
  message: Message; memories: MemorySummary[]; changed: () => void;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const items: LearnedMemoryReceipt[] = message.learned_memories ??
    (message.memory_id && message.memory_undo ? [{...message, memory_id:message.memory_id}] : []);
  const active = items.filter(receipt => !receipt.undone && memories.some(memory =>
    memory.id === receipt.memory_id && memory.active !== false &&
    (receipt.memory_saved_revision ?? 1) === (memory.revision ?? 1)));
  async function undo(receipt: LearnedMemoryReceipt) {
    setPending(true); setError("");
    try {
      if (message.learned_memories || receipt.memory_previous_revision) {
        await api("/messages/" + encodeURIComponent(message.id) + "/undo-memory?memory_id=" +
          encodeURIComponent(receipt.memory_id), "POST");
      } else {
        await api("/memories/" + encodeURIComponent(receipt.memory_id), "PATCH", {
          active:false, expected_revision:receipt.memory_saved_revision ?? 1,
        });
      }
      changed();
    } catch (cause) { setError(asText(cause)); }
    finally { setPending(false); }
  }
  return <>
    {active.map(receipt => <div className="learned-rule-receipt" key={receipt.memory_id + ":" + receipt.memory_saved_revision}>
      {receipt.memory_saved_scope && <small>{receipt.memory_previous_revision ? "Updated a" : "Saved as a"} {receipt.memory_saved_scope} preference
        {items.length > 1 && receipt.source_excerpt && <> · {receipt.source_excerpt}</>}
      </small>}
      <button type="button" className="secondary" disabled={pending} onClick={() => void undo(receipt)}>
        {receipt.memory_previous_revision ? "Undo rule change" : "Undo saved rule"}
      </button>
    </div>)}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </>;
}

const scopeName = {global:"All projects and chats", project:"This project", chat:"This chat"};
export const memoryWorkflows: Record<string,string> = {proactive:"Proactive work",experiment:"Experiments",pull_request:"Pull requests",
  scheduled:"Scheduled work",independent_review:"Independent reviews",interactive:"User-directed chats"};
const kindName: Record<string,string> = {rule:"Rule",preference:"Preference",note:"Note"};

export function MemoryConditions({memory}: {memory: Pick<Memory,"condition"|"workflows"|"keywords"|"skills"|"prepare_pr_fixes">}) {
  return <>
    {memory.condition && <p className="memory-condition"><strong>Applies when</strong> {memory.condition}</p>}
    {!!memory.workflows?.length && <p className="meta">Workflow · {memory.workflows.map(key =>
      memoryWorkflows[key === "review" ? "independent_review" : key] || key).join(" + ")}</p>}
    {!!memory.keywords?.length && <p className="meta">Matches any · {memory.keywords.join(", ")}</p>}
    {!!memory.skills?.length && <p className="meta">Requested skills · {memory.skills.join(", ")}</p>}
    {memory.prepare_pr_fixes && <p className="memory-condition">Prepare local pull request fixes for review.</p>}
  </>;
}

function ProposedRule({memory}: {memory: ProposedMemory}) {
  return <>
    {(memory.scope || memory.kind) && <p className="memory-origin">{[memory.scope && scopeName[memory.scope],
      memory.kind && (kindName[memory.kind] || memory.kind)].filter(Boolean).join(" · ")}</p>}
    <p className="run-memory-text">{memory.content}</p>
    <MemoryConditions memory={memory}/>
  </>;
}

export function memoryPreview(approval: Approval) {
  if (approval.tool !== "propose_rule") return null;
  const value = approval.value;
  if (!value?.content) return <p className="meta">No memory preview is available.</p>;
  return <div className="memory-proposal">
    {value.operation === "revise" && value.before && <section>
      <h4>Previous memory</h4><ProposedRule memory={value.before}/>
    </section>}
    <section><h4>{value.operation === "forget" ? "Memory to forget" : value.operation === "revise" ? "Revised memory" : "Memory to save"}</h4>
      <ProposedRule memory={value}/></section>
  </div>;
}

function MemoryItem({entry, current, chatId, sourceLink, close}: {
  entry: RunMemoryEntry; current?: MemorySummary; chatId: string; sourceLink?: string; close?:()=>void;
}) {
  const compose = useContext(EvidenceDraftContext);
  const label = useId();
  const [editingRevision, edit] = useState<number | null>(null);
  const [request, setRequest] = useState("");
  const revision = current?.revision ?? 1;
  const available = !!current && current.active !== false && !entry.deleted;
  const updated = available && entry.revision !== revision;
  const [viewCurrent, setViewCurrent] = useState(false);
  const latest = useMemoryResource<Memory>(updated && viewCurrent ? "/memories/"+encodeURIComponent(entry.id) : undefined,revision);
  const end = () => { edit(null); setRequest(""); };
  if (entry.deleted || !current) return <li>
    <p className="memory-origin">{scopeName[entry.scope]} · Version {entry.revision}</p>
    <p className="meta">{entry.deleted ? "This memory was deleted." : "This memory is no longer available here."}</p>
  </li>;
  return <li>
    <p className="memory-origin">{scopeName[entry.scope]} · Version {entry.revision}{entry.kind && " · "+(kindName[entry.kind] || entry.kind)}</p>
    <p className="run-memory-text">{entry.content}</p>
    <MemoryConditions memory={entry}/>
    {(entry.source || sourceLink) && <p className="meta">{entry.source}{entry.source && sourceLink && " · "}
      {sourceLink && <a href={sourceLink} onClick={close}>{entry.source_message_id ? "Source message" : "Source chat"}</a>}</p>}
    {!available && <p className="meta">Forgotten since this run.</p>}
    {updated && <details onToggle={e=>setViewCurrent(e.currentTarget.open)}><DisclosureSummary>Current version {revision}</DisclosureSummary>
      {latest.error ? <div><p role="alert">{latest.error}</p><button type="button" onClick={latest.retry}>Retry current version</button></div>
        : latest.data ? <><p className="run-memory-text">{latest.data.content}</p><MemoryConditions memory={latest.data}/></>
        : <p role="status">Loading current version…</p>}</details>}
    {available && compose && (!updated || latest.data || editingRevision !== null) && (editingRevision === null
      ? <button type="button" className="text-button" onClick={() => edit(revision)}>Request a change</button>
      : <form className="run-memory-edit" onSubmit={event => {
        event.preventDefault();
        if (!request.trim() || editingRevision !== revision) return;
        const text = "Please change saved memory "+entry.id+" (revision "+editingRevision+").\n"+request.trim();
        close?.();
        compose(chatId, text);
        end();
      }}>
        <label htmlFor={label}>How should this memory change?</label>
        <textarea id={label} rows={2} autoFocus value={request} onChange={event => setRequest(event.target.value)}
          placeholder="Describe a correction or ask to forget it."/>
        {editingRevision !== revision && <p role="alert">This memory changed while you were editing. Check its current version and start again.</p>}
        <div className="actions"><button type="submit" className="secondary" disabled={!request.trim() || editingRevision !== revision}>Add to chat draft</button>
          <button type="button" onClick={end}>Cancel</button></div>
      </form>)}
  </li>;
}

export function RunMemory({run, close}: {run: Run; close?:()=>void}) {
  const {memories,chats} = useContext(CurrentMemories);
  const count = run.memory_count, inline = run.memory_snapshot;
  const {data:entries,error,retry} = useMemoryResource<RunMemoryEntry[]>(
    !inline && count ? "/runs/"+encodeURIComponent(run.id)+"/memories" : undefined,count);
  if (!inline && count === undefined) return <p className="empty-line">No memory record is available for this run.</p>;
  const rows = inline || (count === 0 ? [] : entries);
  if (error) return <div><p role="alert">{error}</p><button type="button" onClick={retry}>Retry</button></div>;
  if (!rows) return <p role="status">Loading memory…</p>;
  if (!rows.length) return <p className="empty-line">No saved memories were supplied for this run.</p>;
  const applicable = new Map(memories.filter(memory =>
    (!memory.project_id || memory.project_id === run.project_id) &&
    (!memory.chat_id || memory.chat_id === run.chat_id)).map(memory => [memory.id,memory]));
  return <>
    <p className="meta">Supplied to the agent for this run</p>
    <ul className="run-memory-list" aria-label="Memories supplied for this run">{rows.map(entry => {
      const source = entry.source_chat_id;
      const inScope = source === run.chat_id || (run.project_id && chats.some(chat => chat.id === source && chat.project_id === run.project_id));
      return <MemoryItem key={entry.id} entry={entry} current={applicable.get(entry.id)} chatId={run.chat_id} close={close}
        sourceLink={source && inScope ? routeHash({view:"chat",id:source,message:entry.source_message_id}) : undefined}/>;
    })}</ul>
  </>;
}

export function ActivityMemory({run, close}: {run:Run; close?:()=>void}) {
  const [opened, setOpened] = useState(false);
  const count = run.memory_count ?? run.memory_snapshot?.length;
  return <details className="activity-memory" onToggle={e => setOpened(e.currentTarget.open)}>
    <DisclosureSummary><BookOpen size={15} aria-hidden="true"/>Memory{count !== undefined && <small>{count}</small>}</DisclosureSummary>
    {opened && <RunMemory key={run.id} run={run} close={close}/>}
  </details>;
}
