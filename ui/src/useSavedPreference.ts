import { useRef, useState } from "react";

/** Show the user's choice immediately and send writes in order, even on a slow host. */
export function useSavedPreference<T extends number | boolean>(saved: T, save?: (value: T) => Promise<void>) {
  const [pending, setPending] = useState<T | null>(null);
  const writes = useRef(Promise.resolve());
  const latest = useRef(0);
  function commit(value: T) {
    setPending(value);
    if (!save) return;
    const version = ++latest.current;
    writes.current = writes.current.then(async () => {
      if (version !== latest.current) return;
      try { await save(value); }
      finally { if (version === latest.current) setPending(null); }
    }).catch(() => {}); // The save callback reports failures to the user.
  }
  return [pending ?? saved, commit] as const;
}
