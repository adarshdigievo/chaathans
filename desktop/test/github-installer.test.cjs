const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { saveGitHubInstaller } = require('../app/github-installer.cjs');

const payload = Buffer.from('fixture release bytes');
const name = 'Chaathans-1.2.3-arm64.dmg';
const url = 'https://github.com/adarshdigievo/chaathans/releases/download/v1.2.3/' + name;
const asset = { url, name, bytes: payload.length, sha256: createHash('sha256').update(payload).digest('hex') };
const location = 'https://release-assets.githubusercontent.com/github-production-release-asset/example?token=test';

async function fixture(t, fetcher) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans download '));
  t.after(() => fs.rm(dir, { recursive: true, force: true }));
  const target = path.join(dir, name);
  const revealed = [];
  const options = { fetcher, chooseDestination: async filename => {
    assert.equal(filename, name);
    return target;
  }, reveal: filename => revealed.push(filename) };
  return { dir, target, revealed, save: () => saveGitHubInstaller(asset, () => {}, options) };
}

test('follows the GitHub asset redirect, verifies the bytes and reveals the saved installer', async t => {
  const requested = [];
  const f = await fixture(t, async (request, options) => {
    requested.push(request);
    assert.equal(options.redirect, 'manual');
    assert.equal(options.credentials, 'omit');
    return request === url ? Response.redirect(location, 302) : new Response(payload);
  });
  assert.equal(await f.save(), true);
  assert.deepEqual(requested, [url, location]);
  assert.deepEqual(await fs.readFile(f.target), payload);
  assert.deepEqual(f.revealed, [f.target]);
  if (process.platform === 'darwin') {
    assert.match(execFileSync('/usr/bin/xattr', ['-p', 'com.apple.quarantine', f.target], { encoding: 'utf8' }), /;Chaathans;/);
  } else if (process.platform === 'win32') {
    assert.match(await fs.readFile(f.target + ':Zone.Identifier', 'utf8'), /ZoneId=3/);
  }
});

test('preserves a previous download on an incorrect digest, oversized file or untrusted redirect', async t => {
  for (const response of [new Response(Buffer.alloc(payload.length)), new Response(Buffer.alloc(payload.length + 1)),
    Response.redirect('https://example.org/update', 302)]) {
    const f = await fixture(t, async request => {
      assert.equal(request, url);
      return response;
    });
    await fs.writeFile(f.target, 'keep original');
    await assert.rejects(f.save(), /verification|size|location/);
    assert.equal(await fs.readFile(f.target, 'utf8'), 'keep original');
    assert.deepEqual(await fs.readdir(f.dir), [name]);
    assert.deepEqual(f.revealed, []);
  }
});

test('canceling the save dialog makes no download, and a URL outside the repository never opens the dialog', async () => {
  const options = { chooseDestination: () => null, fetcher: assert.fail, reveal: assert.fail };
  assert.equal(await saveGitHubInstaller(asset, assert.fail, options), false);
  const foreign = { ...asset, url: url.replace('adarshdigievo', 'another-owner') };
  await assert.rejects(saveGitHubInstaller(foreign, assert.fail, { ...options, chooseDestination: assert.fail }), /Invalid GitHub/);
});
