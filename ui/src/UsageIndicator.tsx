import { Gauge } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, type AllowanceReport, type AllowanceResult, type AllowanceWindow, type Provider } from "./types";
import { useComposerPopup } from "./useComposerPopup";
import "./usage-indicator.css";

const compactNames: Record<string, string> = {copilot: "Copilot", antigravity: "Antigravity"};
const windowNames: Record<string, string> = {
  five_hour: "5-hour", seven_day: "Weekly", seven_day_oauth_apps: "Weekly · OAuth apps",
  seven_day_opus: "Weekly · Opus", seven_day_sonnet: "Weekly · Sonnet",
  premium_interactions: "Premium requests", ai_credits: "AI credits", chat: "Chat", completions: "Completions",
};
const statusNames: Record<string, string> = { exhausted: "Limit reached", rejected: "Limit reached", warning: "Near limit",
  allowed_warning: "Near limit", allowed: "Available", unlimited: "Unlimited", disabled: "Disabled" };
const percent = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const credits = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const localTime = new Intl.DateTimeFormat(undefined, {month:"short", day:"numeric", hour:"numeric", minute:"2-digit"});
function share(w: AllowanceWindow) {
  const n = w.remaining_percent;
  return typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= 100 ? n : undefined;
}
function amount(n: number) {
  if (n > 0 && n < 0.1) return "<0.1% left";
  if (n < 100 && n > 99.9) return ">99.9% left";
  return percent.format(n) + "% left";
}
function windowLabel(w: AllowanceWindow, provider: string) {
  if (windowNames[w.name]) return windowNames[w.name];
  if (provider === "antigravity") return w.name;
  if (w.duration_minutes && w.name.includes("/")) {
    const source = w.name.split("/")[0];
    const minutes = w.duration_minutes;
    const label = minutes === 10080 ? "Weekly" : minutes % 1440 === 0 ? minutes / 1440 + "-day"
      : minutes % 60 === 0 ? minutes / 60 + "-hour" : minutes + "-minute";
    return source === "codex" ? label : source + " · " + label;
  }
  return w.name.replaceAll("_", " ").replace(/^codex\//, "");
}
function timestamp(seconds?: number) {
  if (!seconds || !Number.isFinite(seconds)) return "";
  const date = new Date(seconds * 1000);
  return Number.isFinite(date.getTime()) ? localTime.format(date) : "";
}
function resetLabel(seconds: number, now: number) {
  if (seconds <= now) return "Reset was " + timestamp(seconds);
  const minutes = Math.ceil((seconds - now) / 60);
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor(minutes % 1440 / 60);
  const remaining = minutes % 60;
  const until = days ? days + "d" + (hours ? " " + hours + "h" : "")
    : hours ? hours + "h" + (remaining ? " " + remaining + "m" : "") : minutes + "m";
  return "Resets in " + until + " · " + timestamp(seconds);
}
function staleReport(value: AllowanceResult, now: number) {
  return value.status === "stale" || !value.report || now - value.report.observed_at >= 180;
}
function currentWindow(w: AllowanceWindow, now: number) {
  return !w.resets_at || w.resets_at > now;
}
function compactValue(id: string, report: AllowanceReport, now: number) {
  const current = report.windows.filter(w => currentWindow(w, now));
  // A model group reaching its limit does not exhaust the whole account.
  if (id === "antigravity" && current.length > 1) {
    const shares = current.map(share).filter((n): n is number => n !== undefined);
    if (shares.length !== current.length) return "By model";
    const low = Math.min(...shares);
    const high = Math.max(...shares);
    if (percent.format(low) !== percent.format(high)) return percent.format(low) + "–" + percent.format(high) + "% left";
    return amount(low);
  }
  const account = current.filter(w => id === "claude" ? ["five_hour","seven_day","fiveHour","sevenDay"].includes(w.name)
    : id === "codex" ? w.name.startsWith("codex/") : true);
  if (account.some(w => share(w) == null && (w.status === "exhausted" || w.status === "rejected"))) return "Limit reached";
  const values = account.filter(w => w.status !== "unlimited").map(share).filter((n): n is number => n !== undefined);
  if (values.length) return amount(Math.min(...values));
  const counted = account.find(w => w.remaining_amount != null);
  if (counted?.remaining_amount != null) return credits.format(counted.remaining_amount) + " left";
  const metered = account.find(w => w.name === "ai_credits" && w.credits_used != null);
  if (metered?.credits_used != null) return credits.format(metered.credits_used) + " credits used";
  if (account.length && account.every(w => w.status === "unlimited")) return "Unlimited";
  if (account.some(w => w.status === "warning" || w.status === "allowed_warning")) return "Near limit";
  return "";
}

type Account = { id: string; name: string; key: string; ready: boolean; reason: string };
function accountsFor(providers: Provider[]): Account[] {
  return providers.filter(p => p.allowance_supported).map(p => {
    const source = p.credential_source || "subscription";
    // An installed CLI can report its limits even if its chat adapter is unavailable.
    const ready = source === "subscription" && p.status !== "signed_out";
    const reason = source !== "subscription" ? "API key selected. Subscription limits do not apply."
      : p.status === "signed_out" ? "Sign in with the provider CLI to see limits." : "Quota data is unavailable.";
    // Providers without an account tag change their catalog revision on reconnect.
    const binding = p.allowance_account ?? p.catalog_revision;
    return {id:p.id, name:compactNames[p.id] ?? p.name ?? p.id, key:JSON.stringify([p.id, source, p.status, binding, ready]), ready, reason};
  });
}

type Cached = { value: AllowanceResult; next: number };
function useQuotaReports(accounts: Account[], selected: string, open: boolean, visible: boolean) {
  const cache = useRef(new Map<string, Cached>());
  const pending = useRef(new Set<string>());
  const [, repaint] = useState(0);
  const latest = useRef(accounts);
  latest.current = accounts;
  const identities = JSON.stringify(accounts.map(a => a.key));
  useEffect(() => {
    for (const key of cache.current.keys()) if (!latest.current.some(a => a.key === key)) cache.current.delete(key);
    if (!visible) return;
    async function load(account: Account) {
      const {key, id} = account;
      if (!account.ready || (cache.current.get(key)?.next || 0) > Date.now() || pending.current.has(key)) return;
      pending.current.add(key);
      try {
        let value: AllowanceResult;
        try {
          value = await api<AllowanceResult>("/allowances/" + encodeURIComponent(id));
        } catch {
          value = {provider:id, status:"unavailable", report:null, detail:"Could not read limits from the host.",
            checked_at:Date.now()/1000, retry_after_seconds:60};
        }
        if (value.provider !== id || !latest.current.some(a => a.key === key)) return;
        const retry = Math.max(5, value.retry_after_seconds || 30);
        cache.current.set(key, {value, next:Date.now() + retry * 1000});
        repaint(n => n + 1);
      } finally { pending.current.delete(key); }
    }
    const refresh = () => {
      if (document.hidden) return;
      for (const account of latest.current) if (open || account.id === selected) void load(account);
    };
    refresh();
    const timer = window.setInterval(refresh, 30_000);
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("focus", refresh);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", refresh); window.removeEventListener("focus", refresh); };
  }, [identities, open, selected, visible]);
  return cache.current;
}

function QuotaWindows({report,provider,now}: {report:AllowanceReport;provider:string;now:number}) {
  return <ul>{report.windows.map((w,i) => {
      const expired = !currentWindow(w, now);
      const n = share(w);
      const value = expired ? "Awaiting update" : w.status === "unlimited" ? "Unlimited" : w.status === "disabled" ? "Disabled" : n !== undefined ? amount(n)
        : w.remaining_amount != null ? credits.format(w.remaining_amount) + " left"
        : statusNames[w.status || ""] || "Not reported";
      return <li key={w.name + i}><div className="quota-window"><span>{windowLabel(w, provider)}</span><strong>{value}</strong></div>
        {!expired && n !== undefined && w.status !== "unlimited" && w.status !== "disabled" &&
          <div className="quota-meter" aria-hidden="true"><span style={{width:n+"%"}}/></div>}
        {w.credits_used != null && <small>{credits.format(w.credits_used)} credits used this period</small>}
        {w.resets_at != null && timestamp(w.resets_at) && <small>{resetLabel(w.resets_at, now)}</small>}
      </li>;
    })}</ul>;
}

export function ReportedAllowance({report,provider,name}: {report:AllowanceReport;provider:string;name:string}) {
  return <section className="quota-group" aria-label={name}>
    <div className="quota-group-head"><strong>{name}</strong><small>Reported {timestamp(report.observed_at)}</small></div>
    {report.windows.length ? <QuotaWindows report={report} provider={provider} now={Date.now()/1000}/> : <p>No limits reported.</p>}
  </section>;
}

function QuotaGroup({ account, result, now }: { account: Account; result?: AllowanceResult; now: number }) {
  const report = account.ready ? result?.report : null;
  const stale = result && staleReport(result, now);
  return <section className="quota-group" aria-label={account.name}>
    <div className="quota-group-head"><h3>{account.name}</h3>
      {report && <small>{stale ? "Last known" : "Updated"} {timestamp(report.observed_at)}</small>}
    </div>
    {report && now - report.observed_at > 900 ? <p>Waiting for a current quota report.</p> : report?.windows.length ? <QuotaWindows report={report} provider={account.id} now={now}/> : <p>{account.ready ? result?.detail || (result ? "Quota data is unavailable." : "Checking limits…") : account.reason}</p>}
  </section>;
}

export function UsageIndicator({ providers, selected, anchor, visible }: {
  providers: Provider[]; selected: string;
  anchor: HTMLElement | null; visible: boolean;
}) {
  const [open, setOpen] = useState(false);
  const pinned = useRef(false);
  const keyboardFocus = useRef(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  useComposerPopup(panel, open && !!anchor);
  const leaveTimer = useRef<number | undefined>(undefined);
  const id = useId();
  const accounts = accountsFor(providers).sort((a,b) => Number(b.id === selected) - Number(a.id === selected));
  const reports = useQuotaReports(accounts, selected, open, visible);
  const now = Date.now() / 1000;
  const active = accounts.find(a => a.id === selected && a.ready);
  const result = active && reports.get(active.key)?.value;
  const summary = result?.status === "fresh" && result.report && !staleReport(result, now) ? compactValue(selected, result.report, now) : "";
  function close() {
    clearTimeout(leaveTimer.current);
    pinned.current = false; keyboardFocus.current = false; setOpen(false);
  }
  useLayoutEffect(() => { close(); }, [anchor, visible]);
  useEffect(() => () => clearTimeout(leaveTimer.current), []);
  useEffect(() => {
    if (!open) return;
    const outside = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) close(); };
    const escape = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "Escape" || document.querySelector("dialog[open]")) return;
      e.preventDefault(); e.stopPropagation();
      if (root.current?.contains(document.activeElement)) trigger.current?.focus({preventScroll:true});
      close();
    };
    document.addEventListener("pointerdown", outside, true);
    document.addEventListener("keydown", escape, true);
    return () => { document.removeEventListener("pointerdown", outside, true); document.removeEventListener("keydown", escape, true); };
  }, [open]);
  const content = <div className={"quota-indicator" + (anchor ? " in-composer" : "")} ref={root}
    onPointerEnter={e => { if (e.pointerType !== "touch") { clearTimeout(leaveTimer.current); setOpen(true); } }}
    onPointerLeave={e => {
      if (e.pointerType === "touch") return;
      leaveTimer.current = window.setTimeout(() => { if (!pinned.current && !keyboardFocus.current) setOpen(false); }, 160);
    }}
    onFocus={() => { keyboardFocus.current = true; clearTimeout(leaveTimer.current); setOpen(true); }}
    onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) close(); }}>
    <button type="button" className="quota-trigger" aria-label="Usage limits" ref={trigger}
      data-stack-summary={selected === "antigravity" || !!result?.report?.windows.some(window => window.credits_used != null)}
      aria-expanded={open} aria-controls={open ? id : undefined} aria-describedby={summary ? id+"-value" : undefined}
      onClick={() => { if (pinned.current) close(); else {pinned.current = true; setOpen(true);} }}>
      <Gauge aria-hidden="true" /><span>Usage</span>
      {summary && <span className="quota-summary" id={id+"-value"}><span className="quota-provider">{active?.name}</span>{" "}<span className="quota-value">{summary}</span></span>}
    </button>
    {open && <section ref={panel} className="quota-popover" role="region" aria-label="Provider quotas" id={id} tabIndex={0}>
      <h2>Usage limits</h2>
      {accounts.length ? accounts.map(account => <QuotaGroup key={account.key} account={account} result={reports.get(account.key)?.value} now={now} />)
        : <p className="meta">Connect a provider to see its limits.</p>}
    </section>}
  </div>;
  return anchor ? createPortal(content, anchor) : content;
}
