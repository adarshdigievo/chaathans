/**
 * Paired devices. `CompanionSettings` is the owner's Settings → Devices page.
 * `CompanionApp` is the page another browser or phone opens at /companion
 * through an SSH tunnel. That page talks only to /companion/api with its own
 * device cookie and never to the owner endpoints under /api.
 */
import {
  Activity,
  ArrowLeft,
  Bot,
  Check,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  Copy,
  CirclePause,
  Folder,
  Radio,
  FileDiff,
  Hourglass,
  KeyRound,
  LoaderCircle,
  LogOut,
  MessageSquare,
  MonitorSmartphone,
  Plus,
  Send,
  Smartphone,
  Unlink,
} from "lucide-react";
import {
  Fragment,
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from "react";
import { PatchFiles, useInspectorSource } from "./Inspector";
import { MessageAuthor, Prose } from "./Chat";
import { GitHubCommentPreview } from "./GitHubCommentPreview";
import { ChatTime } from "./ChatTime";
import { ApprovalStatusTag, DisclosureSummary, BrandMark, Dialog, Empty, Field, IconButton } from "./controls";
import { useAppearance } from "./theme";
import {
  RequestError,
  api,
  asText,
  relative,
  pollSnapshot,
  type Snapshot,
  type Approval,
  type Chat,
  type Evidence,
  type Message,
  type Preferences,
  type Project,
  type Run,
  type RunEvent,
  type State,
  type Watch,
} from "./types";

type Grants = { read: true; steer: boolean; approve: boolean };
export interface CompanionDevice {
  id: string;
  name: string;
  grants: Grants;
  /** null means every project and one-off chat. */
  projects: string[] | null;
  created_at: string;
  last_seen_at: string | null;
  last_action_at: string | null;
}
interface Pairing {
  id: string;
  status: "pending" | "paired" | "expired" | "cancelled" | "locked" | "revoked";
  expires_at: string;
  expires_in: number;
  projects: string[] | null;
  device: CompanionDevice | null;
  /** Returned once, when the owner creates the pairing. */
  code?: string;
}
interface Overview {
  devices: CompanionDevice[];
  pairing: Pairing | null;
  pairing_seconds: number;
}
type DeviceChat = Pick<Chat, "id" | "title" | "project_id" | "origin"> & {
  updated_at: string | null;
  run_status: string | null;
};
type DeviceApproval = Pick<
  Approval,
  "id" | "kind" | "tool" | "title" | "description" | "status" | "chat_id" | "run_id"
> & {
  project_id: string | null;
  path: string | null;
  detail?: string;
  updated_at: string;
  action: string | null;
  device_decidable: boolean;
  can_decide: boolean;
  decided_by_device: string | null;
};
type DeviceWatch = Pick<
  Watch,
  "id" | "name" | "project_id" | "chat_id" | "kind" | "repository" | "enabled" | "last_status" | "last_checked_at" | "next_check_at"
>;
interface DeviceState {
  device: CompanionDevice;
  host: { version: string; availability?: string };
  preferences: Pick<Preferences, "theme" | "custom_theme" | "color_palette" | "typography">;
  projects: Pick<Project, "id" | "name">[];
  chats: DeviceChat[];
  approvals: DeviceApproval[];
  watches: DeviceWatch[];
}
type DeviceRun = Pick<
  Run,
  "id" | "chat_id" | "status" | "title" | "summary" | "origin" | "provider" | "model" | "effort" | "review_of" | "helper_of" | "updated_at"
> & {
  steering: boolean;
  question: string | null;
  evidence: (Evidence & { truncated?: boolean })[];
  evidence_count?: number;
};
type DeviceMessage = Pick<Message, "id" | "role" | "content" | "run_id" | "created_at" | "native_time_unknown" | "provider" | "model" | "effort"> & {
  mode?: string | null;
  device: string | null;
};
interface DeviceChatDetail {
  id: string;
  title: string;
  project_id: string | null;
  archived: boolean;
  messages: DeviceMessage[];
  earlier_messages: number;
  runs: DeviceRun[];
  approvals: DeviceApproval[];
  live_run_id: string | null;
  steerable: boolean;
}
type DeviceEvent = RunEvent & { seq: number; title?: string; status?: string; at?: string };
/** Reports a device request failure. A revoked device returns to pairing. */
type Fail = (e: unknown) => string;

const BUSY = new Set(["queued", "running", "waiting"]);
const STATUS: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  waiting: "Waiting",
  completed: "Completed",
  failed: "Failed",
  blocked: "Blocked",
  interrupted: "Interrupted",
  cancelled: "Cancelled",
};
const scroll: CSSProperties = { height: "100%", overflowY: "auto", overscrollBehavior: "contain" };
const choice: CSSProperties = { display: "flex", alignItems: "center", gap: 7 };

export const CompanionsIcon = MonitorSmartphone;
export const isCompanionPage = () => /^\/companion(\/|$)/.test(location.pathname);

async function deviceApi<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch("/companion/api" + path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const detail = error.detail;
    throw new RequestError(
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((x: { msg: string }) => x.msg).join(". ")
          : "Could not complete this request (" + response.status + ").",
      response.status,
    );
  }
  return response.json();
}

