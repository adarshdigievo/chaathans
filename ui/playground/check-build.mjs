import { readFile, copyFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const at = (relative) => fileURLToPath(new URL(relative, import.meta.url));
const catalog = JSON.parse(await readFile(at("./catalog.json"), "utf8"));
const index = JSON.parse(await readFile(at("../storybook-static/index.json"), "utf8"));
const built = Object.values(index.entries).filter(entry => entry.type === "story").map(entry => entry.id).sort();
const expected = catalog.map(entry => entry.id).sort();
if (new Set(expected).size !== expected.length || JSON.stringify(built) !== JSON.stringify(expected)) {
  throw Error("Storybook index differs from the review catalog. Built: " + built.join(", "));
}
await copyFile(at("./catalog.json"), at("../storybook-static/catalog.json"));
console.log("Verified " + built.length + " reviewable stories.");
