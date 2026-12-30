const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { updates } = require('../app/updates.cjs');

const url = 'https://github.com/adarshdigievo/chaathans/releases';
const sha256 = 'f'.repeat(64);
const version = '1.10.0';
const filenames = [
  'Chaathans-1.10.0-arm64.dmg', 'Chaathans-1.10.0-win-x64-Setup.exe',
  'Chaathans-1.10.0-x64.AppImage', 'Chaathans-1.10.0-arm64.AppImage',
  'chaathans_1.10.0_amd64.deb', 'chaathans_1.10.0_arm64.deb', 'Chaathans-1.10.0-x64.dmg',
];
function record() {
  return {
    tag_name: 'v' + version, html_url: url + '/tag/v' + version,
    prerelease: false, draft: false, body: 'Better file previews.',
    assets: filenames.map(name => ({
      name, state: 'uploaded', size: 1024, digest: 'sha256:' + sha256,
      browser_download_url: url + '/download/v' + version + '/' + name,
    })),
  };
}

async function fixture(t) {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-github-'));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const opened = [], files = [], requests = [];
  const release = record();
  const deps = { platform: 'darwin', arch: 'arm64', version: '1.9.0', directory,
    channel: { githubReleases: true },
    fetcher: async (address, options) => {
      requests.push(address);
      assert.equal(address, 'https://api.github.com/repos/adarshdigievo/chaathans/releases/latest');
      assert.equal(options.redirect, 'error');
      assert.equal(options.credentials, 'omit');
      return Response.json(release);
    },
    openReleasePage: async page => { opened.push(page); },
    saveInstaller: async asset => { files.push(asset); return true; },
  };
  return { deps, opened, files, requests, release };
}

test('a stable GitHub release downloads only its uploaded installer for the running package', async t => {
  const { deps, files, opened } = await fixture(t);
  for (const [target, name] of [
    [{ platform: 'darwin', arch: 'arm64' }, filenames[0]],
    [{ platform: 'darwin', arch: 'x64' }, filenames[6]],
    [{ platform: 'win32', arch: 'x64' }, filenames[1]],
    [{ platform: 'linux', arch: 'x64', appImage: '/tmp/current.AppImage' }, filenames[2]],
    [{ platform: 'linux', arch: 'arm64', appImage: '/tmp/current.AppImage' }, filenames[3]],
    [{ platform: 'linux', arch: 'x64', executablePath: '/usr/lib/chaathans/Chaathans' }, filenames[4]],
    [{ platform: 'linux', arch: 'arm64', executablePath: '/usr/lib/chaathans/Chaathans' }, filenames[5]],
  ]) {
    const up = updates({ ...deps, ...target });
    const found = await up.check();
    assert.equal(found.status, 'available');
    assert.equal(found.updateMode, 'github');
    assert.equal(found.githubReleasePageOnly, false);
    assert.equal(found.availableVersion, version);
    assert.equal(found.notes, 'Better file previews.');
    assert.equal(files.length, 0);
    assert.equal((await up.install()).status, 'available');
    assert.match((await up.download()).message, /saved and verified/);
    assert.deepEqual(files.pop(), { name, url: url + '/download/v' + version + '/' + name, bytes: 1024, sha256 });
  }
  assert.deepEqual(opened, []);
});

test('missing files, unidentified packages or unusable digests open only the tagged release page on request', async t => {
  const { deps, files, opened, release } = await fixture(t);
  for (const [target, change] of [
    [{ platform: 'linux', arch: 'x64', executablePath: '/home/user/Chaathans' }, () => {}],
    [{ arch: 'ia32' }, () => {}],
    [{}, file => { file.digest = null; }],
    [{}, file => { file.digest = 'sha256:invalid'; }],
    [{}, file => { file.size = 0; }],
    [{}, file => { file.state = 'starting'; }],
    [{}, () => { release.assets = []; }],
  ]) {
    release.assets = record().assets;
    change(release.assets[0]);
    const up = updates({ ...deps, ...target });
    assert.equal((await up.check()).githubReleasePageOnly, true);
    assert.deepEqual(opened, []);
    await up.download();
    assert.equal(opened.pop(), release.html_url);
  }
  assert.deepEqual(files, []);
});

