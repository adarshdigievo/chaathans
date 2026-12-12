// Local session metadata, conversation replay and first-send branching via Claude's SDK.
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { createRequire } = require("node:module");
const { pathToFileURL } = require("node:url");

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const pageSize = 50;

function iso(value) {
  if (typeof value !== "number" && (typeof value !== "string" || !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value))) return undefined;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toISOString() : undefined;
}

function conversationMessage(row) {
  if ((row.type !== "user" && row.type !== "assistant") || row.is_meta || row.isSynthetic ||
      row.isCompactSummary || row.isCompletedLocalCommand || row.parent_tool_use_id || row.parent_agent_id ||
      (row.origin && row.origin.kind !== "human") || row.message?.model === "<synthetic>") return;
  const content = row.message?.content;
  const text = typeof content === "string" ? content : Array.isArray(content) ?
    content.filter(block => block?.type === "text" && typeof block.text === "string").map(block => block.text).join("\n") : "";
  const model = row.type === "assistant" && typeof row.message?.model === "string" ? row.message.model : undefined;
  if (text.trim()) return {role:row.type, text, timestamp:iso(row.timestamp), model};
}

async function history(sdk, request) {
  if (request.action === "list") {
    const cursor = request.cursor ?? "0";
    if (typeof cursor !== "string" || !/^\d{1,12}$/.test(cursor)) throw Error("Invalid cursor");
    const offset = Number(cursor);
    const rows = await sdk.listSessions({offset, limit:pageSize + 1});
    const sessions = rows.slice(0, pageSize).filter(row => uuid.test(row.sessionId)).map(row => ({
      id:row.sessionId, title:(row.customTitle || row.summary || "Claude chat").slice(0,240),
      cwd:row.cwd || null, updated_at:iso(row.lastModified), created_at:iso(row.createdAt),
    }));
    return {supported:true, detail:"", sessions, next_cursor:rows.length > pageSize ? String(offset+pageSize) : null};
  }
  if (!["load","fork"].includes(request.action) || typeof request.id !== "string" || !uuid.test(request.id)) throw Error("Invalid request");
  const cwd = request.cwd ?? null;
  if (cwd !== null && (typeof cwd !== "string" || !path.isAbsolute(cwd))) throw Error("Invalid session folder");
  const location = cwd ? {dir:cwd} : {};
  const info = await sdk.getSessionInfo(request.id, location);
  if (info?.sessionId !== request.id || (cwd && info.cwd !== cwd)) throw Error("Session folder changed");
  if (request.action === "fork") {
    if (!cwd) throw Error("Session has no original folder");
    const fork = await sdk.forkSession(request.id, location);
    if (!uuid.test(fork.sessionId) || fork.sessionId === request.id) throw Error("No independent session");
    return {id:fork.sessionId};
  }
  const messages = [];
  let bytes = 0;
  for (const row of await sdk.getSessionMessages(request.id, location)) {
    const message = row.session_id === request.id && conversationMessage(row);
    if (!message) continue;
    messages.push(message);
    bytes += Buffer.byteLength(message.text);
    if (messages.length > 16000 || bytes > 32 * 1024 * 1024) {
      return {messages:[], can_resume:false, detail:"This conversation exceeds the local import limit."};
    }
  }
  return {messages, cwd:info.cwd ?? null, created_at:iso(info.createdAt), updated_at:iso(info.lastModified),
    can_resume:!!info.cwd, detail:messages.length ? "" : "Claude returned no conversation text."};
}

async function main() {
  const dep = createRequire(path.resolve(process.argv[2], "package.json"));
  const sdk = await import(pathToFileURL(dep.resolve("@anthropic-ai/claude-agent-sdk")).href);
  const result = await history(sdk, JSON.parse(readFileSync(0, "utf8")));
  process.stdout.write(JSON.stringify(result));
}

main().catch(() => {process.exitCode = 1;});
