import { api, asText } from "./types";

export type ListedChat = {
  id:string; title:string; cwd:string | null; updated_at:string | null; imported_chat_id:string | null;
  project_path?:string | null; suggested_project_id?:string | null;
};
export type ImportSelection = {chat: ListedChat; target: string};
export type ImportProgress = {
  running: boolean;
  stopping: boolean;
  total: number;
  completed: number;
  copied: number;
  chatIds: Map<string, string>;
  failures: Map<string, string>;
  choices: ImportSelection[];
};
type Listener = (progress: ImportProgress) => void;

const running = new Map<string, ImportProgress>();
const unseen = new Map<string, ImportProgress>();
const listeners = new Map<string, Set<Listener>>();

export function watchImport(key: string, listener: Listener) {
  const group = listeners.get(key) ?? new Set<Listener>();
  listeners.set(key, group);
  group.add(listener);
  const current = running.get(key) || unseen.get(key);
  unseen.delete(key);
  if (current) listener(current);
  return () => {
    group.delete(listener);
    if (!group.size) listeners.delete(key);
  };
}

function publish(key: string, state: ImportProgress) {
  if (state.running) running.set(key, state);
  else {
    running.delete(key);
    if (!listeners.has(key)) {
      unseen.set(key, state);
      if (unseen.size > 8) unseen.delete(unseen.keys().next().value!);
    }
  }
  listeners.get(key)?.forEach(listener => listener(state));
}

export function stopImport(key: string) {
  const state = running.get(key);
  if (state) publish(key, {...state, stopping: true});
}

export async function startImport(key: string, endpoint: string, choices: ImportSelection[],
  custom: boolean, account: string | undefined, changed: () => void) {
  if (running.has(key) || !choices.length) return;
  let next = 0;
  publish(key, {running:true, stopping:false, completed:0, copied:0, total:choices.length, chatIds:new Map(), failures:new Map(), choices});
  async function copy() {
    while (!running.get(key)?.stopping && next < choices.length) {
      const {chat, target} = choices[next++];
      const id = chat.id;
      try {
        const result = await api<{chat_id: string; imported: boolean}>(endpoint + "/import", "POST", {
          session_id: id, account, ...(custom ? {confirm_launch:true} : {}),
          ...(target === "@auto" ? {} : {project_id: target === "@standalone" ? null : target}),
        });
        const current = running.get(key)!;
        publish(key, {...current, completed:current.completed + 1, copied:current.copied + Number(result.imported),
          chatIds:new Map(current.chatIds).set(id,result.chat_id)});
      } catch (error) {
        const current = running.get(key)!;
        publish(key, {...current, completed:current.completed + 1, failures:new Map(current.failures).set(id,asText(error))});
      }
    }
  }
  // A registered adapter has a per-launch consent step. Built-in histories can replay independently.
  const workers = custom ? 1 : Math.min(3, choices.length);
  await Promise.all(Array.from({length:workers}, copy));
  const completed = running.get(key)!;
  publish(key, {...completed, running:false});
  if (completed.chatIds.size) changed();
}

export function progressText(job: ImportProgress | null) {
  if (!job) return "";
  if (job.running) return job.stopping ? "Finishing active imports…" : `Imported ${job.completed - job.failures.size} of ${job.total}…`;
  const existing = job.chatIds.size - job.copied;
  const remaining = job.total - job.completed;
  return [
    job.copied && `Imported ${job.copied} ${job.copied === 1 ? "chat" : "chats"}.`,
    existing && `${existing} already imported.`,
    job.failures.size && "Check the highlighted chats and retry.",
    remaining && `${remaining} still selected.`,
  ].filter(Boolean).join(" ");
}
