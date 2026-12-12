import { useEffect, useRef, useState } from "react";
import { api, asText, RequestError } from "./types";

interface AuthMethod { id:string; name:string; description?:string; type?:string }
interface Connection { protocol:number; models:number; requires_auth?:boolean; auth_methods?:AuthMethod[] }

export function ProviderConnectionTest({ id, sha256, registryId, canTest=true, onChecked, checkOnConnect=false, onAutoCheck }: {
  id: string;
  sha256?: string;
  registryId?: string;
  canTest?: boolean;
  onChecked?: () => void;
  checkOnConnect?: boolean;
  onAutoCheck?: () => void;
}) {
  const [busy, setBusy] = useState<"test"|"auth"|"disconnect"|null>(null);
  const [result, setResult] = useState<Connection>();
  const [error, setError] = useState("");
  const [retryTest, setRetryTest] = useState(false);
  const testButton = useRef<HTMLButtonElement>(null);
  const started = useRef(false);

  async function check(authMethod?:string) {
    if (busy) return;
    setBusy(authMethod ? "auth" : "test");
    setError("");
    setRetryTest(false);
    if (!authMethod) setResult(undefined);
    try {
      const route = "/providers/" + encodeURIComponent(id);
      const reply = authMethod
        ? await api<Connection>(route+"/authenticate","POST",{method_id:authMethod})
        : await api<Connection>(route+"/test-connection" + (sha256 ? "?sha256="+encodeURIComponent(sha256) : ""), "POST");
      setResult(reply);
      onChecked?.();
    } catch (e) {
      setRetryTest(!authMethod);
      setError(e instanceof RequestError && e.status === 0
        ? (authMethod ? "Sign-in could not be confirmed. Test the connection to check its status."
          : "The workspace service could not be reached. Retry the connection when it is available.")
        : asText(e));
    } finally {
      setBusy(null);
    }
  }

  async function disconnect() {
    if (busy || !registryId) return;
    setBusy("disconnect");
    setError("");
    try {
      await api("/acp-registry/" + encodeURIComponent(registryId) + "/connection", "DELETE");
      onChecked?.();
    } catch (e) {
      setError(e instanceof RequestError && e.status === 0
        ? "Disconnect could not be confirmed. Refresh clients to check whether the agent is still connected."
        : asText(e));
    } finally {
      setBusy(null);
    }
  }

  useEffect(() => {
    if (!checkOnConnect) { started.current = false; return; }
    if (started.current || !canTest) return;
    started.current = true;
    testButton.current?.focus();
    onAutoCheck?.();
    void check();
  }, [checkOnConnect, canTest]);

  return <div className="provider-connection">
    <div className="provider-connection-actions">
      {canTest && <button type="button" ref={testButton} className="secondary" disabled={!!busy} onClick={()=>void check()}
        title="Open an empty ACP session without sending a message.">
        {busy==="test" ? "Testing…" : retryTest ? "Retry connection" : "Test connection"}
      </button>}
      {registryId && <button type="button" className="secondary" disabled={!!busy} onClick={()=>void disconnect()}>
        {busy==="disconnect" ? "Disconnecting…" : "Disconnect"}
      </button>}
    </div>
    {result && !result.requires_auth && <span role="status">Connected · ACP v{result.protocol}
      {result.models > 0 && ` · ${result.models} ${result.models === 1 ? "model" : "models"}`}
    </span>}
    {result?.requires_auth && <section className="registry-auth" aria-label="Agent sign-in">
      <strong role="status">{busy==="auth" ? "Signing in…" : "Sign-in required"}</strong>
      {result.auth_methods?.length ? result.auth_methods.map(method=><div key={method.id}>
        {method.type==="agent"
          ? <button type="button" className="secondary" disabled={!!busy} onClick={()=>void check(method.id)}>{method.name || "Sign in"}</button>
          : <strong>{method.name}</strong>}
        {method.description && <p>{method.description}</p>}
      </div>) : <p>Sign in with the agent’s CLI, then test the connection again.</p>}
    </section>}
    {error && <span className="provider-connection-error" role="alert">{error}</span>}
  </div>;
}
