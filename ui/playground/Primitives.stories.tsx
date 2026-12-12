import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  Activity,
  ArrowUp,
  BookOpen,
  ChevronDown,
  FolderOpen,
  Inbox,
  Layers,
  Palette,
  Plus,
  RefreshCw,
  Settings2,
  X,
} from "lucide-react";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type ReactNode,
} from "react";
import { ApprovalCard, ChoiceField } from "../src/Chat";
import { Dialog, Empty, Field, IconButton, StopRunButton } from "../src/controls";
import type { Approval } from "../src/types";

/*
 * Component stories for the Chaathans playground.
 *
 * Every story renders the shipped components from src/controls.tsx and
 * src/Chat.tsx, or the production class names where the app has no extracted
 * component (primary, secondary, seg, settings-nav and so on). Nothing here
 * defines new visual styles. Inline styles only place specimens on the page.
 *
 * Approval stories never patch fetch. ApprovalCard posts through the shared
 * api() helper to /api/approvals/<id>/<approve|reject>, which the preview
 * intercepts. The card updates when the preview dispatches
 *   new CustomEvent("playground-decision", { detail: { id, decision } })
 * on window, where decision is "approve" or "reject".
 */

type Decision = "approve" | "reject";
type Args = {
  /** Called once for each accepted decision on an interactive approval. */
  onDecision?: (decision: Decision) => void;
};

const meta = { title: "Components" } satisfies Meta<Args>;
export default meta;
type Story = StoryObj<Args>;

const DECISION_EVENT = "playground-decision";
/** The status the host stores after each decision. */
const OUTCOME: Record<Decision, string> = {
  approve: "approved",
  reject: "rejected",
};

const FILE_DIFF = [
  "--- docs/setup.md",
  "+++ docs/setup.md",
  "@@ -1,5 +1,6 @@",
  " # Setup",
  " ",
  "-Run `make dev` to start the workspace.",
  "+Install dependencies with `uv sync`.",
  "+Run `uv run chaathans` to start the workspace.",
  " ",
  " Open the workspace in your browser.",
].join("\n");

const FILE_EDIT: Approval = {
  id: "demo-file",
  kind: "file_edit",
  status: "pending",
  title: "Edit docs/setup.md",
  description: "Apply this file change to demo-project.",
  path: "docs/setup.md",
  content: [
    "# Setup",
    "",
    "Install dependencies with `uv sync`.",
    "Run `uv run chaathans` to start the workspace.",
    "",
    "Open the workspace in your browser.",
    "",
  ].join("\n"),
  diff: FILE_DIFF,
  chat_id: "demo-chat",
  project_id: "demo-project",
  run_id: "demo-run",
};

/** Mirrors a draft_git_action push. The destination is a reserved test name. */
const PUSH_VALUE = {
  action: "push",
  branch: "main",
  revision: "5d1c0a7e9b2f4c6d8e0a1b3c5d7e9f0a2b4c6d8e",
  scope: "project",
  destination: "git@example.invalid:demo/demo-project.git",
  target_ref: "refs/heads/main",
  remote_revision: "0a2b4c6d8e1f3a5b7c9d0e2f4a6b8c0d1e3f5a7b",
  commits: "5d1c0a7e9b2f4c6d8e0a1b3c5d7e9f0a2b4c6d8e Document the uv setup",
  diff: FILE_DIFF,
};

const GIT_PUSH: Approval = {
  id: "demo-push",
  kind: "workspace_change",
  tool: "draft_git_action",
  value: PUSH_VALUE,
  status: "pending",
  title: "Push the reviewed revision",
  description:
    "Approve this exact Git action. Git hooks and content filters will not run. A push performs an ordinary fast-forward update.",
  content: JSON.stringify(PUSH_VALUE, null, 2),
  chat_id: "demo-chat",
  project_id: "demo-project",
  run_id: "demo-run",
};

const EFFORTS = [
  { value: "low", name: "Low" },
  { value: "medium", name: "Medium" },
  { value: "high", name: "High" },
];
const SOURCES = [
  ["open", "Open folder", "Use an existing folder, with or without Git."],
  ["clone", "Clone", "Create a local copy in an empty destination."],
] as const;
const SECTIONS = [
  ["Appearance", Palette],
  ["Agents", Layers],
  ["Workspace", Settings2],
  ["Memory", BookOpen],
] as const;
const PROJECTS = ["demo-project", "docs-site"];

