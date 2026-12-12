import { useEffect, useState } from "react";
import { api, asText } from "./types";

/** Only fetch memory bodies when their owner is open. Ignore replies for previous selections. */
export function useMemoryResource<T>(path?: string, version?: string | number) {
  const [state,setState] = useState<{path:string;version?:string|number;data?:T;error?:string}>();
  const [attempt,setAttempt] = useState(0);
  useEffect(() => {
    setState(undefined);
    if (!path) return;
    const controller = new AbortController();
    api<T>(path,"GET",undefined,controller.signal)
      .then(data=>{if (!controller.signal.aborted) setState({path,version,data});})
      .catch(cause=>{if (!controller.signal.aborted) setState({path,version,error:asText(cause)});});
    return () => controller.abort();
  }, [path,version,attempt]);
  const result = path && state?.path === path && state.version === version ? state : undefined;
  return {data:result?.data,error:result?.error,retry:()=>setAttempt(n=>n + 1)};
}
