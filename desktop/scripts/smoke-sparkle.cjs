// Run after packaging on macOS. Only the GitHub HTTP responses are simulated.
// Both apps, the service, the update signature check and relaunch are real.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { createHash, generateKeyPairSync, randomUUID } = require('node:crypto');
const { packager } = require('@electron/packager');
const { _electron, expect } = require(require.resolve('@playwright/test', {paths:[path.resolve(__dirname, '../../ui')]}));
const { signMacUpdate, sparklePublicKey } = require('./sign-mac-update.cjs');

function fixture(root) {
  // Launch Services starts the replacement with a new environment. Pin both
  // copies to a disposable workspace before loading the real entry point.
  const fs = require('node:fs');
  const path = require('node:path');
  const { app } = require('electron');
  process.env.CHAATHANS_DATA_DIR = path.join(root, 'data');
  process.env.CHAATHANS_TEST_OFFSCREEN = '1';
  process.env.CHAATHANS_AGENT_UPDATE_CHECKS = '0';
  const fetchLocal = globalThis.fetch;
  globalThis.fetch = (url, options) => {
    if (new URL(url).hostname === '127.0.0.1') return fetchLocal(url, options);
    const release = JSON.parse(fs.readFileSync(path.join(root, 'release.json')));
    if (url === 'https://api.github.com/repos/adarshdigievo/chaathans/releases/latest') return Response.json(release);
    const asset = release.assets.find(a => a.browser_download_url === url);
    if (!asset) throw Error('Unexpected network request in update smoke test');
    const stream = fs.createReadStream(path.join(root, asset.name));
    return new Response(require('node:stream').Readable.toWeb(stream));
  };
  if (app.getVersion() === '0.0.2') app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', async () => {
      const health = await win.webContents.executeJavaScript("fetch('/api/health').then(r => r.status)");
      fs.writeFileSync(path.join(root, 'reopened.json'), JSON.stringify({
        version:app.getVersion(), health, pid:process.pid, execPath:process.execPath, profile:app.getPath('userData'),
      }));
      app.quit();
    });
  });
}

