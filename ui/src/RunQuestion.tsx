import { questionKey } from "./decisionFocus";
import { ArrowRight, MessageSquare, ShieldQuestionMark } from "lucide-react";
import { useId, useRef, useState } from "react";
import { DisclosureSummary } from "./controls";
import { api, asText, providerName, type QuestionField, type Run, type RunQuestion } from "./types";

type Scalar = string | number | boolean | null;
type Choice = { value: Scalar; label: string; description?: string };

function PermissionInput({tool}: {tool:NonNullable<RunQuestion["tool"]>}) {
  const input = tool.input;
  if (!input) return null;
  if (tool.kind === "edit") {
    try {
      const edit = JSON.parse(input);
      if (typeof edit?.fileName === "string" && edit.fileName.trim() && typeof edit.diff === "string" &&
          edit.diff.trim() && Object.keys(edit).every(key => key === "fileName" || key === "diff")) {
        return <><code className="permission-path">{edit.fileName}</code>
          <details><DisclosureSummary>Review file change</DisclosureSummary><pre className="source">{edit.diff}</pre></details></>;
      }
    } catch { /* Some agents send plain text or truncated JSON. Show their original input. */ }
  }
  return <pre className="source">{input}</pre>;
}
function choices(field: QuestionField): Choice[] | undefined {
  const alternatives = field.oneOf || field.anyOf;
  const values = field.enum || alternatives?.map(option => option.const) ||
    (field.type === "boolean" ? [true, false] : undefined);
  if (!values?.length || !values.every(v => v === null || ["string", "number", "boolean"].includes(typeof v))) return undefined;
  return values.map((value, index) => ({
    value,
    description: alternatives?.find(option=>option.const===value)?.description,
    label: alternatives?.find(option => option.const === value)?.title || field.enumNames?.[index] ||
      (value === null ? "None" : typeof value === "boolean" ? value ? "Yes" : "No" : String(value) || "Empty value"),
  }));
}

function FormField({ name, field, required, permission, errorId, titleInHeading }: {
  titleInHeading?: boolean;
  errorId?:string;
  name: string; field: QuestionField; required: boolean; permission: boolean;
}) {
  const label = titleInHeading ? <span className="sr-only">{field.title}</span> : field.title || name;
  const hint = !permission && <small className="question-requirement" aria-hidden="true">{required ? "Required" : "Optional"}</small>;
  const many = field.type === "array";
  const options = choices(many ? field.items || {} : field);
  if (options) {
    const initial = permission ? undefined : field.default;
    const shortcuts = !permission;
    return <fieldset className="question-choices" aria-describedby={errorId} aria-invalid={!!errorId || undefined} onKeyDown={shortcuts ? event => {
      if (!(event.target instanceof HTMLInputElement) || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !/^[1-9]$/.test(event.key)) return;
      const choice = event.currentTarget.querySelectorAll<HTMLInputElement>("input[data-answer-option]")[Number(event.key) - 1];
      if (choice) { event.preventDefault(); choice.focus(); choice.click(); }
    } : undefined}>
      <legend>{label}{hint}</legend>
      {field.description && <p className="meta">{field.description}</p>}
      {options.map((option, index) => {
        const value = JSON.stringify(option.value);
        return <label key={value}>
          <input data-answer-option="" type={many ? "checkbox" : "radio"} name={name} value={value}
            required={!many && required}
            defaultChecked={many ? Array.isArray(initial) && initial.includes(option.value) : initial === option.value} />
          <span>{option.label}{option.description && <small className="choice-description">{option.description}</small>}</span>
          {shortcuts && index < 9 && <kbd aria-hidden="true">{index + 1}</kbd>}
        </label>;
      })}
      {!required && !many && <label><input type="radio" name={name} value="" defaultChecked={initial === undefined} /><span>No answer</span></label>}
    </fieldset>;
  }
  const numeric = field.type === "integer" || field.type === "number";
  return <label className="field"><span>{label}{hint}</span>
    <input name={name} required={required} defaultValue={field.default == null ? "" : String(field.default)}
      type={numeric ? "number" : field.format === "email" ? "email" : field.format === "date" ? "date" : field.format === "uri" ? "url" : "text"}
      minLength={field.minLength} maxLength={field.maxLength} step={numeric ? field.type === "integer" ? 1 : "any" : undefined}
      min={field.minimum} max={field.maximum} />
    {field.description && <small>{field.description}</small>}
  </label>;
}

