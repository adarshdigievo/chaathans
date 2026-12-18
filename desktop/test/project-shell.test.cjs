const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {stripVTControlCharacters} = require('node:util');
const { projectShells } = require('../app/project-shell.cjs');

const root = path.resolve(__dirname, '../..');
const python = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const delay = ms => new Promise(done => setTimeout(done, ms));
function alive(pid) { try { process.kill(pid, 0); return true; } catch { return false; } }

test('Windows project shell accepts a command in a narrow terminal with a spaced path', {
  skip: process.platform !== 'win32', timeout: 90000,
}, async () => {
  const project = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans project shell ')));
  const shell = projectShells(process.env.CHAATHANS_TEST_WINDOWS_PYTHON || python, ['-m', 'chaathans.cli'], process.env);
  try {
    await fs.writeFile(path.join(project, 'check.cjs'), "require('node:fs').writeFileSync('test.txt', 'ok')");
    const { id } = await shell.open(project, 38, 20);
    let output = '', closed = false;
    const reader = (async () => {
      while (!closed) {
        const frame = await shell.read(id);
        output += Buffer.from(frame.data, 'base64').toString();
        closed = frame.ended;
      }
    })();
    const file = path.join(project, 'test.txt');
    try {
      for (let i = 0; !closed && i < 150 && !stripVTControlCharacters(output).trimEnd().endsWith('>'); i++) {
        await delay(100);
      }
      assert.match(stripVTControlCharacters(output).trimEnd(), />$/, 'Expected an interactive Windows prompt');
      await shell.write(id, { type: 'input', data: 'node check.cjs\r' });
      for (let i = 0; !closed && i < 600; i++) {
        if (await fs.readFile(file, 'utf8').catch(() => '') === 'ok') return;
        await delay(100);
      }
      assert.fail('The Windows shell did not write to the selected project');
    } catch (error) {
      if (process.env.GITHUB_ACTIONS === 'true') {
        console.error('Test project terminal', JSON.stringify(output.slice(-2400)), { closed });
        console.error('Test project files', await fs.readdir(project));
      }
      throw error;
    } finally {
      await shell.close(id);
      await reader;
    }
  } finally { await shell.close(); await fs.rm(project, { recursive: true, force: true }); }
});

test('interactive PTY uses the selected project, resizes, excludes host credentials and closes child jobs', {
  skip: process.platform === 'win32', timeout: 16000,
}, async () => {
  const tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans PTY '));
  const project = await fs.realpath(tmp);
  const shell = projectShells(python, ['-m', 'chaathans.cli'], { ...process.env, SHELL: '/bin/sh', CHAATHANS_DESKTOP_PROOF: 'private-test-cursor' });
  try {
    shell.pauseStarts(true);
    await assert.rejects(shell.open(project, 84, 29), /restart for an update/);
    shell.pauseStarts(false);
    const { id } = await shell.open(project, 84, 29);
    assert.equal(shell.busy(), true);
    assert.equal(shell.stopAgent(id), false);
    await assert.rejects(shell.open(project, 80, 24), /already open/);
    await assert.rejects(shell.read('incorrect session'), /closed/);
    assert.throws(() => shell.write(id, { type: 'size', rows: -1, cols: 9 }), /dimensions/);
    await shell.write(id, { type: 'size', rows: 33, cols: 99 });
    await shell.write(id, { type: 'input', data: 'pwd > cwd.txt; printenv CHAATHANS_DESKTOP_PROOF > proof.txt; printf "\\nSIZE:"; stty size; printf "M%s\\n" ARKER\r' });
    let output = '';
    while (!output.includes('MARKER\r\n')) {
      const r = await shell.read(id);
      assert.equal(r.ended, false);
      output += Buffer.from(r.data, 'base64').toString();
    }
    assert.match(output, /SIZE:33 99/);
    assert.equal((await fs.readFile(path.join(project, 'cwd.txt'), 'utf8')).trim(), project);
    assert.equal(await fs.readFile(path.join(project, 'proof.txt'), 'utf8'), '');
    await shell.write(id, { type: 'input', data: "echo $$ > shell.pid; sleep 80 & echo $! > background.pid; sh -c 'echo $$ > child.pid; exec sleep 80'\r" });
    for (let i = 0; i < 40; i++) {
      if (await fs.stat(path.join(project, 'child.pid')).catch(() => null)) break;
      await delay(50);
    }
    const pids = await Promise.all(['shell.pid', 'child.pid', 'background.pid'].map(async name => Number(await fs.readFile(path.join(project, name), 'utf8'))));
    assert.ok(pids.every(pid => pid > 1 && alive(pid)));
    await shell.close(id);
    assert.equal(shell.busy(), false);
    for (let i = 0; i < 80 && pids.some(alive); i++) await delay(50);
    assert.ok(pids.every(pid => !alive(pid)), 'shell, foreground and background jobs ended after disconnect');
  } finally { await shell.close(); await fs.rm(tmp, { recursive: true, force: true }); }
});

