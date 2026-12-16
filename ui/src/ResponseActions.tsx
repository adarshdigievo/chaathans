import { Check, Copy, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import "./response-actions.css";

async function copyText(text: string) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }

  // A self-hosted HTTP tab may only offer the native copy command.
  const previous = document.activeElement;
  const selection = window.getSelection();
  const ranges = selection
    ? Array.from({length: selection.rangeCount}, (_, index) => selection.getRangeAt(index).cloneRange())
    : [];
  const field = document.createElement("textarea");
  field.value = text;
  field.readOnly = true;
  field.className = "clipboard-source";
  document.body.append(field);
  try {
    field.focus({preventScroll: true});
    field.select();
    if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
  } finally {
    field.remove();
    if (previous instanceof HTMLElement) previous.focus({preventScroll: true});
    if (selection && ranges.length) {
      selection.removeAllRanges();
      for (const range of ranges) selection.addRange(range);
    }
  }
}

const actionNames: Record<string, string> = {
  "Copy response":"Copy", "Quote in reply":"Quote", "Inspect run":"Inspect",
  "Request independent review":"Request review", "Queuing review":"Queuing review",
};

export function ChatActionButton({icon: Icon, label, hint = label, className = "", ...props}: Pick<
  ButtonHTMLAttributes<HTMLButtonElement>, "className" | "disabled" | "onClick" | "aria-expanded"
> & {
  icon: LucideIcon; label: string; hint?: string;
}) {
  const [dismissed, setDismissed] = useState(false);
  return <button {...props} type="button" aria-label={label} className={"chat-action " + className}
    onFocus={() => setDismissed(false)} onPointerEnter={() => setDismissed(false)}
    onKeyDown={e => { if (e.key === "Escape") setDismissed(true); }}>
    <Icon aria-hidden="true"/>
    {actionNames[label] && <span className="response-label" aria-hidden="true">{actionNames[label]}</span>}
    {!dismissed && <span className="chat-action-hint" aria-hidden="true">{hint}</span>}
  </button>;
}

export function CopyMessageButton({content, label, className}: {
  content: string | (() => string);
  label: string;
  className?: string;
}) {
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 2500);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const copied = notice === "Copied";
  async function copy() {
    try {
      await copyText(typeof content === "function" ? content() : content);
      setNotice("Copied");
    } catch {
      setNotice("Clipboard unavailable");
    }
  }
  const Icon = copied ? Check : Copy;
  return <>
    <ChatActionButton icon={Icon} className={className} label={label} hint={notice || label} onClick={copy}/>
    <span className={notice && !copied ? "clipboard-error" : "sr-only"} role="status">{notice}</span>
  </>;
}

export function ResponseActions({content, children}: {content: string; children?: ReactNode}) {
  if (!content && !children) return null;
  return <div role="group" aria-label="Response actions" className="response-actions">
    {content && <CopyMessageButton content={content} label="Copy response" className="copy-response"/>}
    {children}
  </div>;
}

export function ResponseCodeBlock({children}: {children?: ReactNode}) {
  const code = useRef<HTMLPreElement>(null);
  return <div className="response-code-block">
    <pre ref={code}>{children}</pre>
    <CopyMessageButton content={() => code.current?.textContent ?? ""} label="Copy code" className="copy-code"/>
  </div>;
}