const right: CSSProperties = { justifyContent: "flex-end" };
const check: CSSProperties = { display: "flex", alignItems: "center", gap: 7 };
const group: CSSProperties = {
  border: 0,
  padding: 0,
  margin: "12px 0",
  display: "grid",
  gap: 6,
};
const legend: CSSProperties = {
  padding: 0,
  marginBottom: 6,
  fontSize: 12,
  fontWeight: 600,
};
const rule: CSSProperties = { borderBottom: "1px solid var(--border)" };

/**
 * One specimen row, using the same markup as a Settings row. A `bare` control
 * sits directly in the row, as form controls do in Settings.
 */
function Spec({
  title,
  detail,
  bare = false,
  children,
}: {
  title: string;
  detail?: string;
  bare?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="settings-row">
      <div>
        <strong>{title}</strong>
        {detail && <p>{detail}</p>}
      </div>
      {bare ? (
        children
      ) : (
        <div className="actions" style={right}>
          {children}
        </div>
      )}
    </div>
  );
}

function ButtonsDemo() {
  const [lastAction, setLastAction] = useState("");
  const [saving, setSaving] = useState(false),
    [open, setOpen] = useState(false);
  const details = useId();
  useEffect(() => {
    if (!saving) return;
    const timer = window.setTimeout(() => setSaving(false), 1200);
    return () => window.clearTimeout(timer);
  }, [saving]);
  return (
    <div className="page">
      <Spec
        title="Primary"
      >
        <div className="button-sample"><small>Default</small><button type="button" className="primary" onClick={() => setLastAction("Changes saved.")}>
          Save changes
        </button></div>
        <div className="button-sample"><small>Disabled</small><button type="button" className="primary" disabled>
          Save changes
        </button></div>
      </Spec>
      <Spec
        title="Secondary"
      >
        <div className="button-sample"><small>Default</small><button type="button" className="secondary" onClick={() => setLastAction("Check complete.")}>
          <RefreshCw />
          Check now
        </button></div>
        <div className="button-sample"><small>Disabled</small><button type="button" className="secondary" disabled>
          <RefreshCw />
          Check now
        </button></div>
      </Spec>
      <Spec
        title="Plain"
      >
        <div className="button-sample"><small>Default</small><button type="button" onClick={() => setLastAction("Canceled.")}>Cancel</button></div>
        <div className="button-sample"><small>Disabled</small><button type="button" disabled>
          Cancel
        </button></div>
      </Spec>
      <Spec
        title="Pending"
        detail="Try saving."
      >
        <button
          type="button"
          className="primary"
          disabled={saving}
          onClick={() => setSaving(true)}
        >
          {saving ? "Saving…" : "Save changes"}
        </button>
      </Spec>
      <Spec
        title="Toolbar"
      >
        <div className="button-sample"><small>Default</small><button type="button" className="tool-button" onClick={() => setLastAction("Chat settings selected.")}>
          <Settings2 />
          <span>Chat settings</span>
        </button></div>
        <div className="button-sample"><small>Disabled</small><button type="button" className="tool-button" disabled>
          <Settings2 />
          <span>Chat settings</span>
        </button></div>
      </Spec>
      <Spec
        title="Disclosure"
        detail="Open the file diff."
      >
        <button
          type="button"
          className="secondary"
          aria-expanded={open}
          aria-controls={details}
          onClick={() => setOpen(!open)}
        >
          {open ? "Hide details" : "Review details"}
          <ChevronDown />
        </button>
      </Spec>
      <p className="meta" role="status">{lastAction}</p>
      {/* Stays mounted so aria-controls always names a real element. */}
      <pre className="source" id={details} hidden={!open}>
        {FILE_DIFF}
      </pre>
    </div>
  );
}