test('a failed or untrusted check cannot reuse a previously offered installer', async t => {
  const { deps, files, opened, release } = await fixture(t);
  const up = updates(deps);
  for (const change of [
    item => { item.assets[0].browser_download_url = 'https://example.test/Chaathans-1.10.0-arm64.dmg'; },
    item => { item.html_url = 'https://github.com/another/project/releases/tag/v1.10.0'; },
    item => { item.tag_name = 'v1.10.0-beta'; },
    item => { item.draft = true; },
    item => { item.prerelease = true; },
  ]) {
    Object.assign(release, record());
    assert.equal((await up.check()).status, 'available');
    change(release);
    const invalid = await up.check();
    assert.equal(invalid.status, 'error');
    assert.equal(invalid.availableVersion, version);
    await up.download();
  }
  assert.deepEqual(files, []);
  assert.deepEqual(opened, []);
});

test('an empty repository, same or older release, and a retry after a GitHub error', async t => {
  const { deps, files, opened } = await fixture(t);
  const responses = [new Response(null, { status: 503 }), new Response(null, { status: 404 }), Response.json(record())];
  const up = updates({ ...deps, fetcher: async () => responses.shift() });
  assert.match((await up.check()).message, /503/);
  assert.match((await up.check()).message, /No public release/);
  assert.equal((await up.check()).status, 'available');
  for (const installed of [version, '2.0.0']) {
    const other = updates({ ...deps, version: installed });
    assert.equal((await other.check()).status, 'current');
    assert.equal((await other.download()).availableVersion, null);
  }
  assert.deepEqual(files, []);
  assert.deepEqual(opened, []);
});

test('download progress, cancellation, failure and retry keep manual installation available', async t => {
  const { deps } = await fixture(t);
  let resolve, reject, report;
  let started = Promise.withResolvers();
  const up = updates({ ...deps, saveInstaller: (_, progress) => {
    report = progress;
    started.resolve();
    return new Promise((yes, no) => { resolve = yes; reject = no; });
  } });
  await up.check();
  let pending = up.download();
  await started.promise;
  report(50);
  assert.equal(up.state().status, 'downloading');
  assert.equal(up.state().progress, 50);
  resolve(false);
  assert.match((await pending).message, /canceled/);
  started = Promise.withResolvers();
  pending = up.download();
  await started.promise;
  reject(new Error('Try another file location.'));
  assert.equal((await pending).status, 'error');
  started = Promise.withResolvers();
  pending = up.download();
  await started.promise;
  resolve(true);
  assert.match((await pending).message, /saved and verified/);
  assert.equal(up.state().progress, null);
});

test('automatic checks respect saved preferences and interval and never trigger a download', async t => {
  const { deps, requests, files, opened } = await fixture(t);
  updates(deps).automatic(false);
  const up = updates(deps);
  await up.tick({});
  assert.deepEqual(requests, []);
  up.automatic(true);
  await up.tick({});
  await up.tick({});
  await updates(deps).tick({});
  assert.equal(requests.length, 1);
  assert.deepEqual(files, []);
  assert.deepEqual(opened, []);
  const managed = updates({ ...deps, platform: 'win32', msix: true });
  assert.equal((await managed.check()).status, 'managed');
  assert.equal((await updates({ ...deps, channel: {} }).check()).status, 'local');
  assert.equal(requests.length, 1);
});

test('a pending patch survives restart and rechecks the installer before it can be saved', async t => {
  const { deps, release, requests, files } = await fixture(t);
  const notices = [];
  deps.onAvailable = value => notices.push(value);
  release.body = '<!-- chaathans-source ' + 'a'.repeat(40) + ' -->\n\nFaster startup.';
  const up = updates(deps);
  await up.tick({});
  assert.equal(up.state().notes, 'Faster startup.');
  assert.deepEqual(notices, [version]);
  up.automatic(false);
  const reopened = updates(deps);
  await reopened.tick({});
  assert.equal(reopened.state().availableVersion, version);
  assert.equal(reopened.state().status, 'available');
  assert.equal(reopened.state().notes, 'Faster startup.');
  assert.equal(requests.length, 1);
  assert.deepEqual(files, []);
  release.assets[0].digest = 'sha256:' + 'a'.repeat(64);
  const pending = reopened.download();
  assert.equal(reopened.state().status, 'checking');
  assert.equal(reopened.state().availableVersion, version);
  await pending;
  assert.equal(requests.length, 2);
  assert.equal(files.pop().sha256, 'a'.repeat(64));
  const installed = updates({ ...deps, version });
  assert.equal(installed.state().availableVersion, null);
  release.draft = true;
  assert.equal((await reopened.check()).status, 'error');
  assert.deepEqual(notices, [version]);
  assert.equal(updates(deps).state().availableVersion, version);
  assert.deepEqual(files, []);
});

