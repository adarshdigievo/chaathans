import { useEffect, useState } from "react";
import { ExternalLink, RefreshCw, Search } from "lucide-react";
import { Dialog } from "./controls";
import { api, asText, RequestError, type Provider } from "./types";
import "./agent-registry.css";

interface Agent {
  id: string;
  name: string;
  version: string;
  description: string;
  website?: string;
  repository?: string;
  distribution: "npx" | "uvx" | "binary" | null;
  source: string;
  available: boolean;
  detail: string;
  provider_id: string | null;
  connected_version?: string | null;
  builtin: boolean;
}

interface Catalog { agents: Agent[]; fetched_at: number; stale: boolean; detail: string }

function website(agent: Agent) {
  for (const url of [agent.website, agent.repository]) {
    if (url && /^https:\/\//i.test(url)) return url;
  }
}

function sourceLabel(agent: Agent) {
  if (agent.distribution!=="binary" || !URL.canParse(agent.source)) return agent.source;
  const url = new URL(agent.source);
  return url.host+" / "+url.pathname.split("/").pop();
}

export function AgentRegistry({providers, close, connected}: {
  providers:Provider[]; close:()=>void; connected:(providerId:string)=>void
}) {
  const [catalog, setCatalog] = useState<Catalog>();
  const [query, setQuery] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [connecting, setConnecting] = useState("");
  const [failure, setFailure] = useState<{id:string; message:string}>();

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError("");
    api<Catalog>("/acp-registry" + (refresh ? "?refresh=true" : ""))
      .then(value => {
        if (!active) return;
        setCatalog(value);
        setFailure(undefined);
      })
      .catch(error => {
        if (active) setLoadError(error instanceof RequestError && error.status === 0
          ? "The workspace service could not be reached. Choose Refresh to load the registry again."
          : asText(error));
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [refresh]);

  async function connect(agent: Agent) {
    if (connecting) return;
    setConnecting(agent.id);
    setFailure(undefined);
    try {
      const result = await api<{provider_id:string}>("/acp-registry/"+encodeURIComponent(agent.id)+"/connect",
        "POST", {version:agent.version});
      connected(result.provider_id);
    } catch (error) {
      setFailure({id:agent.id, message:error instanceof RequestError && error.status === 0
        ? "Installation could not be confirmed. Refresh the registry to check whether the agent was added."
        : asText(error)});
    } finally {
      setConnecting("");
    }
  }

  const term = query.trim().toLowerCase();
  const results = (catalog?.agents ?? []).filter(agent =>
    [agent.name, agent.id, agent.description].some(value => value?.toLowerCase().includes(term)));
  return <Dialog title="ACP agent registry" onClose={close}>
    <section className="agent-registry">
      <p className="meta">Connecting an agent from the <a href="https://agentclientprotocol.com/get-started/registry" target="_blank" rel="noreferrer">official ACP registry</a> runs it as your user. It can access the network and local files, including credentials your user can read.</p>
      <div className="registry-toolbar">
        <label className="list-search"><Search size={16} aria-hidden="true"/>
          <input type="search" aria-label="Search agents" placeholder="Search agents…" data-dialog-focus
            value={query} onChange={event=>setQuery(event.target.value)}/>
        </label>
        <button type="button" className="secondary" disabled={loading || !!connecting} onClick={()=>setRefresh(n=>n+1)}>
          <RefreshCw aria-hidden="true"/>Refresh
        </button>
      </div>
      {loading && <p role="status" className="meta">{catalog ? "Refreshing registry…" : "Loading registry…"}</p>}
      {loadError && <p role="alert" className="inline-error">{loadError}</p>}
      {catalog?.stale && <p role="status" className="meta">{catalog.detail || "Showing the last downloaded registry."}</p>}
      {catalog && !results.length && <p role="status">{term ? "No matching agents." : "The registry is empty."}</p>}
      {!!results.length && <ul className="registry-results" aria-label="Registry agents">
        {results.map(agent=>{
          const url=website(agent);
          const upgrade=!!agent.connected_version && agent.connected_version!==agent.version;
          const repair=!!agent.provider_id && providers.some(p=>p.id===agent.provider_id && p.available===false);
          const action=upgrade ? "Update" : repair ? "Reconnect" : "Connect";
          return <li key={agent.id} aria-label={agent.name}>
            <div className="registry-entry">
              <div className="registry-name"><strong>{agent.name}</strong>
                {agent.version && <small className="meta">{agent.version}</small>}
                {url && <a href={url} target="_blank" rel="noreferrer" title={agent.name+" website"} aria-label={agent.name+" website"}><ExternalLink aria-hidden="true"/></a>}
              </div>
              {agent.description && <p>{agent.description}</p>}
              {agent.distribution && agent.source && <small className="registry-source" title={agent.source}>
                {agent.distribution==="binary" ? "Binary" : agent.distribution} · {sourceLabel(agent)}
              </small>}
              {!agent.available && !agent.builtin && !agent.provider_id && <p className="meta">{agent.detail || "Unavailable on this host."}</p>}
              {failure?.id===agent.id && <p role="alert" className="inline-error">{failure.message}</p>}
            </div>
            {agent.builtin || (agent.provider_id && !upgrade && !repair) ? <span className="registry-status">{agent.builtin ? "Built in" : "Added"}</span> :
              <button type="button" className="secondary" disabled={!agent.available || !!connecting || loading}
                aria-label={action+" "+agent.name} onClick={()=>void connect(agent)}>
                {connecting===agent.id ? "Installing…" : action}
              </button>}
          </li>;
        })}
      </ul>}
    </section>
  </Dialog>;
}

