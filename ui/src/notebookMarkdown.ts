import { micromark } from "micromark";
import { gfm, gfmHtml } from "micromark-extension-gfm";

const options = { extensions: [gfm()], htmlExtensions: [gfmHtml()] };
self.onmessage = ({ data }: MessageEvent<{ id: number; markdown: string }>) => {
  try {
    self.postMessage({ id: data.id, result: micromark(data.markdown, options) });
  } catch {
    self.postMessage({ id: data.id, error: "Could not preview this Markdown." });
  }
};
