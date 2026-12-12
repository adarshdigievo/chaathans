import { activeRun, type Message, type Run } from "./types";

function plain(text: string) {
  return text.replace(/\[([^\]\n]+)\]\([^\s)]+\)/g, "$1").replace(/\*\*([^*]+)\*\*|`([^`]+)`/g, (_, strong, code) => strong || code).trim();
}

// Retain ordinary prose for the composer. Fenced code, quotations, and
// indented code may themselves contain sample "Next steps" headings.
function replyProse(text: string): string {
  if (text.length > 32_000) return "";
  let fence = "";
  return text.split("\n").filter(line => {
    const marker = line.match(/^ {0,3}(`{3,}|~{3,})/);
    if (marker) {
      if (!fence) fence = marker[1];
      else if (marker[1].startsWith(fence) && line.trim() === marker[1]) fence = "";
      return false;
    }
    return !fence && !/^(?: {4}|\t|\s*>)/.test(line);
  }).join("\n").trim();
}

const stepHeading = /^(?:(?:suggested )?next steps?|possible follow[- ]ups?|what to try next)$/i;
const offer = /^(?:would you like me to|shall I|should I|do you want me to)\s+(.+)\?$/i;
const generalWords = new Set(("the and for you are out was has can see its will our when than how just any done only " +
  "then this that these those them they could would should about after before into with from above " +
  "show give make check test tests review changes change project files file source example concrete " +
  "explain finding findings answer result results steps follow next again please some work more using need " +
  "your what does have here also implementation investigate print exercise trace").split(" "));

function terms(text: string) {
  return (text.toLowerCase().match(/[\p{L}\d]{3,}/gu) || []).filter(word => !generalWords.has(word));
}

function offeredStep(answer: string, request: string): string | undefined {
  let inSteps = false;
  const context = new Set(terms(request));
  const lines = answer.split("\n").map(line => line.trim()).filter(Boolean);
  for (const [index, line] of lines.entries()) {
    const heading = plain(line.replace(/^#{1,6}\s+/, ""));
    const intro = heading.indexOf(":");
    const label = intro < 0 ? heading : heading.slice(0, intro).trim();
    const startsSteps = stepHeading.test(label);
    const bullet: RegExpMatchArray | null = inSteps ? line.match(/^(?:[-*+]|\d+[.)])\s+(.+)/) : null;
    const question = index === lines.length - 1 && line.match(offer);
    const candidate = (startsSteps && intro >= 0 && heading.slice(intro + 1).trim()) ||
      (bullet && bullet[1]) || (question && question[1]);
    if (candidate) {
      const draft = plain(candidate);
      if (draft.length >= 12 && draft.length <= 160 && /^\p{L}/u.test(draft) && !/\bor\b/i.test(draft) &&
          terms(draft.replace(/^\S+\s*/, "")).some(term => context.has(term))) {
        const text = draft[0].toUpperCase() + draft.slice(1);
        return /[.!?]$/.test(text) ? text : text + ".";
      }
    } else if (!startsSteps) {
      for (const term of terms(line)) context.add(term);
    }
    inSteps = startsSteps || Boolean(bullet);
  }
}

export function suggestedPrompt(history: Message[] | undefined, runs: Run[]): string | undefined {
  const message = history?.at(-1);
  if (!history || message?.role !== "assistant" || !message.content.trim() || runs.some(activeRun)) return;
  const run = message.run_id ? runs.find(item => item.id === message.run_id) : undefined;
  if (run && (run.status !== "completed" || (run.final_message_id && run.final_message_id !== message.id))) return;

  const result = run?.experiment_result;
  if (result?.verdict && ["regressed", "still_fails", "mixed"].includes(result.verdict)) {
    const failure = result.checks.find(check => check.phase === "candidate" && /^(failed|fail|error)$/i.test(check.outcome)
      && check.title.trim().length > 3 && check.title.length <= 100 && check.title !== "Isolated command");
    if (failure) return "Investigate why “" + failure.title.trim() + "” failed on the candidate and rerun the check.";
  }
  const user = history.slice(-8).reverse().find(item => item.role === "user");
  if (user) return offeredStep(replyProse(message.content), user.content.slice(-3000));
}