async function smoke(root) {
  const pair = generateKeyPairSync('ed25519');
  const publicKey = sparklePublicKey(pair.publicKey);
  delete process.env.CHAATHANS_RELEASE_CHANNEL;
  delete process.env.CHAATHANS_MAC_SIGN_IDENTITY;
  Object.assign(process.env, { CHAATHANS_PUBLIC_BUILD: '0', CHAATHANS_GITHUB_UPDATES: '1',
    CHAATHANS_SPARKLE_PUBLIC_KEY: publicKey });
  const { packagerConfig } = require('../forge.config.cjs');
  const appBundleId = 'dev.chaathans.smoke.' + randomUUID();
  const dir = path.join(root, 'source');
  const out = path.resolve(__dirname, '../out/Chaathans-darwin-' + process.arch);
  require('@electron/asar').extractAll(path.join(out, 'Chaathans.app/Contents/Resources/app.asar'), dir);
  const main = path.join(dir, 'app/main.cjs');
  fs.writeFileSync(main, '(' + fixture.toString() + ')(' + JSON.stringify(root) + ');\n' + fs.readFileSync(main, 'utf8'));
  async function build(version) {
    const json = path.join(dir, 'package.json');
    fs.writeFileSync(json, JSON.stringify({ ...JSON.parse(fs.readFileSync(json)), version }));
    const [folder] = await packager({ ...packagerConfig, dir, out:path.join(root, version),
      platform:'darwin', arch:process.arch, appBundleId, electronVersion:require('electron/package.json').version,
      appVersion:version, buildVersion:version, prune:false, tmpdir:root });
    const app = path.join(folder, 'Chaathans.app');
    execFileSync('codesign', ['--verify', '--deep', '--strict', app]);
    return app;
  }

  const current = await build('0.0.1');
  const next = await build('0.0.2');
  const zip = path.join(root, 'Chaathans-darwin-' + process.arch + '-0.0.2.zip');
  // Match Forge's ZIP maker, including symlinks in the frameworks.
  execFileSync('/usr/bin/zip', ['-qry', zip, path.basename(next)], {cwd:path.dirname(next)});
  signMacUpdate(zip, pair.privateKey, publicKey);
  const signature = fs.readFileSync(zip + '.sig');
  const releases = 'https://github.com/adarshdigievo/chaathans/releases';
  function publish(sig) {
    fs.writeFileSync(zip + '.sig', sig);
    const assets = [zip, zip + '.sig'].map(file => ({
      name:path.basename(file), state:'uploaded', size:fs.statSync(file).size,
      digest:'sha256:' + createHash('sha256').update(fs.readFileSync(file)).digest('hex'),
      browser_download_url:releases + '/download/v0.0.2/' + path.basename(file),
    }));
    fs.writeFileSync(path.join(root, 'release.json'), JSON.stringify({ draft:false, prerelease:false,
      tag_name:'v0.0.2', html_url:releases + '/tag/v0.0.2', assets, body:'Test update' }));
  }
  publish(Buffer.alloc(64, 42).toString('base64')); // correct asset digests, forged signature
  const executablePath = path.join(current, 'Contents/MacOS/Chaathans');
  const reopened = path.join(root, 'reopened.json');
  const profile = path.join(root, 'data/desktop');
  const settings = () => JSON.parse(fs.readFileSync(path.join(profile, 'updates/settings.json')));
  const app = await _electron.launch({ executablePath, args:['--mute-audio'], chromiumSandbox:true, timeout:45000 });
  const originalPid = app.process().pid;
  try {
    const page = await app.firstWindow({ timeout:45000 });
    const state = () => page.evaluate(() => window.chaathansDesktop.getUpdateState());
    await page.getByRole('button', {name:'Settings', exact:true}).click({ timeout:35000 });
    const create = () => page.evaluate(async () => (await fetch('/api/chats', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ title:'Survive update' }),
    })).status);
    await page.getByRole('button', {name:'Updates', exact:true}).click();
    const button = page.getByRole('button', {name:'Update and restart', exact:true});
    await button.click({ timeout:25000 });
    await expect.poll(async () => (await state()).status, {timeout:90000}).toBe('error');
    assert.match((await state()).message, /Sparkle/);
    assert.equal(fs.existsSync(reopened), false);
    assert.equal((await state()).version, '0.0.1');
    assert.equal(settings().installedVersion, undefined);
    assert.equal(await create(), 201);
    console.log('Rejected bad signature and kept the original running.');

    publish(signature);
    await page.getByRole('button', {name:'Try again', exact:true}).click({ timeout:10000 });
    await expect(page.getByRole('button', {name:'Check again', exact:true})).toBeVisible();
    await button.click({ timeout:15000 });
    await expect.poll(async () => {
      if (fs.existsSync(reopened)) return true;
      const update = await state().catch(() => null);
      if (update?.status === 'error') throw Error(update.message);
      return false;
    }, {timeout:120000}).toBe(true);
    const record = JSON.parse(fs.readFileSync(reopened));
    assert.notEqual(record.pid, originalPid);
    assert.deepEqual(record, { version:'0.0.2', health:200, pid:record.pid, execPath:executablePath, profile });
    assert.equal(settings().installedVersion, '0.0.2');
    execFileSync('codesign', ['--verify', '--deep', '--strict', current]);
    await expect.poll(() => {
      try { process.kill(record.pid, 0); return false; } catch { return true; }
    }, {timeout:20000}).toBe(true);
    for (const file of [settings().backup, path.join(root, 'data/workspace.sqlite3')]) {
      const query = "PRAGMA quick_check; SELECT json_extract(data,'$.title') FROM objects WHERE kind='chat';";
      const uri = 'file:' + file + '?immutable=1';
      assert.equal(execFileSync('/usr/bin/sqlite3', ['-readonly', uri, query], {encoding:'utf8'}).trim(), 'ok\nSurvive update');
    }
    console.log('Verified backup, app replacement, restart and healthy service in the same workspace.');
  } finally {
    await app.close().catch(() => {});
  }
}

const root = fs.mkdtempSync('/private/tmp/Chaathans Sparkle ');
smoke(root).catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(() => fs.rmSync(root, {recursive:true, force:true}));