test('an offline refresh retains the last offer, never the installer, until a successful check', async t => {
  const { deps, release, files, opened } = await fixture(t);
  release.assets = [];
  const up = updates(deps);
  await up.check();
  const offline = updates({ ...deps, fetcher: async () => new Response(null, { status: 503 }) });
  assert.equal((await offline.download()).status, 'error');
  assert.equal(offline.state().availableVersion, version);
  assert.equal(offline.state().githubReleasePageOnly, true);
  assert.equal(updates(deps).state().availableVersion, version);
  assert.deepEqual(files, []);
  assert.deepEqual(opened, []);
  await updates({ ...deps, fetcher: async () => new Response(null, { status: 404 }) }).check();
  assert.equal(updates(deps).state().availableVersion, null);
});

test('a restored offer never opens a browser instead of saving the requested installer', async t => {
  const { deps, release, files, opened } = await fixture(t);
  await updates(deps).check();
  release.assets = [];
  const up = updates(deps);
  assert.equal((await up.download()).githubReleasePageOnly, true);
  assert.deepEqual(files, []);
  assert.deepEqual(opened, []);
  await up.download();
  assert.deepEqual(opened, [release.html_url]);
});

async function upgradeFixture(t, target, name, bytes = Buffer.from('test update package')) {
  const { deps, release, files, requests } = await fixture(t);
  const { createHash } = require('node:crypto');
  const digest = 'sha256:' + createHash('sha256').update(bytes).digest('hex');
  const asset = { name, state:'uploaded', size:bytes.length, digest, browser_download_url:url + '/download/v' + version + '/' + name };
  release.assets = [asset, ...release.assets.filter(a => a.name !== name)];
  const calls = [];
  const check = deps.fetcher;
  let signature, sidecar;
  if (['win32', 'linux'].includes(target.platform)) {
    const { generateKeyPairSync, sign } = require('node:crypto');
    const { githubUpdatePayload } = require('../app/release.cjs');
    const pair = generateKeyPairSync('ed25519');
    deps.channel.githubPublicKey = require('../scripts/sign-mac-update.cjs').sparklePublicKey(pair.publicKey);
    signature = sign(null, githubUpdatePayload(name, digest.slice(7)), pair.privateKey).toString('base64');
    sidecar = { name:name+'.sig', state:'uploaded', size:88, browser_download_url:asset.browser_download_url+'.sig',
      digest:'sha256:' + createHash('sha256').update(signature).digest('hex') };
    release.assets.push(sidecar);
  }
  let busy = false;
  Object.assign(deps, target, {
    fetcher: async (address, options) => {
      if (sidecar && address === sidecar.browser_download_url) return new Response(signature);
      if (address === asset.browser_download_url) {
        assert.equal(options.redirect, 'manual');
        calls.push('download');
        return new Response(bytes);
      }
      return check(address, options);
    },
    drain: async enabled => { calls.push('drain:' + enabled); return {active_tasks:busy ? 1 : 0, active_titles:['Running job']}; },
    backup: async () => { calls.push('backup'); return {path:'backup.db'}; },
    restart: async image => calls.push(image || 'restart'),
  });
  return { deps, release, calls, files, asset, sidecar, requests, busy: value => { busy = value; } };
}

test('Sparkle requires a matching signature and pins both digests to the user decision', async t => {
  const f = await upgradeFixture(t, { sparkle:'test-helper', openDiskImage:async () => {} }, 'Chaathans-darwin-arm64-1.10.0.zip');
  const name = f.asset.name + '.sig';
  const sig = { name, state:'uploaded', size:88, digest:'sha256:' + sha256,
    browser_download_url:url + '/download/v' + version + '/' + name };
  const up = updates(f.deps);
  const manual = await up.check();
  assert.equal(manual.githubUpdateId, null);
  assert.ok(manual.githubDmgId);
  f.release.assets.push(sig);
  const offer = await up.check();
  assert.equal(offer.githubDmgId, null);
  assert.equal(offer.githubUpdateId, [version, f.asset.digest.slice(7), sha256].join(':'));
  sig.digest = 'sha256:' + 'a'.repeat(64);
  const changed = await up.updateAndRestart(offer.githubUpdateId);
  assert.notEqual(changed.githubUpdateId, offer.githubUpdateId);
  assert.deepEqual(f.calls, []);
  sig.size = 87;
  assert.ok((await up.check()).githubDmgId);
  sig.size = 88;
  sig.browser_download_url = 'https://example.com/' + name;
  const fallback = await up.check();
  assert.equal(fallback.status, 'available');
  assert.equal(fallback.githubUpdateId, null);
  assert.ok(fallback.githubDmgId);
  assert.deepEqual(f.calls, []);
});