function IconButtonsDemo() {
  const [last, setLast] = useState("");
  return (
    <div className="page">
      <Spec
        title="Icon button"
        detail="Hover or use Tab to identify each action."
      >
        <IconButton
          icon={Plus}
          label="New chat"
          onClick={() => setLast("New chat")}
        />
        <IconButton
          icon={Settings2}
          label="Chat settings"
          onClick={() => setLast("Chat settings")}
        />
        <IconButton
          icon={X}
          label="Dismiss"
          onClick={() => setLast("Dismiss")}
        />
      </Spec>
      <Spec title="Disabled">
        <IconButton
          icon={Plus}
          label="New chat"
          onClick={() => setLast("New chat")}
          disabled
        />
      </Spec>
      <Spec
        title="Sidebar heading"
      >
        <div className="side-heading" style={{ width: 216 }}>
          Projects
          <IconButton
            icon={Plus}
            label="Add project"
            onClick={() => setLast("Add project")}
          />
        </div>
      </Spec>
      <Spec
        title="Send"
      >
        <button
          type="button"
          className="send primary"
          aria-label="Send message"
          title="Send message"
          onClick={() => setLast("Send message")}
        >
          <ArrowUp />
        </button>
        <button
          type="button"
          className="send primary"
          aria-label="Send message"
          title="Send message"
          disabled
        >
          <ArrowUp />
        </button>
      </Spec>
      <Spec title="Stop">
        <StopRunButton onClick={() => setLast("Stop run")} />
      </Spec>
      <p className="meta" role="status" style={{ marginTop: 12 }}>
        {last
          ? "Selected action: " + last
          : "Activate a button with a click, Enter or Space."}
      </p>
    </div>
  );
}

function TextFieldsDemo() {
  const [title, setTitle] = useState("Setup notes"),
    [path, setPath] = useState(""),
    [note, setNote] = useState(""),
    [model, setModel] = useState(""),
    [error, setError] = useState(""),
    [saved, setSaved] = useState("");
  const folder = useRef<HTMLInputElement>(null);
  const problem = useId();
  function submit(e: FormEvent) {
    e.preventDefault();
    setSaved("");
    if (!/^(\/|~\/)/.test(path.trim())) {
      setError("Enter an absolute path, such as /path/to/project.");
      folder.current?.focus();
      return;
    }
    setError("");
    setSaved("Saved “" + title.trim() + "” for " + path.trim() + ".");
  }
  return (
    <div className="page">
      <h2 className="section-head" style={{ marginTop: 0 }}>
        Form
      </h2>
      <form onSubmit={submit} style={{ maxWidth: 460 }}>
        <Field label="Title">
          <input
            required
            maxLength={240}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </Field>
        <Field label="Project folder">
          <span className="input-line">
            <input
              ref={folder}
              type="text"
              required
              value={path}
              onChange={(e) => {
                setPath(e.target.value);
                setError("");
              }}
              placeholder="/path/to/project"
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? problem : undefined}
            />
            <button
              className="secondary"
              type="button"
              onClick={() => {
                setPath("/path/to/project");
                setError("");
              }}
            >
              Browse
            </button>
          </span>
        </Field>
        {error && (
          <p className="inline-error" role="alert" id={problem}>
            {error}
          </p>
        )}
        <Field label="Rule">
          <textarea
            rows={3}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Include this rule in future matching turns."
          />
        </Field>
        <Field label="Workspace">
          <input disabled defaultValue="demo-workspace" />
        </Field>
        <div className="dialog-actions">
          <button
            type="button"
            onClick={() => {
              setTitle("Setup notes");
              setPath("");
              setNote("");
              setError("");
              setSaved("");
            }}
          >
            Reset
          </button>
          <button className="primary">Save</button>
        </div>
        <p className="meta" role="status">
          {saved}
        </p>
      </form>
      <h2 className="section-head">Provider model</h2>
      <div style={{ maxWidth: 460 }}>
        <Field label="Model (optional)">
          <ChoiceField
            value={model}
            choices={[{ value: "fixture-standard", name: "Sample Standard" }, { value: "fixture-fast", name: "Sample Fast" }]}
            placeholder="Agent default"
            onCommit={setModel}
          />
        </Field>
        <p className="meta" role="status">
          {model
            ? "Saved model: " + model
            : "Choose one of the sample agent’s models."}
        </p>
      </div>
    </div>
  );
}

