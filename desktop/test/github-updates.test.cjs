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