class ChoiceError extends Error {
  constructor(readonly field:string, message:string) { super(message); }
}

function readAnswer(form: FormData, fields: [string, QuestionField][], required: Set<string>, supported: boolean) {
  if (!supported) {
    const result = JSON.parse(String(form.get("_json")));
    if (!result || Array.isArray(result) || typeof result !== "object") throw Error("Enter a JSON object.");
    return result as Record<string, unknown>;
  }
  const result: Record<string, unknown> = Object.create(null);
  for (const [key, field] of fields) {
    if (field.type === "array") {
      const values = form.getAll(key).map(value => JSON.parse(String(value)) as Scalar);
      if (values.length || required.has(key)) {
        if (field.minItems != null && values.length < field.minItems) throw new ChoiceError(key, "Select at least " + field.minItems + " for " + (field.title || key) + ".");
        if (field.maxItems != null && values.length > field.maxItems) throw new ChoiceError(key, "Select at most " + field.maxItems + " for " + (field.title || key) + ".");
        result[key] = values;
      }
      continue;
    }
    const value = form.get(key);
    if (value == null || value === "") continue;
    result[key] = choices(field) ? JSON.parse(String(value))
      : field.type === "integer" || field.type === "number" ? Number(value) : value;
  }
  return result;
}

export function Question({run, question, agent, refresh, resolved, labelledBy}: {
  labelledBy?: string; run: Run; question: RunQuestion; agent?: string; refresh: () => void; resolved?: (key: string) => void;
}) {
  const [error, setError] = useState("");
  const errorId = useId();
  const noteId = useId();
  const [invalidField, setInvalidField] = useState<string>();
  const [sending, setSending] = useState(false);
  const submitting = useRef(false);
  const schema = question.requestedSchema;
  const fields = Object.entries<QuestionField>(schema?.properties ?? (question.kind === "elicitation" ? {} :
    {answer:{type:"string", title:"Answer"}}));
  const permission = question.kind === "permission";
  // Native permissions contain the option ID. A local adapter launch has its own named choice.
  const decisionField = fields.length === 1 ? fields[0][0] : "option";
  const decision = schema?.properties?.[decisionField];
  const decisions = permission && decision ? choices(decision) : undefined;
  const validOptions = !!decisions?.length && decisions.every(({value}) => typeof value === "string" && value.length > 0);
  const direct = validOptions && fields.length === 1;
  const canDismiss = !!question.id && question.kind === "elicitation";
  const required = new Set(schema?.required || []);
  if (permission) required.add(decisionField);
  const supported = fields.every(([, field]) => field.type === "array" ? !!choices(field.items || {})
    : !!choices(field) || (!Array.isArray(field.type) && !field.oneOf && !field.anyOf && ["boolean", "integer", "number", "string"].includes(field.type || "string")));
  const restriction = question.form_restriction;
  const agentName = agent || (run.provider && providerName([], run.provider));
  async function send(payload: Record<string, unknown>) {
    if (submitting.current) return;
    submitting.current = true;
    setSending(true);
    setError("");
    try {
      await api("/runs/" + run.id + "/answer", "POST", payload);
    } catch (cause) {
      submitting.current = false;
      setSending(false);
      setError(asText(cause));
      return;
    }
    resolved?.(questionKey(run));
    refresh();
  }

  function accept(values: Record<string, unknown>) {
    if (permission && (!validOptions || !decisions?.some(({value}) => value === values[decisionField]))) {
      setError("Choose one of the permission decisions supplied by the agent.");
      return;
    }
    const payload = question.id ? {question_id:question.id, values} : values;
    void send(payload);
  }

  const title = question.message.split("\n")[0];
  // Async forms already show each prompt as a field label. The inbox names the first one above the form.
  const promptsInFields = !!question.delivery_note && supported && !restriction;
  const firstTitleInHeading = promptsInFields && !!labelledBy && fields[0]?.[1].title === title;
  return <form className="question" data-decision-key={questionKey(run)} data-decision-title={title}
    onChange={() => { if (invalidField) { setError(""); setInvalidField(undefined); } }}
    aria-describedby={question.delivery_note ? noteId : undefined}
    tabIndex={-1} aria-label={labelledBy ? undefined : title} aria-labelledby={labelledBy} aria-busy={sending} onSubmit={event => {
      event.preventDefault();
      if (submitting.current || restriction || direct) return;
      try { accept(readAnswer(new FormData(event.currentTarget), fields, required, supported)); }
      catch (cause) {
        if (cause instanceof ChoiceError) {
          setInvalidField(cause.field);
          event.currentTarget.querySelector<HTMLInputElement>('input[name="' + CSS.escape(cause.field) + '"]')?.focus();
        }
        setError(asText(cause));
      }
    }}>
    <div className="question-kind">
      {permission ? <ShieldQuestionMark aria-hidden="true"/> : <MessageSquare aria-hidden="true"/>}
      {permission ? "Native permission request" : "Question"}{agentName && " · " + agentName}
    </div>
    {!promptsInFields && (!labelledBy || question.delivery_note) && <p className="question-prompt">{permission && question.tool?.input ? title : question.message}</p>}
    {permission && question.tool?.input && <PermissionInput tool={question.tool}/>}
    {restriction ? <p role="alert" className="inline-error">{restriction}</p>
      : direct ? <fieldset className="question-choices question-decisions" disabled={sending}>
        <legend>{decision?.title || "Decision"}</legend>
        {decision?.description && <p className="meta">{decision.description}</p>}
        {decisions.map(({value, label, description}) =>
          <button type="button" className="question-decision" key={String(value)} aria-label={label}
            onClick={() => accept({[decisionField]:value})}>
            <span>{label}{description && <small className="choice-description">{description}</small>}</span>
            <ArrowRight size={15} aria-hidden="true"/>
          </button>
        )}
      </fieldset> : (!permission || validOptions) && (supported ? fields.map(([key, field], index) =>
        <FormField key={key} titleInHeading={index === 0 && firstTitleInHeading}
          errorId={invalidField === key && error ? errorId : undefined} name={key} field={field} required={required.has(key)} permission={permission}/>
      ) : <>
        <details><DisclosureSummary>Expected response</DisclosureSummary><pre>{JSON.stringify(schema, null, 2)}</pre></details>
        <label className="field">Response JSON<textarea required name="_json" placeholder="{}" /></label>
      </>)}
    {permission && !validOptions && <p className="inline-error">The agent did not supply valid permission choices.</p>}
    <div className="question-actions">
      {!restriction && !direct &&
        <button type="submit" disabled={sending || (permission && !validOptions)} className="primary">Send answer</button>}
      {canDismiss && <>
        <button type="button" disabled={sending} className="text-button" onClick={() => void send({question_id:question.id, action:"decline"})}>Decline request</button>
        <button type="button" disabled={sending} className="text-button" onClick={() => void send({question_id:question.id, action:"cancel"})}>Cancel request</button>
      </>}
    </div>
    {error && <p id={errorId} role="alert" className="inline-error">{error}</p>}
    {question.delivery_note && <p id={noteId} role="note" className="question-delivery">{question.delivery_note}</p>}
  </form>;
}
