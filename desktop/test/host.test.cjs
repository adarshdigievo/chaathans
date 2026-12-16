const test = require('node:test');
const assert = require('node:assert/strict');
const os = require('node:os');
const path = require('node:path');
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const { migrateWindowsData } = require('../app/host.cjs');
const { isInstallerEvent } = require('../app/installer.cjs');
const { windowsDataDirectory, parseHandshake, isTrusted, isWorkspaceDocument, syncAwake, startService, workspaceService } = require('../app/host.cjs');

test('only the four handled Squirrel events bypass normal workspace startup', () => {
  for (const name of ['install', 'updated', 'uninstall', 'obsolete']) {
    assert.equal(isInstallerEvent('--squirrel-' + name), true);
  }
  for (const arg of ['--squirrel-firstrun', '--squirrel-other', '--background', undefined]) {
    assert.equal(isInstallerEvent(arg), false);
  }
});

test('Squirrel first run uses the host to migrate the database and profile', {skip: process.platform !== 'win32'}, t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'Chaathans first run '));
  t.after(() => fs.rmSync(root, {recursive:true, force:true}));
  const python = path.resolve(__dirname, '../../.venv/Scripts/python.exe');
  const legacy = path.join(root, 'Chaathans');
  fs.mkdirSync(path.join(legacy, 'desktop'), {recursive:true});
  fs.writeFileSync(path.join(legacy, 'desktop', 'draft'), 'keep');
  const database = 'workspace.sqlite3';
  execFileSync(python, ['-c', 'import sqlite3,sys; sqlite3.connect(sys.argv[1]).execute("CREATE TABLE saved AS SELECT 42")',
    path.join(legacy, database)]);
  const current = windowsDataDirectory(root, folder => migrateWindowsData(python, ['-m', 'chaathans.cli'], folder),
    '--squirrel-firstrun');
  assert.equal(current, path.join(root, 'ChaathansData'));
  assert.equal(fs.readFileSync(path.join(current, 'desktop', 'draft'), 'utf8'), 'keep');
  const value = execFileSync(python, ['-c', 'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("SELECT * FROM saved").fetchone()[0])',
    path.join(current, database)]);
  assert.equal(value.toString().trim(), '42');
});

test('new Windows data survives installer directory replacement and existing databases stay discoverable', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'Chaathans data '));
  t.after(() => fs.rmSync(root, {recursive:true, force:true}));
  const legacy = path.join(root, 'Chaathans');
  const current = path.join(root, 'ChaathansData');
  fs.mkdirSync(legacy);
  fs.writeFileSync(path.join(legacy, 'Update.exe'), '');
  assert.equal(windowsDataDirectory(root, undefined, '--squirrel-firstrun'), current);
  fs.writeFileSync(path.join(legacy, 'workspace.sqlite3'), 'existing');
  assert.equal(windowsDataDirectory(root, () => assert.fail('installer'), '--squirrel-updated'), legacy);
  assert.throws(() => windowsDataDirectory(root, () => { throw new Error('locked'); }), /locked/);
  assert.throws(() => windowsDataDirectory(root, () => {}), /migration/i);
  assert.equal(windowsDataDirectory(root, local => {
    assert.equal(local, root);
    fs.mkdirSync(current);
    fs.copyFileSync(path.join(legacy, 'workspace.sqlite3'), path.join(current, 'workspace.sqlite3'));
  }, '--squirrel-firstrun'), current);
  assert.equal(fs.readFileSync(path.join(current, 'workspace.sqlite3'), 'utf8'), 'existing');
  fs.writeFileSync(path.join(current, 'workspace.sqlite3'), 'new');
  assert.equal(windowsDataDirectory(root, () => assert.fail('already migrated')), current);
  fs.rmSync(legacy, {recursive:true});
  assert.equal(windowsDataDirectory(root), current);
  assert.equal(fs.readFileSync(path.join(current, 'workspace.sqlite3'), 'utf8'), 'new');
});

test('the handshake binds controls to the actual loopback service', () => {
  const origin = 'http://127.0.0.1:51113';
  assert.deepEqual(parseHandshake(JSON.stringify({ port: 51113, url: origin + '/auth/token' })),
    { origin, url: origin + '/auth/token' });
  for (const url of [origin + '/other', origin + '/auth/t#hint', 'http://127.0.0.1:51114/auth/t',
    'http://user@127.0.0.1:51113/auth/t', 'https://example.org/auth/t']) {
    assert.throws(() => parseHandshake(JSON.stringify({ port: 51113, url })));
  }
  assert.equal(isTrusted(origin + '/#new', origin), true);
  assert.equal(isTrusted('http://127.0.0.1:51114/', origin), false);
});

test('workspace frames open enabled documents, approval previews and reply visuals on this host', () => {
  const origin = 'http://127.0.0.1:51113';
  const id = '0'.repeat(32);
  assert.equal(isWorkspaceDocument(origin + '/api/extensions/' + id + '/document?message=reply#bridge=key', origin), true);
  assert.equal(isWorkspaceDocument(origin + '/api/approvals/' + id + '/interface-preview#bridge=key', origin), true);
  assert.equal(isWorkspaceDocument(origin + '/api/messages/' + id + '/visual', origin), true);
  for (const route of ['/api/state', '/api/extensions/' + id + '/interface-preview', '/api/approvals/' + id + '/approve',
    '/api/messages/not-an-id/visual', '/api/messages/' + id + '/undo-memory', '/api/messages/' + id + '/visual/extra',
    '/api/approvals/not-an-id/interface-preview', '/api/approvals/' + id + '/interface-preview/extra']) {
    assert.equal(isWorkspaceDocument(origin + route, origin), false);
  }
  assert.equal(isWorkspaceDocument('http://127.0.0.1:51114/api/approvals/' + id + '/interface-preview',origin), false);
});

