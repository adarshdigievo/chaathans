import { useId, useRef, useState } from "react";

export const MAX_BACKGROUND_RUNS = 100;
const concurrencyOptions = Array.from({length: MAX_BACKGROUND_RUNS}, (_, i) => i + 1);

export function BackgroundRunLimits({concurrency, daily, unlimitedExperiments, busy, save}: {
  concurrency: number; daily: number; unlimitedExperiments?: boolean; busy: boolean;
  save: (values: {background_concurrency?: number; background_daily_limit?: number;
    unlimited_concurrent_experiments?: boolean}, onSaved?: () => void) => Promise<void>;
}) {
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [invalid, setInvalid] = useState(false);
  const picker = useRef<HTMLSelectElement>(null);
  const number = useRef<HTMLInputElement>(null);
  const runs = (n: number) => n === 1 ? "1 run" : n + " runs";

  function closeEditor() {
    setDraft(null);
    setInvalid(false);
    requestAnimationFrame(() => picker.current?.focus());
  }
  return <section className="background-run-limits" aria-labelledby={id + "-title"}>
    <div className="run-limit-heading">
      <h4 id={id + "-title"}>Background run limits</h4>
      <p>Chats you start are outside these limits.</p>
    </div>
    <div className="run-limit-fields">
      <div>
        <label htmlFor={id + "-concurrency"}>At once</label>
        <select id={id + "-concurrency"} value={concurrency} disabled={busy}
          onChange={e => void save({background_concurrency: Number(e.target.value)})}>
          {concurrencyOptions.map(n => <option key={n} value={n}>{runs(n)}</option>)}
        </select>
      </div>
      <div>
        <label htmlFor={id + "-daily"}>Per day</label>
        {draft === null ? <select id={id + "-daily"} ref={picker} value={daily} disabled={busy}
          onChange={e => {
            if (e.target.value === "custom") setDraft(daily ? String(daily) : "");
            else void save({background_daily_limit: 0});
          }}>
          <option value={0}>No limit</option>
          {daily > 0 && <option value={daily}>{runs(daily)}</option>}
          <option value="custom">{daily ? "Edit limit…" : "Set a limit…"}</option>
        </select> : <form className="run-limit-editor" noValidate onSubmit={e => {
          e.preventDefault();
          if (busy || !number.current) return;
          if (!number.current.validity.valid) { setInvalid(true); number.current.focus(); return; }
          const limit = number.current.valueAsNumber;
          if (daily === limit) closeEditor();
          else void save({background_daily_limit: limit}, closeEditor);
        }} onKeyDown={e => {
          if (e.key === "Escape" && !busy) { e.preventDefault(); closeEditor(); }
        }}>
          <input id={id + "-daily"} ref={number} autoFocus type="number" inputMode="numeric" min={1} max={1000} step={1}
            required placeholder="1–1000" value={draft} disabled={busy} aria-invalid={invalid || undefined}
            aria-describedby={id + "-range" + (invalid ? " " + id + "-error" : "")}
            onChange={e => { setDraft(e.target.value); setInvalid(false); }}/>
          <small className="limit-range" id={id + "-range"}><span>1–1,000</span><button type="button" className="text-button" disabled={busy}
            onClick={() => daily ? void save({background_daily_limit:0}, closeEditor) : closeEditor()}>No limit</button></small>
          {invalid && <p className="inline-error" role="alert" id={id + "-error"}>Enter a whole number from 1 to 1000.</p>}
          <div><button type="submit" className="secondary" disabled={busy}>Save</button>
            <button type="button" disabled={busy} onClick={closeEditor}>Cancel</button></div>
        </form>}
      </div>
    </div>
    <div className="experiment-concurrency">
      <label><input type="checkbox" checked={!!unlimitedExperiments} disabled={busy}
        aria-describedby={id + "-experiments"}
        onChange={e => void save({unlimited_concurrent_experiments:e.target.checked})}/>
        Unlimited concurrent experiments</label>
      <p id={id + "-experiments"}>Run one experiment per eligible project at the same time, outside the “At once” limit. The daily limit still applies.</p>
    </div>
  </section>;
}