test('a rejected native URL cannot hide a separately validated manual installer', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const up = updates(f.deps);
  const offer = await up.check();
  f.asset.browser_download_url = 'https://example.com/other.nupkg';
  const fallback = await up.updateAndRestart(offer.githubUpdateId);
  assert.equal(fallback.status, 'available');
  assert.equal(fallback.githubUpdateId, null);
  assert.deepEqual(f.calls, []);
  await up.download();
  assert.equal(f.files[0].name, filenames[1]);
});

test('bad signature downloads never reach the Mac ZIP, workspace drain or native helper', async t => {
  const f = await upgradeFixture(t, { sparkle:'test-helper' }, 'Chaathans-darwin-arm64-1.10.0.zip');
  const name = f.asset.name + '.sig';
  const address = url + '/download/v' + version + '/' + name;
  f.release.assets.push({ name, state:'uploaded', size:88, digest:'sha256:' + sha256, browser_download_url:address });
  for (const response of [new Response('x'.repeat(89)), new Response(Buffer.alloc(64).toString('base64')),
    Response.redirect('https://example.com/file'), new Response(null, {status:404})]) {
    const up = updates({ ...f.deps, fetcher:(u, opts) => u === address ? response : f.deps.fetcher(u, opts) });
    const offer = await up.check();
    assert.ok(offer.githubUpdateId);
    const failed = await up.updateAndRestart(offer.githubUpdateId);
    assert.equal(failed.status, 'error');
    assert.equal(failed.progress, null);
    assert.deepEqual(f.calls, []);
  }
});

test('authorizing Sparkle is not recorded as success until the target app starts', async t => {
  const { deps } = await fixture(t);
  const config = path.join(deps.directory, 'settings.json');
  await fs.writeFile(config, JSON.stringify({sparkleTarget:version}));
  assert.notEqual(updates(deps).state().status, 'current');
  assert.equal(JSON.parse(await fs.readFile(config)).installedVersion, undefined);
  await fs.writeFile(config, JSON.stringify({sparkleTarget:version}));
  assert.equal(updates({...deps, version}).state().status, 'current');
  const saved = JSON.parse(await fs.readFile(config));
  assert.equal(saved.installedVersion, version);
  assert.equal(saved.sparkleTarget, undefined);
});

test('a shell-selected Mac workspace keeps the manual DMG instead of relaunching with a different profile', async t => {
  const f = await upgradeFixture(t, {macSigned:true, openDiskImage:async () => {}}, 'Chaathans-darwin-arm64-1.10.0.zip');
  const initial = await updates(f.deps).check();
  assert.ok(initial.githubUpdateId);
  const custom = updates({...f.deps, customMacWorkspace:true});
  assert.equal(custom.state().githubUpdateId, null);
  const offer = await custom.check();
  assert.ok(offer.githubDmgId);
  assert.equal(offer.githubUpdateId, null);
  await custom.updateAndRestart(initial.githubUpdateId);
  assert.deepEqual(f.calls, []);
});

test('a Mac disk image opens only on explicit request after a fresh check and a verified download', async t => {
  const f = await upgradeFixture(t, { platform: 'darwin' }, filenames[0]);
  const opened = [];
  f.deps.openDiskImage = async file => {
    assert.equal(path.extname(file), '.dmg');
    assert.equal(await fs.readFile(file, 'utf8'), 'test update package');
    opened.push(file);
  };
  const first = updates(f.deps);
  await first.tick({});
  assert.deepEqual(f.calls, []);
  const id = first.state().githubDmgId;
  assert.ok(id);
  const up = updates(f.deps);
  await up.download('stale');
  assert.deepEqual(f.calls, []);
  assert.match((await up.download(id)).message, /Disk image opened/);
  assert.equal(opened.length, 1);
  assert.deepEqual(f.calls, ['download']);
  assert.deepEqual(f.files, []);
  f.asset.digest = 'sha256:' + 'c'.repeat(64);
  const changed = await up.download(id);
  assert.notEqual(changed.githubDmgId, id);
  assert.deepEqual(f.calls, ['download']);
  assert.equal((await up.download(changed.githubDmgId)).status, 'error');
  assert.equal(opened.length, 1);
  assert.match((await up.download()).message, /saved and verified/);
  assert.equal(f.files.length, 1);
});

