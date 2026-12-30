import { useEffect, useId, useState } from "react";
import type { Preferences, Project } from "./types";

export function AgentWorkPreferences({preferences, project, save, workspaceDraft, onDraft}: {
  workspaceDraft?: string;
  onDraft?: (draft?:string)=>void;
  preferences: Preferences;
  project?: Project;
  save: (value: object) => Promise<unknown>;
}) {
  const stored = (project ? project.personality : preferences.personality) || "";
  const field = useId();
  const [projectDraft, setProjectDraft] = useState(stored);
  const draft = onDraft ? workspaceDraft ?? stored : projectDraft;
  const dirty = draft.trim() !== stored;
  const setDraft = (text:string) => onDraft ? onDraft(text === stored ? undefined : text) : setProjectDraft(text);
  const [creatingOverride, setCreatingOverride] = useState(false);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    setProjectDraft(stored);
    setCreatingOverride(false);
  }, [stored]);
  const custom = !!stored.trim() || creatingOverride;
  async function savePersonality(value:string | null) {
    setSaving(true);
    try {
      await save({personality:value});
    } finally {
      setSaving(false);
    }
  }
  const editor = <form className="personality-form" onSubmit={event => {
    event.preventDefault();
    if (!saving && (!project || draft.trim()) && draft.trim() !== stored) void savePersonality(draft.trim());
  }}>
    <textarea id={field + "-text"} aria-label={project ? "Project personality" : "Agent personality"} rows={3} maxLength={4000}
      value={draft} onChange={event => setDraft(event.target.value)} disabled={saving}
      placeholder="For example, keep updates short and recommend one next step."/>
    <div className="personality-actions">
      {dirty && <><small role="status">Unsaved changes</small>
        <button type="button" disabled={saving} onClick={()=>setDraft(stored)}>Discard</button></>}
      <button className={dirty ? "primary" : undefined} disabled={saving || !dirty || (!!project && !draft.trim())} type="submit" aria-label="Save personality">{dirty ? "Save" : "Save personality"}</button>
    </div>
  </form>;
  return <>
    {project && <div className="settings-row">
      <div><strong>New chat checkout</strong><p>Git worktrees start at the current commit. Folders without a commit use the shared folder. Existing chats keep their files.</p></div>
      <select aria-label="New chat checkout" value={project.chat_worktrees === false ? "shared" : "worktree"}
        onChange={event => void save({chat_worktrees: event.target.value === "worktree"})}>
        <option value="worktree">Separate Git worktree</option><option value="shared">Shared project folder</option>
      </select>
    </div>}
    <div className="settings-row">
      <div><strong>Project file edits</strong><p>Review mode sends changes from a private text copy to Needs you. Native mode uses the agent’s own permissions.</p></div>
      <select aria-label="Project file edits" value={project ? project.file_edits || "" : preferences.file_edits || "native"}
        onChange={event => void save({file_edits: event.target.value || null})}>
        {project && <option value="">Workspace · {preferences.file_edits === "review" ? "Review before applying" : "Native permissions"}</option>}
        <option value="native">Native permissions</option><option value="review">Review before applying</option>
      </select>
    </div>
    <div className={"settings-row" + (project ? " project-personality-row" : "")}>
      <div><label htmlFor={project ? field : field + "-text"}><strong>Agent personality</strong></label>
        {!project && <p>Describe how the agent should communicate and approach your tasks.</p>}</div>
      {project && <select id={field} value={custom ? "custom" : "workspace"} disabled={saving} onChange={event => {
        if (event.target.value === "custom") { setCreatingOverride(true); return; }
        if (stored.trim()) void savePersonality(null);
        else { setCreatingOverride(false); setDraft(""); }
      }}>
        <option value="workspace">Use workspace</option>
        <option value="custom">Custom</option>
      </select>}
      {(!project || custom) && editor}
    </div>
  </>;
}
