import { createContext, useContext, useEffect, useMemo, useRef, useSyncExternalStore } from "react";
import { api, asText, optionChoices, type ConfigOption, type OptionChoice, type Provider, type Preferences, type Run } from "./types";
interface Report {
  options: ConfigOption[];
  source: string;
  detail: string;
  resolvedModel?: string;
  effortsByModel?: Record<string, OptionChoice[]>;
}
interface Entry { family: string; value: Report; expires: number }

export const ModelHistory = createContext<Run[]>([]);
const cache = new Map<string, Entry>();
const pending = new Map<string, string>();
// Leave HTTP/1 connections free for opening chats and refreshing workspace state.
const warmupLimit = 2;
const waiting = new Map<string, () => void>();
const listeners = new Set<() => void>();
let revision = 0;
const snapshot = () => revision;
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
const option = (report: Report | undefined, category: string) => report?.options.find(item => item.category === category);
const keyFor = (family: string, model: string | null) => JSON.stringify([family, model]);
const familyFor = (provider: Provider | undefined, review: boolean) =>
  JSON.stringify([provider?.id, provider?.allowance_account, provider?.catalog_revision, provider?.available, provider?.status, review]);
function remember(key: string, entry: Entry) {
  cache.delete(key);
  cache.set(key, entry);
  if (cache.size > 48) cache.delete(cache.keys().next().value!);
}

// null is the model-list preview. An empty string asks ACP about the configured model.
function load(id: string, family: string, model: string | null, review: boolean, warmup: boolean) {
  const key = keyFor(family, model);
  if ((cache.get(key)?.expires ?? 0) > Date.now() || pending.has(key)) return;
  if (warmup && pending.size >= warmupLimit) {
    waiting.set(key, () => load(id, family, model, review, true));
    return;
  }
  // Opening the picker can start a queued model or effort request immediately.
  waiting.delete(key);
  const params = new URLSearchParams({review: String(review)});
  if (model === null) params.set("preview", "true");
  else params.set("model", model);
  pending.set(key, family);
  void api<Report>("/providers/" + encodeURIComponent(id) + "/options?" + params)
    .catch((error): Report => ({source: "unavailable", options: [], detail: asText(error)}))
    .then(report => {
      const failed = report.source === "unavailable";
      const value = failed ? cache.get(key)?.value ?? report : report;
      const entry = {family, value, expires: Date.now() + (failed ? 15_000 : 180_000)};
      remember(key, entry);
      const current = option(report, "model")?.currentValue;
      if (model === "" && report.source === "live" && typeof current === "string" && current)
        remember(keyFor(family, current), entry);
      pending.delete(key);
      revision++;
      listeners.forEach(listener => listener());
      while (pending.size < warmupLimit && waiting.size) {
        const [nextKey, start] = waiting.entries().next().value!;
        waiting.delete(nextKey);
        start();
      }
    });
}

function discover(provider: Provider, family: string, model: string, review: boolean, warmup = false) {
  load(provider.id, family, model, review, warmup);
  if (provider.id !== "codex" || !provider.available || !(provider.catalog_revision || provider.allowance_account) ||
      (review && provider.review === false)) return;
  const saved = provider.model_catalogs?.[review ? "review" : "writer"];
  const complete = (models?: OptionChoice[], efforts?: Record<string, OptionChoice[]>) =>
    !!models?.length && !!efforts && (!model || Object.hasOwn(efforts, model)) && models.every(m => Object.hasOwn(efforts, m.value));
  if (complete(saved?.models, saved?.efforts)) return;
  for (const entry of cache.values()) {
    if (entry.family === family && entry.value.source === "live" && entry.value.effortsByModel &&
        complete(optionChoices(option(entry.value, "model")), entry.value.effortsByModel)) return;
  }
  load(provider.id, family, null, review, warmup);
}

/** Start discovery once per signed-in account/adapter on first paint, even outside a chat. */
export function usePreloadModels(providers?: Provider[], preferences?: Preferences) {
  const warmed = useRef(new Set<string>());
  useEffect(() => {
    if (!providers || !preferences) return;
    const available = providers.filter(p => !p.custom && (!p.registry_id || p.id===preferences.provider)
      && (p.subscription_available ?? p.available));
    const writer = preferences.provider || available[0]?.id;
    available.sort((a, b) => Number(b.id === writer) - Number(a.id === writer));
    const current = new Set<string>();
    for (const provider of available) {
      const family = familyFor(provider, false);
      const model = writer === provider.id ? preferences.model || "" : "";
      const key = keyFor(family, model);
      current.add(key);
      current.add(keyFor(family, null));
      // A mounted composer may already be discovering a draft-specific model.
      if (warmed.current.has(key) || (!model && [...pending.values()].includes(family))) continue;
      discover(provider, family, model, false, true);
    }
    for (const key of waiting.keys()) if (!current.has(key)) waiting.delete(key);
    warmed.current = current;
  }, [providers, preferences?.provider, preferences?.model]);
}