test('a stopped agent PTY delivers its final status to the attached reader and closes its child', {
  timeout:20000, skip:process.platform === 'win32',
}, async () => {
  const directory = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans stop PTY ')));
  const shells = projectShells(python, ['-m', 'chaathans.cli'], process.env);
  try {
    const program = [
      'import os, subprocess, sys, time',
      'child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"])',
      'print(os.getpid(), child.pid, flush=True)',
      'time.sleep(30)',
    ].join('; ');
    let exited;
    const done = new Promise(resolve => { exited = resolve; });
    const session = await shells.openAgent({id:'d'.repeat(32),chat_id:'a'.repeat(32),directory,
      action:'run_command',argv:[python, '-I', '-c', program]}, 80, 24, exited);
    let output = '';
    while (!output.includes('\n')) {
      const frame = await shells.read(session.id);
      assert.equal(frame.ended, false);
      output += Buffer.from(frame.data, 'base64').toString();
    }
    const pids = output.trim().split(/\s+/).map(Number);
    assert.equal(pids.length, 2);
    assert.ok(pids.every(pid => pid > 1 && alive(pid)));
    assert.equal(shells.stopAgent(session.id), true);
    let frame;
    do { frame = await shells.read(session.id); } while (!frame.ended);
    assert.equal(frame.exitCode, await done);
    assert.ok(Number.isInteger(frame.exitCode));
    for (let i = 0; i < 80 && pids.some(alive); i++) await delay(50);
    assert.ok(pids.every(pid => !alive(pid)));
    assert.equal(shells.stopAgent(session.id), false);
  } finally {
    await shells.close();
    await fs.rm(directory, {recursive:true,force:true});
  }
});

test('the reviewed sign-in command runs interactively alongside a project shell and reports its own exit status', {
  skip: process.platform === 'win32', timeout: 20000,
}, async () => {
  const home = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans account PTY ')));
  const project = path.join(home, 'checkout');
  const profile = path.join(home, 'other-profile');
  await fs.mkdir(project);
  await fs.mkdir(profile);
  const fakeCli = path.join(home, 'claude');
  await fs.writeFile(fakeCli, [
    '#!/bin/sh',
    '[ "$1" = auth ] && [ "$2" = login ] && [ -t 0 ] && [ -t 1 ] || exit 3',
    'pwd > "$HOME/command.cwd"',
    'printf "%s" "$CLAUDE_CONFIG_DIR" > "$HOME/profile"',
    '[ -z "$CHAATHANS_DESKTOP_PROOF$ANTHROPIC_API_KEY" ] || exit 4',
    'printf "Choose a fixture code:\\n"',
    'IFS= read -r answer',
    'printf "received-%s\\n" "$answer"',
    'exit 7',
  ].join('\n'), {mode: 0o700});
  const shell = projectShells(python, ['-m', 'chaathans.cli'], {
    ...process.env, HOME: home, SHELL: '/bin/sh', PATH: home + ':/usr/bin:/bin', CLAUDE_CONFIG_DIR: profile,
    CHAATHANS_DESKTOP_PROOF: 'test-host-credential', ANTHROPIC_API_KEY: 'test-only',
  });
  try {
    const projectSession = await shell.open(project, 70, 18);
    await assert.rejects(shell.openAction('claude.signin', 80, 24, 'echo unreviewed'), /Could not start/);
    assert.equal(await fs.stat(path.join(home, 'command.cwd')).catch(() => null), null);
    await assert.rejects(shell.openAction('unlisted.command', 80, 24, 'echo anything'), /Could not start/);
    const login = await shell.openAction('claude.signin', 80, 24, 'claude auth login');
    await assert.rejects(shell.openAction('claude.signin', 80, 24, 'claude auth login'), /already open/);
    let output = '';
    while (!output.includes('Choose a fixture code:')) {
      const frame = await shell.read(login.id);
      assert.equal(frame.ended, false);
      output += Buffer.from(frame.data, 'base64').toString();
    }
    assert.equal((await fs.readFile(path.join(home, 'command.cwd'), 'utf8')).trim(), home);
    assert.equal(await fs.readFile(path.join(home, 'profile'), 'utf8'), profile);
    await shell.write(login.id, {type: 'input', data: 'confirmed\r'});
    let frame;
    do {
      frame = await shell.read(login.id);
      output += Buffer.from(frame.data, 'base64').toString();
    } while (!frame.ended);
    assert.match(output, /received-confirmed/);
    assert.equal(frame.exitCode, 7);
    await shell.write(projectSession.id, {type: 'input', data: 'exit\r'});
  } finally {
    await shell.close();
    await fs.rm(home, {recursive:true, force:true});
  }
});

