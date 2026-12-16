import { DestinationField, projectChoices } from "./DestinationField";
import { useEffect, useState } from "react";
import "./registered-adapters.css";
import { DisclosureSummary } from "./controls";
import { ProviderConnectionTest } from "./ProviderConnectionTest";
import { api, asText, type Project } from "./types";

type RecordItem = {
  id: string;
  name: string;
  path: string;
  argv: string[];
  sha256: string;
  project_id: string | null;
  reported?: {
    protocol: number;
    agent: { name?: string; version?: string };
    prompt: Record<string, boolean>;
    mcp?: Record<string, boolean>;
    load_session: boolean;
    steering: boolean;
  };
};
type Listing = { adapters: RecordItem[]; supported: boolean };
type Inventory = {
  entries: { path: string; status: string; detail: string }[];
  revision: string;
  portable: number;
  inspected: number;
};

export function RegisteredAdapters({
  projects,
  changed,
}: {
  projects: Project[];
  changed: () => void;
}) {
  const [data, setData] = useState<Listing | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const [name, setName] = useState(""),
    [path, setPath] = useState(""),
    [args, setArgs] = useState(""),
    [scope, setScope] = useState(""),
    [trust, setTrust] = useState(false);
  useEffect(() => {
    let active = true;
    api<Listing>("/registered-adapters")
      .then((r) => {
        if (active) setData(r);
      })
      .catch((e) => {
        if (active) setError(asText(e));
      });
    return () => {
      active = false;
    };
  }, []);
  async function act(work: () => Promise<void>) {
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      await work();
    } catch (e) {
      setError(asText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="registered-adapters">
      <details className="settings-group">
        <DisclosureSummary><span className="section-summary"><strong>Registered ACP adapters</strong>
          <small>Connect an agent using its local executable.</small></span></DisclosureSummary>
        <p className="meta">
          Connect a self-contained, local ACP v1 executable. You approve each
          foreground turn. Its tools can read a filtered project copy. The
          sandbox blocks network access and changes to your project.
        </p>
        {data && !data.supported && (
          <p role="status">
            On macOS, launching an adapter requires sandbox-exec. On Linux, Bubblewrap must be able to create private namespaces.
          </p>
        )}
        {data?.adapters.map((row) => (
          <div key={row.id} className="record">
            <strong>{row.name}</strong> ·{" "}
            {projects.find((p) => p.id === row.project_id)?.name ||
              (row.project_id ? "Former project" : "Workspace")}
            <pre>{JSON.stringify([row.path, ...row.argv])}</pre>
            <small className="meta">SHA-256 {row.sha256}</small>
            {row.reported ? (
              <p className="meta">
                ACP v{row.reported.protocol} · {row.reported.agent.name}{" "}
                {row.reported.agent.version}
                {" · Reported inputs: text" +
                  Object.entries(row.reported.prompt)
                    .filter(([, yes]) => yes)
                    .map(([key]) => ", " + key)
                    .join("")}
                {" · Steering " +
                  (row.reported.steering ? "reported" : "unreported")}
                {" · Session reload " +
                  (row.reported.load_session ? "reported" : "unreported")}
                {Object.entries(row.reported.mcp || {}).some(
                  ([, yes]) => yes,
                ) &&
                  " · Advertised MCP transports " +
                    Object.entries(row.reported.mcp || {})
                      .filter(([, yes]) => yes)
                      .map(([name]) => name)
                      .join(", ")}
                . This profile sends text and supported images, starts a fresh
                process with recent chat excerpts, and leaves MCP servers
                disconnected.
              </p>
            ) : (
              <p className="meta">
                Test the connection to see which features this adapter supports.
              </p>
            )}
            <div className="registered-actions">
            {data.supported && <ProviderConnectionTest id={row.id} sha256={row.sha256} onChecked={() => {
              api<Listing>("/registered-adapters").then(setData).catch((e) => setError(asText(e)));
            }}/>}
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={() =>
                act(async () => {
                  await api("/registered-adapters/" + row.id, "DELETE");
                  setData(await api<Listing>("/registered-adapters"));
                  await changed();
                })
              }
            >
              Remove {row.name}
            </button>
            </div>
          </div>
        ))}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void act(async () => {
              const argv = args.split("\n").filter(Boolean);
              await api("/registered-adapters", "POST", {
                name,
                executable: path,
                argv,
                scope: scope === "workspace" ? "workspace" : "project",
                project_id: scope === "workspace" ? null : scope,
                trusted: trust,
              });
              setData(await api<Listing>("/registered-adapters"));
              setTrust(false);
              setPath("");
              setName("");
              setArgs("");
              setScope("");
              await changed();
            });
          }}
        >
          <label className="field">
            Adapter name
            <input
              required
              maxLength={120}
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setTrust(false);
              }}
            />
          </label>
          <label className="field">
            Installed executable
            <input
              required
              value={path}
              placeholder="/opt/tools/reviewer"
              onChange={(e) => {
                setPath(e.target.value);
                setTrust(false);
              }}
            />
          </label>
          <label className="field">
            Arguments (one literal per line)
            <textarea
              value={args}
              rows={2}
              placeholder={"--mode\nreview"}
              onChange={(e) => {
                setArgs(e.target.value);
                setTrust(false);
              }}
            />
          </label>
          <div className="adapter-preview"><strong>{path || args ? "Command preview" : "Example command"}</strong>
            <code>{[path || (args ? "…" : "/opt/tools/reviewer"), ...(args || path ? args.split("\n").filter(Boolean) : ["--mode","review"])]
              .map(part => /^[a-zA-Z0-9_./:=+-]+$/.test(part) ? part : JSON.stringify(part)).join(" ")}</code>
          </div>
          <DestinationField label="Trusted scope" required value={scope} change={value=>{setScope(value);setTrust(false);}}
            groups={[{choices:[{id:"",name:"Choose a scope"},{id:"workspace",name:"Workspace · every chat"}]},
              {label:"Projects",choices:projectChoices(projects)}]}/>
          <label>
            <input
              type="checkbox"
              checked={trust}
              onChange={(e) => setTrust(e.target.checked)}
            />{" "}
            I trust this executable and its arguments in this scope.
          </label>
          <button
            className="secondary"
            type="submit"
            disabled={busy || !trust || !scope || !name.trim() || !path.trim()}
          >
            Register adapter
          </button>
        </form>
      </details>
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