function ChoicesDemo() {
  const [source, setSource] = useState<string>("open"),
    [effort, setEffort] = useState("medium"),
    [all, setAll] = useState(true),
    [picked, setPicked] = useState<string[]>([PROJECTS[0]]),
    [automatic, setAutomatic] = useState(true),
    [tab, setTab] = useState<string>("Appearance");
  const radios = useId();
  return (
    <div className="page">
      <h2 className="section-head" style={{ marginTop: 0 }}>
        Segmented
      </h2>
      <div className="seg" role="group" aria-label="Project source">
        {SOURCES.map(([id, name]) => (
          <button
            type="button"
            key={id}
            aria-pressed={id === source}
            onClick={() => setSource(id)}
          >
            {name}
          </button>
        ))}
      </div>
      <p className="meta" style={{ marginTop: 8 }}>
        {SOURCES.find(([id]) => id === source)?.[2]}
      </p>

      <h2 className="section-head">Select</h2>
      <Spec
        bare
        title="Reasoning effort"
        detail="Choose an effort level."
      >
        <ChoiceField
          label="Reasoning effort"
          value={effort}
          choices={EFFORTS}
          placeholder="Agent default"
          onCommit={setEffort}
        />
      </Spec>
      <Spec
        bare
        title="Disabled"
        detail="Previously saved effort level."
      >
        <ChoiceField
          label="Saved effort"
          value="maximum"
          choices={EFFORTS}
          placeholder="Agent default"
          onCommit={() => {}}
          disabled
        />
      </Spec>

      <h2 className="section-head">Radio and checkbox</h2>
      <fieldset style={group}>
        <legend style={legend}>What this device can see</legend>
        <label style={check}>
          <input
            type="radio"
            name={radios}
            checked={all}
            onChange={() => setAll(true)}
          />
          All projects and standalone chats
        </label>
        <label style={check}>
          <input
            type="radio"
            name={radios}
            checked={!all}
            onChange={() => setAll(false)}
          />
          Only selected projects
        </label>
        {!all && (
          <div style={{ display: "grid", gap: 5, paddingLeft: 22 }}>
            {PROJECTS.map((name) => (
              <label key={name} style={check}>
                <input
                  type="checkbox"
                  checked={picked.includes(name)}
                  onChange={(e) =>
                    setPicked(
                      e.target.checked
                        ? [...picked, name]
                        : picked.filter((x) => x !== name),
                    )
                  }
                />
                {name}
              </label>
            ))}
            <label style={check} className="muted">
              <input type="checkbox" disabled />
              archived-project (unavailable)
            </label>
          </div>
        )}
      </fieldset>
      <label className="settings-row">
        <span>Review complex work automatically</span>
        <input
          type="checkbox"
          role="switch"
          checked={automatic}
          onChange={(e) => setAutomatic(e.target.checked)}
        />
      </label>
      <label className="settings-row">
        <span className="muted">Check automatically (unavailable)</span>
        <input type="checkbox" role="switch" defaultChecked disabled />
      </label>

      <h2 className="section-head">Current section</h2>
      <div className="settings-layout" style={{ marginTop: 0 }}>
        <nav className="settings-nav" aria-label="Settings sections">
          {SECTIONS.map(([name, Icon]) => (
            <button
              type="button"
              key={name}
              aria-current={name === tab ? "page" : undefined}
              onClick={() => setTab(name)}
            >
              <Icon />
              {name}
            </button>
          ))}
        </nav>
        <section className="settings-main">
          <h3>{tab}</h3>
        </section>
      </div>
    </div>
  );
}

