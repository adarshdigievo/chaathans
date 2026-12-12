import { useEffect, useState } from "react";
import { DestinationField } from "./DestinationField";
import { api, asText, type Extension, type NotebookTarget } from "./types";

type PageSummary = { id: string; title: string; parent_id: string | null };
type Choice = { id: string; label: string };

function pageChoices(pages: PageSummary[]): Choice[] {
  const pagesById = new Map(pages.map(p => [p.id, p]));
  return pages.map(page => {
    const path = [page.title], seen = new Set([page.id]);
    let parent = page.parent_id;
    while (parent && !seen.has(parent)) {
      const row = pagesById.get(parent);
      if (!row) break;
      seen.add(parent);
      path.unshift(row.title);
      parent = row.parent_id;
    }
    return {id:page.id, label:path.join(" / ")};
  }).sort((a,b) => a.label.localeCompare(b.label));
}

export function NotebookTargetField({ extensions, project, target, setTarget }: {
  extensions: Extension[]; project: string | null; target: NotebookTarget | null; setTarget: (v: NotebookTarget | null) => void;
}) {
  const books = extensions.filter(e => e.enabled && e.kind === "view" && e.config?.pages === true && (!e.project_id || e.project_id === project));
  const ids = JSON.stringify(books.map(book => book.id));
  const [pages,setPages] = useState<Record<string,Choice[]>>({});
  const [error,setError] = useState("");
  const [attempt,setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    setPages({});
    void Promise.all((JSON.parse(ids) as string[]).map(async id => {
      try {
        const result = await api<{pages:PageSummary[]}>("/extensions/" + encodeURIComponent(id) + "/pages","POST",{operation:"list"},controller.signal);
        if (!controller.signal.aborted) setPages(previous => ({...previous, [id]:pageChoices(result.pages)}));
      } catch (err) { if (!controller.signal.aborted) setError(asText(err)); }
    }));
    return () => controller.abort();
  },[ids,attempt]);
  if (!books.length && !target) return null;
  const value = target ? target.extension_id + "/" + target.page_id : "";
  const missing = target && !pages[target.extension_id]?.some(page => page.id === target.page_id);
  return <>
    <DestinationField label="Save a copy of each result" value={value} change={id => {
      const [extension_id,page_id] = id.split("/");
      setTarget(extension_id && page_id ? {extension_id,page_id} : null);
    }} groups={[{choices:[{id:"",name:"Chat only"},...(missing ? [{id:value,name:"Previously selected page"}] : [])]},
      ...books.map(book => ({label:book.name,choices:(pages[book.id] || []).map(page => ({
        id:book.id + "/" + page.id, name:page.label, detail:book.name
      }))}))]}/>
    {books.length > 0 && books.every(book=>pages[book.id]?.length === 0) &&
      <p className="meta">Create a notebook page to save scheduled results there.</p>}
    {error && <p role="alert" className="inline-error">{error} <button type="button" onClick={()=>setAttempt(value=>value+1)}>Retry pages</button></p>}
  </>;
}
