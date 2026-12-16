const { execFileSync, spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { isInstallerEvent } = require('./installer.cjs');

function migrateWindowsData(executable, serviceArgs, folder, showProgress = false) {
  const args = [...serviceArgs, '_migrate-windows-data', folder];
  if (showProgress) args.push('--show-progress');
  execFileSync(executable, args, { windowsHide: true, stdio: 'pipe' });
}

function windowsDataDirectory(local, migrate, event) {
  // Squirrel can replace the entire Chaathans installation on reinstall.
  // The Python host owns the workspace lock and the SQLite snapshot.
  const current = path.join(local, 'ChaathansData');
  const legacy = path.join(local, 'Chaathans');
  // --squirrel-firstrun is a real launch and must use the migrated profile.
  if (isInstallerEvent(event)) return legacy;
  if (!fs.existsSync(path.join(current, 'workspace.sqlite3')) && fs.existsSync(path.join(legacy, 'workspace.sqlite3'))) {
    migrate(local);
    if (!fs.existsSync(path.join(current, 'workspace.sqlite3'))) throw new Error('Workspace migration incomplete.');
  }
  return current;
}

function parseHandshake(line) {
  const { url, port } = JSON.parse(line);
  const target = new URL(url);
  if (!Number.isInteger(port) || port < 1 || port > 65535 ||
      target.origin !== `http://127.0.0.1:${port}` ||
      target.username || target.password || target.search || target.hash ||
      !/^\/auth\/[A-Za-z0-9_-]+$/.test(target.pathname)) {
    throw new Error('The service returned an invalid startup address.');
  }
  return { url: target.href, origin: target.origin };
}

function hostEnv(agentsDirectory, nodeBin, dataDir) {
  const home = os.homedir();
  const entries = (process.env.PATH || '').split(path.delimiter).filter(path.isAbsolute);
  if (process.platform !== 'win32') {
    entries.push(path.join(home, '.local/bin'), path.join(home, '.cargo/bin'),
      path.join(home, '.volta/bin'), path.join(home, '.bun/bin'),
      '/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin');
    const versions = path.join(home, '.nvm/versions/node');
    if (fs.existsSync(versions)) {
      for (const version of fs.readdirSync(versions).sort((a, b) => b.localeCompare(a, undefined, { numeric: true }))) {
        entries.push(path.join(versions, version, 'bin'));
      }
    }
  }
  return {
    ...process.env,
    PATH: [...new Set(entries)].join(path.delimiter),
    CHAATHANS_AGENTS_DIR: agentsDirectory,
    CHAATHANS_NODE: nodeBin,
    CHAATHANS_DESKTOP_CHILD: '1',
    CHAATHANS_DATA_DIR: dataDir,
    PYTHONUNBUFFERED: '1',
  };
}

function startService(executable, prefixArgs, env, dataDir, port = 0) {
  const service = spawn(executable, [...prefixArgs, 'serve', '--host', '127.0.0.1', '--port', String(port), '--data-dir', dataDir], {
    stdio: ['pipe', 'pipe', 'pipe'],
    env,
    cwd: dataDir,
    windowsHide: true,
  });
  // Extract known startup errors without sending raw tracebacks or credentials to the UI.
  let startupError;
  let stderrTail = '';
  function readStartupError(chunk) {
    stderrTail = (stderrTail + chunk).slice(-4096);
    if (stderrTail.includes('Another Chaathans host owns this data directory.')) {
      startupError = 'Another Chaathans host is using this workspace. Quit that host and reopen the app.';
    } else if (stderrTail.includes('This workspace requires a newer Chaathans host.')) {
      startupError = 'Install a newer version of Chaathans to open this workspace.';
    }
  }
  service.stderr.setEncoding('utf8').on('data', readStartupError);
  service.stdin.on('error', () => {});
  const exited = new Promise(resolve => {
    service.once('close', (code, signal) => resolve({ code, signal }));
  });
  const ready = new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('The local service took too long to start.')), 45000);
    let buffer = '';
    function fail(error) {
      clearTimeout(timeout);
      reject(error);
    }
    service.once('error', fail);
    exited.then(({ code }) => fail(new Error(startupError || `The local service stopped (exit ${code ?? 'signal'}). Reopen Chaathans to try again.`)));
    service.stdout.setEncoding('utf8').on('data', function handshake(chunk) {
      buffer += chunk;
      const end = buffer.indexOf('\n');
      if (buffer.length > 65536) {
        fail(new Error('The local service returned an unreadable startup message.'));
      } else if (end < 0) {
        return;
      } else {
        clearTimeout(timeout);
        try { resolve(parseHandshake(buffer.slice(0, end))); }
        catch { fail(new Error('The local service returned an invalid startup address.')); }
      }
      stderrTail = '';
      service.stderr.removeListener('data', readStartupError);
      service.stderr.resume();
      service.stdout.removeListener('data', handshake);
      service.stdout.resume();
    });
  });
  let stopping;
  function stop() {
    if (stopping) return stopping;
    service.stdin.end();
    const terminate = setTimeout(() => service.kill('SIGTERM'), 12000);
    const force = setTimeout(() => service.kill('SIGKILL'), 15000);
    stopping = exited.finally(() => { clearTimeout(terminate); clearTimeout(force); });
    return stopping;
  }
  return { ready, exited, stop };
}

