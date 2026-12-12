import { useEffect, useState } from "react";
import { Search } from "lucide-react";
import { api, asText } from "./types";
import { Dialog, Field } from "./controls";

type Status = {connected:boolean; enabled:boolean; storage:"system" | "session" | null; cleanup_pending?:boolean};
const path = "/builtins/serpapi";

export function SerpApiSettings({changed}: {changed:()=>void}) {
  const [state,setState]=useState<Status|null>(null);
  const [editing,setEditing]=useState(false),[key,setKey]=useState("");
  const [storage,setStorage]=useState("system"),[busy,setBusy]=useState(false),[error,setError]=useState("");
  useEffect(()=>{
    let open=true;
    api<Status>(path).then(s=>{if(open)setState(s);}).catch(e=>{if(open)setError(asText(e));});
    return ()=>{open=false};
  },[]);
  async function apply(request:()=>Promise<Status>){
    setBusy(true);setError("");
    try {setState(await request());setEditing(false);setKey("");changed();}
    catch(e){setError(asText(e));try {setState(await api<Status>(path));} catch { /* Keep the last known status. */ }}
    finally{setBusy(false);}
  }
  function close(){if(busy)return;setEditing(false);setKey("");setError("");}
  return <section aria-label="Built-in SerpApi search">
    <div className="section-head"><h3 className="extension-heading"><Search size={15}/>SerpApi search</h3>
    {state?.connected && <label className="extension-switch"><input type="checkbox" role="switch" aria-label="Enable SerpApi" disabled={busy}
      checked={state.enabled} onChange={e=>{const enabled=e.target.checked;setState({...state,enabled});void apply(()=>api<Status>(path+"?enabled="+enabled,"PATCH",{}));}}/>{state.enabled ? "Enabled" : "Disabled"}</label>}</div>
    <p className="extension-help">Connect SerpApi search to your agent. Only the search extension uses this key.</p>
    <div className="actions"><button className="secondary" disabled={busy || !state} onClick={()=>{setKey("");setError("");setStorage(state?.storage || "system");setEditing(true);}}>
      {state?.connected ? "Replace API key" : "Connect SerpApi"}</button>
      {state?.connected && <button className="secondary" disabled={busy} onClick={()=>void apply(()=>api<Status>(path,"DELETE"))}>Disconnect</button>}
      {state?.cleanup_pending && <button className="secondary" disabled={busy} onClick={()=>void apply(()=>api<Status>(path,"DELETE"))}>Remove saved key</button>}
      {state?.connected && <small className="meta">{state.storage==="session" ? "Key held for this host session." : "Key saved in the system credential store."}</small>}
    </div>
    {!editing && error && <p role="alert" className="inline-error">{error}</p>}
    {editing && <Dialog title="Connect SerpApi" onClose={close}><form onSubmit={e=>{e.preventDefault();void apply(()=>api<Status>(path,"PUT",{key,storage}));}}>
      <Field label="SerpApi API key"><input type="password" autoComplete="off" data-dialog-focus required maxLength={512}
        value={key} onChange={e=>setKey(e.target.value)}/></Field>
      <Field label="Keep key in"><select value={storage} onChange={e=>setStorage(e.target.value)}>
        <option value="system">System credential store</option><option value="session">This host session</option>
      </select></Field>
      <p className="meta">Saving runs one test search with this key. A successful search enables SerpApi for the next agent turn.</p>
      {error && <p className="inline-error" role="alert">{error}</p>}
      <div className="dialog-actions"><button type="button" disabled={busy} onClick={close}>Cancel</button>
        <button className="primary" type="submit" disabled={busy||!key.trim()}>{busy ? "Testing key…" : "Save and enable"}</button></div>
    </form></Dialog>}
  </section>;
}