function grantLabel(g: Grants) {
  if (g.steer && g.approve) return "Can steer and approve";
  if (g.steer) return "Can steer";
  if (g.approve) return "Can approve";
  return "Read only";
}
function scopeLabel(scope: string[] | null, projects: Pick<Project, "id" | "name">[]) {
  if (scope === null) return "All projects";
  const names = projects.filter((p) => scope.includes(p.id)).map((p) => p.name);
  return names.length ? names.join(", ") : "No open projects";
}
const ago = (stamp: string | null) => {
  const r = relative(stamp);
  return r === "Just now" ? "just now" : r;
};
const hashValue = (key: string) => new URLSearchParams(location.hash.slice(1)).get(key) || "";
function guessName() {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  if (/Android/.test(ua)) return /Mobile/.test(ua) ? "Android phone" : "Android tablet";
  if (/Mac/.test(ua)) return "Mac browser";
  if (/Windows/.test(ua)) return "Windows browser";
  if (/Linux/.test(ua)) return "Linux browser";
  return "Browser";
}
const approveLabel = (a: DeviceApproval) =>
  a.tool === "propose_project_automation" ? "Apply project settings" :
  a.tool === "draft_github_reply"
    ? "Approve and post to GitHub"
    : a.tool === "draft_git_action" && a.action === "push"
      ? "Approve and push to origin"
      : a.kind === "file_edit" ? "Apply file edit"
      : a.kind === "release_report" ? "Apply release report"
      : a.action === "stage" ? "Stage files"
      : a.action === "commit" ? "Create commit" : "Approve local action";

