import { approvalPath } from "./approvalPath";
import { ReportLink } from "./ReportLink";
import { AgentSignIn } from "./AgentSignIn";
import { AgentMark } from "./AgentMark";
import { ArrowRight, CheckCheck, ChevronDown, ChevronRight, CircleAlert, CircleCheck, GitPullRequest, Inbox, Radio } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ApprovalCard, IssueFileReview } from "./Chat";
import { ApprovalStatusTag, DisclosureSummary, Empty } from "./controls";
import { Question } from "./RunQuestion";
import { api, asText, approvalStatus, proposalStatusLabel, providerName, type Digest, type Route, type Run, type State } from "./types";
import { decisionRoute, inboxRoute, kinds, origin, type Item, type Go } from "./attention";
import { experimentReviews, measuredVerdicts } from "./experimentReview";
import { ExperimentChecks, ExperimentFileActions } from "./ExperimentResult";
import "./attention-inbox.css";

export function AttentionSidebar({ items, data, route, go }: { items: Item[]; data: State; route: Route; go: Go }) {
  const requests = items.filter(item => item.kind !== "experiment");
  const results = items.filter(item => item.kind === "experiment");
  function section(title: string, list: Item[], optional: boolean) {
    const target = optional && list.length ? inboxRoute(list[0]) : {view:"approvals" as const};
    const current = route.view === "approvals" && !route.project
      && (optional ? list.some(item => item.key === route.id) : !results.some(item => item.key === route.id));
    return <div className="side-group attention-nav">
      <button className="side-heading" aria-current={current ? "page" : undefined} onClick={() => go(target)}>
        {title}<span>{list.length}</span>
      </button>
      {list.slice(0, 3).map(item => {
        const { Icon, label } = kinds[item.kind];
        const { projectName, chatName } = origin(data, item);
        const description = [label, item.title, projectName, chatName].join(" · ");
        return <button className={optional ? "side-row" : "side-row attention"} key={item.key} aria-label={description} title={description}
          aria-current={route.view === "approvals" && route.id === item.key ? "location" : undefined}
          onClick={() => go(decisionRoute(data, item))}><Icon/><span className="ellipsis">{item.title}</span></button>;
      })}
    </div>;
  }
  return <>{(requests.length > 0 || !results.length) && section("Needs you", requests, false)}
    {results.length > 0 && section("Experiment results", results, true)}</>;
}

function RetryHeldReview({run,refresh}: {run:Run; refresh:()=>void}) {
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  return <><p>{run.summary || "This reviewer stopped before finishing."}</p>
    <button type="button" className="secondary" disabled={busy} onClick={async () => {
      setBusy(true); setError("");
      try { await api("/runs/"+run.id+"/retry","POST",{}); await refresh(); }
      catch (cause) { setError(asText(cause)); } finally { setBusy(false); }
    }}>Retry review</button>{error && <p role="alert">{error}</p>}</>;
}

