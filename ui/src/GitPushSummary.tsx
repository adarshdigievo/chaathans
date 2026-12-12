import { Terminal } from "lucide-react";
import type { Approval } from "./types";

export function GitPushSummary({approval}: {approval:Approval}) {
  const push = approval.value!;
  const ref = push.target_ref || push.branch;
  const branch = ref?.replace(/^refs\/heads\//, "");
  return <>
    <div className="approval-review-title git-push-operation"><Terminal aria-hidden="true"/><strong>
      <code>git push origin{branch ? " " + branch : ""}</code>
    </strong></div>
    <p className="approval-target-line approval-review-description">{ref && <code>{ref}</code>}{ref && push.destination && <span>to</span>}
      {push.destination && <code>{push.destination}</code>}</p>
  </>;
}
