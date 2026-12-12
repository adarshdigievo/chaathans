import { DestinationField } from "./DestinationField";
import { Download, Upload } from "lucide-react";
import { useState } from "react";
import { Dialog, Field } from "./controls";
import { api, asText, type Chat, type Project } from "./types";

type Scope = {
  key: string;
  kind: "global" | "project" | "chat" | "unassigned";
  label: string;
  target_id: string | null;
};
type Preview = {
  created: number;
  updated: number;
  unchanged: number;
  policy_count: number;
  scopes: Scope[];
  ready: boolean;
  preview_token: string;
};
type Destinations = { projects: Project[]; chats: Chat[] };

function ImportRules({ projects, chats, close, saved }: Destinations & {
  close: () => void;
  saved: (summary: string) => void;
}) {
  const [markdown, setMarkdown] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [unmatched, setUnmatched] = useState<Scope[]>([]);
  const [scopeMap, setScopeMap] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sourceOpen, setSourceOpen] = useState(false);

  async function check(content: string, map: Record<string, string>, newFile = false) {
    const result = await api<Preview>("/memories/import", "POST", { markdown: content, scope_map: map });
    const missing = result.scopes.filter(scope => scope.kind !== "global" && !scope.target_id);
    setUnmatched(previous => newFile ? missing : [
      ...previous, ...missing.filter(scope => !previous.some(item => item.key === scope.key)),
    ]);
    setPreview(result);
  }

  async function choose(file?: File) {
    setError(""); setMarkdown(""); setPreview(null); setUnmatched([]); setScopeMap({});
    if (!file) return;
    setBusy(true);
    try {
      const content = await file.text();
      setMarkdown(content);
      await check(content, {}, true);
    } catch (cause) { setError(asText(cause)); }
    finally { setBusy(false); }
  }

  async function recheck(map: Record<string, string>) {
    setScopeMap(map); setPreview(null); setError(""); setBusy(true);
    try { await check(markdown, map); }
    catch (cause) { setError(asText(cause)); }
    finally { setBusy(false); }
  }

  async function apply() {
    if (busy || !preview?.ready) return;
    setError(""); setBusy(true);
    try {
      const result = await api<Preview>("/memories/import", "POST", {
        markdown, scope_map: scopeMap, apply: true, preview_token: preview.preview_token,
      });
      saved(`Imported Markdown. ${result.created} added, ${result.updated} updated, ${result.unchanged} unchanged.`);
    } catch (cause) { setPreview(null); setError(asText(cause)); }
    finally { setBusy(false); }
  }

  const allMatch = preview?.ready && !preview.created && !preview.updated;
  const projectNames = new Map(projects.map(p => [p.id, p.name]));
  return <Dialog title="Import Markdown" closeDisabled={busy} onClose={close}>
    <Field label="Memory file">
      <input type="file" accept=".md,.markdown,text/markdown" data-dialog-focus disabled={busy}
        onChange={event => void choose(event.currentTarget.files?.[0])}/>
    </Field>
    {unmatched.length > 0 && <p className="meta">{unmatched[0].kind === "unassigned"
      ? "This document will be saved as one note. Choose where it should apply."
      : "Choose where each imported scope belongs in this workspace."}</p>}
    {unmatched.map(scope => <DestinationField key={scope.key} label={`Destination for ${scope.label}`}
      disabled={busy} value={scopeMap[scope.key] || ""} change={value => {
        const map = { ...scopeMap };
        if (value) map[scope.key] = value;
        else delete map[scope.key];
        void recheck(map);
      }} groups={[
        {choices:[{id:"",name:scope.kind === "unassigned" ? "Choose a destination" : `Choose a ${scope.kind}`},
          ...(scope.kind === "unassigned" ? [{id:"global",name:"Entire workspace"}] : [])]},
        {label:"Projects",choices:scope.kind === "chat" ? [] : projects.map(p => ({
          id:scope.kind === "unassigned" ? "project:" + p.id : p.id,name:p.name + " · " + p.path,detail:p.path}))},
        {label:"Chats",choices:scope.kind === "project" ? [] : chats.filter(c=>!c.archived).map(c => ({
          id:scope.kind === "unassigned" ? "chat:" + c.id : c.id,name:c.title + " · " + ((c.project_id && projectNames.get(c.project_id)) || "One-off chat")}))},
      ]}/>)}
    {preview?.ready && <p role="status">{allMatch
      ? (preview.unchanged ? `${preview.unchanged} ${preview.unchanged === 1 ? "rule already matches" : "rules already match"}.` : "This file has no saved rules.")
      : `${preview.created} to add, ${preview.updated} to update, ${preview.unchanged} unchanged.`}</p>}
    {!!preview?.policy_count && <p><strong>Local PR repairs</strong> · {preview.policy_count} {preview.policy_count === 1 ? "rule authorizes" : "rules authorize"} agents to prepare fixes on contributor pull requests.</p>}
    {markdown && <details className="memory-import-source" onToggle={event => setSourceOpen(event.currentTarget.open)}>
      <summary>View file contents</summary>{sourceOpen && <pre>{markdown}</pre>}
    </details>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    {busy && <p className="meta" role="status">Processing memory file…</p>}
    <div className="dialog-actions">
      <button type="button" disabled={busy} onClick={close}>{allMatch ? "Done" : "Cancel"}</button>
      {markdown && !preview && error && <button type="button" className="secondary" disabled={busy}
        onClick={() => void recheck(scopeMap)}>Check file again</button>}
      {!allMatch && <button type="button" className="primary" disabled={busy || !preview?.ready}
        onClick={() => void apply()}>Import rules</button>}
    </div>
  </Dialog>;
}

export function MemoryMarkdown({ projects, chats, changed }: Destinations & {changed: () => void}) {
  const [importing, setImporting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  async function download() {
    setExporting(true); setError(""); setNotice("");
    try {
      const { filename, markdown } = await api<{ filename: string; markdown: string }>("/memories/export");
      const link = document.createElement("a");
      const url = URL.createObjectURL(new Blob([markdown], { type: "text/markdown;charset=utf-8" }));
      link.href = url; link.download = filename;
      document.body.append(link);
      try { link.click(); }
      finally { link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000); }
    } catch (cause) { setError(asText(cause)); }
    finally { setExporting(false); }
  }
  return <>
    <div className="settings-row">
      <div><strong>Markdown files</strong><p>Back up your saved rules or move them between workspaces.</p></div>
      <div className="memory-transfer-actions">
        <button type="button" className="secondary" onClick={() => { setError(""); setNotice(""); setImporting(true); }}>
          <Upload aria-hidden="true"/>Import Markdown
        </button>
        <button type="button" className="secondary" disabled={exporting} onClick={() => void download()}>
          <Download aria-hidden="true"/>Export Markdown
        </button>
      </div>
    </div>
    {notice && <p className="meta" role="status" aria-label="Memory import result">{notice}</p>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    {importing && <ImportRules projects={projects} chats={chats} close={() => setImporting(false)}
      saved={summary => { setImporting(false); setNotice(summary); changed(); }}/>}
  </>;
}
