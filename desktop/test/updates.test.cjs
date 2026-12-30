const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { generateKeyPairSync, sign, createHash } = require('node:crypto');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { updates } = require('../app/updates.cjs');
const { compareVersions, readRelease } = require('../app/release.cjs');
const keys = generateKeyPairSync('ed25519');
const publicKey = keys.publicKey.export({ type: 'spki', format: 'pem' });
function envelope(release) {
  const raw = Buffer.from(JSON.stringify(release));
  return { payload: raw.toString('base64'), signature: sign(null, raw, keys.privateKey).toString('base64') };
}
async function fixture(t, platform = 'darwin') {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans release '));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const bundle = Buffer.from('a locally generated test artifact');
  const release = { product: 'Chaathans', channel: 'stable', platform, arch: 'arm64', version: '0.2.0', notes: 'New local test.',
    artifact: { bytes: bundle.length, sha256: createHash('sha256').update(bundle).digest('hex'), url: 'https://updates.test/artifact' } };
  const signed = envelope(release), autoUpdater = new EventEmitter();
  let feed, active = 0;
  const calls = [];
  autoUpdater.setFeedURL = input => { feed = input.url; };
  autoUpdater.checkForUpdates = async () => {
    try {
      if (platform === 'darwin') {
        const json = await (await fetch(feed)).json();
        assert.equal(json.currentRelease, release.version);
        const url = json.releases[0].updateTo.url;
        assert.deepEqual(Buffer.from(await (await fetch(url)).arrayBuffer()), bundle);
      } else {
        const index = await (await fetch(feed + 'RELEASES')).text();
        const [sha1, file, size] = index.trim().split(' ');
        assert.equal(sha1, createHash('sha1').update(bundle).digest('hex'));
        assert.equal(Number(size), bundle.length);
        assert.deepEqual(Buffer.from(await (await fetch(feed + file)).arrayBuffer()), bundle);
      }
      autoUpdater.emit('update-downloaded');
    } catch (error) { autoUpdater.emit('error', error); }
  };
  const deps = { directory, platform, arch: 'arm64', version: '0.1.0', channel: { manifest: 'https://updates.test/manifest', publicKey }, autoUpdater,
    fetcher: async url => { calls.push(url); return new Response(url.endsWith('/manifest') ? JSON.stringify(signed) : bundle); },
    drain: async on => { calls.push('drain:' + on); return { active_tasks: active, active_titles: active ? ['My task'] : [] }; },
    backup: async () => { calls.push('backup'); return { path: 'snapshot.db' }; }, restart: async () => { calls.push('restart'); } };
  return { deps, calls, release, signed, setActive: n => { active = n; } };
}
for (const platform of ['darwin','win32']) {
  test(platform + ' discovers metadata, explicitly downloads, waits, then stages the verified native feed', async t => {
    const f = await fixture(t, platform); let up = updates(f.deps);
    assert.equal((await up.check()).status, 'available');
    assert.equal(f.calls.length, 1);
    assert.equal((await up.download()).status, 'ready');
    f.setActive(1); assert.equal((await up.install(true)).status, 'waiting');
    up = updates(f.deps); assert.equal(up.state().status, 'waiting');
    await up.tick({ draining: true, drain_tasks: 1 });
    assert.ok(!f.calls.includes('restart'));
    f.setActive(0); await up.tick({ draining: true, drain_tasks: 0 });
    assert.deepEqual(f.calls.slice(-3), ['drain:true','backup','restart']);
  });
}
test('restart now waits for checkpoints without requiring a second click', async t => {
  const f = await fixture(t);
  let saving = true;
  const up = updates({...f.deps, drain:async () => saving
    ? {active_tasks:1, pausing_tasks:1, active_titles:['Saving a review']}
    : {active_tasks:0}});
  await up.check();
  await up.download();
  assert.equal((await up.install()).status, 'waiting');
  assert.ok(!f.calls.includes('backup'));
  saving = false;
  await up.tick({draining:true, drain_tasks:0});
  assert.deepEqual(f.calls.slice(-2), ['backup', 'restart']);
});

test('a signed download stays ready after a cancellation has to resume the workspace twice', async t => {
  const f = await fixture(t);
  let resumes = 0;
  const up = updates({...f.deps, drain:async enabled => {
    if (!enabled && ++resumes === 1) throw Error('Resume failed.');
    return f.deps.drain(enabled);
  }});
  await up.check();
  await up.download();
  f.setActive(1);
  assert.equal((await up.install(true)).status, 'waiting');
  assert.equal((await up.cancel()).status, 'error');
  await up.tick({draining:true, drain_tasks:0});
  assert.equal(up.state().status, 'ready');
  assert.equal(resumes, 2);
  assert.ok(!f.calls.includes('restart'));
  f.setActive(0);
  await up.install();
  assert.equal(f.calls.at(-1), 'restart');
});

