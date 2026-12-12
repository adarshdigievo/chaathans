import { expect, test } from "@playwright/test";
import { browserReport } from "../src/browserReport";

const previousLocation = Object.getOwnPropertyDescriptor(globalThis, "location");
test.beforeAll(() => {
  Object.defineProperty(globalThis, "location", { configurable: true, value: new URL("http://127.0.0.1:38118/") });
});
test.afterAll(() => {
  if (previousLocation) Object.defineProperty(globalThis, "location", previousLocation);
  else Reflect.deleteProperty(globalThis, "location");
});

test("ordinary commands, tests, diffs, and external tool output do not produce browser previews", () => {
  const text = "https://docs.example.org/ ![diagram](diagram.png)";
  const run = {
    summary: "",
    evidence: ["check", "test", "diff", "proposal"].map(kind => ({ kind, title: "Local check", content: text })),
  };
  expect(browserReport(run, [
    { type: "tool", id: "shell", kind: "execute", input: { command: "whoami" }, terminal: { output: text } },
    { type: "tool", id: "shell", status: "completed", result: JSON.stringify({ ok: true, url: "https://example.org" }) },
    { type: "tool", id: "other", input: { server: "other-tools", tool: "workspace_browser" }, result: text },
  ])).toEqual({ pages: [], images: [] });
});

test("acknowledged visits, reported sources and explicit screenshots retain their origin", () => {
  const page = "https://example.org/actual";
  const id = "d".repeat(64);
  const request = { type: "tool", id: "same", session_id: "one", kind: "execute" };
  const browserInput = { server: "chaathans-workspace", tool: "workspace_browser" };
  const run = {
    summary: "Source: https://example.org/research?view=all#details",
    evidence: [
      { kind: "source", title: "Documentation", content: "https://example.org/guide" },
      { kind: "screenshot", title: "Preview", content: "", image_id: id },
    ],
  };
  expect(browserReport(run, [
    { type: "evidence", kind: "page", url: page },
    { ...request, input: JSON.stringify(browserInput) },
    { ...request, session_id: "another", status: "completed", result: { ok: true, url: "https://other.example" } },
    { ...request, status: "completed", result: [{ type: "text", text: JSON.stringify({ ok: true, url: page }) }] },
    { ...request, id: "older", input: browserInput, result: { ok: true, url: "https://example.org/older" } },
    { ...request, id: "failed", input: browserInput, status: "failed", result: { ok: true, url: "https://failed.example" } },
    { ...request, id: "pending", input: browserInput, result: { ok: false, url: "https://pending.example" } },
    { type: "evidence", kind: "page", url: "https://example.org/oauth/authorize" },
  ])).toEqual({
    pages: [
      { url: page, source: "Opened in Chaathans" },
      { url: "https://example.org/older", source: "Opened in Chaathans" },
      { url: "https://example.org/guide", source: "Documentation" },
      { url: "https://example.org/research", source: "Run summary" },
    ],
    images: [{ id, title: "Preview" }],
  });
});
