import { chatAge } from "./projectTree";
import { relative } from "./types";

export function ChatTime({stamp, compact, className}: {stamp: string | null; compact?: boolean; className?: string}) {
  if (!stamp || !Number.isFinite(Date.parse(stamp))) return null;
  return <time className={className} dateTime={stamp} title={new Date(stamp).toLocaleString()}>
    {compact ? chatAge(stamp) : relative(stamp)}
  </time>;
}