export function PortableImport({ projects, changed, onDraft }: {projects: Project[]; changed: () => void; onDraft?: (text:string, project?:string) => void}) {
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [source, setSource] = useState(""),
    [target, setTarget] = useState(""),
    [migration, setMigration] = useState<Inventory | null>(null),
    [result, setResult] = useState(""),
    [feature, setFeature] = useState(""), [sourceFile, setSourceFile] = useState("");
  async function act(work: () => Promise<void>) {
    if (busy) return;
    setError("");
    setResult("");
    setBusy(true);
    try {
      await work();
    } catch (e) {
      setError(asText(e));
    } finally {
      setBusy(false);
    }
  }
  return <section className="registered-adapters">
      <details className="settings-group">
        <DisclosureSummary><span className="section-summary"><strong>Import from another agent</strong>
          <small>Bring in skills and tool connections from a local plugin.</small></span></DisclosureSummary>
        <p className="meta">
          Reuse skills and MCP servers from an existing local plugin, such as OpenClaw or Hermes. Review the files before importing. Imported items start disabled.
        </p>
        <label className="field">
          Local plugin folder
          <input
            value={source}
            onChange={(e) => {
              setSource(e.target.value);
              setFeature("");
              setSourceFile("");
              setMigration(null);
              setResult("");
            }}
          />
        </label>
        <label className="field">
          Import into
          <select
            value={target}
            onChange={(e) => {
              setTarget(e.target.value);
              setMigration(null);
            }}
          >
            <option value="">Workspace</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className="secondary"
          disabled={busy || !source.trim()}
          onClick={() =>
            act(async () => {
              setMigration(
                await api<Inventory>("/portable-migration", "POST", {
                  path: source,
                  project_id: target || null,
                }),
              );
            })
          }
        >
          Inspect portable files
        </button>
        {migration && (
          <>
            <p>
              {migration.portable} of {migration.inspected} inspected entries
              can be imported.
            </p>
            <ul>
              {migration.entries.map((entry, i) => (
                <li key={i}>
                  <code>{entry.path}</code> ·{" "}
                  {entry.status === "portable"
                    ? entry.detail
                    : "Skipped · " + entry.detail}
                </li>
              ))}
            </ul>
            <p className="meta">
              Counts cover skill files, individual MCP definitions and other
              top-level entries. Skipped directories and host manifests are
              counted once each. New skills and MCP servers start disabled.
            </p>
            <button
              type="button"
              className="secondary"
              disabled={busy || !migration.portable}
              onClick={() =>
                act(async () => {
                  await api("/portable-migration", "POST", {
                    path: source,
                    project_id: target || null,
                    revision: migration.revision,
                  });
                  setResult(
                    "Imported " +
                      migration.portable +
                      " portable entries. Manage them in Extensions.",
                  );
                  setMigration(null);
                  await changed();
                })
              }
            >
              Import reviewed entries
            </button>
            {onDraft && <div className="field">
              <label>Feature to adapt<input value={feature} maxLength={1600} placeholder="e.g. Its release checklist"
                onChange={e=>setFeature(e.target.value)}/></label>
              <label>Source file (optional)<input value={sourceFile} maxLength={500} placeholder="src/command.ts"
                onChange={e=>setSourceFile(e.target.value)}/></label>
              <small className="meta">Review the README, license and any source excerpt in your chat draft before sending.</small>
              <button className="secondary" disabled={busy || !feature.trim()} onClick={() => void act(async () => {
                const {draft} = await api<{draft:string}>("/portable-migration/draft","POST",{
                  path:source, project_id:target || null, feature, revision:migration.revision, source_file:sourceFile.trim() || undefined,
                });
                onDraft(draft,target || undefined);
              })}>Draft an adaptation</button>
            </div>}
          </>
        )}
        {result && <p role="status">{result}</p>}
      </details>
    {error && <p className="inline-error" role="alert">{error}</p>}
  </section>;
}
