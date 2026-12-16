import { DestinationField, projectChoices } from "./DestinationField";
import { ExtensionDocument, type ExtensionAction } from "./ExtensionDocument";
import { SerpApiSettings } from "./SerpApiSettings";
import { ExtensionLaunchers, extensionScopes } from "./InterfaceExtensions";
import { PortableImport } from "./RegisteredAdapters";
import { BoardLaneHeading } from "./BoardLaneHeading";
import { useState } from "react";
import {
  ArrowLeft,
  Blocks,
  BookOpen,
  ChevronRight,
  FolderOpen,
  GitPullRequest,
  Plus,
  Plug,
  Rows3,
  Palette,
  Search,
  Trash2,
} from "lucide-react";
import { DisclosureSummary, Dialog, Field } from "./controls";
import { api, asText, relative, routeHash, type State, type Extension } from "./types";
import type { Actions } from "./Workspace";

const sections = [
  ["skill", "Skills", BookOpen],
  ["mcp", "MCP servers", Plug],
  ["plugin", "Plugins", Blocks],
  ["view", "Sidebar views", Rows3],
  ["style", "Interface styles", Palette],
] as const;
export type ToolPreset = "Playwright" | "Peekaboo" | "Custom";
const serverTemplates = {
  Playwright: {command:"npx", args:["-y", "@playwright/mcp", "--isolated"]},
  Peekaboo: {command:"npx", args:["-y", "@steipete/peekaboo", "mcp"]},
  DDGS: {command:"ddgs", args:["mcp"]},
  SearXNG: {command:"mcp-searxng", args:[], env_refs:{SEARXNG_URL:"SEARXNG_URL"}},
};
type ImportResult = { skill_review?: {status:string; reports:{skill:string; count:number; findings:{title:string; severity:string}[]}[]}; components: { kind: string; name: string }[] };

function GitHubWatcherSettings({enabled, changed}: {enabled: boolean; changed: () => void}) {
  const [pending, setPending] = useState<boolean | null>(null);
  const [error, setError] = useState("");
  async function toggle(value: boolean) {
    setPending(value);
    setError("");
    try {
      await api("/builtins/github-watcher", "PATCH", {enabled:value});
      await changed();
    } catch (err) {
      setError(asText(err));
    } finally {
      setPending(null);
    }
  }
  return <section aria-label="Built-in GitHub Watcher">
    <div className="section-head">
      <h3 className="extension-heading"><GitPullRequest size={15}/>GitHub Watcher</h3>
      <label className="extension-switch">
        <input aria-label="Enable GitHub Watcher" role="switch" type="checkbox"
          checked={pending ?? enabled} disabled={pending !== null} onChange={e => void toggle(e.target.checked)}/>
        {(pending ?? enabled) ? "Enabled" : "Disabled"}
      </label>
    </div>
    <p className="extension-help">See your GitHub mentions, assigned issues, and pull requests in the sidebar. Uses your GitHub CLI sign-in.</p>
    {error && <p className="inline-error" role="alert">{error}</p>}
  </section>;
}