test('one idle inhibitor for overlapping eligible tasks, released when none remain', () => {
  const actions = [];
  const blocker = { start: type => { actions.push(type); return 0; }, stop: id => actions.push(id) };
  let id = null;
  for (const [keep_awake, active_user_tasks] of [[false, 1], [true, 0], [true, 1], [true, 2], [true, 1], [true, 0]]) {
    id = syncAwake(blocker, id, { keep_awake, active_user_tasks, active_tasks: 3 });
  }
  assert.equal(id, null);
  assert.deepEqual(actions, ['prevent-app-suspension', 0]);
});

test('service receives EOF on quit and duplicate shutdown requests join', async () => {
  const fixture = "process.stdout.write(JSON.stringify({port:53210,url:'http://127.0.0.1:53210/auth/once'})+'\\n');process.stdin.resume()";
  const service = startService(process.execPath, ['-e', fixture, '--'], process.env, os.tmpdir());
  assert.equal((await service.ready).origin, 'http://127.0.0.1:53210');
  const stopped = service.stop();
  assert.equal(service.stop(), stopped);
  assert.deepEqual(await stopped, { code: 0, signal: null });
});

test('a Tonight blocker requires a live deadline and confirmed AC power', () => {
  const calls = [];
  const blocker = {start: type => { calls.push(type); return 0; }, stop: id => calls.push(id)};
  const deadline = '2026-11-24T01:30:00.000Z';
  const end = Date.parse(deadline);
  const activity = {tonight_awake_until:deadline, active_tasks:1};
  for (const onBattery of [true, undefined, null]) {
    assert.equal(syncAwake(blocker, null, activity, onBattery, end - 1), null);
  }
  assert.equal(syncAwake(blocker, null, activity, false, end - 1), 0);
  assert.equal(syncAwake(blocker, 0, activity, true, end - 1), null);
  assert.equal(syncAwake(blocker, null, activity, false, end - 1), 0);
  assert.equal(syncAwake(blocker, 0, activity, false, end), null);
  assert.equal(syncAwake(blocker, null, {active_tasks:1}, false, end), null);
  assert.deepEqual(calls, ['prevent-app-suspension', 0, 'prevent-app-suspension', 0]);
});

test('an invalid readiness line rejects startup and the service is still reaped', async () => {
  const fixture = "console.log('not JSON');process.stdin.resume()";
  const service = startService(process.execPath, ['-e', fixture, '--'], process.env, os.tmpdir());
  await assert.rejects(service.ready, /invalid startup address/);
  assert.deepEqual(await service.stop(), { code: 0, signal: null });
});

test('spawn failure rejects startup and cannot leave shutdown pending', async () => {
  const service = startService('/missing/chaathans-service', [], process.env, os.tmpdir());
  await assert.rejects(service.ready, { code: 'ENOENT' });
  await service.stop();
});

test('reports a data directory conflict without echoing host diagnostics', async () => {
  const fixture = "console.error('private trace: Another Chaathans host owns this data directory.'); process.exitCode = 1";
  const service = startService(process.execPath, ['-e', fixture, '--'], process.env, os.tmpdir());
  await assert.rejects(service.ready, error => /Another Chaathans host/.test(error.message) && !error.message.includes('private trace'));
  await service.stop();
});

function recoveryDriver() {
  const children = [];
  const authenticated = [];
  function start(port) {
    let announce, exit;
    const ready = new Promise(resolve => { announce = resolve; });
    const exited = new Promise(resolve => { exit = resolve; });
    const child = { ready, exited, stop: () => { exit(); return exited; } };
    const token = 'fixture-' + children.length;
    children.push({port, exit, announce: (at = 52001) => announce({origin: 'http://127.0.0.1:' + at,
      url: 'http://127.0.0.1:' + at + '/auth/' + token})});
    return child;
  }
  return {children, authenticated, service:workspaceService(start, async url => { authenticated.push(url); }, () => {}, () => 1000)};
}

test('a stopped workspace reconnects on its original port, then leaves a second crash to user retry', async () => {
  const {children, authenticated, service} = recoveryDriver();
  children[0].announce(); await service.ready;
  children[0].exit(); await Promise.resolve();
  assert.equal(service.acceptingRequests(), false);
  assert.equal(children[1].port, 52001);
  const automatic = service.reconnect();
  children[1].announce(); await automatic;
  assert.equal(service.acceptingRequests(), true);
  children[1].exit(); await Promise.resolve();
  assert.equal(children.length, 2);
  const retry = service.reconnect();
  assert.equal(service.reconnect(), retry);
  children[2].announce(); await retry;
  assert.deepEqual(authenticated, ['http://127.0.0.1:52001/auth/fixture-1', 'http://127.0.0.1:52001/auth/fixture-2']);
  await service.stop();
  assert.equal(children.length, 3);
});

test('a changed origin or shutdown cannot reactivate desktop requests', async () => {
  const {children, authenticated, service} = recoveryDriver();
  children[0].announce(); await service.ready;
  children[0].exit(); await Promise.resolve();
  const automatic = service.reconnect();
  children[1].announce(52002);
  await assert.rejects(automatic, /original port/);
  assert.equal(service.acceptingRequests(), false);
  const retry = service.reconnect();
  const stopped = service.stop();
  children[2].announce();
  await assert.rejects(retry, /stopped/);
  await stopped;
  await assert.rejects(service.reconnect(), /closing/);
  assert.deepEqual(authenticated, []);
  assert.equal(children.length, 3);
});
