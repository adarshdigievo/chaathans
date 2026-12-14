const assert = require('node:assert/strict');
const { randomBytes } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { _electron } = require(require.resolve('playwright', { paths: [path.resolve(__dirname, '../../ui')] }));

const token = () => randomBytes(7).toString('hex');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const exe = process.platform === 'darwin' ? 'Chaathans.app/Contents/MacOS/Chaathans' :
  process.platform === 'win32' ? 'Chaathans.exe' : 'Chaathans';
const appDir = process.env.CHAATHANS_TEST_PACKAGE || path.resolve(__dirname, '../out', 'Chaathans-' + process.platform + '-' + process.arch);
async function request(page, url, body, method) {
  return page.evaluate(async ({url, body, method}) => {
    const res = await fetch(url, { method: method || (body ? 'POST' : 'GET'),
      headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body) });
    if (!res.ok) throw new Error(res.status + ' ' + await res.text());
    return res.json();
  }, { url, body, method });
}
async function held(app) {
  return app.evaluate(({powerSaveBlocker}) => Array.from({length: 128}, (_, i) => powerSaveBlocker.isStarted(i)).some(Boolean));
}
async function turn(app, page, check, prompt, allowEdit) {
  const { run } = await request(page, '/api/chats/' + check.chat + '/messages', { content: prompt });
  assert.ok(run, 'Expected an agent turn, but the host handled a local command');
  assert.ok(run.started_on_desktop, check.provider + ': foreground origin was not recorded');
  let observed = false;
  let answered;
  for (let i = 0; i < 280; i++) {
    const current = await request(page, '/api/runs/' + run.id);
    observed ||= await held(app);
    if (current.status === 'waiting' && current.question?.id !== answered) {
      const q = current.question;
      const input = JSON.parse(q.tool?.input || '{}');
      const target = check.provider === 'copilot' ? input.fileName : input.file_path;
      assert.ok(allowEdit && q.kind === 'permission' && q.tool.kind === 'edit' && typeof target === 'string' &&
        path.resolve(check.folder, target) === path.join(check.folder, 'proof.txt'), 'Unexpected native permission request');
      const choices = q.requestedSchema.properties.option.oneOf;
      const once = choices.find(option => /allow|accept|yes/i.test(option.title) && !/always|session/i.test(option.title));
      assert.ok(once, 'Expected a one-time workspace permission');
      await request(page, '/api/runs/' + run.id + '/answer', { question_id: q.id, values: { option: once.const } });
      answered = q.id;
    } else if (!['queued', 'running', 'waiting', 'starting'].includes(current.status)) {
      assert.equal(current.status, 'completed', check.provider + ': ' + current.status + ' ' + current.summary);
      assert.equal(current.workspace_tools, 'native_project');
      assert.ok(current.session_id);
      const history = await request(page, '/api/chats/' + check.chat);
      const reply = history.messages.filter(m => m.role === 'assistant' && m.run_id === run.id).at(-1)?.content;
      assert.ok(reply);
      return { session: current.session_id, continuation: current.continuation, model: current.model, observed, reply };
    }
    await sleep(700);
  }
  throw new Error(check.provider + ' turn timed out');
}
async function main() {
  const providers = process.argv.slice(2);
  if (!providers.length || providers.some(p => !['codex','claude','copilot'].includes(p))) {
    throw new Error('Specify the signed-in providers to test (codex, claude, copilot).');
  }
  const scratch = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans native check ')));
  const checks = [], result = [];
  const env = { ...process.env, CHAATHANS_AGENT_UPDATE_CHECKS: '0', CHAATHANS_DATA_DIR: path.join(scratch, 'data') };
  if (process.platform === 'darwin') env.PATH = '/usr/bin:/bin:/usr/sbin:/sbin';
  async function launch() {
    const app = await _electron.launch({ executablePath: path.join(appDir, exe), chromiumSandbox: true, env, timeout: 45000 });
    try {
      const page = await app.firstWindow({ timeout: 45000 });
      await page.getByRole('button').first().waitFor({ timeout: 45000 });
      return { app, page };
    } catch (error) { await app.close(); throw error; }
  }
  try {
    let { app, page } = await launch();
    try {
      await request(page, '/api/preferences', { keep_awake: true }, 'PATCH');
      for (const provider of providers) {
        const folder = path.join(scratch, provider + ' project');
        await fs.mkdir(folder);
        await fs.writeFile(path.join(folder, 'proof.txt'), 'initial\n');
        const project = await request(page, '/api/projects', { path: folder });
        const chat = await request(page, '/api/chats', { project_id: project.id, provider, title: 'Packaged ' + provider });
        const check = { provider, chat: chat.id, folder, memory: token(), file: token(), fresh: token() };
        console.log('Checking native edit with ' + provider);
        const first = await turn(app, page, check,
          'Read proof.txt and use your native editing tool to replace its contents with ' + check.file +
          ' and a newline. Only change that file. The conversation-only code is ' + check.memory + '. Keep that code in this conversation. Reply once done.', true);
        assert.equal((await fs.readFile(path.join(folder, 'proof.txt'), 'utf8')).trim(), check.file);
        assert.equal(first.continuation, 'new');
        check.session = first.session;
        check.observed = first.observed;
        checks.push(check);
      }
    } finally { await app.close(); }
    ({ app, page } = await launch());
    try {
      for (const check of checks) {
        await fs.writeFile(path.join(check.folder, 'proof.txt'), check.fresh + '\n');
        console.log('Checking restored session with ' + check.provider);
        const resumed = await turn(app, page, check,
          'Read proof.txt again using your native file tool. Reply with both the chat-only code I gave earlier and the value you read now.', false);
        assert.ok(['resumed', 'loaded'].includes(resumed.continuation), 'Expected native session restoration');
        assert.equal(resumed.session, check.session);
        assert.ok(resumed.reply.includes(check.memory) && resumed.reply.includes(check.fresh));
        assert.ok(check.observed || resumed.observed, 'Expected the opt-in power blocker during a user turn');
        result.push({ provider: check.provider, model: resumed.model, nativeEdit: true, restoredSession: true, keepAwake: true });
      }
      await sleep(5000);
      assert.equal(await held(app), false);
    } finally { await app.close(); }
    console.log(JSON.stringify(result, null, 2));
  } finally { await fs.rm(scratch, { recursive: true, force: true }); }
}
main().catch(error => { console.error(error.stack); process.exitCode = 1; });
