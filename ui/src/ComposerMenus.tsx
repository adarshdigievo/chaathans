import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";
import { AppWindow, Check, ChevronDown, FilePlus2, Info, MessagesSquare, Paperclip, Search } from "lucide-react";
import { AgentMark } from "./AgentMark";
import { Dialog } from "./controls";
import { asText, providerName, type OptionChoice, type Provider } from "./types";
import { useProviderOptions } from "./useProviderOptions";
import type { AgentSelection } from "./chatFiles";

export function AttachMenu({busy, chooseFiles, chooseChat, hasChats}:{busy:boolean;chooseFiles:()=>void;chooseChat:()=>void;hasChats:boolean}) {
  const menu=useRef<HTMLDetailsElement>(null);
  const close=()=>{if(menu.current)menu.current.open=false;};
  useEffect(()=>{
    function outside(e:PointerEvent){if(!menu.current?.contains(e.target as Node))close();}
    document.addEventListener("pointerdown",outside);
    return ()=>document.removeEventListener("pointerdown",outside);
  },[]);
  function item(action:()=>void){close();menu.current?.querySelector("summary")?.focus();action();}
  return <details ref={menu} className="compose-attach" onKeyDown={e=>{if(e.key==="Escape" && menu.current?.open){e.preventDefault();e.stopPropagation();close();menu.current.querySelector("summary")?.focus();}}}>
    <summary aria-label="Attach" title="Attach"><Paperclip size={17}/></summary>
    <div className="attach-options">
      <button type="button" disabled={busy} onClick={()=>item(chooseFiles)}><FilePlus2/>Attach files…</button>
      <button type="button" onClick={()=>item(()=>window.dispatchEvent(new Event("chaathans:open-appshot")))}><AppWindow/>Capture a window…</button>
      {hasChats && <button type="button" onClick={()=>item(chooseChat)}><MessagesSquare/>Add related chats</button>}
    </div>
  </details>;
}

export interface ModelDefaults { provider?:string; model?:string; effort?:string }

interface AgentControlProps {
  providers:Provider[]; provider:string; selection:AgentSelection;
  fullAccess?: boolean; openAgentSetup?: () => void; defaults?: ModelDefaults;
  onSelection:(id:string,value:AgentSelection,names:AgentSelection)=>Promise<void>; displayEffort?:string | null; savedSelections?:Record<string,AgentSelection>;
}

export function ComposerAgentMenu({providers,provider,selection,onSelection,defaults,displayEffort,savedSelections,fullAccess,steering,steeringModel,openAgentSetup}:AgentControlProps & {steering?:boolean;steeringModel?:string}) {
  const [open,setOpen]=useState(false);
  const trigger=useRef<HTMLButtonElement>(null);
  const activeProvider=providers.find(p=>p.id===provider && p.available && !p.custom);
  const model=selection.model || steeringModel || (defaults?.provider === provider ? defaults.model : undefined);
  const {displayModel,efforts,defaultEffort,effortsKnown}=useProviderOptions(activeProvider,model || "");
  const name=provider ? providerName(providers,provider) : "Choose agent";
  const offeredEffort=efforts.find(choice=>choice.value===displayEffort || choice.name===displayEffort);
  const unavailableEffort=displayEffort && !steering && effortsKnown && !offeredEffort;
  const effort=displayEffort===null ? undefined : offeredEffort?.name || (unavailableEffort ? defaultEffort : displayEffort || defaultEffort);
  const description=[displayModel || model, effort].filter(Boolean).join(" · ");
  return <><button ref={trigger} type="button" aria-label={"Coding agent: "+name} aria-expanded={open} aria-haspopup="dialog"
    title={[name, description, unavailableEffort && "This model uses its default reasoning effort", "Choose agent and model"].filter(Boolean).join(" · ")} aria-description={description || undefined} className="compose-agent-trigger" onClick={event=>{event.currentTarget.focus();setOpen(true);}}>
    <AgentMark id={provider}/><span className="compose-model-name">{displayModel || model || (provider ? "Default model" : name)}</span>
    {effort && <span className="compose-effort" title="Reasoning effort">{effort}</span>}
    <ChevronDown size={13} aria-hidden="true"/></button>
    {open && <AgentDialog anchor={trigger.current} openAgentSetup={openAgentSetup} defaults={defaults} providers={providers} provider={provider}
      selection={selection} savedSelections={savedSelections} fullAccess={fullAccess} onSelection={onSelection} close={()=>setOpen(false)}/>}
  </>;
}

function matchesModel(model: OptionChoice, provider: string, query: string) {
  return [provider, model.group, model.name, model.value, model.description].join(" ").toLowerCase().includes(query);
}

