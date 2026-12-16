import { CircleCheck, CircleHelp, Plug, Wrench } from "lucide-react";
import { useState } from "react";
import type { Provider } from "./types";
import { AgentSignIn } from "./AgentSignIn";
import { CommandStep } from "./CommandStep";
import { ProviderConnectionTest } from "./ProviderConnectionTest";
import "./provider-inventory.css";

const builtinMarks = new Set(["claude", "codex", "copilot"]);

export function ProviderInventory({ providers, disabledIds, busy, setEnabled, refresh, justConnected, tested }: {
  providers:Provider[]; disabledIds:string[]; busy:boolean; setEnabled:(id:string, enabled:boolean)=>Promise<void>;
  refresh:()=>void; justConnected?:string; tested?:(id:string)=>void
}) {
  const [changing,setChanging] = useState<{id:string;enabled:boolean}>();
  async function toggle(id:string, enabled:boolean) {
    setChanging({id,enabled});
    try { await setEnabled(id,enabled); }
    finally { setChanging(undefined); }
  }
  return <ul className="provider-inventory" aria-label="Local coding clients">
    {providers.map(provider => {
      const disabled = changing?.id === provider.id ? !changing.enabled : disabledIds.includes(provider.id);
      const unknown = provider.status === "unknown";
      const label = provider.custom
        ? provider.available ? "Registered" : "Unsupported host"
        : provider.auth_recovery ? "Reconnect" : unknown ? "Status unknown" : provider.available ? "Ready" : provider.status === "signed_out" ? "Sign in required" : "Setup needed";
      const StatusIcon = provider.auth_recovery ? Wrench : unknown ? CircleHelp : provider.available ? CircleCheck : Wrench;
      const canTest = !!provider.connection_test && !provider.custom && (!provider.auth_recovery || !!provider.registry_id);
      const detail = provider.detail || (provider.registry_id ? ["ACP registry",provider.version].filter(Boolean).join(" · ") : provider.reason || provider.status);
      return <li key={provider.id}>
        {builtinMarks.has(provider.id) && !provider.custom
          ? <span aria-hidden="true" className={"provider-mark provider-mark-" + provider.id} />
          : <Plug className="provider-mark" aria-hidden="true" />}
        <div className="provider-description">
          <strong>{provider.name || provider.id}</strong>
          {disabled ? <p>Disabled in this workspace</p> : provider.auth_recovery || (provider.status === "signed_out" && provider.signin_action) ? <AgentSignIn provider={provider} refresh={refresh}/> :
            provider.setup_action ? <CommandStep title={"Set up " + (provider.name || provider.id)} action={provider.setup_action} onSuccess={refresh}/> :
            detail && String(detail).toLowerCase() !== label.toLowerCase() ? <p>{String(detail)}</p> : null}
        </div>
        <div className="provider-controls">
          {!disabled && <span className="provider-status"><StatusIcon aria-hidden="true" />{label}</span>}
          <input type="checkbox" role="switch" aria-label={"Enable " + (provider.name || provider.id)}
            checked={!disabled} disabled={busy || !!changing} onChange={e => void toggle(provider.id,e.target.checked)}/>
        </div>
        {((canTest && !disabled) || provider.registry_id) &&
          <ProviderConnectionTest id={provider.id} registryId={provider.registry_id} canTest={canTest && !disabled}
            checkOnConnect={!disabled && provider.id===justConnected} onAutoCheck={()=>tested?.(provider.id)} onChecked={refresh}/>}
      </li>;
    })}
  </ul>;
}