test('rejects altered metadata and the wrong target', async t => {
  const f = await fixture(t);
  assert.throws(() => readRelease({ ...f.signed, payload: Buffer.from('{}').toString('base64') }, publicKey, 'darwin', 'arm64'), /signature/);
  assert.throws(() => readRelease(f.signed, publicKey, 'win32', 'arm64'), /installation/);
  assert.ok(compareVersions('1.10.0', '1.9.0') > 0);
  assert.throws(() => compareVersions('1.1.0-beta.1', '1.0.0'));
});
test('discard a bad download and allow a retry, including corruption after staging', async t => {
  const f = await fixture(t); const original = f.deps.fetcher;
  let bad = true;
  f.deps.fetcher = url => bad && url.endsWith('artifact') ? Promise.resolve(new Response('broken')) : original(url);
  const up = updates(f.deps); await up.check(); assert.equal((await up.download()).status, 'error');
  assert.deepEqual(await fs.readdir(f.deps.directory), ['settings.json']);
  bad = false; assert.equal((await up.download()).status, 'ready');
  await fs.writeFile(path.join(f.deps.directory, 'Chaathans-0.2.0.zip'), 'changed');
  assert.equal((await up.install()).status, 'error'); assert.equal(f.calls.at(-1), 'drain:false');
  assert.ok(!f.calls.includes('backup')); assert.ok(!f.calls.includes('restart'));
});
test('automatic checks can be disabled and local or managed builds stay offline', async t => {
  const f = await fixture(t); const up = updates(f.deps); up.automatic(false); await up.tick({});
  assert.equal(f.calls.length, 0); assert.equal(updates(f.deps).state().automatic, false);
  assert.equal((await updates({ ...f.deps, channel: {} }).check()).status, 'local');
  assert.equal((await updates({ ...f.deps, platform: 'linux', appImage: null }).check()).status, 'managed');
  assert.equal(f.calls.length, 0);
});

test('Windows manages MSIX updates even when a previous install saved an update or a feed is configured', async t => {
  const f = await fixture(t, 'win32');
  await fs.writeFile(path.join(f.deps.directory, 'settings.json'), JSON.stringify({
    installedVersion: f.deps.version, envelope: f.signed, waiting: true,
  }));
  for (const channel of [{}, f.deps.channel]) {
    const up = updates({ ...f.deps, channel, msix: true });
    assert.equal((await up.check()).status, 'managed');
    assert.match(up.state().message, /MSIX/);
    await up.tick({});
    assert.equal((await up.install()).status, 'managed');
  }
  assert.deepEqual(f.calls, []);
});

test('AppImage replacement verifies its digest, atomically switches paths and retains the prior image', { skip: process.platform === 'win32' }, async t => {
  const { stageAppImage } = require('../app/native-update.cjs');
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'AppImage update '));
  t.after(() => fs.rm(dir, { recursive: true, force: true }));
  const elf = Buffer.from([0x7f,69,76,70,2,1,1,0,65,73,2,0]);
  const old = Buffer.concat([elf, Buffer.from('old')]), next = Buffer.concat([elf, Buffer.from('new')]);
  const file = path.join(dir, 'Chaathans.AppImage'), download = path.join(dir, 'release');
  await fs.writeFile(file, old); await fs.writeFile(download, next);
  const digest = createHash('sha256').update(next).digest('hex');
  await assert.rejects(stageAppImage(file, download, '0'.repeat(64)), /digest/);
  assert.deepEqual(await fs.readFile(file), old);
  await stageAppImage(file, download, digest);
  assert.deepEqual(await fs.readFile(file), next); assert.deepEqual(await fs.readFile(file + '.previous'), old);
});

test('build-time release configuration cannot embed a private key', () => {
  const { channelConfig } = require('../app/release.cjs');
  const manifest = 'https://updates.test/{platform}/{arch}/stable.json';
  const privatePem = keys.privateKey.export({type: 'pkcs8', format: 'pem'});
  assert.throws(() => channelConfig({manifest, publicKey: privatePem}, 'darwin', 'arm64'), /public PEM/);
  assert.deepEqual(channelConfig({manifest, publicKey}, 'darwin', 'arm64'), {manifest:'https://updates.test/darwin/arm64/stable.json', publicKey});
});