function AgentDialog({providers,provider,selection,onSelection,defaults,savedSelections,fullAccess,close,anchor,openAgentSetup}:AgentControlProps & {close:()=>void;anchor:HTMLElement|null}) {
  const [id,setId]=useState(provider),[model,setModel]=useState(selection.model||""),[effort,setEffort]=useState(selection.effort||""),[query,setQuery]=useState("");
  const [saving, setSaving] = useState(false), [error, setError] = useState("");
  const [modelHelp, setModelHelp] = useState(false);
  const helpId = useId();
  const statusPrefix=useId();
  const container=useRef<HTMLDivElement>(null);
  const chosen=providers.find(p=>p.id===id);
  const account=chosen?.allowance_account;
  const effortByModel = useRef(new Map<string,string>());
  const previousAccount=useRef({id,account});
  useLayoutEffect(()=>{
    if (previousAccount.current.id===id && previousAccount.current.account && previousAccount.current.account!==account) {
      effortByModel.current.clear();
      setModel("");
      setEffort("");
    }
    previousAccount.current={id,account};
  },[id,account]);
  const inheritedModel = defaults?.provider === id ? defaults.model : undefined;
  const effectiveModel=model || inheritedModel || "";
  const catalog=useProviderOptions(chosen,effectiveModel);
  const [nativeByAgent,setNativeByAgent]=useState<Record<string,Record<string,string>>>({[provider]:selection.native_options ?? {}});
  const nativeOptions=nativeByAgent[id] ?? savedSelections?.[id]?.native_options ?? {};
  const knownModels:OptionChoice[]=catalog.loading && effectiveModel && !catalog.models.some(m=>m.value===effectiveModel)
    ? [{value:effectiveModel,name:effectiveModel}, ...catalog.models] : catalog.models;
  const term=query.trim().toLowerCase();
  const models=knownModels.filter(m=>matchesModel(m,providerName(providers,id),term));
  const efforts=catalog.loadingEfforts && effort && !catalog.efforts.some(e=>e.value===effort)
    ? [{value:effort,name:effort}, ...catalog.efforts] : catalog.efforts;
  const showEfforts=chosen?.available && !chosen.custom;
  const settingKeys=Array.from(new Set([...catalog.ordinarySettings.map(o=>o.id), ...Object.keys(nativeOptions)]));
  const missingModel=!!model && catalog.reportedModels && !catalog.models.some(m=>m.value===model);
  const selectedEffort=catalog.effortsKnown && !efforts.some(e=>e.value===effort) ? "" : effort;
  const needsSetup = chosen?.available === false && chosen.status !== "unknown" && !!openAgentSetup;
  const modelName = knownModels.find(m => m.value === inheritedModel)?.name || inheritedModel || catalog.configuredName || (!model && catalog.displayModel);
  const defaultLevel = defaults?.provider === id && (!model || model === inheritedModel) ? defaults.effort : undefined;
  const defaultName = efforts.find(e=>e.value === defaultLevel)?.name || defaultLevel || catalog.defaultEffort;
  usePickerPosition(container,anchor);
  useLayoutEffect(()=>{
    container.current?.querySelector('.picker-providers [aria-pressed="true"]')?.scrollIntoView({block:"nearest",inline:"nearest"});
  },[id, providers.length]);
  function chooseModel(value:string, chosenId=id) {
    effortByModel.current.set(JSON.stringify([id, model]), selectedEffort);
    const saved=savedSelections?.[chosenId];
    setId(chosenId);
    setModel(value);
    setEffort(effortByModel.current.get(JSON.stringify([chosenId, value])) ?? (value===saved?.model ? saved?.effort || "" : ""));
    if (chosenId!==id) setQuery("");
  }
  async function apply() {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      await onSelection(id,{model:model||undefined,effort:selectedEffort||undefined, native_options:Object.keys(nativeOptions).length ? nativeOptions : undefined}, {
        model: catalog.models.find(choice => choice.value === model)?.name?.trim().slice(0,240) || undefined,
        effort: efforts.find(choice => choice.value === selectedEffort)?.name?.trim().slice(0,240) || undefined,
      });
      close();
    } catch (e) {
      setError(asText(e));
      setSaving(false);
    }
  }
  return <Dialog title="Choose agent and model" onClose={close} closeDisabled={saving}>
    <div ref={container} className="composer-model-picker" onKeyDown={movePickerFocus} inert={saving || undefined}>
      <section className="picker-providers" aria-label="Coding agents"><h3>Agent</h3>{providers.map(p=>{
        const name=providerName(providers,p.id);
        const status=p.available===true ? "Available" : p.available===false && p.status!=="unknown" ? "Setup needed" : "Status unknown";
        const statusId=statusPrefix+"-"+p.id;
        return <button type="button" key={p.id} title={name + " · " + status} aria-label={name} aria-describedby={statusId} aria-pressed={id===p.id}
          onClick={()=>{
            if(id===p.id) return;
            const saved=savedSelections?.[p.id];
            chooseModel(saved?.model || "", p.id);
          }}>
          <AgentMark id={p.id}/><span>{p.id==="copilot" && name==="GitHub Copilot" ? <><span className="provider-prefix">GitHub </span>Copilot</> : name}<small id={statusId} className="picker-provider-status">{status}</small></span>
        </button>;
      })}</section>
      <section className="picker-models" aria-label="Models">
        <label className="picker-search"><Search size={15}/><input type="search" data-dialog-focus aria-label="Find model" value={query} placeholder="Find a model…" onChange={e=>setQuery(e.target.value)}/></label>
        <div className="model-results">
          {!term && chosen && <>
            <div className="configured-model-row">
              <button type="button" aria-pressed={!model} aria-label="Use configured model" aria-description={modelName || undefined} onClick={()=>chooseModel("")}>
                <span>Use configured model{modelName && <small>{modelName}</small>}</span>{!model && <Check size={14}/>}
              </button>
              <button type="button" className="icon configured-model-info" aria-label="About the configured model"
                title="About the configured model" aria-expanded={modelHelp} aria-controls={helpId}
                onClick={()=>setModelHelp(value=>!value)}><Info size={14} aria-hidden="true"/></button>
            </div>
          </>}
          {models.map((m,index)=><Fragment key={m.value}>
            {m.group && models[index-1]?.group!==m.group && <h4 className="model-group">{m.group}</h4>}
            <button type="button" aria-pressed={m.value===model} title={m.description}
              aria-description={[m.group,m.description].filter(Boolean).join(" · ") || undefined}
              onClick={()=>chooseModel(m.value)}>{m.name}{m.value===model && <Check size={14}/>}</button>
          </Fragment>)}
          {term && providers.filter(p=>p.id!==id && p.available).map(p=><OtherModelMatches key={p.id} provider={p}
            name={providerName(providers,p.id)} query={term} model={savedSelections?.[p.id]?.model}
            choose={value=>chooseModel(value,p.id)}/>)}
          {missingModel && <p className="meta" role="status">This model is unavailable. Choose another model.</p>}
          {!models.length && <p className={"meta"+(term ? " model-search-empty" : "")} role="status">
            {!providers.length ? "Connect an agent in Settings → Agents." : id && !chosen ? "This agent was disconnected. Choose another agent." : term && !catalog.loading ? <>
              No matching models. { !missingModel && <>Selected: {catalog.displayModel || effectiveModel || "Configured model"}.</>}
              {" "}<button type="button" className="text-button" onClick={() => {
                setQuery(""); container.current?.querySelector<HTMLInputElement>("input[type=search]")?.focus();
              }}>Clear search</button>
            </> : catalog.detail}
          </p>}
        </div>
      </section>
      {(settingKeys.length>0 || showEfforts) && <div className="picker-options">
        {settingKeys.length>0 && <fieldset className="picker-settings"><legend>Agent settings</legend>
          {settingKeys.map(key=>{
            const setting=catalog.ordinarySettings.find(o=>o.id===key);
            return <label key={key}>{setting?.name || key}
              <select value={nativeOptions[key] || ""} onChange={e=>{
                const next={...nativeOptions};
                if (e.target.value) next[key]=e.target.value; else delete next[key];
                setNativeByAgent({...nativeByAgent,[id]:next});
              }}>
                <option value="">Agent default</option>
                {nativeOptions[key] && !setting?.choices.some(c=>c.value===nativeOptions[key]) && <option value={nativeOptions[key]}>{nativeOptions[key]} (unavailable)</option>}
                {setting?.choices.map(c=><option key={c.value} value={c.value}>{c.name}</option>)}
              </select>
            </label>;
          })}
        </fieldset>}
        {showEfforts && <fieldset className="picker-efforts"><legend>Reasoning effort</legend>
          {efforts.length===0 && <small className="meta" role="status">
            {catalog.loadingEfforts ? "Loading…" : catalog.effortsKnown ? "This model has no effort setting." : "No options reported."}
          </small>}
          {efforts.length>0 && [{value:"",name:"Default"},...efforts].map(choice=><label key={choice.value}><input type="radio"
            name={statusPrefix+"-effort"} aria-label={choice.name} aria-description={!choice.value ? defaultName : undefined} checked={selectedEffort===choice.value} onChange={()=>setEffort(choice.value)}/><span>{choice.name}{!choice.value && defaultName && <small>{defaultName}</small>}</span></label>)}
        </fieldset>}
      </div>}
    </div>
    {modelHelp && !term && chosen && <p id={helpId} className="configured-model-help meta" role="note">
      Uses the workspace default in Settings → Agents unless this project sets a model. If neither is set for this agent, it uses its own default.
    </p>}
    {id !== provider && fullAccess && <p className="meta">Changing agents resets Full access to {chosen?.registry_id ? "the agent’s default permissions" : "Auto"} for this chat.</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
    <div className="dialog-actions">
      <button type="button" className={needsSetup ? "secondary" : "primary"} disabled={!chosen || missingModel || saving} onClick={() => void apply()}>Use selection</button>
      {needsSetup && <button type="button" className="primary" disabled={saving} onClick={() => { close(); openAgentSetup(); }}>Open agent setup</button>}
    </div>
  </Dialog>;
}