export function ExtensionSettings({
  data,
  changed,
  initialPreset,
  directory = "extensions",
  onDraft,
}: {
  initialPreset?: ToolPreset | null;
  directory?: "extensions" | "appearance" | "recovery";
  onDraft?: (text: string, project?: string) => void;
  data: State;
  changed: () => void;
}) {
  const initialTemplate = initialPreset && initialPreset !== "Custom" ? initialPreset : "";
  const existing = initialTemplate && data.extensions.some(ext => ext.kind === "mcp" && ext.name === initialTemplate);
  const [template, setTemplate] = useState<keyof typeof serverTemplates | "">(initialTemplate);
  const [dialog, setDialog] = useState(initialPreset && !existing ? "mcp" : ""),
    [scope, setScope] = useState(""),
    [name, setName] = useState<string>(initialTemplate);
  const [content, setContent] = useState(initialTemplate ? JSON.stringify(serverTemplates[initialTemplate], null, 2) : ""),
    [error, setError] = useState(""),
    [pending, setPending] = useState(false);
  const [preview, setPreview] = useState<ImportResult | null>(null),
    [selected, setSelected] = useState<Extension | null>(null);
  const [scanSkills,setScanSkills]=useState(false);
  const [query, setQuery] = useState<string>(existing ? initialTemplate : "");
  const [found, setFound] = useState<{ path: string; name: string }[]>([]);
  function open(kind: string) {
    setTemplate("");
    setDialog(kind);
    setScope("");
    setName("");
    setContent("");
    setError("");
    setPreview(null);
    setSelected(null);
    setScanSkills(false);
    setFound([]);
  }
  function close() {
    setDialog("");
    setError("");
    setSelected(null);
  }
  async function act(f: () => Promise<void>) {
    setPending(true);
    setError("");
    try {
      await f();
      await changed();
    } catch (e) {
      setError(asText(e));
    } finally {
      setPending(false);
    }
  }
  async function submit() {
    if (dialog === "import") {
      const result = await api<ImportResult>("/extensions/import", "POST", {
        path: content.trim(),
        project_id: scope || null,
        preview: !preview,
        scan_skills: scanSkills,
      });
      if (!preview) {
        setPreview(result);
        return;
      }
    } else {
      const cfg = dialog === "mcp" ? JSON.parse(content) : null;
      await api("/extensions", "POST", {
        kind: dialog,
        name: dialog === "kanban" ? "Kanban" : name.trim(),
        project_id: scope || null,
        ...(dialog === "mcp" ? { config: cfg, enabled: false } : {}),
        ...(dialog === "skill" ? { instructions: content } : {}),
      });
    }
    if (dialog === "mcp" && initialPreset) setQuery(name.trim());
    close();
  }
  const needle = query.trim().toLocaleLowerCase();
  const matches = (value:string) => value.toLocaleLowerCase().includes(needle);
  const ordinaryDirectory = directory === "extensions";
  const showBuiltin = ordinaryDirectory && matches("SerpApi search built-in web MCP server");
  const showGitHub = ordinaryDirectory && matches("GitHub Watcher built-in plugin sidebar mentions assigned issues pull requests reviews");
  const groups = sections.flatMap(([kind, label, Icon]) => {
    if (ordinaryDirectory && kind === "style") return [];
    if (directory === "appearance" && kind !== "style") return [];
    if (directory === "recovery" && kind !== "style" && kind !== "view") return [];
    const categoryMatch = matches(label);
    const entries = data.extensions.filter(e =>
      (e.kind === kind || (kind === "view" && e.kind === "kanban")) &&
      (categoryMatch || matches([e.name, e.description, data.projects.find(p => p.id === e.project_id)?.name || "Global"].join(" "))));
    if (!entries.length && (!categoryMatch || !ordinaryDirectory)) return [];
    return [{kind, label, Icon, entries}];
  });
  const scopes = extensionScopes(groups.flatMap(group => group.entries), data.projects);
  const extensionLabel = (e:Extension) => scopes.has(e.id) ? e.name + " · " + scopes.get(e.id) : e.name;
  if (directory === "appearance" && !groups.length) return null;
  if (directory === "recovery" && !groups.length) return <p>No custom styles or views are installed.</p>;
  return (
    <>
      {ordinaryDirectory && <><div className="extension-tools">
        <ExtensionLaunchers extensions={data.extensions} projects={data.projects} placement="settings"/>
        <label className="list-search"><Search size={16}/>
          <input type="search" aria-label="Search extensions" placeholder="Search extensions" value={query} onChange={e=>setQuery(e.target.value)}/>
        </label>
        <button className="secondary" onClick={() => open("import")}>
          <FolderOpen />
          Import file or folder
        </button>
      </div>
      <PortableImport projects={data.projects} changed={changed} onDraft={onDraft}/></>}
      <div className="extension-directory">
      {showGitHub && <GitHubWatcherSettings enabled={!!data.github_watcher_enabled} changed={changed}/>}
      {showBuiltin && <SerpApiSettings changed={changed}/>}
      {groups.map(({kind, label, Icon, entries}) => (
        <section className="extension-category" key={kind}>
          <div className="section-head">
            <h3 className="extension-heading">
              <Icon size={15} /> {label}
            </h3>
            {ordinaryDirectory && kind !== "plugin" && kind !== "style" && (
              <button
                className="extension-add"
                onClick={() => open(kind === "view" ? "kanban" : kind)}
              >
                <Plus />
                Add{" "}
                {kind === "view"
                  ? "board"
                  : kind === "mcp"
                    ? "server"
                    : "skill"}
              </button>
            )}
          </div>
          {kind === "skill" && (
            <p className="extension-help">Instructions for Claude Code and Codex. Install globally or for one project.</p>
          )}
          {ordinaryDirectory && kind === "view" && (
            <p className="extension-help">Add a board, or ask your agent for a custom view.</p>
          )}
          {kind === "mcp" && (
            <p className="extension-help">Connect tools and resources to Claude Code or Codex. SSE connections require Claude Code.</p>
          )}
          {entries.map((e) => (
              <div className="extension-entry" key={e.id}>
                <div className="extension-description">
                  <div className="extension-entry-title">
                    <strong>{e.name}</strong>
                    <span className="meta">
                      {scopes.get(e.id) || data.projects.find((p) => p.id === e.project_id)?.name || "Global"}
                    </span>
                  </div>
                  {e.description && <p className="meta">{e.description}</p>}
                  {e.components?.length ? (
                    <p className="meta">{e.components.join(" · ")}</p>
                  ) : null}
                  {e.kind === "mcp" && e.config && (
                    <details>
                      <DisclosureSummary>Server configuration</DisclosureSummary>
                      <pre>{JSON.stringify(e.config, null, 2)}</pre>
                    </details>
                  )}
                  {e.tested_tools && (e.tested_tools.length ? (
                    <details>
                      <DisclosureSummary>{e.tested_tools.length} {e.tested_tools.length === 1 ? "tool" : "tools"} reported</DisclosureSummary>
                      <ul className="extension-tool-list">
                        {e.tested_tools.map(tool => <li key={tool}><code>{tool}</code></li>)}
                      </ul>
                    </details>
                  ) : <p className="meta">Connected. The server reported no tools.</p>)}
                  {e.kind === "mcp" && (
                    <button
                      className="extension-test"
                      disabled={pending}
                      onClick={() => {
                        setSelected(e);
                        setDialog("test");
                        setError("");
                      }}
                    >
                      Test connection
                    </button>
                  )}
                </div>
                <div className="extension-actions">
                  {e.has_previous && <button disabled={pending} aria-label={scopes.has(e.id) ? "Restore previous version of " + extensionLabel(e) : undefined} onClick={() => void act(async () => {
                    await api("/extensions/"+e.id+"/restore", "POST", {});
                  })}>Restore previous version</button>}
                  {e.kind !== "plugin" && (
                    <label className="extension-switch">
                      <input
                        type="checkbox" role="switch"
                        aria-label={"Enable " + extensionLabel(e)}
                        checked={e.enabled}
                        disabled={pending}
                        onChange={(ev) => {
                          const enabled = ev.target.checked;
                          if (enabled && e.kind === "mcp") {
                            setSelected(e);
                            setDialog("enable");
                            setError("");
                            return;
                          }
                          void act(async () => {
                            await api("/extensions/" + e.id, "PATCH", {
                              enabled,
                            });
                          });
                        }}
                      />
                      <span>{e.enabled ? "Enabled" : "Disabled"}</span>
                    </label>
                  )}
                  {e.kind === "mcp" && e.enabled && !!e.tested_tools?.length && <details>
                    <summary>Tools for watches and reviews</summary>
                    <p>Selected tools can run unattended.</p>
                    {e.tested_tools.map(tool => <label key={tool} className="extension-switch">
                      <input type="checkbox" checked={e.unattended_tools?.includes(tool) ?? false} disabled={pending}
                        onChange={ev => {
                          const current = e.unattended_tools ?? [];
                          const next = ev.target.checked ? [...current, tool] : current.filter(name => name !== tool);
                          void act(async () => { await api("/extensions/" + e.id, "PATCH", {unattended_tools: next}); });
                        }}/>
                      {tool}
                    </label>)}
                  </details>}
                  <button
                    className="icon remove-extension"
                    aria-label={"Remove " + extensionLabel(e)}
                    title={"Remove " + extensionLabel(e)}
                    disabled={pending}
                    onClick={() => {
                      setSelected(e);
                      setDialog("remove");
                      setError("");
                    }}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>
            ))}
          {!entries.length && <p className="meta">{kind === "plugin" ? "Import a plugin folder to see its components." : "None installed."}</p>}
        </section>
      ))}
      </div>
      {!showBuiltin && !showGitHub && !groups.length && <div className="extension-empty">
        <p role="status" className="meta">No extensions match “{query}”.</p>
        <div className="actions">
          <button className="text-button" onClick={()=>setQuery("")}>Clear search</button>
          <button className="secondary" onClick={()=>{setQuery("");open("skill");}}>Add skill</button>
          <button className="secondary" onClick={()=>{setQuery("");open("mcp");}}>Add server</button>
        </div>
      </div>}
      {!dialog && error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
      {dialog && (
        <Dialog
          title={
            dialog === "import"
              ? "Import extension"
              : dialog === "test"
                ? "Test MCP connection"
                : dialog === "enable"
                  ? "Enable MCP server"
                  : dialog === "remove"
                    ? "Remove extension"
                    : "Add " +
                      (dialog === "kanban"
                        ? "Kanban board"
                        : dialog === "mcp"
                          ? "MCP server"
                          : "skill")
          }
          onClose={close}
        >
          {selected ? (
            <>
              <p>
                {dialog === "enable"
                  ? "This server will be available to supported interactive chats in its scope. Local commands run as your OS account."
                  : dialog === "test"
                    ? "Connect to " +
                      selected.name +
                      " and list its tools. A local command runs with your operating-system account."
                    : selected.kind === "view"
                      ? "Remove " + extensionLabel(selected) + "? Removing this view permanently deletes any pages it stores. Disable it to keep its pages."
                      : "Remove " +
                      selected.name +
                      " from this workspace? Files on disk are preserved."}
              </p>
              {selected.kind === "mcp" && (
                <pre>{JSON.stringify(selected.config, null, 2)}</pre>
              )}
              {selected.kind === "plugin" && (
                <p>Its imported components have separate entries.</p>
              )}
              {error && <p role="alert">{error}</p>}
              <div className="dialog-actions">
                <button onClick={close}>Cancel</button>
                <button
                  className="primary"
                  disabled={pending}
                  onClick={() =>
                    void act(async () => {
                      await api(
                        "/extensions/" +
                          selected.id +
                          (dialog === "test" ? "/test" : ""),
                        dialog === "test"
                          ? "POST"
                          : dialog === "enable"
                            ? "PATCH"
                            : "DELETE",
                        dialog === "enable" ? { enabled: true } : undefined,
                      );
                      close();
                    })
                  }
                >
                  {dialog === "test"
                    ? pending ? "Connecting…" : "Connect and list tools"
                    : dialog === "enable"
                      ? "Enable for chats"
                      : "Remove"}
                </button>
              </div>
            </>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void act(submit);
              }}
            >
              <DestinationField label="Scope" value={scope} change={value => {
                setScope(value); setPreview(null); setFound([]);
              }} groups={[{choices:[{id:"",name:"Global"}]},{label:"Projects",choices:projectChoices(data.projects)}]}/>
              {dialog === "mcp" && <>
                <Field label="Server template"><select value={template} onChange={event=>{
                  const key = event.target.value as keyof typeof serverTemplates | "";
                  setTemplate(key);
                  setName(key);
                  setContent(key ? JSON.stringify(serverTemplates[key], null, 2) : "");
                }}>
                  <option value="">Custom MCP server</option>
                  {Object.keys(serverTemplates).map(key=><option key={key}>{key}</option>)}
                </select></Field>
                {template === "Playwright" && <p className="meta">Requires Node.js, npm and Chrome on the host. Testing starts the server through npx. Each agent session uses a fresh browser profile. <a href="https://github.com/microsoft/playwright-mcp" target="_blank" rel="noreferrer">Playwright setup</a></p>}
                {template === "Peekaboo" && <p className="meta">Requires macOS 15 or later and Node.js 22 or later. Testing starts the server through npx. Grant Screen Recording and Accessibility to the process named by macOS when using its tools. <a href="https://github.com/openclaw/Peekaboo" target="_blank" rel="noreferrer">Peekaboo setup</a></p>}
                {template === "DDGS" && <p className="meta">Install ddgs[mcp] on the host.</p>}
                {template === "SearXNG" && <p className="meta">Install mcp-searxng and set SEARXNG_URL on the host.</p>}
              </>}
              {dialog === "import" ? (
                <>
                  <label><input type="checkbox" checked={scanSkills} onChange={e=>{setScanSkills(e.target.checked);setPreview(null);}}/> Inspect imported skills with Cisco Skill Scanner</label>
                  {preview?.skill_review && <div role="status"><p>{preview.skill_review.status}</p>{preview.skill_review.reports.map((r,i)=><div key={i}><strong>{r.skill} · {r.count} findings</strong><ul>{r.findings.map((f,j)=><li key={j}>{f.severity} · {f.title}</li>)}</ul></div>)}</div>}
                  <Field label="File or folder">
                    <input
                      required
                      value={content}
                      onChange={(e) => {
                        setContent(e.target.value);
                        setPreview(null);
                      }}
                      placeholder="Plugin folder, SKILL.md or MCP JSON"
                    />
                  </Field>
                  <button
                    type="button"
                    className="secondary"
                    onClick={() =>
                      void act(async () => {
                        const items = await api<{
                          skills: { path: string; name: string }[];
                        }>(
                          "/extensions/discover" +
                            (scope
                              ? "?project_id=" + encodeURIComponent(scope)
                              : ""),
                        );
                        setFound(items.skills);
                        if (!items.skills.length)
                          setError("No universal skills found in this scope.");
                      })
                    }
                  >
                    Find installed skills
                  </button>
                  {found.length > 0 && (
                    <Field label="Universal skills">
                      <select
                        defaultValue=""
                        onChange={(e) => {
                          setContent(e.target.value);
                          setPreview(null);
                        }}
                      >
                        <option value="" disabled>
                          Choose a skill
                        </option>
                        {found.map((x) => (
                          <option key={x.path} value={x.path}>
                            {x.name}
                          </option>
                        ))}
                      </select>
                    </Field>
                  )}
                  {preview && (
                    <ul>
                      {preview.components.map((x, i) => (
                        <li key={i}>
                          {x.name} · {x.kind}
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              ) : (
                dialog !== "kanban" && (
                  <>
                    <Field label="Name">
                      <input
                        required
                        maxLength={64}
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                      />
                    </Field>
                    <Field
                      label={
                        dialog === "mcp"
                          ? "Server configuration (JSON)"
                          : "Skill instructions"
                      }
                    >
                      <textarea
                        required
                        rows={5}
                        value={content}
                        placeholder={
                          dialog === "mcp"
                            ? '{"command":"npx","args":["-y","your-server"]}'
                            : "Describe when and how to use this skill."
                        }
                        onChange={(e) => setContent(e.target.value)}
                      />
                    </Field>
                  </>
                )
              )}
              {dialog === "mcp" && (
                <p className="meta">
                  Local commands run under your OS account. New servers start disabled. Review the configuration and test the connection before enabling a server you trust.
                </p>
              )}
              {error && (
                <p role="alert" className="inline-error">
                  {error}
                </p>
              )}
              <div className="dialog-actions">
                <button type="button" onClick={close}>
                  Cancel
                </button>
                <button className="primary" disabled={pending}>
                  {dialog === "import"
                    ? preview
                      ? "Import components"
                      : "Preview contents"
                    : dialog === "mcp" ? "Save disabled" : "Save"}
                </button>
              </div>
            </form>
          )}
        </Dialog>
      )}
    </>
  );
}

export function ExtensionView({
  data,
  id,
  message,
  replyChat,
  projectId,
  draftReview,
  addProject,
  go,
}: {
  data: State;
  projectId?: string;
  draftReview:(id:string)=>void;
  addProject:()=>void;
  id?: string;
  message?: string;
  replyChat?: string;
  go: Actions["go"];
}) {
  const [chooseProject, setChooseProject] = useState<ExtensionAction | null>(null);
  const [actionError, setActionError] = useState("");
  async function invoke(extensionId:string, action:ExtensionAction, requestedProject?:string | null) {
    const params = new URLSearchParams();
    if (requestedProject) params.set("project", requestedProject);
    if (message) params.set("message", message);
    const location = window.location.hash;
    const {project_id:id} = await api<{project_id:string|null}>("/extensions/" + encodeURIComponent(extensionId) + "/actions/" + action + "?" + params);
    if (window.location.hash !== location) return;
    setActionError("");
    if (!id) { setChooseProject(action); return; }
    if (!data.projects.some(project => project.id === id)) throw new Error("This project is no longer available.");
    setChooseProject(null);
    if (action === "draft_project_review") draftReview(id);
    else go({view:action === "open_project_diff" ? "changes" : "files", project:id});
  }
  const ext = data.extensions.find(
    (x) => x.id === id && x.enabled && x.kind === "view",
  );
  const back = message && replyChat && data.chats.some(chat => chat.id === replyChat) &&
    <a className="extension-return" href={routeHash({view:"chat", id:replyChat, message})}><ArrowLeft aria-hidden="true"/>Back to chat</a>;
  if (!ext)
    return (
      <div className="page">
        {back}<h1>View unavailable</h1>
      </div>
    );
  const cfg = ext.config || {},
    fields = Array.isArray(cfg.fields)
      ? cfg.fields.map(String)
      : ["title", "status"];
  const projectName = (id?: string | null) =>
    data.projects.find((p) => p.id === id)?.name ?? "Standalone";
  const rows = data.runs
    .filter(
      (r) =>
        (!ext.project_id || r.project_id === ext.project_id) &&
        (!cfg.status || r.status === cfg.status),
    )
    .map((r) => ({
      id: r.id,
      chat_id: r.chat_id,
      title: r.title || "Agent run",
      status: r.status,
      project: projectName(r.project_id),
      provider: r.provider || "—",
      origin: r.origin,
      updated_at: relative(r.updated_at),
    }));
  type DisplayField = keyof (typeof rows)[number];
  const open = (id: string) => go({ view: "chat", id });
  return (
    <div className={"page wide" + (cfg.pages === true ? " pages-extension" : "")}>
      {back}
      <p className="eyebrow">
        {ext.project_id ? projectName(ext.project_id) : projectId && Array.isArray(cfg.actions) && cfg.actions.length ? "All projects · Actions for " + projectName(projectId) : "All projects"}
      </p>
      <h1>{ext.name}</h1>
      {cfg.template !== "notebook" && ext.description && <p className="meta">{ext.description}</p>}
      {chooseProject && <Dialog title="Choose a project" onClose={() => setChooseProject(null)}>
        {data.projects.length ? <div className="list">{data.projects.map(project =>
          <button key={project.id} className="list-row" onClick={() => invoke(ext.id, chooseProject, project.id).catch(error => setActionError(asText(error)))}>
            <strong>{project.name}</strong><small className="meta">{project.path}</small>
          </button>)}</div> : <><p>Open a project to use this action.</p>
          <button className="primary" onClick={() => { setChooseProject(null); addProject(); }}>Open a project</button></>}
        {actionError && <p role="alert">{actionError}</p>}
      </Dialog>}
      {cfg.layout === "document" ? <ExtensionDocument key={JSON.stringify([ext.id,ext.updated_at,message,projectId])} extension={ext} message={message}
        onAction={action => invoke(ext.id, action, ext.project_id || projectId)} runs={data.runs} watches={data.watches}/>
      : !rows.length ? (
        <p className="empty-line">No matching tasks.</p>
      ) : cfg.layout === "board" ? (
        <div className="board">
          {[...new Set(rows.map((r) => r.status))].map((status) => {
            const lane = rows.filter((r) => r.status === status);
            return <section key={status}>
              <BoardLaneHeading status={status} count={lane.length} />
              {lane.map((r) => (
                  <button
                    className="record"
                    key={r.id}
                    onClick={() => open(r.chat_id)}
                  >
                    <strong>{r.title}</strong>
                    {fields.filter((f) => f !== "title" && f !== "status").map((f) => (
                      <small className="meta" key={f}>{r[f as DisplayField]}</small>
                    ))}
                  </button>
                ))}
            </section>;
          })}
        </div>
      ) : cfg.layout === "list" ? (
        <div className="list">
          {rows.map((r) => (
            <button
              className="list-row"
              key={r.id}
              onClick={() => open(r.chat_id)}
            >
              <strong className="grow">{r.title}</strong>
              {fields
                .filter((f) => f !== "title")
                .map((f) => (
                  <small key={f}>{r[f as DisplayField]}</small>
                ))}
              <ChevronRight />
            </button>
          ))}
        </div>
      ) : (
        <div className="extension-table">
          <table>
            <thead>
              <tr>
                {fields.map((f) => (
                  <th key={f}>{f.replace("_", " ")}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  {fields.map((f) => (
                    <td key={f}>
                      {f === "title" ? (
                        <button
                          className="secondary"
                          onClick={() => open(r.chat_id)}
                        >
                          {r.title}
                        </button>
                      ) : (
                        r[f as DisplayField]
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