test('CLI updates run independently of sign-in and reject a duplicate or changed command', {
  skip: process.platform === 'win32', timeout: 20000,
}, async () => {
  const home = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans update PTY ')));
  const bin = path.join(home, '.local/bin');
  const versions = path.join(home, '.local/share/claude/versions');
  const shells = projectShells(python, ['-m', 'chaathans.cli'], {
    ...process.env, HOME: home, PATH: bin + ':/usr/bin:/bin', CLAUDE_CONFIG_DIR: home,
  });
  try {
    await fs.mkdir(bin, {recursive:true});
    await fs.mkdir(versions, {recursive:true});
    const program = [
      '#!/bin/sh',
      'case "$1" in',
      '  --help) echo "  update   Install updates"; exit 0 ;;',
      '  auth) [ "$2" = login ] && exit 0; exit 1 ;;',
      '  update) [ "$CLAUDE_CONFIG_DIR" = "$HOME" ] || exit 2 ;;',
      '  *) exit 3 ;;',
      'esac',
      'echo "ready"; read -r answer; [ "$answer" = finish ]',
    ].join('\n');
    await fs.writeFile(path.join(versions, '1.0.0'), program, {mode:0o700});
    await fs.symlink(path.join(versions, '1.0.0'), path.join(bin, 'claude'));
    await fs.writeFile(path.join(bin, 'copilot'), program, {mode:0o700});
    await assert.rejects(shells.openAction('claude.update', 80, 24, 'claude auth login'), /Could not start/);
    const claude = await shells.openAction('claude.update', 80, 24, 'claude update');
    await assert.rejects(shells.openAction('claude.update', 80, 24, 'claude update'), /already open/);
    const copilot = await shells.openAction('copilot.update', 80, 24, 'copilot update');
    for (const {id} of [claude, copilot]) {
      const frame = await shells.read(id);
      assert.equal(frame.ended, false);
      assert.match(Buffer.from(frame.data, 'base64').toString(), /ready/);
    }
    async function exitCode(id) {
      let frame;
      do { frame = await shells.read(id); } while (!frame.ended);
      return frame.exitCode;
    }
    const login = await shells.openAction('claude.signin', 80, 24, 'claude auth login');
    assert.equal(await exitCode(login.id), 0);
    await shells.close(claude.id);
    await shells.write(copilot.id, {type:'input', data:'finish\r'});
    assert.equal(await exitCode(copilot.id), 0);
  } finally {
    await shells.close();
    await fs.rm(home, {recursive:true, force:true});
  }
});

test('agent sidebar PTYs run a fixed action or exact approved arguments and return the program exit', {timeout:20000}, async () => {
  const directory = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans sidebar ')));
  const shells = projectShells(python, ['-m', 'chaathans.cli'], process.env);
  const job = {id:'d'.repeat(32), chat_id:'a'.repeat(32), directory, action:'pwd'};
  async function run(fields) {
    let exit;
    const done = new Promise(resolve => { exit = resolve; });
    const session = await shells.openAgent({...job,...fields}, 80,24, exit);
    let frame, text = '';
    do {
      frame = await shells.read(session.id);
      text += Buffer.from(frame.data,'base64').toString();
    } while (!frame.ended);
    assert.equal(await done, frame.exitCode);
    // Windows ConPTY sends terminal setup sequences before the program's output.
    return {text:stripVTControlCharacters(text), code:frame.exitCode};
  }
  try {
    const location = await run({});
    assert.equal(location.text.trim(), directory);
    assert.equal(location.code, 0);
    const arg = '$(echo not-a-shell); literal & argument';
    const approved = await run({action:'run_command',
      argv:[python,'-I','-c','import sys; print(sys.argv[1]); sys.exit(7)',arg]});
    assert.equal(approved.text.trim(), arg);
    assert.equal(approved.code, 7);
    let exited;
    const done = new Promise(resolve => { exited = resolve; });
    const background = await shells.openAgent({...job,action:'run_command',
      argv:[python,'-I','-c','import sys; sys.stdout.write("x"*2000000); sys.exit(8)']},80,24,exited);
    shells.detach(background.id);
    assert.throws(() => shells.write(background.id,{type:'input',data:'bad'}), /detached|closed/);
    assert.equal(await done,8);
    await assert.rejects(shells.openAgent({...job,action:'unknown'},80,24), /Could not start/);
  } finally {
    await shells.close();
    await fs.rm(directory, {recursive:true,force:true});
  }
});

