import { test, expect } from "@playwright/test";
import { proactiveTaskBrief } from "../src/ProactiveTaskBrief";
import type { ChatDetail, Run, State, Watch } from "../src/types";

const chat: ChatDetail = {id:"c", title:"Research", project_id:null, origin:"user", updated_at:"", messages:[], runs:[]};
const data: Pick<State,"projects"|"watches"|"suggestions"> = {projects:[],watches:[]};
const sensor: Run = {id:"check", chat_id:"c", origin:"watch", title:"Check", status:"completed", summary:"",
  started_at:"", created_at:"", updated_at:"", evidence:[], watch_id:"w"};
const writer: Run = {...sensor, id:"work", source_run_id:sensor.id, status:"running"};
const watch: Watch = {id:"w", name:"Inbox", path:"", interval_seconds:60, project_id:null, enabled:true,
  last_checked_at:null, next_check_at:null, last_status:"checked"};

test("an ordinary chat stays ordinary until its schedule reports; a deep link keeps the historical task", () => {
  const schedule = {...watch, kind:"schedule", chat_id:chat.id, prompt:"Use next quarter’s prices."};
  const config = {...data,watches:[schedule]};
  expect(proactiveTaskBrief(chat, config)).toBeNull();
  const report = {...sensor, watch_name:"Price changes", summary:"Compare this quarter’s prices.\nLong supporting details"};
  const analysis = {...writer,schedule_owner_chat_id:chat.id};
  const followedUp = {...chat,runs:[report, analysis, {...sensor, id:"manual",origin:"user",watch_id:undefined}]};
  expect(proactiveTaskBrief(followedUp, config)).toBeNull();
  expect(proactiveTaskBrief(followedUp, config, analysis.id)).toMatchObject({label:"Scheduled task",task:"Compare this quarter’s prices."});
  expect(proactiveTaskBrief({...chat,runs:[report,analysis]}, data)?.task).toBe("Compare this quarter’s prices.");
});

test("old event chats retain the specific GitHub subject, reviewer and intent after the watch is removed", () => {
  for (const [work, label, verb] of [["issue_fix","Issue triage","Validate"],["feedback_fix","Review feedback","Check Ada’s feedback"],["pr_review","Pull request review","Review"]] as const) {
    const source = {...sensor, repository:"garden/seeds",subject_number:12,github_work:work,reviewer:"Ada",
      title:"New issue · garden/seeds#12: Drop inactive samples"};
    const brief = proactiveTaskBrief({...chat,origin:"watch",runs:[source,{...writer,github_work:work}]},data);
    expect(brief).toMatchObject({label});
    expect(brief?.task).toContain(verb);
    expect(brief?.task).toContain("garden/seeds#12");
    expect(brief?.task).toContain("Drop inactive samples");
    expect(brief?.watch).toBeUndefined();
  }
});

test("experiment intent uses the target and recorded change paths; title or prompt text alone never marks a manual chat", () => {
  const sample = {...writer,experiment:true,assignment:"internal agent instructions",experiment_result:{checks:[],changed_files:["totals.py"]}};
  expect(proactiveTaskBrief({...chat,origin:"watch",runs:[{...sensor,experiment_focus:"project"}, sample]},data)?.task).toContain("totals.py");
  const historical = {...sample, source_run_id:undefined,title:"Improve totals"};
  expect(proactiveTaskBrief({...chat,runs:[historical]},data)).toMatchObject({label:"Project experiment",task:"Improve totals. Proposed edits: totals.py."});
  const fallback = {...sample, background_provider_reason:"Antigravity only supports foreground work. This experiment uses Codex."};
  expect(proactiveTaskBrief({...chat,origin:"watch",runs:[sensor,fallback]},data)?.why).toContain(fallback.background_provider_reason);
  const specific = proactiveTaskBrief({...chat,origin:"watch",runs:[{...sensor,experiment_focus:"eval/total.py"},sample]},data);
  expect(specific?.task).toContain("eval/total.py");
  expect(specific?.task).not.toContain("internal agent");
  expect(proactiveTaskBrief({...chat,title:"Experiment · garden",runs:[{...sensor, id:"user",origin:"user"}]},data)).toBeNull();
});

test("a suggestion draft and a release watch can explain why they exist before the first agent reply", () => {
  expect(proactiveTaskBrief({...chat,title:"Track release latency",suggestion_id:"s"},data)).toMatchObject({label:"Suggested task",task:"Track release latency"});
  const release = {...watch, kind:"github_release",watch_chat_id:chat.id,repository:"garden/seeds"};
  expect(proactiveTaskBrief({...chat,origin:"watch"}, {...data,watches:[release]})).toMatchObject({label:"Upstream release",watch:release});
  const old = {...chat,origin:"watch",runs:[{...sensor,provider:"github-release",title:"garden/seeds released v2"}]};
  expect(proactiveTaskBrief(old, data)?.task).toContain("garden/seeds v2");
});

test("a completed experiment shows one readable finding from its writer", () => {
  const source = {...sensor, experiment_focus:"tests/e2e_test.go", summary:"Internal watch assignment"};
  const run = {...writer, experiment:true, status:"completed", summary:"## Summary\nFixed the order of duplicate warnings in `pkg/params.go`. Added two tests."};
  const brief = (current: Run) => proactiveTaskBrief({...chat, origin:"watch", runs:[source,current]},data);
  expect(brief(run)?.task).toContain("tests/e2e_test.go");
  expect(brief(run)?.result).toBe("Fixed the order of duplicate warnings in pkg/params.go.");
  expect(brief({...run,status:"running"})?.result).toBeUndefined();
  expect(brief({...run,summary:"",assignment:"Private instructions"})?.result).toBeUndefined();
  expect(brief({...run,answer_source:"recorded_checks"})?.result).toBeUndefined();
  expect(brief({...run,summary:brief(run)!.task})?.result).toBeUndefined();
  expect(brief({...run,summary:"Task completed."})?.result).toBeUndefined();
});

test("a source review distinguishes waiting for the local runner from GitHub CI", () => {
  const source = {...sensor, github_work:"pr_review" as const, repository:"garden/seeds",subject_number:12};
  const status = (overrides: Partial<Run>) => proactiveTaskBrief({...chat,origin:"watch",
    runs:[source,{...writer, github_work:source.github_work, ...overrides}]},data)?.verification;
  expect(status({status:"running", pending_verification:1})).toBe("Tests waiting");
  expect(status({status:"completed", pending_verification:1})).toBe("Review ready · tests waiting");
  expect(status({github_ci_pending:true})).toBe("GitHub checks running");
  expect(status({status:"completed", pending_verification:0, github_ci_pending:false})).toBeUndefined();
});
