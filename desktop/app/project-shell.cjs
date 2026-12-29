const { execFile, spawn } = require('node:child_process');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { stat } = require('node:fs/promises');
const { promisify } = require('node:util');

function size(cols, rows) {
  if (!Number.isInteger(cols) || cols < 2 || cols > 500 ||
      !Number.isInteger(rows) || rows < 1 || rows > 250) throw new Error('Invalid terminal dimensions.');
}

function shellEnvironment(env) {
  const allowed = /^(HOME|USER|LOGNAME|SHELL|PATH|LANG|LANGUAGE|LC_.*|TMPDIR|TMP|TEMP|USERPROFILE|SYSTEMROOT|SYSTEMDRIVE|COMSPEC|USERNAME|APPDATA|LOCALAPPDATA|PROGRAMFILES(?:\(X86\))?|PROGRAMW6432|PATHEXT|HOMEDRIVE|HOMEPATH|XDG_(?:CONFIG_HOME|DATA_HOME|RUNTIME_DIR|CURRENT_DESKTOP)|DBUS_SESSION_BUS_ADDRESS|SSH_AUTH_SOCK|DISPLAY|WAYLAND_DISPLAY)$/i;
  return Object.fromEntries(Object.entries(env).filter(([key]) => allowed.test(key)));
}