for (const [platform, options, name] of [
  ['win32', { arch:'x64', squirrel:true }, 'Chaathans-1.10.0-full.nupkg'],
  ['darwin', { arch:'arm64', macSigned:true }, 'Chaathans-darwin-arm64-1.10.0.zip'],
]) {
  test(platform + ' waits for work, backs up, then serves the selected GitHub update to the native updater', async t => {
    const { EventEmitter } = require('node:events');
    const f = await upgradeFixture(t, {platform, ...options}, name);
    const native = new EventEmitter();
    let feed;
    native.setFeedURL = input => { feed = input.url; };
    native.checkForUpdates = async () => {
      try {
        let source;
        if (platform === 'win32') {
          const index = await (await fetch(feed + 'RELEASES')).text();
          assert.equal(index.split(' ')[1], name);
          assert.equal(index.split(' ')[0], require('node:crypto').createHash('sha1').update('test update package').digest('hex'));
          source = feed + name;
        } else {
          const json = await (await fetch(feed)).json();
          assert.equal(json.currentRelease, version);
          source = json.releases[0].updateTo.url;
        }
        assert.equal(await (await fetch(source)).text(), 'test update package');
        f.calls.push('verified');
        native.emit('update-downloaded');
      } catch (error) { native.emit('error', error); }
    };
    f.deps.autoUpdater = native;
    const first = updates(f.deps);
    await first.tick({});
    assert.deepEqual(f.calls, []);
    const up = updates(f.deps);
    const id = up.state().githubUpdateId;
    assert.ok(id);
    await up.updateAndRestart('different-version');
    assert.deepEqual(f.calls, []);
    f.busy(true);
    assert.equal((await up.updateAndRestart(id)).status, 'waiting');
    await up.tick({draining:true, drain_tasks:1, drain_titles:['Permission needed in current chat']});
    assert.match(up.state().message, /Permission needed in current chat/);
    assert.doesNotMatch(up.state().message, /Running job/);
    await up.tick({draining:true, drain_tasks:0, drain_titles:[]}, true);
    assert.match(up.state().message, /Close open terminals/);
    assert.deepEqual(f.calls, ['download','drain:true']);
    f.busy(false);
    await up.tick({draining:true, drain_tasks:0});
    assert.deepEqual(f.calls, ['download','drain:true','drain:true','backup','verified','restart']);
    assert.equal(f.requests.length,3);
    assert.equal(updates({...f.deps,version}).state().status, 'current');
    assert.deepEqual(f.files, []);
  });
}

test('manual and managed packages cannot trigger native installation with a copied offer', async t => {
  for (const [capable, manual, name] of [
    [{platform:'win32', arch:'x64', squirrel:true}, {squirrel:false}, 'Chaathans-1.10.0-full.nupkg'],
    [{platform:'darwin', macSigned:true}, {macSigned:false}, 'Chaathans-darwin-arm64-1.10.0.zip'],
  ]) {
    const f = await upgradeFixture(t, capable, name);
    const id = (await updates(f.deps).check()).githubUpdateId;
    assert.ok(id);
    for (const target of [manual, {msix:true}, {channel:{}}, {arch:'ia32'}]) {
      const up = updates({...f.deps, ...target});
      assert.ok(!up.state().githubUpdateId);
      assert.ok(!(await up.check()).githubUpdateId);
      await up.updateAndRestart(id);
    }
    assert.deepEqual(f.calls, []);
  }
});

test('a missing key or signature preserves the manual installer and drops restored permission', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const up = updates(f.deps);
  const id = (await up.check()).githubUpdateId;
  assert.ok(id);
  const noKey = updates({...f.deps, channel:{githubReleases:true}});
  assert.equal(noKey.state().githubUpdateId, null);
  assert.equal((await noKey.check()).githubUpdateId, null);
  f.sidecar.state = 'deleted';
  assert.equal((await up.updateAndRestart(id)).githubUpdateId, null);
  await up.download();
  assert.equal(f.files[0].name, filenames[1]);
  assert.deepEqual(f.calls, []);
});

