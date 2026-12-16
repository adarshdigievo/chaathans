const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash, generateKeyPairSync } = require('node:crypto');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { releaseSettings } = require('../scripts/native-release.cjs');
const { writeManifest } = require('../scripts/release-manifest.cjs');
const { readRelease } = require('../app/release.cjs');
const { updates } = require('../app/updates.cjs');
const product = require('../package.json');

test('local packages discover GitHub releases by default and respect explicit release settings', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-package-channel-'));
  t.after(() => fs.rm(directory, { recursive: true, force: true }));
  const copy = path.join(directory, 'app', 'release.json');
  await fs.mkdir(path.dirname(copy));
  const afterCopy = require('../forge.config.cjs').packagerConfig.afterCopy[0];
  const pack = async (env, platform = 'darwin') => {
    await fs.copyFile(path.resolve(__dirname, '../app/release.json'), copy);
    await afterCopy({ buildPath: directory, platform, arch: 'arm64' }, env);
    return JSON.parse(await fs.readFile(copy, 'utf8'));
  };
  const requests = [];
  const desktop = async env => updates({
    directory, platform: 'darwin', arch: 'arm64', version: '1.0.0', channel: await pack(env),
    fetcher: async url => {
      requests.push(url);
      return Response.json({ tag_name: 'v1.1.0', draft: false, prerelease: false, assets: [],
        html_url: 'https://github.com/adarshdigievo/chaathans/releases/tag/v1.1.0' });
    },
  });
  const local = await desktop({});
  await local.tick({});
  assert.equal(local.state().availableVersion, '1.1.0');
  for (const env of [{ CHAATHANS_GITHUB_UPDATES: '0' }, { CHAATHANS_PUBLIC_BUILD: '1' }]) {
    const offline = await desktop(env);
    assert.equal((await offline.check()).status, 'local');
  }
  assert.deepEqual(requests, ['https://api.github.com/repos/adarshdigievo/chaathans/releases/latest']);
  const github = { CHAATHANS_GITHUB_UPDATES: '1' };
  assert.equal(releaseSettings(github, 'darwin').publiclyDistributed, false);
  assert.deepEqual(await pack(github), { githubReleases: true });
  const sparkle = { CHAATHANS_SPARKLE_PUBLIC_KEY: Buffer.alloc(32, 1).toString('base64') };
  assert.deepEqual(await pack(sparkle), { githubReleases: true, sparkle: true });
  for (const target of ['win32','linux']) {
    assert.deepEqual(await pack(sparkle, target), {githubReleases:true, githubPublicKey:sparkle.CHAATHANS_SPARKLE_PUBLIC_KEY});
    await assert.rejects(pack({CHAATHANS_SPARKLE_PUBLIC_KEY:'invalid'}, target), /public key/);
  }
  assert.deepEqual(await pack({ ...sparkle, CHAATHANS_GITHUB_UPDATES:'0' }), { manifest:null, publicKey:null });
  assert.deepEqual(await pack({ ...github, CHAATHANS_PUBLIC_BUILD: '1',
    CHAATHANS_MAC_SIGN_IDENTITY: 'Developer ID Application: Test (1234567890)', CHAATHANS_NOTARY_PROFILE: 'test' }),
  { githubReleases: true, macSigned: true });

  const publicKey = generateKeyPairSync('ed25519').publicKey.export({ type: 'spki', format: 'pem' });
  const source = path.join(directory, 'channel.json');
  await fs.writeFile(source, JSON.stringify({
    manifest: 'https://example.test/{platform}/{arch}.json', publicKey,
  }));
  assert.deepEqual(await pack({ ...github, CHAATHANS_RELEASE_CHANNEL: source }),
    { manifest: 'https://example.test/darwin/arm64.json', publicKey });
});

test('Mac release signing authenticates each ZIP with the embedded key and rejects key mismatches', async t => {
  const { execFileSync } = require('node:child_process');
  const { createPublicKey, verify } = require('node:crypto');
  const { sparklePlist } = require('../scripts/sparkle.cjs');
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'chaathans-signing-'));
  t.after(() => fs.rm(root, { recursive:true, force:true }));
  const script = path.resolve(__dirname, '../scripts/sign-mac-update.cjs');
  const key = path.join(root, 'private.pem');
  const run = (args, env) => execFileSync(process.execPath, [script, ...args], {env, encoding:'utf8', stdio:'pipe'});
  const pub = run(['generate', key]).trim();
  assert.throws(() => run(['generate', key]), /EEXIST/);
  if (process.platform !== 'win32') assert.equal((await fs.stat(key)).mode & 0o777, 0o600);
  const pem = await fs.readFile(key, 'utf8');
  assert.throws(() => sparklePlist(pem), /public key/);
  const expected = createPublicKey(pem);
  assert.equal(sparklePlist(pub).SUPublicEDKey, Buffer.from(expected.export({format:'jwk'}).x, 'base64url').toString('base64'));
  const files = [];
  for (const arch of ['arm64','x64']) {
    const folder = path.join(root, 'chaathans-native-macos-' + arch);
    await fs.mkdir(folder);
    const file = path.join(folder, 'Chaathans-darwin-' + arch + '-1.0.1.zip');
    await fs.writeFile(file, arch + '-test');
    files.push(file);
  }
  const native = [];
  for (const [platform, name] of [['windows-x64','full.nupkg'],['linux-arm64','arm64.AppImage'],['linux-x64','x64.AppImage']]) {
    const folder = path.join(root, 'chaathans-native-' + platform);
    await fs.mkdir(folder);
    const file = path.join(folder, 'Chaathans-1.0.1-' + name);
    await fs.writeFile(file, platform + ' test');
    native.push(file);
  }
  const sign = key => run(['sign', root, '1.0.1'], { ...process.env,
    CHAATHANS_SPARKLE_PUBLIC_KEY:key, CHAATHANS_SPARKLE_PRIVATE_KEY:pem });
  assert.throws(() => sign(Buffer.alloc(32).toString('base64')), /does not match/);
  sign(pub);
  for (const file of native) {
    const sig = file + '.sig';
    const digest = createHash('sha256').update(await fs.readFile(file)).digest('hex');
    const check = (path, hash) => run(['verify-asset', path, hash], {...process.env, CHAATHANS_SPARKLE_PUBLIC_KEY:pub});
    check(sig, digest);
    assert.throws(() => check(sig, 'a'.repeat(64)), /could not verify/);
    const renamed = sig.replace('1.0.1-', '2.0.0-');
    await fs.copyFile(sig, renamed);
    assert.throws(() => check(renamed, digest), /could not verify/);
  }
  for (const file of files) {
    const signature = Buffer.from(await fs.readFile(file + '.sig', 'utf8'), 'base64');
    assert.equal(verify(null, await fs.readFile(file), expected, signature), true);
    assert.equal(verify(null, Buffer.from('changed'), expected, signature), false);
    const check = () => run(['verify', file], {...process.env, CHAATHANS_SPARKLE_PUBLIC_KEY:pub});
    check();
    await fs.appendFile(file, 'changed');
    assert.throws(check, /does not match/);
  }
});

test('only explicitly public and signed channel builds require native signing', () => {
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
