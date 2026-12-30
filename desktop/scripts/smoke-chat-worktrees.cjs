const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');
const {disableAutomaticUpdates} = require('./smoke-profile.cjs');
const {_electron} = require(require.resolve('playwright', {paths:[path.resolve(__dirname, '../../ui')]}));

const windows = process.platform === 'win32';
const executablePath = path.resolve(__dirname, '../out', 'Chaathans-' + process.platform + '-' + process.arch,
  windows ? 'Chaathans.exe' : 'Chaathans.app/Contents/MacOS/Chaathans');

async function checkShell(page, project, chat) {
  const id = await page.evaluate(async ([project, chat]) =>
    (await window.chaathansDesktop.startShell(project, 120, 24, chat)).id, [project, chat.id]);
  try {
    // On Windows the ConPTY handshake precedes the PowerShell prompt.
    if (windows) {
      const deadline = Date.now() + 60000;
      let output = '';
      do {
        const frame = await page.evaluate(id => window.chaathansDesktop.readShell(id), id);
        assert(!frame.ended && Date.now() < deadline, 'PowerShell did not become ready');
        output += Buffer.from(frame.data, 'base64').toString();
      } while (!output.includes('>'));
    }
    const command = windows
      ? "if ((git config --bool --get core.longpaths) -eq 'true') { echo isolated > marker.txt }"
      : 'echo isolated > marker.txt';
    await page.evaluate(([id, command]) => window.chaathansDesktop.writeShell(id,
      {type:'input', data:command + '\r'}), [id, command]);
    const marker = path.join(chat.worktree.path, 'marker.txt');
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline && !(await fs.stat(marker).catch(() => null))?.size) await delay(100);
    // Windows PowerShell redirects to UTF-16LE by default.
    const bytes = await fs.readFile(marker);
    assert.equal(bytes.toString(bytes[0] === 0xff ? 'utf16le' : 'utf8').trim(), 'isolated');
  } finally {
    await page.evaluate(id => window.chaathansDesktop.closeShell(id), id);
  }
}

async function main() {
  const root = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chat shell ')));
  const project = path.join(root, 'Git project');
  const data = path.join(root, 'state');
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) =>
    /^(PATH|PATHEXT|SYSTEMROOT|SYSTEMDRIVE|WINDIR|COMSPEC|PROGRAMFILES(\(X86\))?|PROGRAMDATA|PROGRAMW6432|TEMP|TMP|TMPDIR|LANG|LC_.*)$/i.test(name)));
  Object.assign(env, {HOME:root, USERPROFILE:root, SHELL:'/bin/sh', GIT_CONFIG_NOSYSTEM:'1',
    GIT_CONFIG_GLOBAL:windows ? 'NUL' : '/dev/null', GIT_TERMINAL_PROMPT:'0',
    CHAATHANS_DATA_DIR:data, CHAATHANS_TEST_OFFSCREEN:'1', CHAATHANS_AGENT_UPDATE_CHECKS:'0'});
  const git = (cwd, ...args) => execFileSync('git', args, {cwd, env, windowsHide:true});
  let app;
  try {
    // Give Electron the canonical fixture directory even if Windows has
    // different TEMP and TMP paths or a short name for the runner profile.
    if (windows) Object.assign(env, {TEMP:root, TMP:root});
    for (const key of ['APPDATA','LOCALAPPDATA','CODEX_HOME','CLAUDE_CONFIG_DIR','COPILOT_HOME','GH_CONFIG_DIR']) {
      env[key] = path.join(root, key);
      await fs.mkdir(env[key]);
    }
    await fs.mkdir(project);
    git(project, 'init', '-q');
    git(project, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
      '-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-m', 'Fixture');
    disableAutomaticUpdates(data);
    async function launch() {
      app = await _electron.launch({executablePath, env, chromiumSandbox:true, timeout:60000});
      const page = await app.firstWindow({timeout:60000});
      await page.getByRole('button', {name:'Add project', exact:true}).waitFor();
      return page;
    }
    let page = await launch();
    const [id, first, second] = await page.evaluate(async folder => {
      async function create(route, body) {
        const response = await fetch('/api/' + route, {method:'POST',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
        if (!response.ok) throw Error(route + ' returned ' + response.status);
        return response.json();
      }
      const {id} = await create('projects', {path:folder});
      return [id, await create('chats', {project_id:id}), await create('chats', {project_id:id})];
    }, project);
    for (const chat of [first, second]) {
      const folder = await fs.realpath(chat.worktree.path);
      assert(folder.startsWith(data + path.sep), 'Expected a checkout inside the temporary workspace');
    }
    assert.notEqual(first.worktree.path, second.worktree.path);
    // Reopen the same database so both shell lookups use persisted bindings.
    await app.close();
    page = await launch();
    await checkShell(page, id, first);
    for (const folder of [project, second.worktree.path]) {
      await assert.rejects(fs.stat(path.join(folder, 'marker.txt')), {code:'ENOENT'});
    }
    git(first.worktree.path, 'switch', '-q', '-c', 'reassigned');
    const status = await page.evaluate(async ([project, chat]) =>
      (await fetch('/api/projects/' + project + '?chat_id=' + chat)).status, [id, first.id]);
    assert.equal(status, 409);
    await assert.rejects(page.evaluate(([project, chat]) =>
      window.chaathansDesktop.startShell(project, 120, 24, chat), [id, first.id]), /local service is unavailable/);
    await checkShell(page, id, second);
    console.log('Chat shells wrote to their own worktrees and refused a reassigned branch.');
  } finally {
    try { if (app) await app.close(); }
    finally { await fs.rm(root, {recursive:true, force:true, maxRetries:5}); }
  }
}
main().catch(error => {console.error(error); process.exitCode = 1;});