function usePickerPosition(container:RefObject<HTMLDivElement|null>, anchor:HTMLElement|null) {
  useLayoutEffect(()=>{
    const dialog=container.current?.closest("dialog");
    if (!dialog || !anchor) return;
    function place() {
      if(!dialog || !anchor) return;
      const box=anchor.getBoundingClientRect();
      const margin=8, gap=6;
      const above=box.top-gap-margin, below=innerHeight-box.bottom-gap-margin;
      // Narrow pickers have a compact layout. Allow a wrapped heading above the composer.
      const minPickerHeight=innerWidth <= 540 ? 340 : 210;
      const opensBelow=below >= minPickerHeight;
      const compact=!opensBelow && above < minPickerHeight;
      const availableHeight=compact ? innerHeight-2*margin : opensBelow ? below : above;
      dialog.style.maxHeight=availableHeight+"px";
      dialog.style.left=Math.max(margin,Math.min(box.right-dialog.offsetWidth,innerWidth-dialog.offsetWidth-margin))+"px";
      // Native settings can require more height than the space beside the composer.
      const floating=compact || dialog.offsetHeight>Math.ceil(availableHeight);
      dialog.style.top=(floating ? (innerWidth <= 540 ? innerHeight-dialog.offsetHeight-margin : (innerHeight-dialog.offsetHeight)/2)
        : opensBelow ? box.bottom+gap : box.top-gap-dialog.offsetHeight)+"px";
    }
    place(); const observer=new ResizeObserver(place); observer.observe(anchor); observer.observe(dialog);
    window.addEventListener("resize",place); return ()=>{ observer.disconnect();window.removeEventListener("resize",place); };
  },[anchor,container]);
}