test('a different signing key or changed signed digest never reaches the package or workspace', async t => {
  for (const wrongKey of [true, false]) {
    const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
    if (wrongKey) f.deps.channel.githubPublicKey = Buffer.alloc(32, 3).toString('base64');
    else f.asset.digest = 'sha256:' + 'd'.repeat(64);
    const up = updates(f.deps);
    const id = (await up.check()).githubUpdateId;
    const result = await up.updateAndRestart(id);
    assert.equal(result.status, 'error');
    assert.match(result.message, /could not verify/);
    assert.deepEqual(f.calls, []);
  }
});

test('the verification timer cannot kill the Sparkle helper at install handoff',
  {skip:process.platform === 'win32'}, async t => {
    const { stageNative } = require('../app/native-update.cjs');
    const { deps } = await fixture(t);
    const helper = path.join(deps.directory, 'test-helper');
    await fs.writeFile(helper, '#!/bin/sh\necho ready\nread action\ntest "$action" = install\n', {mode:0o700});
    t.mock.timers.enable({apis:['setTimeout']});
    let ready = false;
    await stageNative(null, 'darwin', {version}, 'unused.zip', {helper, ready: async () => {
      ready = true;
      t.mock.timers.tick(180001);
    }});
    assert.equal(ready, true);
  });

test('a settings error after Squirrel accepts an update still completes the restart', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const native = new (require('node:events').EventEmitter)();
  native.setFeedURL = () => {};
  native.checkForUpdates = () => native.emit('update-downloaded');
  const up = updates({...f.deps, autoUpdater:native});
  const disk = require('node:fs');
  const write = disk.writeFileSync;
  let failed = false;
  t.mock.method(disk, 'writeFileSync', (file, bytes, ...options) => {
    if (file === path.join(f.deps.directory,'settings.json.tmp') && JSON.parse(bytes).installedVersion) {
      failed = true;
      throw new Error('Disk full');
    }
    return write(file, bytes, ...options);
  });
  const offer = await up.check();
  await up.updateAndRestart(offer.githubUpdateId);
  assert.equal(failed, true);
  assert.deepEqual(f.calls, ['download','drain:true','backup','restart']);
});

test('a new digest, a missing package or a different version needs a new decision', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const up = updates(f.deps);
  const id = (await up.check()).githubUpdateId;
  f.asset.digest = 'sha256:' + 'b'.repeat(64);
  const newer = await up.updateAndRestart(id);
  assert.ok(newer.githubUpdateId && newer.githubUpdateId !== id);
  f.asset.state = 'deleted';
  const fallback = await up.updateAndRestart(newer.githubUpdateId);
  assert.equal(fallback.githubUpdateId, null);
  assert.equal(fallback.githubReleasePageOnly, false);
  f.asset.state = 'uploaded';
  await up.check();
  Object.assign(f.release, {tag_name:'v2.0.0',html_url:url+'/tag/v2.0.0',assets:[]});
  assert.equal((await up.updateAndRestart(newer.githubUpdateId)).availableVersion, '2.0.0');
  assert.deepEqual(f.calls, []);
});

test('cancelling a queued GitHub update or losing its release unpauses work and never restarts', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const up = updates(f.deps);
  const id = (await up.check()).githubUpdateId;
  f.busy(true);
  await up.updateAndRestart(id);
  assert.equal((await up.cancel()).status,'available');
  await up.tick({draining:false, drain_tasks:0});
  assert.deepEqual(f.calls, ['download','drain:true','drain:false']);
  await up.updateAndRestart(id);
  f.busy(false);
  f.release.assets = [];
  await up.tick({draining:true, drain_tasks:0});
  assert.equal(up.state().githubReleasePageOnly,true);
  assert.equal(up.state().githubUpdateId,null);
  assert.deepEqual(f.calls.slice(3), ['download','drain:true','drain:true','drain:false']);
  assert.deepEqual(await fs.readdir(path.join(f.deps.directory,'github')), []);
});

