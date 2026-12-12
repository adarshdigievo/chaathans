import type { ReactNode } from "react";
import { ChatTime } from "./ChatTime";
import { CopyMessageButton } from "./ResponseActions";
import type { Message } from "./types";

export function TurnMeta({message, children}: {message: Message; children: ReactNode}) {
  return <div className="byline">
    {children}
    <ChatTime stamp={message.native_time_unknown ? null : message.created_at}/>
    {message.role !== "assistant" && message.content && <CopyMessageButton content={message.content} className="copy-message" label="Copy message"/>}
  </div>;
}
