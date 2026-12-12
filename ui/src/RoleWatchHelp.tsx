import { Info } from "lucide-react";
import { useState, type ReactNode } from "react";
import "./project-role.css";

const contributor = "Only pull requests you opened are watched. Each new review from Copilot, a maintainer or another contributor starts a separate project chat. The agent checks the feedback and drafts any fixes.";
const maintainer = "Each new issue or incoming pull request starts a project chat. The agent validates issues and drafts fixes. For pull requests, it reads the diff, looks up CI for that commit and chooses checks that fit the change. It also follows up on reviews of your own pull requests.";
const custom = "Set up your own watches in Watches.";
export const roleWatchReview = "Configured automatic reviewers check the work. You approve changes and GitHub replies in Needs you.";

export function roleWatchDescription(role: string | undefined) {
  switch (role?.toLowerCase()) {
    case "contributor": return contributor;
    case "maintainer": return maintainer;
    default: return custom;
  }
}

export function RoleHelpRow({id, label, detail, children}: {
  id:string; label:ReactNode; detail?:string; children:ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return <div className="settings-row project-role-row">
    <div>
      <div className="project-role-label">{label}
        <button type="button" className="icon" title="About project roles" aria-label="About project roles" aria-expanded={open} aria-controls={id}
          onClick={() => setOpen(value => !value)} onKeyDown={e => {
            if (e.key === "Escape" && open) { e.preventDefault(); setOpen(false); }
          }}><Info size={15} aria-hidden="true"/></button>
      </div>
      {detail && <p>{detail}</p>}
    </div>
    {children}
    <div id={id} className="project-role-help" hidden={!open}>
      <dl><dt>Contributor</dt><dd>{contributor}</dd><dt>Maintainer</dt><dd>{maintainer}</dd><dt>Custom role</dt><dd>{custom}</dd></dl>
      <p>{roleWatchReview}</p>
      <p>Automatic watches use the project’s GitHub remote and your signed-in GitHub CLI account. Set workspace initiative to Medium or High to run them. Local experiments are a separate project setting.</p>
    </div>
  </div>;
}