function DialogsDemo() {
  const [open, setOpen] = useState<"" | "rule" | "revoke">(""),
    [scope, setScope] = useState(""),
    [text, setText] = useState(""),
    [result, setResult] = useState("");
  function show(which: "rule" | "revoke") {
    setResult("");
    setOpen(which);
  }
  function close(outcome: string) {
    setOpen("");
    setResult(outcome);
  }
  return (
    <div className="page">
      <Spec
        title="Form"
        detail="Escape, Close or a click outside dismisses it without saving."
      >
        <button
          type="button"
          className="secondary"
          aria-haspopup="dialog"
          onClick={() => show("rule")}
        >
          Add a rule
        </button>
      </Spec>
      <Spec
        title="Confirmation"
      >
        <button
          type="button"
          className="secondary"
          aria-haspopup="dialog"
          onClick={() => show("revoke")}
        >
          Revoke device
        </button>
      </Spec>
      <p className="meta" role="status" style={{ marginTop: 12 }}>
        {result}
      </p>
      {open === "rule" && (
        <Dialog
          title="Add a rule"
          onClose={() => close("Closed without saving.")}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              close(
                "Saved a " +
                  (scope || "global") +
                  " rule: “" +
                  text.trim() +
                  "”",
              );
              setText("");
            }}
          >
            <Field label="Scope">
              <select value={scope} onChange={(e) => setScope(e.target.value)}>
                <option value="">Global</option>
                {PROJECTS.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Rule">
              <textarea
                data-dialog-focus
                required
                rows={4}
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
            </Field>
            <div className="dialog-actions">
              <button
                type="button"
                onClick={() => close("Closed without saving.")}
              >
                Cancel
              </button>
              <button className="primary" disabled={!text.trim()}>
                Save
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {open === "revoke" && (
        <Dialog
          title="Revoke Demo tablet"
          onClose={() => close("Demo tablet keeps its access.")}
        >
          <p>
            Demo tablet loses access now and its next request is refused. Pair
            it again with a new code to restore access.
          </p>
          <div className="dialog-actions">
            <button
              type="button"
              onClick={() => close("Demo tablet keeps its access.")}
            >
              Cancel
            </button>
            <button
              type="button"
              className="primary"
              onClick={() => close("Revoked Demo tablet.")}
            >
              Revoke
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

function EmptyStatesDemo() {
  const [opened, setOpened] = useState(false);
  return (
    <div className="page">
      <div style={rule}>
        <Empty icon={Inbox} title="All caught up">
          Pending decisions appear here.
        </Empty>
      </div>
      <div style={rule}>
        <Empty icon={Activity} title="No runs yet" />
      </div>
      <div style={rule}>
        <Empty
          icon={FolderOpen}
          title="Open a project to add a watch"
          action="Open a project"
          act={() => setOpened(true)}
        >
          Chaathans compares a changed specification with its last snapshot and
          brings the result back to a project chat.
        </Empty>
        <p className="meta" role="status" style={{ textAlign: "center" }}>
          {opened && "Sample project opened."}
        </p>
      </div>
      <p className="empty-line">Nothing is waiting for a decision.</p>
    </div>
  );
}

function decisionFor(event: Event, id: string): Decision | null {
  const detail: unknown = (event as CustomEvent<unknown>).detail;
  if (!detail || typeof detail !== "object") return null;
  const { id: target, decision } = detail as Record<string, unknown>;
  if (target !== id) return null;
  return decision === "approve" || decision === "reject" ? decision : null;
}

/**
 * The shipped ApprovalCard over one fixture record. A pending record follows
 * the decisions the preview reports for its ID.
 */
function ApprovalFixture({
  approval,
  onDecision,
}: {
  approval: Approval;
  onDecision?: (decision: Decision) => void;
}) {
  const [status, setStatus] = useState(approval.status);
  useEffect(() => {
    if (approval.status !== "pending") return;
    function hear(event: Event) {
      const decision = decisionFor(event, approval.id);
      if (decision) {
        setStatus(OUTCOME[decision]);
        onDecision?.(decision);
      }
    }
    window.addEventListener(DECISION_EVENT, hear);
    return () => window.removeEventListener(DECISION_EVENT, hear);
  }, [approval.id, approval.status, onDecision]);
  return (
    <div className="transcript">
      <ApprovalCard approval={{ ...approval, status }} changed={() => {}} />
    </div>
  );
}

const decisions = { onDecision: { action: "decision" } };

export const Buttons: Story = { render: () => <ButtonsDemo /> };
export const IconButtons: Story = { render: () => <IconButtonsDemo /> };
export const TextFields: Story = { render: () => <TextFieldsDemo /> };
export const Choices: Story = { render: () => <ChoicesDemo /> };
export const Dialogs: Story = { render: () => <DialogsDemo /> };
export const EmptyStates: Story = { render: () => <EmptyStatesDemo /> };
export const ApprovalPending: Story = {
  argTypes: decisions,
  render: ({ onDecision }) => (
    <ApprovalFixture approval={FILE_EDIT} onDecision={onDecision} />
  ),
};
export const ApprovalApplied: Story = {
  render: () => (
    <ApprovalFixture approval={{ ...FILE_EDIT, status: "approved" }} />
  ),
};
export const ApprovalDeclined: Story = {
  render: () => (
    <ApprovalFixture approval={{ ...FILE_EDIT, status: "rejected" }} />
  ),
};
export const ApprovalStale: Story = {
  render: () => (
    <ApprovalFixture approval={{ ...FILE_EDIT, status: "stale" }} />
  ),
};
export const GitPush: Story = {
  argTypes: decisions,
  render: ({ onDecision }) => (
    <ApprovalFixture approval={GIT_PUSH} onDecision={onDecision} />
  ),
};
