import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { CommandStep } from "./CommandStep";
import { api, asText, type Provider } from "./types";

export function AgentSignIn({provider, refresh, inInbox = false}: {provider:Provider; refresh:()=>void; inInbox?:boolean}) {
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const recovery = provider.auth_recovery;
  const action = provider.signin_action || (recovery ? {id:provider.id+".signin", command:recovery.command, runnable:false} : null);
  if (!action) return null;
  async function check() {
    setChecking(true);
    setError("");
    try {
      await api("/providers/" + encodeURIComponent(provider.id) + "/check-sign-in", "POST", {});
      refresh();
    } catch (err) {
      setError(asText(err));
    } finally {
      setChecking(false);
    }
  }
  return <div className="agent-signin" role="group" aria-label={"Reconnect " + (provider.name || provider.id)}>
    {!inInbox && <p>Sign in to use {provider.name || provider.id} on this computer.</p>}
    <CommandStep action={action} title={"Sign in to " + (provider.name || provider.id)} onSuccess={check}>
      <button type="button" disabled={checking} onClick={check}><RefreshCw aria-hidden="true" className={checking ? "spin" : undefined}/>{checking ? "Checking…" : "Check sign-in"}</button>
    </CommandStep>
    {error && <p role="alert" className="inline-error">{error}</p>}
  </div>;
}