function previousOptions(runs: Run[], id: string, model: string, review: boolean) {
  let catalog: ConfigOption | undefined;
  if (!id) return {catalog, effort: undefined};
  for (const run of runs) {
    if (run.provider !== id || !run.options?.length || !!run.review_of !== review ||
        (run.credential_source && run.credential_source !== "subscription")) continue;
    const models = run.options.find(o => o.category === "model");
    catalog ??= models;
    if (model ? (models?.currentValue ?? run.model) === model : !run.model)
      return {catalog, effort: run.options.find(o => o.category === "thought_level")};
  }
  return {catalog, effort: undefined};
}

export function useProviderOptions(provider: Provider | undefined, model: string, review = false, probe = true) {
  const id = provider?.id ?? "";
  const family = familyFor(provider, review);
  const version = useSyncExternalStore(subscribe, snapshot);
  const runs = useContext(ModelHistory);
  const historyId = provider?.catalog_revision || provider?.allowance_account || provider?.available === false ? "" : id;
  const history = useMemo(() => previousOptions(runs, historyId, model, review), [runs, historyId, model, review]);
  const saved = provider?.available ? provider.model_catalogs?.[review ? "review" : "writer"] : undefined;

  useEffect(() => {
    if (provider && probe) discover(provider, family, model, review);
  }, [id, family, model, review, probe]);

  return useMemo(() => {
    const exact = cache.get(keyFor(family, model))?.value;
    const fast = cache.get(keyFor(family, null))?.value;
    const provisional = fast?.source === "catalog" ? fast : undefined;
    const reports = Array.from(cache.values()).reverse().filter(e => e.family === family && e.value !== fast).map(e => e.value);
    const recent = reports.map(report => option(report, "model")).find(Boolean);
    const confirmed = exact && exact.source !== "unavailable";
    const modelOption = option(exact, "model");
    const reportedModel = modelOption?.currentValue;
    const modelPreview = recent ?? option(provisional, "model");
    const offeredModels = confirmed ? optionChoices(modelOption) :
      modelPreview ? optionChoices(modelPreview) : saved?.models ?? optionChoices(history.catalog);
    // An exact version can select a native alias. Keep the user's version pin
    // when they reopen settings or change effort without changing the model.
    const alias = model && exact?.resolvedModel === reportedModel && exact?.resolvedModel
      ? offeredModels.find(choice => choice.value === reportedModel) : undefined;
    const models = alias ? [{...alias, value:model, name:alias.name + " (pinned)"}, ...offeredModels] : offeredModels;
    // Model lists can advertise each model's efforts before a model-specific session opens.
    // A concrete empty list means the model does not offer an effort selector.
    const preview = reports.find(report => report.effortsByModel)?.effortsByModel?.[model] ??
      provisional?.effortsByModel?.[model] ?? saved?.efforts[model];
    const matchesSelection = !model || reportedModel === model || !!alias || (!reportedModel && preview === undefined);
    const confirmedEfforts = confirmed && matchesSelection;
    const efforts = confirmedEfforts ? optionChoices(option(exact, "thought_level")) : preview ?? optionChoices(history.effort);
    const effortsKnown = !!confirmedEfforts || preview !== undefined || !!history.effort;
    const current = model || (exact?.source === "live" ? reportedModel : saved?.default_model);
    const displayModel = alias?.name || (typeof current === "string" ? models.find(m => m.value === current)?.name || current : undefined);
    const level = exact?.source === "live" && matchesSelection ? option(exact,"thought_level")?.currentValue : undefined;
    const defaultEffort = typeof level === "string" && level ? efforts.find(choice=>choice.value===level)?.name || level : undefined;
    const loading = !!id && !exact && (probe || pending.has(keyFor(family, model)));
    const modeSettings = (exact?.options ?? []).flatMap(setting => {
      if (!setting.id || !["mode", "permissions"].includes(setting.category ?? "") ||
          !["select", "legacy_mode"].includes(setting.type ?? "")) return [];
      const choices = optionChoices(setting);
      return choices.length ? [{id: setting.id, name: setting.name || setting.id, description: setting.description,
        current: choices.find(c => c.value === setting.currentValue)?.name, choices}] : [];
    });
    const ordinarySettings = (exact?.options ?? []).flatMap(o =>
      o.id && o.type === "select" && !["model","thought_level","permissions","mode"].includes(o.category ?? "") &&
      !["permissions","mode","allow_all"].includes(o.id)
        ? [{id:o.id,name:o.name || o.id,description:o.description,choices:optionChoices(o)}] : []);
    const configured = option(cache.get(keyFor(family, ""))?.value, "model")?.currentValue ?? saved?.default_model;
    const configuredName = typeof configured === "string" ? models.find(m=>m.value===configured)?.name || configured : undefined;
    return {ordinarySettings, models, efforts, configuredName, displayModel, defaultEffort, modeSettings, unavailable: exact?.source === "unavailable",
      live: exact?.source === "live", reportedModels: exact?.source === "live" && !!option(exact, "model"), loading,
      effortsKnown, loadingEfforts: loading && !effortsKnown,
      detail: id ? exact?.detail ?? "Loading choices from the agent…" : "Choose an available agent to see its choices."};
  }, [id, family, model, history, saved, version, probe]);
}
