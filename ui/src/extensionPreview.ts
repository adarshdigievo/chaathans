// A preview owns its sample pages for the lifetime of a single iframe connection.
type Page = {id:string; title:string; markdown:string; parent_id:string|null; revision:number; created_at:string; updated_at:string};
type Request = {operation:string; page_id?:string; revision?:number; title?:string; markdown?:string; parent_id?:string|null; draft?:unknown};

export function previewNotebook() {
  const createdAt = new Date().toISOString();
  const seed:Page = {id:"example", title:"Review notes", markdown:"# Review notes\n\nTry editing this sample page.",
    parent_id:null, revision:1, created_at:createdAt, updated_at:createdAt};
  const pages = new Map([[seed.id, seed]]);
  let selection: string | null = null;
  let draft: unknown = null;
  function checkParent(parent:string|null|undefined, pageId?:string) {
    while (parent) {
      if (parent === pageId) throw new Error("Choose a parent outside this page and its children.");
      const page = pages.get(parent);
      if (!page) throw new Error("The sample parent page is unavailable.");
      parent = page.parent_id;
    }
  }
  return (request:Request) => {
    if (request.markdown !== undefined && (typeof request.markdown !== "string" || request.markdown.length > 2_000_000))
      throw new Error("Use up to two million characters per sample page.");
    if (request.title !== undefined && (typeof request.title !== "string" || !request.title.trim() || request.title.length > 400))
      throw new Error("Enter a page title of up to 400 characters.");
    switch (request.operation) {
      case "list": return {pages: Array.from(pages.values(), ({markdown: _body, ...summary}) => summary)};
      case "getSelection": return selection;
      case "setSelection": return selection = request.page_id ?? null;
      case "getDraft": return draft;
      case "setDraft": draft = request.draft; return null;
      case "create": {
        if (pages.size >= 100) throw new Error("This preview can hold up to 100 sample pages.");
        if (!request.title) throw new Error("Enter a page title.");
        checkParent(request.parent_id);
        const stamp = new Date().toISOString();
        const page:Page = {id:crypto.randomUUID(), parent_id:request.parent_id ?? null, title:request.title,
          markdown:request.markdown ?? "", revision:1, created_at:stamp, updated_at:stamp};
        pages.set(page.id, page);
        return {page};
      }
    }
    const page = request.page_id && pages.get(request.page_id);
    if (!page) throw new Error("This sample page is unavailable.");
    if (request.operation === "get") return {page};
    if (request.operation === "delete" || request.operation === "update") {
      if (page.revision !== request.revision) throw new Error("Reload this sample page before editing it.");
    }
    switch (request.operation) {
      case "delete":
        if (Array.from(pages.values()).some(child => child.parent_id === page.id)) throw new Error("Move the child pages first.");
        pages.delete(page.id);
        return {deleted:true};
      case "update":
        checkParent(request.parent_id, page.id);
        if (request.title !== undefined) page.title = request.title;
        if (request.markdown !== undefined) page.markdown = request.markdown;
        if (request.parent_id !== undefined) page.parent_id = request.parent_id;
        break;
      case "append": {
        if (!request.markdown?.trim()) throw new Error("Enter Markdown to append.");
        const separator = !page.markdown || page.markdown.endsWith("\n\n") ? "" : page.markdown.endsWith("\n") ? "\n" : "\n\n";
        if (page.markdown.length + separator.length + request.markdown.length > 2_000_000) throw new Error("This sample page is full.");
        page.markdown += separator + request.markdown;
        break;
      }
      default: throw new Error("Unsupported preview operation.");
    }
    page.revision++;
    page.updated_at = new Date().toISOString();
    return {page};
  };
}