async function openSystemTerminal(directory) {
  if (!path.isAbsolute(directory) || !(await stat(directory)).isDirectory())
    throw new Error('The project folder is unavailable.');
  const options = { cwd: directory, env: shellEnvironment(process.env) };
  if (process.platform === 'win32' && path.basename(path.dirname(directory)) === 'chat-worktrees'
      && (await stat(path.join(directory, '.git')).catch(() => null))?.isFile()) {
    // Match the embedded terminal without writing to the shared repository.
    Object.assign(options.env, {GIT_CONFIG_COUNT:'1', GIT_CONFIG_KEY_0:'core.longpaths', GIT_CONFIG_VALUE_0:'true'});
  }
  if (process.platform === 'darwin') {
    await promisify(execFile)('/usr/bin/open', ['-b', 'com.apple.Terminal', directory], options);
    return;
  }
  const candidates = process.platform === 'win32' ? [
    ...(process.env.LOCALAPPDATA ? [[path.join(process.env.LOCALAPPDATA, 'Microsoft/WindowsApps/wt.exe'), ['-d', '.']]] : []),
    [path.join(process.env.SystemRoot || 'C:\\Windows', 'System32/WindowsPowerShell/v1.0/powershell.exe'), ['-NoLogo']],
  ] : [
    ['/usr/bin/xdg-terminal-exec', []], ['/usr/bin/x-terminal-emulator', []],
    ['/usr/bin/gnome-terminal', ['--working-directory', directory]], ['/usr/bin/konsole', ['--workdir', directory]],
  ];
  for (const [command, args] of candidates) {
    const child = spawn(command, args, { ...options, detached: true, stdio: 'ignore' });
    try {
      await new Promise((resolve, reject) => { child.once('error', reject); child.once('spawn', resolve); });
      child.unref();
      return;
    } catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
  throw new Error('No system terminal was found. Use Start shell to work inside Chaathans.');
}

async function startProjectShell(shells, directory, cols, rows, checkout) {
  // A chat can move or change branches while the PTY starts. Only close the
  // session we opened, never a pre-existing terminal that caused open to fail.
  const session = await shells.open(directory, cols, rows);
  try {
    if (checkout && await checkout() !== directory) throw new Error('The chat checkout changed. Reopen the chat.');
    return session;
  } catch (error) {
    await shells.close(session.id);
    throw error;
  }
}

function projectShells(executable, prefix, env) {
  const workerEnv = shellEnvironment(env);
  const args = prefix[0] === '-m' ? ['-I', ...prefix] : prefix;
  const sessions = new Map();
  const closing = new Map();
  let paused = false;
  let generation = 0;
  function findSession(id) {
    return [...sessions.values()].find(session => session.id === id);
  }
  function requireSession(id) {
    const session = findSession(id);
    if (!session) throw new Error('The terminal has closed.');
    return session;
  }
  function endProcess(session) {
    if (session.ending) return;
    session.ending = true;
    session.child.stdin.end();
    const grace = setTimeout(() => session.child.kill('SIGKILL'), 5000);
    grace.unref();
    session.child.once('close', () => clearTimeout(grace));
  }
  function stopAgent(id) {
    const session = findSession(id);
    if (!session || session.ended || !session.kind.startsWith('agent:')) return false;
    endProcess(session);
    return true;
  }
  function close(id) {
    if (id === undefined) {
      generation++;
      for (const session of sessions.values()) close(session.id);
      return Promise.all([...closing.values()]);
    }
    const session = findSession(id);
    if (!session) return;
    sessions.delete(session.kind);
    clearTimeout(session.lease);
    session.pending?.();
    if (session.ended) return;
    const exited = new Promise(resolve => session.child.once('close', resolve));
    closing.set(session.kind, exited);
    endProcess(session);
    // Keep the reader alive until the PTY has torn down its foreground job.
    session.child.stdout.removeAllListeners('readable');
    session.child.stdout.resume();
    return exited.then(() => {
      if (closing.get(session.kind) === exited) closing.delete(session.kind);
    });
  }
  function renew(session) {
    clearTimeout(session.lease);
    // A long-polling renderer refreshes the lease even while the shell is idle.
    session.lease = setTimeout(() => close(session.id), 90000);
    session.lease.unref();
  }
  async function start(kind, arguments_, cols, rows, onExit, reportFailure = false) {
    size(cols, rows);
    const action = arguments_[0] === '_desktop-action';
    if (closing.has(kind)) {
      const started = generation;
      await closing.get(kind);
      if (generation !== started) throw new Error('The workspace window has closed.');
    }
    if (paused) throw new Error('Chaathans is preparing to restart for an update.');
    const previous = sessions.get(kind);
    if (previous && !previous.ended)
      throw new Error(action ? 'Another command terminal is already open.' : 'A project shell is already open.');
    if (previous) close(previous.id);
    const launchEnv = { ...workerEnv };
    // GUI launches can use custom provider profiles. Only pass their directory
    // settings to action workers; owner credentials never cross the stdin bridge.
    if (action) for (const key of ['CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'COPILOT_HOME', 'GH_CONFIG_DIR']) {
      if (env[key] && path.isAbsolute(env[key])) launchEnv[key] = env[key];
    }
    const child = spawn(executable, [...args, ...arguments_, String(cols), String(rows)], {
      cwd: path.dirname(executable), env: launchEnv, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
    });
    const session = { kind, id: randomUUID(), child, ended: false };
    sessions.set(kind, session);
    child.stdin.on('error', () => {});
    let handshake = '', didStart = false;
    const ready = new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('The project shell did not start in time.')), 16000);
      const failed = () => {
        if (reportFailure && handshake === 'EXECUTABLE_NOT_FOUND\n') {
          const error = new Error('The executable was not found in this project or on PATH.');
          error.code = 'CHAATHANS_EXECUTABLE_NOT_FOUND';
          reject(error);
        } else reject(new Error(action
          ? 'Could not start this command. Check the installation and refresh its instructions.'
          : 'Could not start the shell in this project folder.'));
      };
      function receive(chunk) {
        // stderr is private to the worker. Never send diagnostics or a traceback to the application.
        if (handshake.length < 64) handshake += chunk.subarray(0, 64 - handshake.length).toString('latin1');
        if (handshake.startsWith('READY\n')) { didStart = true; resolve(); }
        else if (handshake.includes('\n') || handshake.length >= 64) failed();
      }
      child.on('error', failed);
      child.once('close', failed);
      child.stderr.on('data', receive);
      session.finishStarting = () => {
        clearTimeout(timeout);
        child.off('close', failed);
        if (!reportFailure) child.stderr.off('data', receive);
        child.stderr.resume();
      };
    });
    // "close" follows stdout EOF and includes the reaped foreground command's
    // status. Ending on stdout EOF could lose the exit status of a fast command.
    child.on('close', code => {
      session.ended = true; session.exitCode = code; session.pending?.();
      const diagnostic = reportFailure && code !== 0 && /^READY\n([1-9])\n$/.exec(handshake);
      if (didStart) onExit?.(code, diagnostic ? Number(diagnostic[1]) : undefined);
      if (session.detached) close(session.id);
    });
    child.stdout.on('readable', () => session.pending?.());
    try {
      await ready;
      if (sessions.get(kind) !== session) throw new Error('The terminal has closed.');
      renew(session);
      return { id: session.id };
    } catch (error) { close(session.id); throw error; }
    finally { session.finishStarting(); }
  }
  function open(directory, cols, rows) {
    return start('project', ['_desktop-shell', directory], cols, rows);
  }
  async function openAction(id, cols, rows, expectedCommand) {
    if (typeof id !== 'string' || !/^[a-z][a-z0-9_-]{0,40}\.[a-z][a-z0-9_-]{0,40}$/.test(id)
        || typeof expectedCommand !== 'string' || !expectedCommand || expectedCommand.length > 2048
        || /[\x00-\x1F\x7F]/.test(expectedCommand)) throw new Error('Choose a current recommended command.');
    // Updates outlive Settings. Reserve one slot per CLI so a download cannot
    // block another agent's update or the interactive sign-in terminal.
    const kind = id.endsWith('.update') ? 'action:' + id : 'action';
    return start(kind, ['_desktop-action', id, expectedCommand], cols, rows);
  }
  function openAgent(request, cols, rows, onExit) {
    // The main process obtained this request from its authenticated host queue.
    // Only the request ID and terminal dimensions cross the renderer IPC.
    const args = ['_desktop-agent-terminal', request.action, request.directory, request.project_id || request.chat_id,
      request.key_name || '', request.action === 'run_command' ? JSON.stringify(request.argv) : ''];
    const reportFailure = request.action === 'run_command' && request.report_failure === true;
    if (reportFailure) args.push('--report-failure');
    return start('agent:' + request.id, args, cols, rows, onExit, reportFailure);
  }
  function detach(id) {
    const session = findSession(id);
    if (!session || !session.kind.startsWith('agent:') || session.detached) return;
    if (session.ended) { close(id); return; }
    // Drops terminal output without stalling the child or retaining scrollback.
    // The main process keeps the request's expiry and checks its run is active.
    clearTimeout(session.lease);
    session.detached = true;
    session.pending?.();
    session.child.stdout.removeAllListeners('readable');
    session.child.stdout.resume();
  }
  async function read(id) {
    const session = requireSession(id);
    if (session.detached) throw new Error('The terminal is detached.');
    renew(session);
    if (session.pending) throw new Error('A terminal read is already pending.');
    const out = session.child.stdout;
    if (!out.readableLength && !session.ended) {
      await new Promise(resolve => {
        const timer = setTimeout(wake, 12000);
        function wake() { clearTimeout(timer); session.pending = null; resolve(); }
        session.pending = wake;
      });
    }
    if (session.detached) return {ended:true,data:''};
    const count = Math.min(32768, out.readableLength);
    const bytes = count ? out.read(count) : null;
    const ended = sessions.get(session.kind) !== session || (session.ended && !out.readableLength);
    if (ended && sessions.get(session.kind) === session) close(id);
    return { data: bytes?.toString('base64') || '', ended,
      ...(ended && session.kind !== 'project' && Number.isInteger(session.exitCode) ? { exitCode: session.exitCode } : {}) };
  }
  function write(id, command) {
    const session = requireSession(id);
    if (session.detached) throw new Error('The terminal is detached.');
    if (command?.type === 'size') size(command.cols, command.rows);
    else if (command?.type !== 'input' || typeof command.data !== 'string' || Buffer.byteLength(command.data) > 65536) {
      throw new Error('Terminal input is too large.');
    }
    const stream = session.child.stdin;
    if (!stream.writable || stream.writableLength > 262144) throw new Error('The shell cannot accept more input now.');
    const frame = command.type === 'size' ? { type: 'size', cols: command.cols, rows: command.rows }
      : { type: 'input', data: command.data };
    return new Promise((resolve, reject) => stream.write(JSON.stringify(frame) + '\n', error =>
      error ? reject(new Error('The project shell has closed.')) : resolve()));
  }
  const busy = () => closing.size > 0 || [...sessions.values()].some(session => !session.ended);
  function pauseStarts(value) { paused = value; }
  return { open, openAction, openAgent, read, write, close, detach, stopAgent, busy, pauseStarts };
}

module.exports = { projectShells, startProjectShell, openSystemTerminal };