test('relaunch drops abandoned update files without restoring permission to install', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const first = updates(f.deps);
  f.busy(true);
  const offer = await first.check();
  assert.equal((await first.updateAndRestart(offer.githubUpdateId)).status, 'waiting');
  const cache = path.join(f.deps.directory, 'github');
  assert.deepEqual(await fs.readdir(cache), [f.asset.name]);
  await fs.writeFile(path.join(cache, 'Chaathans-1.9.0-full.nupkg.0123456789abcdef.partial'), 'interrupted');
  await fs.writeFile(path.join(cache, 'Chaathans.dmg.0123456789abcdef.partial'), 'interrupted DMG');
  await fs.writeFile(path.join(cache, 'Chaathans.dmg'), 'manual download');
  await fs.writeFile(path.join(cache, 'notes.zip'), 'unrelated');
  await fs.mkdir(path.join(cache, 'Chaathans-1.8.0-full.nupkg'));

  f.busy(false);
  const reopened = updates(f.deps);
  await reopened.tick({draining:false, drain_tasks:0});
  assert.equal(reopened.state().status, 'available');
  assert.deepEqual(f.calls, ['download', 'drain:true']);
  assert.deepEqual((await fs.readdir(cache)).sort(), ['Chaathans-1.8.0-full.nupkg', 'Chaathans.dmg', 'notes.zip']);
});

test('Squirrel never receives a package replaced during the workspace backup', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  f.deps.backup = async () => {
    await fs.writeFile(path.join(f.deps.directory, 'github', f.asset.name), Buffer.alloc(f.asset.size, 1));
    return {path:'backup.db'};
  };
  const native = new (require('node:events').EventEmitter)();
  native.setFeedURL = () => f.calls.push('feed');
  native.checkForUpdates = () => native.emit('update-downloaded');
  const up = updates({...f.deps, autoUpdater:native});
  const result = await up.updateAndRestart((await up.check()).githubUpdateId);
  assert.equal(result.status, 'error');
  assert.match(result.message, /verification/);
  assert.deepEqual(f.calls, ['download','drain:true','drain:false']);
});

test('cancelling during the final idle check prevents backup and restart', async t => {
  const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
  const idle = Promise.withResolvers();
  let checks = 0;
  const up = updates({...f.deps, drain:enabled => {
    if (enabled && ++checks === 2) return idle.promise;
    return f.deps.drain(enabled);
  }});
  f.busy(true);
  await up.updateAndRestart((await up.check()).githubUpdateId);
  const tick = up.tick({draining:true, drain_tasks:0});
  assert.equal(checks, 2);
  assert.equal(up.state().status, 'waiting');
  const canceled = up.cancel();
  idle.resolve({active_tasks:0});
  await tick;
  assert.equal((await canceled).status, 'available');
  assert.deepEqual(f.calls, ['download','drain:true','drain:false']);
  assert.deepEqual(await fs.readdir(path.join(f.deps.directory, 'github')), []);
});

test('a failed workspace resume is retried without reviving a canceled or failed install', async t => {
  for (const cancel of [true, false]) {
    const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
    let resumes = 0;
    const up = updates({...f.deps, drain:async enabled => {
      if (!enabled && ++resumes === 1) throw new Error('Could not resume the workspace.');
      return f.deps.drain(enabled);
    }, backup:async () => { throw new Error('Failed backup.'); }});
    f.busy(cancel);
    await up.updateAndRestart((await up.check()).githubUpdateId);
    if (cancel) await up.cancel();
    assert.equal(up.state().status, 'error');
    assert.equal(resumes, 1);
    assert.deepEqual(await fs.readdir(path.join(f.deps.directory, 'github')), []);
    await up.tick({draining:true, drain_tasks:0});
    await up.tick({draining:false, drain_tasks:0});
    assert.equal(resumes, 2);
    assert.deepEqual(f.calls, ['download','drain:true','drain:false']);
  }
});