test('reviewed PTY publishes a fixed failure code only on opted-in, noninteractive failures', {timeout:30000}, async () => {
  const directory = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans failure ')));
  const shells = projectShells(python, ['-m', 'chaathans.cli'], process.env);
  const marker = 'opaque fixture value 9f18';
  const token = 'Bearer sk-synthetic-5b203db8';
  await fs.writeFile(path.join(directory, 'check.py'), [
    'import sys',
    'if sys.argv[1] == "prompt": input("Enter value: ")',
    'if sys.argv[1] == "volume": print("z" * 2100000)',
    'print(' + JSON.stringify(marker + ' ' + token) + ', file=sys.stderr)',
    'if sys.argv[1] in ("missing", "volume"): import nonexistent_chaathans_qualification_dependency',
    'if sys.argv[1] == "unknown": sys.exit(3)',
    'print("AssertionError: example on success")',
    'if sys.argv[1] == "prompt": raise AssertionError("example on interactive failure")',
  ].join('\n'));
  async function run(mode, reportFailure, detached = false) {
    let exit;
    const done = new Promise(resolve => { exit = (code, kind) => resolve([code, kind]); });
    const request = {id:'d'.repeat(32),chat_id:'f'.repeat(32),directory, action:'run_command',
      argv:[python, '-I', 'check.py', mode], report_failure:reportFailure};
    const {id} = await shells.openAgent(request, 80, 24, exit);
    if (detached) { shells.detach(id); return done; }
    if (mode === 'prompt') await shells.write(id, {type:'input', data:marker + '\r'});
    let output = '';
    for (;;) {
      const frame = await shells.read(id);
      output += Buffer.from(frame.data, 'base64').toString();
      if (frame.ended) break;
    }
    assert.ok(output.includes(marker) && output.includes(token), 'raw example remains visible to its local owner');
    return done;
  }
  try {
    assert.deepEqual(await run('missing', true), [1, 2]);
    assert.deepEqual(await run('missing', false), [1, undefined]);
    assert.deepEqual(await run('unknown', true), [3, undefined]);
    assert.deepEqual(await run('success', true), [0, undefined]);
    assert.deepEqual(await run('prompt', true), [1, undefined]);
    assert.deepEqual(await run('volume', true, true), [1, 2]);
  } finally {
    await shells.close();
    // Windows can briefly hold the detached terminal's directory after exit.
    await fs.rm(directory, {recursive:true, force:true, maxRetries:8, retryDelay:120});
  }
});

test('launch distinguishes missing program, missing project and non-executable file and runs a project-relative tool', {
  timeout:20000, skip:process.platform === 'win32',
}, async () => {
  const directory = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans setup ')));
  const shells = projectShells(python, ['-m', 'chaathans.cli'], process.env);
  const base = {directory, id:'d'.repeat(32), chat_id:'f'.repeat(32), action:'run_command', report_failure:true};
  const open = (argv, fields = {}, onExit) => shells.openAgent({...base,...fields,argv}, 80,24,onExit);
  const missing = error => error.code === 'CHAATHANS_EXECUTABLE_NOT_FOUND';
  const unknown = error => !error.code && /Could not start/.test(error.message);
  try {
    await assert.rejects(open(['no-chaathans-test-program-e691e']), missing);
    await assert.rejects(open(['./missing']), missing);
    await assert.rejects(open(['./missing'], {directory:path.join(directory, 'absent')}), unknown);
    await assert.rejects(open(['./missing'], {report_failure:false}), unknown);
    const file = path.join(directory, 'project-check');
    await fs.writeFile(file, '#!/bin/sh\nprintf "setup checked\\n"\n', {mode:0o600});
    await assert.rejects(open(['./project-check']), unknown);
    await fs.chmod(file, 0o700);
    const {id} = await open(['./project-check']);
    let frame, text = '';
    do {
      frame = await shells.read(id);
      text += Buffer.from(frame.data, 'base64').toString();
    } while (!frame.ended);
    assert.equal(frame.exitCode, 0);
    assert.equal(text.trim(), 'setup checked');
  } finally {
    await shells.close();
    await fs.rm(directory, {recursive:true, force:true});
  }
});