function movePickerFocus(event:KeyboardEvent<HTMLElement>) {
  if (event.altKey || event.metaKey || event.ctrlKey || event.nativeEvent.isComposing) return;
  const active=event.target as HTMLElement;
  const search=event.currentTarget.querySelector<HTMLInputElement>("input[type=search]");
  const rows=Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(".model-results button:not(.configured-model-info)"));
  const index=rows.indexOf(active as HTMLButtonElement);
  if (active!==search && index<0) {
    if (active.closest(".picker-providers") && event.key==="ArrowRight") {
      event.preventDefault();
      search?.focus();
    }
    return;
  }
  if (event.key==="ArrowDown" && rows.length) {
    event.preventDefault();
    rows[Math.min(index+1,rows.length-1)].focus();
  } else if (event.key==="ArrowUp" && index>=0) {
    event.preventDefault();
    (index>0 ? rows[index-1] : search)?.focus();
  } else if (event.key==="Enter" && active===search && rows.length) {
    event.preventDefault();
    rows[0].click();
  }
}


function OtherModelMatches({provider,name,query,model,choose}:{
  provider:Provider;name:string;query:string;model?:string;choose:(value:string)=>void;
}) {
  // Search previously reported registry choices. Selecting the agent itself starts its probe.
  const catalog=useProviderOptions(provider,model || "",false,!provider.registry_id);
  return <>
    {catalog.models.filter(item=>matchesModel(item,name,query)).map(item=>
      <button type="button" key={item.value} onClick={()=>choose(item.value)} title={item.description}>
        {item.name}<small>{[name,item.group].filter(Boolean).join(" · ")}</small>
      </button>)}
    {catalog.loading && <span className="meta catalog-pending" role="status">Loading {name}…</span>}
  </>;
}
