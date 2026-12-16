// Only on disposable GitHub runners after packaging. Use copies of the real
// installation and a test-only release feed. No fixture is uploaded.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { createHash, generateKeyPairSync } = require('node:crypto');
const { sparklePublicKey, signGitHubUpdate } = require('./sign-mac-update.cjs');
const asar = require('@electron/asar');
const { _electron, expect } = require(require.resolve('@playwright/test', {paths:[path.resolve(__dirname, '../../ui')]}));
const { fixture } = require('./update-fixture.cjs');
const { version } = require('../package.json');

const windows = process.platform === 'win32';
const next = version.replace(/\d+$/, patch => String(Number(patch) + 1));
const app = 'Chaathans';
const target = path.resolve(__dirname, '../out', app + '-' + process.platform + '-' + process.arch);

async function packages(root, githubPublicKey) {
  const src = path.join(root, 'source');
  asar.extractAll(path.join(target, 'resources/app.asar'), src);
  const entry = path.join(src, 'app/main.cjs');
  fs.writeFileSync(entry, '(' + fixture.toString() + ')(' + JSON.stringify(root) + ',' +
    JSON.stringify(next) + ');\n' + fs.readFileSync(entry, 'utf8'));
  const manifest = path.join(src, 'package.json');
  const pkg = JSON.parse(fs.readFileSync(manifest));
  assert.equal(pkg.version, version);
  const config = path.join(src, 'app/release.json');
  const channel = JSON.parse(fs.readFileSync(config));
  assert.equal(channel.githubReleases, true);
  assert.equal(channel.githubPublicKey, process.env.CHAATHANS_SPARKLE_PUBLIC_KEY || undefined);
  fs.writeFileSync(config, JSON.stringify({...channel, githubPublicKey}));
  async function prepare(dir, v) {
    fs.cpSync(target, dir, {recursive:true, verbatimSymlinks:true});
    // Ubuntu runners can restrict unprivileged user namespaces. The installed
    // Debian package supplies the same Chromium sandbox with root ownership,
    // which cannot be preserved when a user extracts the AppImage.
    if (!windows) {
      const helper = '/usr/lib/chaathans/chrome-sandbox';
      const bundled = path.join(dir, 'chrome-sandbox');
      const info = fs.statSync(helper);
      assert.equal(info.uid, 0);
      assert.equal(info.mode & 0o4777, 0o4755);
      assert.ok(fs.readFileSync(helper).equals(fs.readFileSync(bundled)));
      fs.unlinkSync(bundled);
      process.env.CHROME_DEVEL_SANDBOX = helper;
    }
    fs.writeFileSync(manifest, JSON.stringify({...pkg, version:v}));
    await asar.createPackage(src, path.join(dir, 'resources/app.asar'));
  }

  const replacement = path.join(root, 'replacement');
  await prepare(replacement, next);
  if (windows) {
    const installed = path.join(process.env.LOCALAPPDATA, app);
    const copy = path.join(root, app);
    const initial = path.join(copy, 'app-' + version);
    await prepare(initial, version);
    fs.copyFileSync(path.join(installed, 'Update.exe'), path.join(copy, 'Update.exe'));
    fs.cpSync(path.join(installed, 'packages'), path.join(copy, 'packages'), {recursive:true});
    const outputDirectory = path.join(root, 'installer');
    await require('electron-winstaller').createWindowsInstaller({
      appDirectory:replacement, outputDirectory, name:app, title:app, exe:app + '.exe',
      authors:pkg.author, version:next, noMsi:true, noDelta:true,
    });
    const name = app + '-' + next + '-full.nupkg';
    fs.copyFileSync(path.join(outputDirectory, name), path.join(root, name));
    return { executablePath:path.join(initial, app + '.exe'), name,
      reopenedPath:path.join(copy, 'app-' + next, app + '.exe') };
  }
  const { buildAppImage } = require('./appimage.cjs');
  const initial = path.join(root, 'initial');
  await prepare(initial, version);
  const executablePath = await buildAppImage(initial, root, process.arch);
  const image = await buildAppImage(replacement, path.join(root, 'new'), process.arch);
  const name = app + '-' + next + '-' + process.arch + '.AppImage';
  fs.renameSync(image, path.join(root, name));
  return { executablePath, name, reopenedPath:executablePath };
}

