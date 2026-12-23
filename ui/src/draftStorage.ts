import type { AgentSelection } from "./chatFiles";

// The desktop host gets a new loopback origin on each launch. Keep unsent
// drafts in the desktop profile. Web clients use storage local to their tab's origin.
// Both composers use this tab's latest edit if persistent storage fills up.
const unsavedText = new Map<string, string | null>();
function save(key: string, value: string | null) {
  try {
    if (window.chaathansDesktop?.draftValue) window.chaathansDesktop.draftValue(key,value);
    else if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key,value);
    unsavedText.delete(key);
  } catch (error) {
    if (key.startsWith("chaathans.draft.")) unsavedText.set(key,value);
    throw error;
  }
}
export const draftStorage = {
  getItem(key:string): string | null {
    if (unsavedText.has(key)) return unsavedText.get(key) ?? null;
    const native = window.chaathansDesktop?.draftValue;
    return native ? native(key) : localStorage.getItem(key);
  },
  setItem(key:string, value:string) { save(key,value); },
  removeItem(key:string) { save(key,null); },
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
