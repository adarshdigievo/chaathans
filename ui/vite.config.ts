import { defineConfig } from "vite";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
export default defineConfig({
  // The decoder's default export uses an entity table and works in workers and windows.
  resolve: { alias: { "decode-named-character-reference": require.resolve("decode-named-character-reference") } },
  build: {
    outDir: "../src/chaathans/web",
    emptyOutDir: true,
    license: { fileName: "licenses/frontend.txt" },
  },
  server: { host: "127.0.0.1" },
});