// The open renderer keeps its original origin, route, forms and pending drafts.
// Recover the host independently. No failed API operation is replayed.
function workspaceService(start, renewSession, onDisconnect, now = Date.now) {
  let child, origin, pending, connected = false, stopped = false;
  let lastAutomatic = -Infinity;

  function connect() {
    if (stopped) return Promise.reject(new Error('Chaathans is closing.'));
    if (pending) return pending;
    if (connected) return Promise.resolve();
    const next = start(origin ? Number(new URL(origin).port) : 0);
    child = next;
    let opened = false;
    next.exited.then(() => {
      if (child !== next) return;
      child = undefined;
      connected = false;
      if (stopped || !opened) return;
      onDisconnect();
      if (now() - lastAutomatic >= 60000) {
        lastAutomatic = now();
        void connect().catch(() => {});
      }
    });
    const opening = (async () => {
      try {
        const connection = await next.ready;
        if (stopped || child !== next) throw new Error('The local service stopped while connecting.');
        if (origin && origin !== connection.origin) throw new Error('The service could not reconnect on its original port.');
        // Allow the new verified child to set its own HttpOnly session cookie.
        connected = true;
        if (origin) await renewSession(connection.url);
        if (stopped || child !== next) throw new Error('The local service stopped while connecting.');
        origin = connection.origin;
        opened = true;
        return connection;
      } catch (error) {
        if (child === next) connected = false;
        await next.stop();
        throw error;
      }
    })();
    pending = opening;
    const clear = () => { if (pending === opening) pending = undefined; };
    opening.then(clear, clear);
    return opening;
  }

  return {
    ready: connect(),
    reconnect: connect,
    acceptingRequests: () => connected && !stopped,
    stop() {
      stopped = true;
      connected = false;
      return child?.stop() ?? Promise.resolve();
    },
  };
}

function isTrusted(url, origin) {
  try {
    const parsed = new URL(url);
    return parsed.origin === origin && !parsed.username && !parsed.password;
  } catch { return false; }
}

function isWorkspaceDocument(url, origin) {
  if (!isTrusted(url, origin)) return false;
  const pathname = new URL(url).pathname;
  return /^\/api\/(?:extensions\/[a-f0-9]{32}\/document|approvals\/[a-f0-9]{32}\/interface-preview|messages\/[a-f0-9]{32}\/visual)$/.test(pathname);
}

function syncAwake(blocker, id, activity, onBattery, now = Date.now()) {
  const tonight = onBattery === false && Date.parse(activity?.tonight_awake_until) > now;
  const needed = tonight || (activity?.keep_awake === true && activity.active_user_tasks > 0);
  if (needed && id === null) return blocker.start('prevent-app-suspension');
  if (!needed && id !== null) { blocker.stop(id); return null; }
  return id;
}

module.exports = { windowsDataDirectory, migrateWindowsData, hostEnv, isTrusted, isWorkspaceDocument, parseHandshake, startService, syncAwake, workspaceService };