function ScopePicker({
  name,
  projects,
  value,
  onChange,
}: {
  name: string;
  projects: Project[];
  value: string[] | null;
  onChange: (next: string[] | null) => void;
}) {
  return (
    <fieldset style={{ border: 0, padding: 0, margin: "12px 0", display: "grid", gap: 6 }}>
      <legend style={{ padding: 0, marginBottom: 6, fontSize: 12, fontWeight: 600 }}>
        What this device can see
      </legend>
      <label style={choice}>
        <input type="radio" name={name} checked={value === null} onChange={() => onChange(null)} />
        All projects and one-off chats
      </label>
      <label style={choice}>
        <input
          type="radio"
          name={name}
          checked={value !== null}
          disabled={!projects.length}
          onChange={() => onChange(value ?? [])}
        />
        Only selected projects
      </label>
      {value !== null && (
        <div style={{ display: "grid", gap: 5, paddingLeft: 22 }}>
          {projects.map((p) => (
            <label key={p.id} style={choice}>
              <input
                type="checkbox"
                checked={value.includes(p.id)}
                onChange={(e) =>
                  onChange(e.target.checked ? [...value, p.id] : value.filter((x) => x !== p.id))
                }
              />
              {p.name}
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

function CopyLine({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="input-line" style={{ alignItems: "stretch", marginTop: 6 }}>
      <pre className="source" style={{ flex: 1, margin: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
        {text}
      </pre>
      <IconButton
        icon={copied ? Check : Copy}
        label={copied ? "Copied" : label}
        onClick={() =>
          void navigator.clipboard?.writeText(text).then(
            () => {
              setCopied(true);
              setTimeout(() => setCopied(false), 1600);
            },
            () => {},
          )
        }
      />
    </div>
  );
}

function PairingDialog({
  projects,
  seconds,
  onClose,
  onChanged,
}: {
  projects: Project[];
  seconds: number;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [scope, setScope] = useState<string[] | null>(null),
    [pairing, setPairing] = useState<Pairing | null>(null),
    [code, setCode] = useState(""),
    [left, setLeft] = useState(0),
    [error, setError] = useState(""),
    [pending, setPending] = useState(false);
  const current = useRef<Pairing | null>(null);
  current.current = pairing;
  const port = location.port || (location.protocol === "https:" ? "443" : "80");
  const page = `http://127.0.0.1:${port}/companion`;
  const tunnel = `ssh -N -L ${port}:127.0.0.1:${port} USER@HOST`;
  const status = pairing?.status;
  async function create() {
    setPending(true);
    setError("");
    try {
      const next = await api<Pairing>("/companions/pairings", "POST", { projects: scope });
      setCode(next.code || "");
      setLeft(next.expires_in);
      setPairing(next);
    } catch (e) {
      setError(asText(e));
    } finally {
      setPending(false);
    }
  }
  useEffect(() => {
    if (status !== "pending") return;
    const tick = window.setInterval(() => setLeft((s) => Math.max(0, s - 1)), 1000);
    const poll = window.setInterval(async () => {
      const id = current.current?.id;
      if (!id) return;
      try {
        const next = await api<Pairing>("/companions/pairings/" + id);
        if (current.current?.id !== id) return;
        setPairing(next);
        if (next.status === "paired") onChanged();
      } catch (e) {
        setError(asText(e));
      }
    }, 1500);
    return () => {
      clearInterval(tick);
      clearInterval(poll);
    };
  }, [pairing?.id, status]);
  /** An unattended code should not outlive the dialog that shows it. */
  function close() {
    const open = current.current;
    if (open?.status === "pending")
      void api("/companions/pairings/" + open.id, "DELETE").catch(() => {});
    onClose();
  }
  function restart() {
    setPairing(null);
    setCode("");
    setError("");
  }
  const clock = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
  return (
    <Dialog title="Pair a device" onClose={close}>
      {!pairing ? (
        <>
          <p className="meta">
            Use this workspace from another browser or phone that reaches this host over SSH port
            forwarding. Chaathans opens no new network port. The device starts read-only.
          </p>
          <ScopePicker name="pair-scope" projects={projects} value={scope} onChange={setScope} />
          {error && (
            <p className="inline-error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            <button type="button" onClick={close}>
              Cancel
            </button>
            <button
              className="primary"
              disabled={pending || (scope !== null && !scope.length)}
              onClick={create}
            >
              <KeyRound />
              Create pairing code
            </button>
          </div>
        </>
      ) : (
        <>
          {status === "pending" && (
            <>
              <p className="field" style={{ margin: 0 }}>
                <span>Pairing code</span>
              </p>
              <p
                className="mono"
                style={{ fontSize: 24, fontWeight: 600, letterSpacing: "0.06em", margin: "2px 0 4px" }}
                aria-label={"Pairing code " + code.split("").join(" ")}
              >
                {code}
              </p>
            </>
          )}
          <p className="meta update-status" role="status">
            {status === "pending" && (
              <>
                <Hourglass />
                Waiting for the device · expires in {clock}
              </>
            )}
            {status === "paired" && (
              <>
                <CircleCheck />
                Paired with {pairing.device?.name || "the device"}. It can read only until you allow
                more.
              </>
            )}
            {status === "expired" && "This code expired. Create a new one."}
            {status === "locked" && "Too many incorrect codes were entered. This code no longer works."}
            {(status === "cancelled" || status === "revoked") && "This code no longer works."}
          </p>
          {status === "pending" && (
            <ol style={{ paddingLeft: 18, display: "grid", gap: 12, margin: "12px 0" }}>
              <li>
                On the other device, forward this host’s port. Replace USER@HOST with how you reach
                this computer over SSH. On a phone, use an SSH app with local port forwarding.
                <CopyLine text={tunnel} label="Copy SSH command" />
              </li>
              <li>
                Open this link there, or open <code>{page}</code> and type the code.
                <CopyLine text={page + "#code=" + code} label="Copy pairing link" />
              </li>
            </ol>
          )}
          <p className="meta">
            The code works once and expires after {Math.round(seconds / 60)} minutes. Closing this
            dialog cancels it.
            {window.chaathansDesktop &&
              " The desktop picks a new port each time it starts, so forward the port shown here."}
          </p>
          {error && (
            <p className="inline-error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            {status === "pending" ? (
              <button type="button" onClick={close}>
                Cancel code
              </button>
            ) : status === "paired" ? (
              <button className="primary" onClick={onClose}>
                Done
              </button>
            ) : (
              <>
                <button type="button" onClick={onClose}>
                  Close
                </button>
                <button className="primary" onClick={restart}>
                  <KeyRound />
                  New code
                </button>
              </>
            )}
          </div>
        </>
      )}
    </Dialog>
  );
}

function DeviceAccess({
  device: d,
  projects,
  pending,
  change,
  allow,
  revoke,
}: {
  device: CompanionDevice;
  projects: Project[];
  pending: boolean;
  change: (body: object) => void;
  allow: () => void;
  revoke: () => void;
}) {
  const [scope, setScope] = useState<string[] | null>(d.projects);
  const key = JSON.stringify(d.projects);
  useEffect(() => setScope(d.projects), [key]);
  const edited = JSON.stringify(scope) !== key;
  return (
    <div className="record">
      <div className="record-head">
        <Smartphone />
        <strong>{d.name}</strong>
        <span className="tag">{grantLabel(d.grants)}</span>
      </div>
      <p className="meta">
        Paired {ago(d.created_at)} · {d.last_seen_at ? "Last used " + ago(d.last_seen_at) : "Not used yet"} ·{" "}
        {scopeLabel(d.projects, projects)}
      </p>
      <div className="settings-row">
        <div>
          <strong>Steer running chats</strong>
          <p>Send a correction to a turn that is already running. It cannot start chats or turns.</p>
        </div>
        <input
          type="checkbox" role="switch"
          aria-label={"Allow " + d.name + " to steer running chats"}
          checked={d.grants.steer}
          disabled={pending}
          onChange={(e) => change({ steer: e.target.checked })}
        />
      </div>
      <div className="settings-row">
        <div>
          <strong>Approve drafts</strong>
          <p>
            Decide file edits, Git actions and GitHub replies after reviewing the exact draft.
            Settings, rule and watch proposals stay on this host.
          </p>
        </div>
        <input
          type="checkbox" role="switch"
          aria-label={"Allow " + d.name + " to approve drafts"}
          checked={d.grants.approve}
          disabled={pending}
          onChange={(e) => (e.target.checked ? allow() : change({ approve: false }))}
        />
      </div>
      <details className="settings-group">
        <DisclosureSummary>
          Projects
          <span className="tag">{scopeLabel(d.projects, projects)}</span>
        </DisclosureSummary>
        <ScopePicker name={"scope-" + d.id} projects={projects} value={scope} onChange={setScope} />
        <div className="actions" style={{ paddingBottom: 12 }}>
          <button
            className="secondary"
            disabled={pending || !edited || (scope !== null && !scope.length)}
            onClick={() => change({ projects: scope })}
          >
            Save access
          </button>
        </div>
      </details>
      <div className="actions">
        <button className="secondary" disabled={pending} onClick={revoke}>
          <Unlink />
          Revoke
        </button>
      </div>
    </div>
  );
}

/** Settings → Devices. Polls only while mounted, like the Updates tab. */
export function CompanionSettings({ data }: { data: State }) {
  const [overview, setOverview] = useState<Overview | null>(null),
    [error, setError] = useState(""),
    [pending, setPending] = useState(false),
    [pairing, setPairing] = useState(false),
    [allowing, setAllowing] = useState<CompanionDevice | null>(null),
    [revoking, setRevoking] = useState<CompanionDevice | null>(null);
  const live = useRef(true);
  const load = useCallback(async () => {
    try {
      const next = await api<Overview>("/companions");
      if (live.current) {
        setOverview(next);
        setError("");
      }
    } catch (e) {
      if (live.current) setError(asText(e));
    }
  }, []);
  useEffect(() => {
    live.current = true;
    void load();
    const timer = window.setInterval(() => !document.hidden && void load(), 5000);
    return () => {
      live.current = false;
      clearInterval(timer);
    };
  }, [load]);
  async function act(f: () => Promise<unknown>) {
    setPending(true);
    setError("");
    try {
      await f();
      await load();
      return true;
    } catch (e) {
      setError(asText(e));
      return false;
    } finally {
      setPending(false);
    }
  }
  const change = (d: CompanionDevice, body: object) =>
    act(() => api("/companions/devices/" + d.id, "PATCH", body));
  const devices = overview?.devices || [];
  return (
    <>
      <p className="meta">
        Pair a browser or phone through an SSH tunnel. New devices have read-only access to the projects you choose.
      </p>
      <div className="section-head">
        <h3>Paired devices</h3>
        <button className="secondary" onClick={() => setPairing(true)}>
          <Plus />
          Pair a device
        </button>
      </div>
      {!overview && !error && <p className="empty-line">Reading paired devices…</p>}
      {devices.map((d) => (
        <DeviceAccess
          key={d.id}
          device={d}
          projects={data.projects}
          pending={pending}
          change={(body) => void change(d, body)}
          allow={() => setAllowing(d)}
          revoke={() => setRevoking(d)}
        />
      ))}
      {overview && !devices.length && (
        <p className="empty-line">No paired devices. Remote access stays off until you pair one.</p>
      )}
      {error && !allowing && !revoking && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
      {pairing && (
        <PairingDialog
          projects={data.projects}
          seconds={overview?.pairing_seconds ?? 300}
          onClose={() => {
            setPairing(false);
            void load();
          }}
          onChanged={() => void load()}
        />
      )}
      {allowing && (
        <Dialog title={"Allow approvals on " + allowing.name} onClose={() => setAllowing(null)}>
          <p>
            {allowing.name} will be able to apply file edits, run reviewed Git actions including
            pushes, and post reviewed GitHub replies. Each decision still shows the exact draft first.
            Theme, rule, view and watch proposals stay on this host.
          </p>
          {error && (
            <p className="inline-error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            <button onClick={() => setAllowing(null)}>Cancel</button>
            <button
              className="primary"
              disabled={pending}
              onClick={async () => (await change(allowing, { approve: true })) && setAllowing(null)}
            >
              Allow approvals
            </button>
          </div>
        </Dialog>
      )}
      {revoking && (
        <Dialog title={"Revoke " + revoking.name} onClose={() => setRevoking(null)}>
          <p>
            {revoking.name} loses access now and its next request is refused. Pair it again with a new
            code to restore access.
          </p>
          {error && (
            <p className="inline-error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            <button onClick={() => setRevoking(null)}>Cancel</button>
            <button
              className="primary"
              disabled={pending}
              onClick={async () =>
                (await act(() => api("/companions/devices/" + revoking.id, "DELETE"))) &&
                setRevoking(null)
              }
            >
              <Unlink />
              Revoke
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}

function PairDevice({ notice, onPaired }: { notice: string; onPaired: () => void }) {
  const [code, setCode] = useState(() => hashValue("code")),
    [name, setName] = useState(guessName),
    [error, setError] = useState(""),
    [pending, setPending] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    setPending(true);
    setError("");
    try {
      await deviceApi("/pair", "POST", { code: code.trim(), name: name.trim() });
      // Keep the used code out of history and bookmarks.
      history.replaceState(null, "", location.pathname);
      onPaired();
    } catch (err) {
      setError(asText(err));
    } finally {
      setPending(false);
    }
  }
  return (
    <div style={scroll}>
      <main className="page" style={{ maxWidth: 460 }}>
        <div className="new-center">
          <span className="new-symbol">
            <Smartphone />
          </span>
          <p className="eyebrow">Chaathans</p>
          <h1>Pair this browser</h1>
          <p className="fresh-note">Enter the code shown in Settings → Devices on the host.</p>
        </div>
        {notice && (
          <p className="inline-error" role="alert">
            {notice}
          </p>
        )}
        <form onSubmit={submit}>
          <Field label="Pairing code">
            <input
              required
              className="mono"
              autoFocus={!code}
              value={code}
              maxLength={40}
              placeholder="XXXX-XXXX-XXXX"
              autoComplete="one-time-code"
              autoCapitalize="characters"
              autoCorrect="off"
              spellCheck={false}
              onChange={(e) => setCode(e.target.value)}
            />
          </Field>
          <Field label="Device name">
            <input required maxLength={64} value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          {error && (
            <p className="inline-error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            <button className="primary" disabled={pending}>
              {pending ? <LoaderCircle className="spin" /> : <KeyRound />}
              Pair
            </button>
          </div>
        </form>
        <p className="meta" style={{ marginTop: 18 }}>
          This device starts read-only. The owner decides whether it may steer running chats or
          approve drafts and can revoke it at any time.
        </p>
      </main>
    </div>
  );
}

function useDeviceRecord<T>(path:string, revision:string, active:boolean, fail:Fail) {
  const [result,setResult] = useState<{key:string; data?:T; error?:string} | null>(null);
  const key = path + "/" + revision;
  useEffect(() => {
    if (!active) return;
    let live = true;
    deviceApi<T>(path).then(data => {if (live) setResult({key,data});})
      .catch(e => {if (live) setResult({key,error:fail(e)});});
    return () => {live=false;};
  },[active,path,key,fail]);
  return result?.key === key ? result : null;
}

function DeviceApprovalCard({
  approval: a,
  fail,
  changed,
  open,
  source,
}: {
  approval: DeviceApproval;
  fail: Fail;
  changed: () => void;
  open?: () => void;
  source?: string;
}) {
  const inspector = useInspectorSource(a.title);
  const record = useDeviceRecord<DeviceApproval>("/approvals/"+a.id, a.updated_at, !!inspector.active && a.detail === undefined, fail);
  const detail = a.detail ?? record?.data?.detail;
  const [pending, setPending] = useState(false),
    [error, setError] = useState("");
  async function decide(verb: "approve" | "reject") {
    setPending(true);
    setError("");
    try {
      await deviceApi("/approvals/" + a.id + "/" + verb, "POST", {});
      inspector.close();
      changed();
    } catch (e) {
      setError(fail(e));
    } finally {
      setPending(false);
    }
  }
  const decisions = a.status === "pending" && (a.can_decide ? <>
    <button className="primary approve-action" disabled={pending} onClick={() => decide("approve")}>{approveLabel(a)}</button>
    <button className="secondary" disabled={pending} onClick={() => decide("reject")}>Decline</button>
  </> : <p className="meta">{a.device_decidable ? "This device can read this draft only. The owner can allow approvals in Settings → Devices." : "Decide this change on the host."}</p>);
  return (
    <section className="action-card approval-review" aria-label={a.title}>
      <div className="approval-review-title"><FileDiff aria-hidden="true"/><strong>{a.title}</strong></div>
      {source && <p className="meta">{source}</p>}
      {a.description && <p className="approval-review-description">{a.description}</p>}
      {a.path && <code className="approval-path">{a.path}</code>}
      {!a.can_decide && decisions}
      <div className="approval-review-footer">
        <ApprovalStatusTag status={a.status}/>
        <div className="approval-review-actions">
          <button className={a.can_decide ? "primary approve-action" : "approval-review-details"} aria-expanded={inspector.active} onClick={e => inspector.toggle(e.currentTarget)}>
            <ChevronRight className="disclosure-mark" aria-hidden="true" />
            {inspector.active ? "Close details" : a.can_decide ? "Review and decide" : "Review details"}
          </button>
          {open && <button className="approval-review-details" onClick={open}>Open chat<ChevronRight aria-hidden="true"/></button>}
        </div>
      </div>
      {a.decided_by_device && a.status !== "pending" && <p className="meta">Decided from {a.decided_by_device}</p>}
      {inspector.panel(<>
        <section className="inspector-content" aria-label="Proposed change">
          {record?.error ? <p role="alert">{record.error}</p> : detail === undefined ? <p role="status">Loading proposal…</p>
            : a.tool === "draft_github_reply" ? <GitHubCommentPreview content={detail}/>
            : /^(?:diff --git |--- [^\n]+\n\+\+\+ )/m.test(detail) ? <PatchFiles text={detail} path={a.path || undefined} /> : <pre>{detail || a.path || a.description}</pre>}
        </section>
        {a.can_decide && a.status === "pending" && detail !== undefined && <div className="device-decision-buttons actions">{decisions}{error && <p role="alert">{error}</p>}</div>}
      </>)}
      {error && (
        <p role="alert" className="inline-error">
          {error}
        </p>
      )}
    </section>
  );
}

function DeviceActivity({ runId, fail }: { runId: string; fail: Fail }) {
  const [rows, setRows] = useState<DeviceEvent[]>([]),
    [expanded,setExpanded] = useState(false),
    [error, setError] = useState("");
  const cursor = useRef(0);
  useEffect(() => {cursor.current=0;setRows([]);},[runId]);
  useEffect(() => {
    if (!expanded) return;
    let live = true,
      timer = 0;
    const read = async () => {
      if (document.hidden) {
        if (live) timer = window.setTimeout(read,1500);
        return;
      }
      try {
        const page = await deviceApi<{ events: DeviceEvent[]; next: number }>(
          `/runs/${runId}/events?after=${cursor.current}`,
        );
        if (!live) return;
        cursor.current = page.next;
        if (page.events.length) setRows((r) => [...r, ...page.events].slice(-30));
        setError("");
      } catch (e) {
        if (live) setError(fail(e));
      }
      if (live) timer = window.setTimeout(read, 1500);
    };
    void read();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [runId,expanded,fail]);
  return (
    <details className="run-body" onToggle={e=>setExpanded(e.currentTarget.open)}>
      <DisclosureSummary>Activity</DisclosureSummary>
      {rows.map((e) => (
        <div className="event" key={e.seq}>
          <code>{e.type}</code>
          <span>{[e.title, e.text, e.status].filter(Boolean).join(" · ")}</span>
        </div>
      ))}
      {!rows.length && <p className="meta">No activity recorded yet.</p>}
      {error && <p className="inline-error">{error}</p>}
    </details>
  );
}

function DeviceRunCard({ run, live, fail }: { run: DeviceRun; live: boolean; fail: Fail }) {
  const [expanded,setExpanded] = useState(false);
  const count = run.evidence_count ?? run.evidence.length;
  const record = useDeviceRecord<DeviceRun>("/runs/"+run.id,run.updated_at,expanded && !run.evidence.length && count > 0,fail);
  const evidence = record?.data?.evidence || run.evidence;
  return (
    <div className="record">
      <div className="record-head">
        <Activity />
        <strong className="ellipsis">{run.review_of ? "Independent review" : run.title || "Agent turn"}</strong>
        <span className="tag">{STATUS[run.status] || run.status}</span>
      </div>
      {run.summary && run.status !== "completed" && <p className="meta">{run.summary}</p>}
      {run.question && (
        <p>
          <strong>Waiting for an answer on the host.</strong> {run.question}
        </p>
      )}
      {count > 0 && (
        <details className="run-body" onToggle={e=>setExpanded(e.currentTarget.open)}>
          <DisclosureSummary>Evidence ({count})</DisclosureSummary>
          {expanded && !evidence.length && <p role="status">{record?.error || "Loading evidence…"}</p>}
          {evidence.map((e, i) => (
            <details key={i}>
              <DisclosureSummary>
                {e.title}
                {e.status && <span className="tag">{e.status}</span>}
              </DisclosureSummary>
              <pre className="source">{e.content}</pre>
              {e.truncated && <p className="meta">Shortened here. Open it on the host for the full text.</p>}
            </details>
          ))}
        </details>
      )}
      {live && <DeviceActivity runId={run.id} fail={fail} />}
    </div>
  );
}

function DeviceSteer({
  detail,
  grants,
  fail,
  changed,
}: {
  detail: DeviceChatDetail;
  grants: Grants;
  fail: Fail;
  changed: () => void;
}) {
  const [text, setText] = useState(""),
    [pending, setPending] = useState(false),
    [error, setError] = useState(""),
    [sent, setSent] = useState("");
  const [coarse,setCoarse] = useState(() => matchMedia("(pointer: coarse)").matches);
  useEffect(() => {
    const media = matchMedia("(pointer: coarse)");
    const change = () => setCoarse(media.matches);
    media.addEventListener("change",change);
    return () => media.removeEventListener("change",change);
  },[]);
  if (!grants.steer)
    return (
      <p className="meta" style={{ padding: "8px 0" }}>
        Read only. The owner can allow steering in Settings → Devices on the host.
      </p>
    );
  if (!detail.steerable)
    return (
      <p className="meta" style={{ padding: "8px 0" }}>
        You can steer this chat while one of its turns is running.
        {sent && " " + sent}
      </p>
    );
  async function send(e?: { preventDefault(): void }) {
    e?.preventDefault();
    const content = text.trim();
    if (!content || pending) return;
    setPending(true);
    setError("");
    setSent("");
    try {
      await deviceApi("/chats/" + detail.id + "/steer", "POST", { content });
      setText("");
      setSent("The running turn received your correction.");
      changed();
    } catch (err) {
      setError(fail(err));
    } finally {
      setPending(false);
    }
  }
  return (
    <form className="composer" onSubmit={send} style={{ margin: "8px 0" }}>
      <label className="sr-only" htmlFor="companion-steer">
        Steer the running turn
      </label>
      <textarea
        id="companion-steer"
        rows={2}
        maxLength={64000}
        enterKeyHint={coarse ? "enter" : "send"}
        aria-describedby="companion-steer-hint"
        value={text}
        placeholder="Correct the running turn…"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229 &&
              (!coarse || e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            if (!e.repeat) void send();
          }
        }}
      />
      <div className="tools">
        <span className="meta" id="companion-steer-hint">
          {coarse ? "Return adds a line. Tap Steer to send." : "Enter steers this run. Shift+Enter adds a line."}
        </span>
        <button
          className="primary"
          style={{ marginLeft: "auto" }}
          aria-label="Steer"
          title="Steer"
          disabled={pending || !text.trim()}
        >
          {pending ? <LoaderCircle className="spin" /> : <Send />} Steer
        </button>
      </div>
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
      {sent && (
        <p className="meta" role="status">
          {sent}
        </p>
      )}
    </form>
  );
}

function DeviceChatView({
  detail,
  state,
  missing,
  back,
  fail,
  changed,
}: {
  detail: DeviceChatDetail | null;
  state: DeviceState;
  missing: boolean;
  back: () => void;
  fail: Fail;
  changed: () => void;
}) {
  const backButton = (
    <div className="actions">
      <button className="secondary" onClick={back}>
        <ArrowLeft />
        All chats
      </button>
    </div>
  );
  if (!detail)
    return (
      <>
        {backButton}
        <p className="empty-line">
          {missing ? "This chat is not available on this device." : "Opening chat…"}
        </p>
      </>
    );
  const shown = new Set<string>();
  const project = state.projects.find((p) => p.id === detail.project_id)?.name;
  return (
    <>
      {backButton}
      <p className="eyebrow" style={{ marginTop: 14 }}>
        {project || "One-off chat"}
      </p>
      <div className="transcript" style={{ padding: "8px 0 12px" }}>
        {detail.earlier_messages > 0 && (
          <p className="meta">{detail.earlier_messages} earlier messages are on the host.</p>
        )}
        {detail.messages.map((m) => {
          const run = m.run_id ? detail.runs.find((r) => r.id === m.run_id) : undefined;
          const attach = !!run && !shown.has(run.id);
          if (attach) shown.add(run.id);
          const activity = attach && <DeviceRunCard run={run} live={run.id === detail.live_run_id} fail={fail} />;
          return (
            <Fragment key={m.id}>{m.role !== "user" && activity}
            <article className={"message " + (m.role === "user" ? "user" : "assistant")}>
              <div className="byline">
                <MessageAuthor message={m} run={run} userName={m.device}/>
                {m.mode === "steer" && <span className="tag">Steer</span>}
                <ChatTime stamp={m.native_time_unknown ? null : m.created_at}/>
              </div>
              <Prose>{m.content}</Prose>
            </article>{m.role === "user" && activity}</Fragment>
          );
        })}
        {detail.runs
          .filter((r) => !shown.has(r.id))
          .map((r) => (
            <DeviceRunCard key={r.id} run={r} live={r.id === detail.live_run_id} fail={fail} />
          ))}
        {detail.approvals.map((a) => (
          <DeviceApprovalCard key={a.id} approval={a} fail={fail} changed={changed} />
        ))}
      </div>
      <DeviceSteer detail={detail} grants={state.device.grants} fail={fail} changed={changed} />
    </>
  );
}

function DeviceHome({
  state,
  open,
  fail,
  changed,
}: {
  state: DeviceState;
  open: (id: string) => void;
  fail: Fail;
  changed: () => void;
}) {
  const names = new Map(state.projects.map((p) => [p.id, p.name]));
  const groups = new Map<string, DeviceChat[]>();
  for (const c of state.chats) {
    const key = c.project_id || "";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(c);
  }
  const projectWatches = new Map<string, DeviceWatch[]>();
  for (const watch of state.watches) {
    const key = watch.project_id || ("chat:" + (watch.chat_id || ""));
    const group = projectWatches.get(key);
    if (group) group.push(watch);
    else projectWatches.set(key, [watch]);
  }
  return (
    <>
      <section aria-labelledby="companion-needs">
        <div className="section-head">
          <h3 id="companion-needs">Needs you</h3>
          {state.approvals.length > 0 && <span>{state.approvals.length}</span>}
        </div>
        {state.approvals.map((a) => (
          <DeviceApprovalCard
            key={a.id}
            approval={a}
            fail={fail}
            changed={changed}
            open={() => open(a.chat_id)}
            source={[state.chats.find(c => c.id === a.chat_id)?.title, a.project_id ? names.get(a.project_id) : "Standalone"].filter(Boolean).join(" · ")}
          />
        ))}
        {!state.approvals.length && <p className="empty-line">Nothing is waiting for a decision.</p>}
      </section>
      <section aria-labelledby="companion-chats">
        <div className="section-head">
          <h3 id="companion-chats">Chats</h3>
        </div>
        <div className="device-chat-groups">{[...groups].filter(([,chats]) => chats.length).map(([key, chats]) => (
          <div key={key || "standalone"} className="device-chat-group">
            <p className="eyebrow">{key ? names.get(key) || "Project" : "One-off chats"}</p>
            <div className="list">
              {chats.map((c) => (
                <button key={c.id} className="list-row" onClick={() => open(c.id)}>
                  {c.origin === "watch" ? <Bot aria-label="Started by Chaathans" /> : <MessageSquare />}
                  <span className="grow ellipsis">{c.title}</span>
                  {c.run_status && BUSY.has(c.run_status) && (
                    <span className="tag">{STATUS[c.run_status]}</span>
                  )}
                  <ChatTime className="meta" stamp={c.updated_at}/>
                  <ChevronRight />
                </button>
              ))}
            </div>
          </div>
        ))}</div>
        {!state.chats.length && (
          <Empty icon={MessageSquare} title="No chats to show">
            This device sees chats in {state.device.projects === null ? "every project" : "its allowed projects"}.
            Chats start on the host.
          </Empty>
        )}
      </section>
      {state.watches.length > 0 && (
        <section aria-labelledby="companion-watches">
          <div className="section-head">
            <h3 id="companion-watches">Watches</h3>
          </div>
          {Array.from(projectWatches, ([key, watches]) => {
            const first = watches[0];
            const ownerChat = state.chats.find(c => c.id === first.chat_id);
            const groupName = (first.project_id ? names.get(first.project_id) : ownerChat?.title) || "One-off chats";
            return <section key={key} className="watch-group" aria-label={groupName}>
              <h4 className="watch-group-title">{first.project_id ? <Folder aria-hidden="true"/> : <MessageSquare aria-hidden="true"/>}{groupName}</h4>
              <ul className="watch-list" role="list">{watches.map(w => (
                <li className="watch-row" key={w.id}>
                  <div className="watch-row-heading">
                    <h5>{w.name}</h5>
                    <span className="watch-state" data-state={w.enabled ? "active" : "paused"}>
                      {w.enabled ? <Radio aria-hidden="true"/> : <CirclePause aria-hidden="true"/>}{w.enabled ? "Enabled" : "Paused"}
                    </span>
                  </div>
                  {w.last_status && <div className="watch-outcome"><strong>{w.last_status === "baseline" ? "Baseline saved" : w.last_status.replaceAll("_", " ")}</strong></div>}
                  {w.chat_id && state.chats.some(c => c.id === w.chat_id) && <button type="button"
                    className="watch-result" onClick={() => open(w.chat_id!)}>Open chat<ChevronRight aria-hidden="true"/></button>}
                  <div className="watch-history">
                    {w.repository && <span><code>{w.repository}</code></span>}
                    <span>{w.last_checked_at ? <>Last checked <time dateTime={w.last_checked_at}>{ago(w.last_checked_at)}</time></> : "Awaiting first check"}</span>
                  </div>
                </li>
              ))}</ul>
            </section>;
          })}
        </section>
      )}
    </>
  );
}

function DeviceWorkspace({ onUnpaired }: { onUnpaired: (notice: string) => void }) {
  const [state, setState] = useState<DeviceState | null>(null),
    [chatId, setChatId] = useState(() => hashValue("chat")),
    [detail, setDetail] = useState<DeviceChatDetail | null>(null),
    [missing, setMissing] = useState(false),
    [offline, setOffline] = useState(""),
    [confirm, setConfirm] = useState(false),
    [leaving, setLeaving] = useState(""),
    [, setTick] = useState(0);
  const request = useRef(0),
    updated = useRef(0),
    stateSnapshot = useRef<Snapshot<DeviceState> | null>(null),
    chatSnapshot = useRef<Snapshot<DeviceChatDetail> | null>(null),
    scroller = useRef<HTMLDivElement>(null),
    target = useRef(chatId),
    busy = useRef(false),
    gone = useRef(onUnpaired);
  target.current = chatId;
  gone.current = onUnpaired;
  const fail = useCallback<Fail>((e) => {
    if (e instanceof RequestError && e.status === 401)
      gone.current("This browser is no longer paired. Ask the owner for a new code.");
    return asText(e);
  }, []);
  const refresh = useCallback(async () => {
    const seq = ++request.current,
      chat = target.current;
    try {
      const next = await pollSnapshot("/state",stateSnapshot.current,"companion");
      let found: Snapshot<DeviceChatDetail> | null = null,
        absent = false;
      if (chat)
        found = await pollSnapshot("/chats/" + chat,chatSnapshot.current,"companion").catch((e) => {
          if (e instanceof RequestError && e.status === 404) {
            absent = true;
            return null;
          }
          throw e;
        });
      if (seq !== request.current) return;
      stateSnapshot.current = next;
      chatSnapshot.current = found;
      busy.current = !!found?.data.live_run_id || next.data.chats.some((c) => !!c.run_status && BUSY.has(c.run_status));
      setState(next.data);
      setDetail(found?.data || null);
      setMissing(absent);
      setOffline("");
      updated.current=Date.now();
    } catch (e) {
      // Keep the last known state while the host sleeps or the tunnel drops.
      if (seq === request.current) setOffline(fail(e));
    }
  }, [fail]);
  useEffect(() => {
    let live = true,
      timer = 0;
    const loop = async () => {
      if (!document.hidden) await refresh();
      if (live) timer = window.setTimeout(loop, busy.current ? 1500 : 4500);
    };
    void loop();
    const onVisible = () => { if (!document.hidden) void refresh(); };
    document.addEventListener("visibilitychange",onVisible);
    return () => {
      live = false;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange",onVisible);
    };
  }, [chatId, refresh]);
  useEffect(() => {
    const pop = () => {
      setDetail(null);
      setChatId(hashValue("chat"));
    };
    addEventListener("popstate", pop);
    return () => removeEventListener("popstate", pop);
  }, []);
  useEffect(() => {
    const timer = window.setInterval(() => setTick((t) => t + 1), 30000);
    return () => clearInterval(timer);
  }, []);
  const prefs = state?.preferences;
  useAppearance(prefs);
  const title = chatId ? detail?.title || "Chat" : "Workspace";
  useEffect(() => {
    document.title = title + " · Chaathans companion";
  }, [title]);
  function open(id: string) {
    setDetail(null);
    setMissing(false);
    setChatId(id);
    history.pushState(null, "", id ? "#chat=" + encodeURIComponent(id) : location.pathname);
    scroller.current?.scrollTo(0, 0);
  }
  async function forget() {
    setLeaving("");
    try {
      await deviceApi("/forget", "POST", {});
      onUnpaired("");
    } catch (e) {
      setLeaving(fail(e));
    }
  }
  if (!state)
    return (
      <div className="boot">
        <span className="brand-mark">
          <BrandMark />
        </span>
        <h1>Chaathans</h1>
        {offline ? (
          <>
            <p>{offline}</p>
            <button className="secondary" onClick={() => void refresh()}>
              Try again
            </button>
          </>
        ) : (
          <p>
            <LoaderCircle className="spin" />
            Opening workspace…
          </p>
        )}
      </div>
    );
  return (
    <div style={scroll} ref={scroller}>
      <main className="page" aria-labelledby="companion-title">
        <header className="page-head">
          <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
            <span className="brand-mark">
              <BrandMark />
            </span>
            <div style={{ minWidth: 0 }}>
              <p className="eyebrow" style={{ margin: 0 }}>
                Chaathans · {state.device.name}
              </p>
              <h1 id="companion-title" className="ellipsis">
                {title}
              </h1>
            </div>
          </div>
          <div className="actions">
            <span className="tag" title="What the owner allows on this device">
              {grantLabel(state.device.grants)}
            </span>
            <IconButton icon={LogOut} label="Unpair this browser" onClick={() => setConfirm(true)} />
          </div>
        </header>
        {offline && (
          <p className="inline-error" role="status" style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <CircleAlert />
            Cannot reach the host. Showing the update from{" "}
            {new Date(updated.current).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}. Retrying…
          </p>
        )}
        {chatId ? (
          <DeviceChatView
            detail={detail}
            state={state}
            missing={missing}
            back={() => open("")}
            fail={fail}
            changed={() => void refresh()}
          />
        ) : (
          <DeviceHome state={state} open={open} fail={fail} changed={() => void refresh()} />
        )}
      </main>
      {confirm && (
        <Dialog title="Unpair this browser" onClose={() => setConfirm(false)}>
          <p>This browser loses access to the host now. Pairing again needs a new code from the owner.</p>
          {leaving && (
            <p className="inline-error" role="alert">
              {leaving}
            </p>
          )}
          <div className="dialog-actions">
            <button onClick={() => setConfirm(false)}>Cancel</button>
            <button className="primary" onClick={forget}>
              <LogOut />
              Unpair
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

/** The page a paired browser or phone opens at /companion. */
export function CompanionApp() {
  const [stage, setStage] = useState<"loading" | "offline" | "pair" | "paired">("loading"),
    [notice, setNotice] = useState("");
  const check = useCallback(async () => {
    setStage("loading");
    try {
      const session = await deviceApi<{ paired: boolean; device: CompanionDevice | null }>("/session");
      // A pairing link opened in an already paired browser offers to replace that access.
      if (session.paired && hashValue("code"))
        setNotice(
          "This browser is already paired as " + session.device?.name + ". Pairing again replaces that access.",
        );
      setStage(session.paired && !hashValue("code") ? "paired" : "pair");
    } catch (e) {
      setNotice(asText(e));
      setStage("offline");
    }
  }, []);
  useEffect(() => {
    document.title = "Chaathans companion";
    void check();
  }, [check]);
  if (stage === "paired")
    return (
      <DeviceWorkspace
        onUnpaired={(message) => {
          setNotice(message);
          setStage("pair");
        }}
      />
    );
  if (stage === "pair")
    return (
      <PairDevice
        notice={notice}
        onPaired={() => {
          setNotice("");
          setStage("paired");
        }}
      />
    );
  return (
    <div className="boot">
      <span className="brand-mark">
        <BrandMark />
      </span>
      <h1>Chaathans</h1>
      {stage === "offline" ? (
        <>
          <p>Cannot reach the host. Check the SSH tunnel and try again.</p>
          <button className="secondary" onClick={() => void check()}>
            Try again
          </button>
        </>
      ) : (
        <p>
          <LoaderCircle className="spin" />
          Connecting to the host…
        </p>
      )}
    </div>
  );
}
