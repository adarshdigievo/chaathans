// Codex forwards selected env_vars by name. Rename opaque host aliases only
// inside this trusted, user-configured MCP subprocess. Its stdio is the MCP pipe.
const { spawn } = require("node:child_process");
const [mapping, command, ...args] = process.argv.slice(2);
const env = { ...process.env };
for (const key of ["ANTHROPIC_API_KEY","OPENAI_API_KEY","CODEX_API_KEY"]) delete env[key];
for (const [name, source] of Object.entries(JSON.parse(mapping))) {
  if (!/^CHAATHANS_MCP_CRED_[A-F0-9]+$/.test(source) || !Object.hasOwn(env, source)) process.exit(2);
  env[name] = process.env[source];
}
for (const name of Object.keys(env)) {
  if (name.startsWith("CHAATHANS_MCP_CRED_")) delete env[name];
}
const child = spawn(command, args, { env, stdio: "inherit", shell: false });
child.on("error", () => {process.exitCode = 1;});
child.on("exit", code => {process.exitCode = code ?? 1;});
for (const sig of ["SIGTERM","SIGINT"]) process.on(sig, () => {child.kill(sig);});