export function AttentionInbox({ data, items, route, go, refresh, report }: {
  data: State; items: Item[]; route: Route; go: Go; refresh: () => void; report: (message: string) => void;
}) {
  const scoped = route.project ? items.filter(x => x.projectId === route.project) : items;
  const experiments = scoped.filter(x => x.kind === "experiment").length;
  const requests = scoped.length - experiments;
  const counts = [
    (requests > 0 || experiments === 0) && (requests === 1 ? "1 open request" : requests + " open requests"),
    experiments > 0 && (experiments === 1 ? "1 experiment ready to review" : experiments + " experiments ready to review"),
  ].filter(Boolean).join(" · ");
  const page = useRef<HTMLDivElement>(null);
  const selected = scoped.find(x => x.key === route.id || ("files" in x && x.files?.some(a => "approval-" + a.id === route.id)));
  const project = data.projects.find(x => x.id === route.project);
  const selectedKey = selected?.key;
  const runsById = new Map(data.runs.map(r => [r.id,r]));
  const waiting = data.approvals.filter(a => a.status === "preparing" && runsById.get(a.run_id)?.github_work && (!route.project || a.project_id === route.project));
  useEffect(() => {
    if (route.id) {
      const target = selectedKey ? page.current?.querySelector<HTMLButtonElement>('[aria-expanded="true"]') : page.current?.querySelector<HTMLElement>("h1");
      if (target && !target.contains(document.activeElement)) {
        const detail = selected?.approval && document.activeElement === document.body && page.current?.querySelector<HTMLElement>(".attention-form");
        (detail || target).focus({preventScroll:true});
      }
    }
  }, [route.id, selectedKey]);

  return <div className="page attention-page" ref={page}>
    <h1 tabIndex={-1}>Needs you</h1>
    <p className="attention-scope" role="status" aria-label="Inbox scope and count">{counts} · {route.project ? project?.name || "Unavailable project" : "All projects and one-off chats"}
      {route.project && <button onClick={() => go({ view: "approvals" })}>View all</button>}</p>
    {scoped.length ? [false,true].map(optional => {
      const rows = scoped.filter(item => (item.kind === "experiment") === optional);
      if (!rows.length) return null;
      return <section key={String(optional)}>
        {optional && <h2 className="section-head">Optional experiments</h2>}
        <ul className="attention-list">{rows.map(item => {
      const { label, action, Icon } = kinds[item.kind];
      const { projectName, chatName, chat } = origin(data, item);
      const expanded = selectedKey === item.key;
      const detailsId = "attention-details-" + item.key;
      const writer = item.kind === "experiment" ? item.run : item.approval && runsById.get(item.approval.run_id);
      const verdict = writer?.experiment_result?.verdict;
      const measured = verdict && (item.kind === "experiment" || item.approval?.kind === "file_edit") ? measuredVerdicts[verdict][0] : null;
      const filesLabel = item.kind === "experiment" ? item.files.length + (item.files.length === 1 ? " file to review" : " files to review") : null;
      const draftStatus = item.approval && proposalStatusLabel(item.approval,writer);
      const openChat = chat && !chat.archived ? () => go(decisionRoute(data, item)) : undefined;
      return <li key={item.key} className={item.approval ? "approval-inbox-item" : item.kind === "signin" ? "signin-inbox-item" : undefined}>
        <button className="attention-row" aria-label={[label, item.title, filesLabel, item.approval && (draftStatus || approvalStatus(item.approval.status)), measured, projectName + " · " + chatName, expanded ? "Hide details" : action].filter(Boolean).join(" · ")} aria-expanded={expanded} aria-controls={expanded ? detailsId : undefined}
          onClick={() => go(expanded ? { view: "approvals", project: route.project } : inboxRoute(item, route.project))}>
          {item.kind === "signin" ? <span className="attention-icon"><AgentMark id={item.provider.id}/></span> : <Icon className="attention-icon" aria-hidden="true"/>}
          <span className="attention-content">
            <strong id={detailsId+"-title"}>{item.approval ? approvalPath(item.title,item.approval.path).content :
              expanded && item.kind === "question" && !item.run.question?.delivery_note ? item.run.question?.message || item.title : item.title}</strong>
            <span className="approval-inbox-meta">{item.kind === "signin"
              ? <small>{chat ? projectName+" · "+chatName : "Workspace sign-in"}</small>
              : <>{item.approval ? <ApprovalStatusTag status={item.approval.status} label={draftStatus}/> : <span className="attention-type">{filesLabel || label}</span>}<small>{measured && measured + " · "}{projectName}{item.kind === "experiment" ? " · Completed experiment" : " · " + chatName}</small></>}
            </span>
          </span>
          <span className="attention-action">{!expanded && action}{expanded ? <ChevronDown/> : <ChevronRight/>}</span>
        </button>
        {expanded && <div className="attention-form" id={detailsId} tabIndex={-1} role="group" aria-label={item.title}>
          {item.kind === "signin" && <AgentSignIn key={item.provider.id} provider={item.provider} refresh={refresh} inInbox/>}
          {(item.kind === "question" || item.kind === "permission") && item.run.question && <Question key={item.run.id + ":" + item.run.question.id} run={item.run} question={item.run.question}
            labelledBy={item.kind === "question" ? detailsId+"-title" : undefined}
            agent={item.run.provider ? providerName(data.providers, item.run.provider) : undefined} refresh={refresh}/>}
          {item.kind === "review" && <RetryHeldReview run={item.run} refresh={refresh}/>}
          {item.kind === "experiment" && <>
            {item.run.experiment_result && <ExperimentChecks result={item.run.experiment_result} approvals={item.files}/>}
            <p>Changes stay in the private copy until you apply them.</p>
            <ExperimentFileActions run={item.run} approvals={item.files} changed={refresh}/>
            {item.files.map(a => <details key={a.id} className="experiment-file-disclosure" open={item.files.length === 1 || route.id === "approval-" + a.id}>
              <DisclosureSummary>{a.path || a.title}</DisclosureSummary>
              <ApprovalCard approval={a} run={item.run} changed={refresh}/>
            </details>)}
          </>}
          {item.approval && (item.files && writer
            ? <IssueFileReview inInbox files={item.files} run={writer} project={projectName} changed={refresh} openChat={openChat} report={report}/>
            : <ApprovalCard inInbox openChat={openChat} approval={item.approval} run={writer} changed={refresh}/>)}
          {!item.approval && chat && !chat.archived && <button className="attention-chat" onClick={() => go(item.kind === "signin" ? {view:"chat",id:chat.id} : decisionRoute(data, item))}>Open chat<ArrowRight/></button>}
        </div>}
      </li>;
    })}</ul>
      </section>;
    }) : !waiting.length && <Empty icon={Inbox} title="All caught up">Questions and approvals will appear here.</Empty>}
    {waiting.length > 0 && <details className="settings-group">
      <DisclosureSummary>Drafts in progress ({waiting.length})</DisclosureSummary>
      <ul className="attention-list">{waiting.map(a => <li key={a.id}>
        <button className="attention-row" onClick={() => go({view:"chat",id:a.chat_id,run:a.run_id})}>
          <GitPullRequest className="attention-icon" aria-hidden="true"/>
          <span className="attention-content"><strong>{approvalPath(a.title,a.path).content}</strong>
            <ApprovalStatusTag status={a.status} label={proposalStatusLabel(a,runsById.get(a.run_id))}/></span><ChevronRight/>
        </button>
      </li>)}</ul>
    </details>}
  </div>;
}

