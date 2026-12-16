import { ChevronRight } from "lucide-react";
import { memo, useState } from "react";
import { approvalPath } from "./approvalPath";
import { ApprovalStatusTag, DiffBlock, DisclosureSummary } from "./controls";
import type { Approval } from "./types";

export function hasPermissionDetails(file: Approval) {
  // Older approvals contain the requested permission but no comparison.
  return file.kind === "file_edit" && !file.delete && typeof file.executable === "boolean"
    && file.permission_changed !== false;
}

export function permissionLabel(file: Approval) {
  if (!hasPermissionDetails(file) || file.permission_changed !== true) return null;
  return file.executable ? "Executable permission enabled" : "Executable permission disabled";
}

export function permissionOnly(file: Approval) {
  return !!permissionLabel(file) && !!file.base_sha256 && file.base_sha256 === file.result_sha256;
}

export function exactProposal(file: Approval) {
  if (hasPermissionDetails(file)) return JSON.stringify(file, null, 2);
  return file.content || JSON.stringify(file.value ?? file, null, 2);
}

export function DiffCounts({files}: {files: Approval[]}) {
  let added = 0, removed = 0;
  for (const file of files) {
    const patch = file.diff || "";
    const start = patch.search(/^@@ /m);
    if (start < 0) continue;
    const hunks = patch.slice(start);
    added += hunks.match(/^\+/gm)?.length ?? 0;
    removed += hunks.match(/^-/gm)?.length ?? 0;
  }
  if (!added && !removed) return null;
  return <span className="issue-diff-counts" role="img" aria-label={added + " additions, " + removed + " deletions"}>
    {!!added && <span className="added">+{added}</span>}{!!removed && <span className="removed">−{removed}</span>}
  </span>;
}

// Toggling a checkbox should not rebuild every line of every diff.
const FileDiff = memo(function FileDiff({patch, content}: {patch?: string; content: string}) {
  return patch ? <DiffBlock text={patch}/> : <pre>{content || "No text changes."}</pre>;
});

export function IssueFileList({files, selected, select, busy}: {
  files: Approval[]; selected: Set<string>; select: (ids: Set<string>) => void; busy: boolean;
}) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const pending = files[0].status === "pending";
  const all = selected.size === files.length;
  const expanded = files.some(file => !collapsed.has(file.id));
  function toggle(ids: Set<string>, id: string) {
    const next = new Set(ids);
    if (ids.has(id)) next.delete(id); else next.add(id);
    return next;
  }
  return <div className="issue-file-list">
    <div className="issue-file-toolbar">
      {pending ? <label><input type="checkbox" aria-label="Select all files" disabled={busy} checked={all}
        ref={box => { if (box) box.indeterminate = !all && selected.size > 0; }}
        onChange={() => select(new Set(all ? [] : files.map(file => file.id)))}/>
        {selected.size} of {files.length} selected</label>
        : <ApprovalStatusTag status={files[0].status}/>}
      <button className="text-button" onClick={() => setCollapsed(new Set(expanded ? files.map(file => file.id) : []))}>
        {expanded ? "Collapse all" : "Expand all"}
      </button>
    </div>
    {files.map(file => {
      const open = !collapsed.has(file.id);
      const title = approvalPath(file.title, file.path);
      const permission = permissionLabel(file);
      return <section key={file.id} aria-label={file.title} className="issue-file">
        <div className="issue-file-heading">
          {pending && <label><input type="checkbox" aria-label={"Include " + file.path} disabled={busy} checked={selected.has(file.id)}
            onChange={() => select(toggle(selected, file.id))}/></label>}
          <button aria-expanded={open} onClick={() => setCollapsed(toggle(collapsed, file.id))}>
            <ChevronRight className="disclosure-mark" aria-hidden="true"/>
            <span>{title.content}{!title.matched && <> <code>{file.path}</code></>}
              {permission && <small className="issue-permission">{permission}</small>}
            </span>
            <DiffCounts files={[file]}/>
          </button>
        </div>
        {open && <>
          {permissionOnly(file) ? <p className="meta">Permission change only</p>
            : <FileDiff patch={file.diff} content={file.content}/>}
          {(file.diff || hasPermissionDetails(file)) && <details className="issue-exact"><DisclosureSummary>Exact proposal</DisclosureSummary>
            <pre>{exactProposal(file)}</pre>
          </details>}
          {file.decided_at && <p className="meta">Decision recorded <time dateTime={file.decided_at}>
            {new Date(file.decided_at).toLocaleString()}</time></p>}
        </>}
      </section>;
    })}
  </div>;
}
