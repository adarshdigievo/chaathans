import { InspectorLayout } from "../src/Inspector";
import type { Preview } from "@storybook/react-vite";
import { fixtureResponse, resetFixtures } from "../playground/fixtures";
import "../src/design.css";
import "../src/workspace.css";
import "../playground/preview.css";

const theme = new URL(location.href).searchParams.get("theme") || "system";
if (theme === "dark" || theme === "light") document.documentElement.dataset.theme = theme;
const setup = window as Window & { __fixtureFetch?: boolean };
if (!setup.__fixtureFetch) {
  setup.__fixtureFetch = true;
  const original = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    if (url.origin === location.origin && url.pathname.startsWith("/api/")) {
      const path = url.pathname.slice(4);
      const body = request.method === "POST" && /^\/chats\/[^/]+\/(?:files|attachments)$/.test(path)
        ? { bytes:await request.blob() }
        : request.method === "GET" || request.method === "HEAD" ? {} : await request.json().catch(() => ({}));
      const response = await fixtureResponse(path, request.method, body, url.searchParams);
      const decision = /^\/approvals\/([^/]+)\/(approve|reject)$/.exec(path);
      if (decision && request.method === "POST" && response.ok) {
        window.dispatchEvent(new CustomEvent("playground-decision", { detail: { id: decision[1], decision: decision[2] } }));
      }
      return response;
    }
    if (url.origin !== location.origin || !["GET", "HEAD"].includes(request.method) || url.pathname.startsWith("/companion/")) {
      return Response.json({ error: "This preview uses sample data." }, { status: 403 });
    }
    return original(request);
  };
}
document.documentElement.style.setProperty("--preview-imp", 'url("' + new URL("watchful-imp.svg", location.href).href + '")');
const preview: Preview = {
  decorators: [Story => <InspectorLayout><Story /></InspectorLayout>],
  parameters: { layout: "fullscreen" },
  loaders: [async ({ id }) => {
    resetFixtures();
    document.body.dataset.story = id.startsWith("workspace--") ? "workspace" : "component";
    return {};
  }],
};
export default preview;