type DigestItem = Digest["projects"][number]["items"][number];

function digestResult(item: DigestItem) {
  const failed = ["failed", "error", "blocked", "interrupted", "cancelled", "canceled"];
  const outcome = item.outcome || "";
  const detail = failed.includes(item.status || "") ? item.status : outcome || item.status;
  const text = detail?.replaceAll("_", " ");
  const tone = failed.includes(detail || "") ? "issue" : ["clean", "completed", "passed"].includes(detail || "") ? "success" : "quiet";
  return { tone, Icon: tone === "issue" ? CircleAlert : tone === "success" ? CircleCheck : CheckCheck,
    label: [item.source ? "Agent assessment" : "Result", text].filter(Boolean).join(" · ") };
}

function digestEntry(data: State, pending: Item[], item: DigestItem, project: string | undefined, experimentLabel?: string) {
  const run = data.runs.find(r => r.id === item.id);
  const chat = data.chats.find(c => c.id === item.chat_id && !c.archived);
  let target: Route | null = null;
  let action = "";
  if (chat) {
    target = {view: "chat", id: chat.id, run: item.kind === "result" || item.kind === "experiment_changes" ? run?.id : undefined};
    action = "Open chat";
  } else if (["gap", "catchup", "catchup_pending"].includes(item.kind) && data.watches.some(w => w.id === item.id)) {
    target = {view: "watches", project};
    action = "Open watches";
  } else if (run) {
    target = {view: "activity", project};
    action = "Open activity";
  }

  const request = pending.find(x => {
    if (item.kind === "approval") {
      const ids = item.approval_ids ?? [item.id];
      return (x.approval && ids.includes(x.approval.id)) || ("files" in x && x.files?.some(a => ids.includes(a.id)));
    }
    if (item.kind !== "question" || x.run?.id !== item.id || !x.run.question) return false;
    // Older snapshots only stored the original question text.
    return item.question_id ? x.run.question.id === item.question_id : (x.run.question.message || x.run.title) === item.title;
  });
  if (request) return {...kinds[request.kind], tone: "attention", target: inboxRoute(request, request.projectId || undefined)};
  if (item.kind === "question") {
    const {Icon, label} = kinds[item.question_kind === "permission" ? "permission" : "question"];
    return {Icon, tone: "quiet", label: label + (run ? " · no longer waiting" : ""), target, action};
  }
  if (item.kind === "approval") {
    if (item.approval_ids) return {Icon: GitPullRequest, tone: "quiet", label: "File review closed", target, action};
    const approval = data.approvals.find(a => a.id === item.id);
    const tone = approval?.status === "approved" ? "success" : approval?.status === "stale" || approval?.status === "unconfirmed" ? "attention" : "quiet";
    return {Icon: GitPullRequest, tone, label: approval ? "Approval · " + approvalStatus(approval.status) : "Approval", target, action};
  }
  if (["gap", "catchup", "catchup_pending"].includes(item.kind)) return {Icon: Radio, tone: item.kind === "gap" ? "attention" : "quiet", label: item.kind === "gap" ? "Coverage gap" : item.kind === "catchup_pending" ? "Check pending" : "Watch catch-up", target, action};
  if ((item.kind === "result" || item.kind === "experiment_changes") && (run?.experiment || item.experiment)) {
    const status = experimentLabel || item.status;
    return {...digestResult(item), label: ["Project experiment", status].filter(Boolean).join(" · "), target, action: chat ? "Open experiment" : action};
  }
  return {...digestResult(item), target, action};
}

