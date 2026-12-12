const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const test = require('node:test');
const { installPackageLicense, prepareLinuxPackage } = require('../scripts/linux-identity.cjs');

test('packaging distinguishes the product license from the original Electron notice across retries', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-license-'));
  t.after(() => fs.rm(dir, { recursive: true, force: true }));
  const license = path.join(dir, 'LICENSE');
  const thirdParty = path.join(dir, 'LICENSE.electron.txt');
  const original = await fs.readFile(path.resolve(__dirname, '../node_modules/electron/LICENSE'));
  const product = await fs.readFile(path.resolve(__dirname, '../../LICENSE'));
  await fs.writeFile(license, 'Unexpected upstream contents');
  await assert.rejects(installPackageLicense(dir), /Unrecognized license/);
  assert.equal(await fs.readFile(license, 'utf8'), 'Unexpected upstream contents');
  await fs.writeFile(license, original);
  await installPackageLicense(dir);
  await installPackageLicense(dir);
  assert.deepEqual(await fs.readFile(license), product);
  assert.deepEqual(await fs.readFile(thirdParty), original);
});

test('Linux packages remain usable by a different account after a private build', {
  skip: process.platform === 'win32',
}, async t => {
  const tmp = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-private-build-'));
  t.after(() => fs.rm(tmp, { recursive: true, force: true }));
  const dir = path.join(tmp, 'app');
  const runtime = path.join(dir, 'resources', 'runtime');
  await fs.mkdir(runtime, { recursive: true, mode: 0o700 });
  await fs.copyFile(path.resolve(__dirname, '../node_modules/electron/LICENSE'), path.join(dir, 'LICENSE'));
  const node = path.join(runtime, 'node');
  const manifest = path.join(runtime, 'package.json');
  const outside = path.join(tmp, 'private');
  await fs.writeFile(node, 'executable', { mode: 0o700 });
  await fs.writeFile(manifest, '{}', { mode: 0o600 });
  await fs.writeFile(outside, 'private', { mode: 0o600 });
  await fs.symlink(outside, path.join(runtime, 'link'));
  await prepareLinuxPackage(dir);
  const mode = async file => (await fs.stat(file)).mode & 0o777;
  for (const file of [dir, path.dirname(runtime), runtime, node]) assert.equal(await mode(file), 0o755);
  assert.equal(await mode(manifest), 0o644);
  assert.equal(await mode(outside), 0o600);
});
