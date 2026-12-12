import type { AgentSelection } from "./chatFiles";

// The desktop host gets a new loopback origin on each launch. Keep unsent
// drafts in the desktop profile. Web clients use storage local to their tab's origin.
export const draftStorage = {
  getItem(key:string): string | null {
    const native = window.chaathansDesktop?.draftValue;
    return native ? native(key) : localStorage.getItem(key);
  },
  setItem(key:string, value:string) {
    if (window.chaathansDesktop?.draftValue) window.chaathansDesktop.draftValue(key,value);
    else localStorage.setItem(key,value);
  },
  removeItem(key:string) {
    if (window.chaathansDesktop?.draftValue) window.chaathansDesktop.draftValue(key,null);
    else localStorage.removeItem(key);
  },
};

export interface DraftWriter {
  provider?: string;
  choices: Record<string, AgentSelection>;
}

export function readDraftWriter(scope: string): DraftWriter {
  try {
    const saved = JSON.parse(draftStorage.getItem("chaathans.draft-model." + scope) || "null");
    if (saved && typeof saved === "object" && !Array.isArray(saved)) {
      if (typeof saved.provider === "string" && saved.choices && typeof saved.choices === "object") return saved;
      // Earlier drafts saved choices by connector, without an active connector.
      return {choices: saved};
    }
  } catch { /* Storage may be unavailable. */ }
  return {choices: {}};
}
