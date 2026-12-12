import { useRef, useState } from "react";
import { Dialog, DisclosureSummary, Field } from "./controls";
import { GoalDialog } from "./ChatGoal";
import { ReviewDialog } from "./Chat";
import { NewWatchDialog } from "./Workspace";
import { TonightDialog } from "./Tonight";
import { type HostCommand } from "./ComposerCommands";
import { memoryWorkflows } from "./RunMemory";
import { api, asText, type Chat, type Project, type Run, type State } from "./types";

export interface CommandDraft {
  command: Exclude<HostCommand, "side">;
  args: string;
  createChat: () => Promise<Chat>;
  clearDraft: () => void;
}

export function ChatCommandDialog({draft, data, chat, project, runs, close, finish}: {
  draft: CommandDraft; data: State; chat?: Chat; project?: Project; runs: Run[];
  close: () => void; finish: (notice: string, newChat?: string) => void;
}) {
  const created = useRef<string>(undefined);
  async function chatId() {
    if (chat) return chat.id;
    if (!created.current) created.current = (await draft.createChat()).id;
    return created.current;
  }
  function done(notice:string) {draft.clearDraft();finish(notice,created.current);}
  const [target, setTarget] = useState(runs[0]?.id || "");
  const [scope, setScope] = useState("chat");
  const [content,setContent] = useState(draft.args);
  const [condition,setCondition] = useState("");
  const [workflows,setWorkflows] = useState<string[]>([]);
  const [phrases,setPhrases] = useState("");
  const [skills,setSkills] = useState("");
  const [prepareFixes,setPrepareFixes] = useState(false);
  const [saving,setSaving] = useState(false);
  const [error,setError] = useState("");
  if (draft.command === "tonight") return <TonightDialog projects={data.projects} project={project} chat={chat}
    chatId={chatId} initial={draft.args} close={close} saved={() => done("Tonight plan saved")}/>;
  if (draft.command === "watch") return <NewWatchDialog projects={data.projects} extensions={data.extensions} project={project} chat={chat}
    createChat={chat ? undefined : chatId} initialKind="schedule" initialPrompt={draft.args} initiative={data.preferences.initiative}
    close={close} created={() => done("Schedule created")}/>;
  if (draft.command === "goal") return <GoalDialog chatId={chatId} close={close} changed={async () => done("Goal started")}/>;
  if (draft.command === "peer-review") {
    const run = runs.find(r=>r.id === target) || runs[0];
    if (!run) return <Dialog title="Request independent review" onClose={close}><p>Complete a run in this chat to request a review.</p></Dialog>;
    return <ReviewDialog key={run.id} data={data} run={run} onClose={close} requested={() => done("Review requested")}
      targetPicker={disabled=><Field label="Run to review"><select disabled={disabled} value={run.id} onChange={e=>setTarget(e.target.value)}>{runs.map(r=>
        <option value={r.id} key={r.id}>{r.title}</option>)}</select></Field>}/>;
  }
  return <Dialog title="Remember a note" onClose={close} closeDisabled={saving}>
    <form onSubmit={async e => {
      e.preventDefault();
      if (!content.trim() || saving) return;
      setSaving(true);setError("");
      try {
        await api("/memories","POST",{content:content.trim(),kind:"note",condition:condition.trim(),workflows,
          keywords:phrases.split(",").map(phrase=>phrase.trim()).filter(Boolean),
          ...(skills.trim() && {skills:skills.split(",").map(skill=>skill.trim()).filter(Boolean)}),
          ...(workflows.includes("pull_request") && prepareFixes && {prepare_pr_fixes:true}),
          ...(scope === "chat" ? {chat_id:await chatId()} : scope === "project" ? {project_id:project!.id} : {})});
        done("Memory saved");
      } catch (cause) { setError(asText(cause));setSaving(false); }
    }}>
      <Field label="Note"><textarea required data-dialog-focus maxLength={64000} value={content} onChange={e=>setContent(e.target.value)}/></Field>
      <Field label="Use in"><select value={scope} onChange={e=>setScope(e.target.value)}>
        <option value="chat">This chat</option>{project && <option value="project">Project · {project.name}</option>}
        <option value="workspace">Entire workspace</option></select></Field>
      <details className="memory-dialog-conditions"><DisclosureSummary>When to use this note</DisclosureSummary>
        <Field label="Instructions for the agent"><textarea rows={2} maxLength={2000} value={condition}
          placeholder="For example, when preparing a public blog post." onChange={e=>setCondition(e.target.value)}/></Field>
        <fieldset><legend>Required workflows</legend>
          <p className="meta">Leave these unchecked for any workflow. All selected workflows must apply.</p>
          {Object.entries(memoryWorkflows).map(([key,label])=><label key={key}>
            <input type="checkbox" checked={workflows.includes(key)} onChange={e=>setWorkflows(
              e.target.checked ? [...workflows,key] : workflows.filter(item=>item!==key))}/>{label}
          </label>)}
        </fieldset>
        <Field label="Match any phrase"><input value={phrases} placeholder="blog post, release notes"
          onChange={e=>setPhrases(e.target.value)}/></Field>
        <p className="meta">Separate phrases with commas. Leave blank to match any task text.</p>
        <Field label="Skills to request"><input value={skills}
          onChange={e=>setSkills(e.target.value)}/></Field>
        <p className="meta">Enter skill names separated by commas.</p>
        {workflows.includes("pull_request") && <label className="memory-pr-policy"><input type="checkbox" checked={prepareFixes}
          onChange={e=>setPrepareFixes(e.target.checked)}/>Prepare local pull request fixes for review</label>}
      </details>
      {error && <p role="alert" className="inline-error">{error}</p>}
      <div className="dialog-actions"><button type="button" disabled={saving} onClick={close}>Cancel</button>
        <button type="submit" className="primary" disabled={saving || !content.trim()}>Save memory</button></div>
    </form>
  </Dialog>;
}
