import type { Run } from "./types";
import { focusTranscriptTarget } from "./transcriptFocus";

export const questionKey = (run: Run) => "question:" + run.id + (run.question?.id ? ":" + run.question.id : "");

export function focusDecision(root: HTMLElement, key: string) {
  const target = Array.from(root.querySelectorAll<HTMLElement>("[data-decision-key]"))
    .find(el => el.dataset.decisionKey === key);
  if (!target) return false;
  focusTranscriptTarget(target, "center");
  return true;
}
