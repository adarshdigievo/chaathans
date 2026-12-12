import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { DisclosureSummary } from "./controls";
import { previewURL } from "./previewUrls";

type GitHubReply = {
  action: "review" | "comment";
  repository: string;
  number: number;
  body: string;
  revision?: string;
  require_pr_head?: boolean;
};

function readReply(value: unknown, content?: string): GitHubReply | undefined {
  if (value == null && content) {
    try { value = JSON.parse(content); } catch { return; }
  }
  if (!value || typeof value !== "object") return;
  const reply = value as Partial<GitHubReply>;
  if ((reply.action === "review" || reply.action === "comment") &&
      typeof reply.repository === "string" && /^[\w.-]+\/[\w.-]+$/.test(reply.repository) &&
      typeof reply.number === "number" && Number.isSafeInteger(reply.number) && reply.number > 0 &&
      typeof reply.body === "string" && (reply.revision == null || typeof reply.revision === "string"))
    return reply as GitHubReply;
}

export function GitHubCommentPreview({value, content}: {value?: unknown; content?: string}) {
  const reply = readReply(value, content);
  const raw = value == null ? content : JSON.stringify(value, null, 2);
  const issueType = reply?.action === "review" || reply?.require_pr_head ? "pull" : "issues";
  const target = reply && `https://github.com/${reply.repository}/${issueType}/${reply.number}`;
  return <div className="github-comment-preview">
    {reply && target ? <>
      <p className="github-comment-destination">
        <span>{reply.action === "review" ? "Review on" : "Comment on"}{" "}
          <a href={target} target="_blank" rel="noreferrer">{reply.repository}#{reply.number}</a>
        </span>
        {reply.revision && <span>Commit <code title={reply.revision}>{reply.revision.slice(0, 7)}</code></span>}
      </p>
      <div className="markdown">
        <Markdown remarkPlugins={[remarkGfm]} components={{
          a: ({href, children}) => {
            const url = href && previewURL(href);
            return url ? <a href={url.href} target="_blank" rel="noreferrer">{children}</a> : <span>{children}</span>;
          },
          img: ({alt}) => <em>{alt || "Image attachment"}</em>,
        }}>{reply.body}</Markdown>
      </div>
    </> : <p>The saved GitHub draft could not be previewed.</p>}
    {raw && <details className="github-comment-raw">
      <DisclosureSummary>Raw JSON</DisclosureSummary><pre>{raw}</pre>
    </details>}
  </div>;
}
