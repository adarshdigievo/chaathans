// Ask the installed Claude CLI for the same structured data used by its /usage command.
// No user message is sent and the control session is never persisted.
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { createRequire } = require("node:module");
async function main() {
  const [packageDir, cli] = process.argv.slice(2);
  const dep = createRequire(path.join(packageDir, "package.json"));
  const { query } = await import(pathToFileURL(dep.resolve("@anthropic-ai/claude-agent-sdk")).href);
  let end;
  const closed = new Promise(resolve => { end = resolve; });
  async function* emptyInput() { await closed; }
  const session = query({prompt: emptyInput(), options: {
    pathToClaudeCodeExecutable: cli, persistSession: false, tools: [], settingSources: [],
    strictMcpConfig: true, env: process.env, extraArgs: {restricted: null}, cwd: process.cwd()
  }});
  try {
    const data = await session.usage_EXPERIMENTAL_MAY_CHANGE_DO_NOT_RELY_ON_THIS_API_YET();
    process.stdout.write(JSON.stringify(data.rate_limits_available ? data.rate_limits : null));
  } finally {
    end();
    session.close();
  }
}
main().catch(() => {process.exitCode = 1;});
