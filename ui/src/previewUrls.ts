export function localHost(host: string) {
  return ["localhost", "localhost.", "127.0.0.1", "[::1]"].includes(host.toLowerCase());
}
export function previewURL(text: string) {
  try {
    const url = new URL(text);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return null;
    if (url.origin === location.origin || (localHost(url.hostname) && localHost(location.hostname) && url.port === location.port)) return null;
    return url;
  } catch { return null; }
}
export function sourceURLs(text: string) {
  const urls = new Set<string>();
  for (const match of text.matchAll(/https?:\/\/[^\s<>"'`]+/g)) {
    const url = previewURL(match[0].replace(/[.,;)\]]+$/, ""));
    if (url) urls.add(url.href);
    if (urls.size >= 6) break;
  }
  return [...urls];
}

// Query strings and hashes may carry signed URLs, OAuth codes or private state.
// A source reference always identifies the reported page without those fields.
export function evidenceURL(text: string) {
  const url = previewURL(text);
  if (!url || /(?:^|\/)(?:auth|oauth|token|session|invite|reset-password)(?:\/|$)/i.test(url.pathname)) return null;
  if (Array.from(url.searchParams.keys()).some(key => /token|code|secret|pass|credential|signature|api[_-]?key|authorization/i.test(key))) return null;
  if (/(?:[a-f0-9]{40,}|[a-z0-9_-]{60,})/i.test(url.pathname)) return null;
  url.search = ""; url.hash = "";
  return url;
}
