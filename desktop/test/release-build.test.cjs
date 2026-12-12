const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash, generateKeyPairSync } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { releaseSettings } = require('../scripts/native-release.cjs');
const { writeManifest } = require('../scripts/release-manifest.cjs');
const { readRelease } = require('../app/release.cjs');
const product = require('../package.json');

test('packaging enables GitHub updates only on request and preserves signed channel settings', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-package-channel-'));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const copy = path.join(directory, 'app', 'release.json');
  await fs.mkdir(path.dirname(copy));
  await fs.copyFile(path.resolve(__dirname, '../app/release.json'), copy);
  const afterCopy = require('../forge.config.cjs').packagerConfig.afterCopy[0];
  const pack = env => afterCopy({ buildPath: directory, platform: 'darwin', arch: 'arm64' }, env);
  const read = async () => JSON.parse(await fs.readFile(copy, 'utf8'));
  await pack({});
  assert.deepEqual(await read(), { manifest: null, publicKey: null });
  const github = { CHAATHANS_GITHUB_UPDATES: '1' };
  assert.equal(releaseSettings(github, 'darwin').publiclyDistributed, false);
  await pack(github);
  assert.deepEqual(await read(), { githubReleases: true });

  const publicKey = generateKeyPairSync('ed25519').publicKey.export({ type: 'spki', format: 'pem' });
  const source = path.join(directory, 'channel.json');
  await fs.writeFile(source, JSON.stringify({
    manifest: 'https://example.test/{platform}/{arch}.json', publicKey,
  }));
  await pack({ ...github, CHAATHANS_RELEASE_CHANNEL: source });
  assert.deepEqual(await read(), { manifest: 'https://example.test/darwin/arm64.json', publicKey });
});

test('local builds stay offline while explicitly public and channel builds require native signing', () => {
  assert.equal(releaseSettings({}, 'darwin').publiclyDistributed, false);
  for (const flag of [{ CHAATHANS_PUBLIC_BUILD: '1' }, { CHAATHANS_RELEASE_CHANNEL: 'stable.json' }]) {
    assert.throws(() => releaseSettings(flag, 'darwin'), /Developer ID Application/);
    assert.throws(() => releaseSettings({ ...flag, CHAATHANS_MAC_SIGN_IDENTITY: '-' }, 'darwin'), /Developer ID Application/);
    const identity = 'Developer ID Application: Sample Publisher (1234567890)';
    assert.throws(() => releaseSettings({ ...flag, CHAATHANS_MAC_SIGN_IDENTITY: identity }, 'darwin'), /NOTARY_PROFILE/);
    assert.equal(releaseSettings({ ...flag, CHAATHANS_MAC_SIGN_IDENTITY: identity,
      CHAATHANS_NOTARY_PROFILE: 'mock-profile' }, 'darwin').profile, 'mock-profile');
    assert.throws(() => releaseSettings(flag, 'win32'), /WINDOWS_CERT_SHA1/);
    assert.equal(releaseSettings({ ...flag, CHAATHANS_WINDOWS_CERT_SHA1: 'a'.repeat(40) }, 'win32').publiclyDistributed, true);
    assert.equal(releaseSettings(flag, 'linux').publiclyDistributed, true);
  }
  assert.throws(() => releaseSettings({ CHAATHANS_PUBLIC_BUILD: 'yes' }, 'darwin'), /0 or 1/);
});

test('the signer binds the current native update artifact to the configured key, version and target', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-release-'));
  t.after(() => fs.rm(directory, { recursive:true, force:true }));
  const f = name => path.join(directory, name);
  const keys = generateKeyPairSync('ed25519');
  const publicKey = keys.publicKey.export({ type:'spki', format:'pem' });
  const privateKey = keys.privateKey.export({ type:'pkcs8', format:'pem' });
  await fs.writeFile(f('key'), privateKey, { mode:0o600 });
  await fs.writeFile(f('notes'), 'Internal test fixture.');
  const config = { manifest:'https://example.test/{platform}/{arch}/release.json', publicKey };
  await fs.writeFile(f('channel'), JSON.stringify(config));
  const artifact = f(`Chaathans-${product.version}-arm64.AppImage`);
  await fs.writeFile(artifact, 'synthetic bytes');
  const args = ['linux', 'arm64', product.version, artifact, 'https://example.test/update.AppImage', f('notes'), f('key'), f('release')];
  const run = (argv=args) => writeManifest(argv,f('channel'));
  await assert.rejects(writeManifest(args),/CHAATHANS_RELEASE_CHANNEL/);
  await assert.rejects(run(['win32', ...args.slice(1)]), /full.nupkg/);
  await assert.rejects(run([...args.slice(0,2),'9.9.9',...args.slice(3)]), /version/);
  await assert.rejects(run([...args.slice(0,3),f('portable.zip'),...args.slice(4)]), /native update artifact/);
  await run();
  const envelope = JSON.parse(await fs.readFile(f('release'), 'utf8'));
  const release = readRelease(envelope, publicKey, 'linux','arm64');
  assert.equal(release.artifact.sha256,createHash('sha256').update('synthetic bytes').digest('hex'));
  assert.equal(release.artifact.bytes,15);
  await assert.rejects(run(), /EEXIST/);
  const other = generateKeyPairSync('ed25519');
  await fs.writeFile(f('channel'), JSON.stringify({ ...config, publicKey:other.publicKey.export({type:'spki',format:'pem'}) }));
  await assert.rejects(run(), /does not match/);
});