export function DigestEntries({ data, items, go }: {data: State; items: Item[]; go: Go}) {
  const reviews = experimentReviews(data);
  const entries = data.digest?.projects.flatMap(group => group.items) ?? [];
  const pending = entries.filter(entry =>
    digestEntry(data,items,entry,undefined).target?.view === "approvals");
  const counts = [pending.filter(x=>x.kind === "approval").length, pending.filter(x=>x.kind === "question").length,
    entries.filter(x=>x.kind === "result").length];
  return <>
    <p className="digest-counts">{counts.map((n,i)=>n+" "+["approval","question","result"][i]+(n===1 ? "" : "s")).join(" · ")}
      {pending.length > 0 && <button className="chat-inline-action" onClick={()=>go({view:"approvals"})}>Open Needs you</button>}
    </p>
    {data.digest?.projects.map(group => {
    const project = data.projects.find(p => p.id === group.project_id);
    const name = project?.name || (group.project_id ? group.name : "One-off chats");
    return <section className="digest-group" key={group.project_id || "standalone"}>
      <h2 className="section-head">{name}</h2>
      <ul className="attention-list">{group.items.map(item => {
        const {Icon, tone, label, action, target} = digestEntry(data, items, item, project?.id, reviews.get(item.id)?.label);
        const body = <>
          <Icon className="attention-icon" data-tone={tone} aria-hidden="true"/>
          <span className="attention-content">
            <strong>{item.kind === "question" ? item.title.split("\n")[0] : item.title}</strong>
            <span className="attention-type">{label}</span>
            {item.source?.outcome && item.source.outcome !== "triggered" && <small>
              Source check · {item.source.outcome.replaceAll("_", " ")}{item.source.summary ? " — " + item.source.summary : ""}
            </small>}
            {item.summary && <small>{item.summary}</small>}
          </span>
          {target && <span className="attention-action">{action}<ChevronRight/></span>}
        </>;
        return <li key={item.kind + item.id}>
          {target ? <ReportLink className="attention-row" source={"digest:"+item.kind+":"+item.id} go={go} target={target}>{body}</ReportLink> : <div className="attention-row">{body}</div>}
          {item.source?.checks?.length ? <details className="digest-checks"><DisclosureSummary>Check evidence ({item.source.checks.length})</DisclosureSummary>
            {item.source.checks.map((check, i) => <div key={i}><strong>{check.title}</strong><pre>{check.content}</pre></div>)}
          </details> : null}
        </li>;
      })}</ul>
    </section>;
  })}</>;
}