test('a corrupt download, changed cached file or failed backup leaves the workspace running', async t => {
  for (const failure of ['download','cached','backup']) {
    const f = await upgradeFixture(t, {platform:'win32', arch:'x64', squirrel:true}, 'Chaathans-1.10.0-full.nupkg');
    if (failure === 'download') {
      // Corrupt the response body while keeping the signed offer unchanged.
      const fetcher = f.deps.fetcher;
      f.deps.fetcher = async (...args) => {
        const response = await fetcher(...args);
        return args[0] === f.asset.browser_download_url ? new Response('fake update package') : response;
      };
    }
    if (failure === 'backup') f.deps.backup = async () => ({});
    const up = updates(f.deps);
    const id = (await up.check()).githubUpdateId;
    f.busy(true);
    await up.updateAndRestart(id);
    if (failure === 'cached') await fs.writeFile(path.join(f.deps.directory,'github',f.asset.name),'changed');
    f.busy(false);
    await up.tick({draining:true, drain_tasks:0});
    assert.equal(up.state().status, 'error');
    assert.match(up.state().message,/verification|backup/);
    assert.equal(f.calls.at(-1), failure === 'download' ? 'download' : 'drain:false');
    assert.ok(!f.calls.includes('restart'));
    assert.deepEqual(await fs.readdir(path.join(f.deps.directory,'github')), []);
  }
});

test('a missing AppImage or portable Linux build offers the matching manual download', async t => {
  const {deps, files, release} = await fixture(t);
  const zip = 'Chaathans-linux-x64-' + version + '.zip';
  release.assets.push({ ...release.assets[0], name:zip, browser_download_url:url + '/download/v' + version + '/' + zip });
  for (const [appImage, name] of [[path.join(deps.directory,'missing.AppImage'), filenames[2]], [undefined,zip]]) {
    const up = updates({...deps, platform:'linux', arch:'x64', appImage});
    assert.equal((await up.check()).githubUpdateId, null);
    await up.download();
    assert.equal(files.pop().name, name);
  }
});

test('a user-owned AppImage is replaced with verified bytes and relaunches from its original path', {skip:process.platform==='win32'}, async t => {
  const header=Buffer.from([0x7f,69,76,70,2,1,1,0,65,73,2,0]);
  const next=Buffer.concat([header,Buffer.from('new')]);
  const f = await upgradeFixture(t, {platform:'linux',arch:'arm64'},filenames[3],next);
  const image = path.join(f.deps.directory,'My Chaathans.AppImage');
  f.deps.appImage = image;
  await fs.writeFile(image,header);
  const up = updates(f.deps);
  const offer=await up.check();
  const result=await up.updateAndRestart(offer.githubUpdateId);
  assert.equal(result.status,'installing');
  assert.deepEqual(await fs.readFile(image), next);
  assert.deepEqual(await fs.readFile(image+'.previous'), header);
  assert.deepEqual(f.calls,['download','drain:true','backup',await fs.realpath(image)]);
});

test('a settings error after the AppImage swap still completes the authorized restart',
  {skip:process.platform==='win32'}, async t => {
    const header = Buffer.from([0x7f,69,76,70,2,1,1,0,65,73,2,0]);
    const next = Buffer.concat([header,Buffer.from('replacement')]);
    const f = await upgradeFixture(t, {platform:'linux',arch:'arm64'},filenames[3],next);
    const image = path.join(f.deps.directory, 'App.AppImage');
    await fs.writeFile(image,header);
    const disk = require('node:fs');
    const write = disk.writeFileSync;
    let failed = false;
    t.mock.method(disk, 'writeFileSync', (file, bytes, ...options) => {
      if (file === path.join(f.deps.directory,'settings.json.tmp') && JSON.parse(bytes).installedVersion) {
        failed = true;
        throw new Error('Disk full');
      }
      return write(file, bytes, ...options);
    });
    const up = updates({...f.deps, appImage:image});
    const offer = await up.check();
    await up.updateAndRestart(offer.githubUpdateId);
    assert.equal(failed, true);
    assert.equal(f.calls.at(-1), await fs.realpath(image));
    assert.deepEqual(await fs.readFile(image), next);
    assert.deepEqual(await fs.readFile(image+'.previous'), header);
  });

test('a live offer refreshes before downloading and asks again if the release or action changed', async t => {
  const { deps, release, files, opened } = await fixture(t);
  const up = updates(deps);
  await up.check();
  release.assets[0].digest = 'sha256:' + 'b'.repeat(64);
  await up.download();
  assert.equal(files.pop().sha256, 'b'.repeat(64));

  release.assets = [];
  assert.equal((await up.download()).githubReleasePageOnly, true);
  assert.deepEqual(files, []);
  release.tag_name = 'v2.0.0';
  release.html_url = url + '/tag/v2.0.0';
  assert.equal((await up.download()).availableVersion, '2.0.0');
  assert.deepEqual(opened, []);
  await up.download();
  assert.deepEqual(opened, [release.html_url]);
});
