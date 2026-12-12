import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ChatDetail } from "./types";

const pageSize = 80;

/** Keep large imported transcripts readable without mounting every Markdown document. */
export function useImportedHistory(chat: ChatDetail, focusMessage: (id: string) => boolean) {
  const count = useMemo(() => {
    if (!chat.native_import) return 0;
    const firstLocal = chat.messages.findIndex(m => !m.imported || !!m.run_id);
    return firstLocal < 0 ? chat.messages.length : firstLocal;
  }, [chat.native_import, chat.messages]);
  const [range, setRange] = useState<{ start: number; end: number } | null>(null);
  const focusAfterRender = useRef("");
  const end = Math.min(range?.end ?? count, count);
  const start = Math.min(range?.start ?? (count > 2 * pageSize ? count - pageSize : 0), end);

  const reveal = useCallback((id: string) => {
    if (focusMessage(id)) return;
    const index = chat.messages.findIndex(m => m.id === id);
    if (index < 0 || index >= count || (index >= start && index < end)) return;
    const from = Math.max(0, Math.min(index - Math.floor(pageSize / 2), count - pageSize));
    focusAfterRender.current = id;
    setRange({start:from, end:Math.min(count, from + pageSize)});
  }, [chat.messages, count, start, end, focusMessage]);

  function showEarlier() {
    const from = Math.max(0, start - pageSize);
    focusAfterRender.current = chat.messages[from].id;
    setRange({start:from, end});
  }
  function showNewer() {
    focusAfterRender.current = chat.messages[end].id;
    setRange({start, end:Math.min(count, end + pageSize)});
  }
  useLayoutEffect(() => {
    if (focusAfterRender.current && focusMessage(focusAfterRender.current)) focusAfterRender.current = "";
  }, [range, focusMessage]);
  return {start, end, count, reveal, showEarlier, showNewer, latest:() => setRange(null)};
}