async function smoke(root) {
  const pair = generateKeyPairSync('ed25519');
  const publicKey = sparklePublicKey(pair.publicKey);
  const { executablePath, name, reopenedPath } = await packages(root, publicKey);
  const asset = path.join(root, name);
  await signGitHubUpdate(asset, pair.privateKey, publicKey);
  const signature = fs.readFileSync(asset + '.sig');
  const hash = createHash('sha256');
  for await (const chunk of fs.createReadStream(asset)) hash.update(chunk);
  const releases = 'https://github.com/adarshdigievo/chaathans/releases';
  const url = releases + '/download/v' + next + '/' + name;
  const digest = 'sha256:' + hash.digest('hex');
  function publish(bytes) {
    fs.writeFileSync(asset + '.sig', bytes);
    fs.writeFileSync(path.join(root, 'release.json'), JSON.stringify({
      draft:false, prerelease:false, tag_name:'v' + next, html_url:releases + '/tag/v' + next,
      assets:[{ name, state:'uploaded', size:fs.statSync(asset).size, digest, browser_download_url:url },
        {name:name+'.sig', state:'uploaded', size:bytes.length, browser_download_url:url+'.sig',
          digest:'sha256:' + createHash('sha256').update(bytes).digest('hex')}],
    }));
  }
  publish(Buffer.from(Buffer.alloc(64).toString('base64')));
  const reopened = path.join(root, 'reopened.json');
  const profile = path.join(root, 'data/desktop');
  let launcher = executablePath;
  if (!windows) {
    // Playwright prepends its debugging flags. The runtime reads only the
    // first long option. Exercise the documented CLI-only, no-FUSE launch.
    launcher = path.join(root, 'launch.sh');
    fs.writeFileSync(launcher, '#!/bin/sh\nunset APPIMAGE_EXTRACT_AND_RUN\n' +
      'exec "$(dirname "$0")/' + path.basename(executablePath) + '" --appimage-extract-and-run "$@"\n', {mode:0o755});
  }
  const client = await _electron.launch({ executablePath:launcher, args:['--mute-audio'],
    chromiumSandbox:true, timeout:90000 });
  try {
    // Playwright releases its original process handle when the old app quits.
    const originalPid = await client.evaluate(() => process.pid);
    const page = await client.firstWindow({timeout:60000});
    await page.getByRole('button', {name:'Settings', exact:true}).click({timeout:45000});
    assert.equal(await page.evaluate(async () => (await fetch('/api/chats', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({title:'Survive update'}),
    })).status), 201);
    await page.getByRole('button', {name:'Updates', exact:true}).click();
    const button = page.getByRole('button', {name:'Update and restart', exact:true});
    await button.click({timeout:30000});
    await expect.poll(async () => (await page.evaluate(() => window.chaathansDesktop.getUpdateState())).status,
      {timeout:30000}).toBe('error');
    await expect(page.getByText(/could not verify this update/)).toBeVisible();
    assert.equal(fs.existsSync(reopened), false);
    publish(signature);
    await page.getByRole('button', {name:'Try again', exact:true}).click();
    await expect(page.getByRole('button', {name:'Check again', exact:true})).toBeVisible();
    await button.click({timeout:30000});
    await expect.poll(async () => {
      if (fs.existsSync(reopened)) return true;
      const state = await page.evaluate(() => window.chaathansDesktop.getUpdateState()).catch(() => null);
      if (state?.status === 'error') throw Error(state.message);
      return false;
    }, {timeout:210000}).toBe(true);
    const result = JSON.parse(fs.readFileSync(reopened));
    assert.notEqual(result.pid, originalPid);
    // Windows can report the executable's long name under an 8.3 TEMP path.
    // Keep the original profile spelling for the offscreen workspace check.
    const {execPath, ...session} = result;
    assert.equal(fs.realpathSync.native(execPath), fs.realpathSync.native(reopenedPath));
    assert.deepEqual(session, {version:next, health:200, pid:result.pid, profile});
    await expect.poll(() => {
      try { process.kill(result.pid, 0); return false; } catch { return true; }
    }, {timeout:30000}).toBe(true);
    const settings = JSON.parse(fs.readFileSync(path.join(profile, 'updates/settings.json')));
    assert.equal(settings.installedVersion, next);
    if (!windows) assert.ok(fs.existsSync(executablePath + '.previous'));
    const { DatabaseSync } = require('node:sqlite');
    for (const file of [settings.backup, path.join(root, 'data/workspace.sqlite3')]) {
      const db = new DatabaseSync(file, {readOnly:true});
      try {
        assert.equal(db.prepare('PRAGMA quick_check').get().quick_check, 'ok');
        assert.equal(db.prepare("SELECT json_extract(data,'$.title') AS title FROM objects WHERE kind='chat'").get().title, 'Survive update');
      } finally { db.close(); }
    }
    console.log('Verified native replacement, restart, healthy service, backup and restored chat on', process.platform, process.arch);
  } finally { await client.close().catch(() => {}); }
}

assert.ok(process.env.GITHUB_ACTIONS === 'true' && process.env.RUNNER_ENVIRONMENT === 'github-hosted');
assert.ok(windows || process.platform === 'linux');
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-restart-'));
smoke(root).catch(error => {
  console.error(error);
  const launches = path.join(root, 'launches.txt');
  if (fs.existsSync(launches)) console.error('Launched versions:', fs.readFileSync(launches, 'utf8'));
  process.exitCode = 1;
}).finally(() => fs.rmSync(root, {recursive:true, force:true, maxRetries:8, retryDelay:250}));
