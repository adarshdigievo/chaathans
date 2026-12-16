const { createHash, createPublicKey, randomBytes, verify } = require('node:crypto');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const { Readable, Transform } = require('node:stream');
const { pipeline } = require('node:stream/promises');

const manifestLimit = 128 * 1024;
const artifactLimit = 2 * 1024 * 1024 * 1024;
function secureUrl(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.username || url.password || url.hash) throw new Error('The release requires an HTTPS address.');
  return url.href;
}
function channelConfig(input, platform, arch) {
  if (typeof input?.publicKey !== 'string' || !input.publicKey.trim().startsWith('-----BEGIN PUBLIC KEY-----') || input.publicKey.includes('PRIVATE KEY')) {
    throw new Error('The release channel accepts only a public PEM key.');
  }
  const key = createPublicKey(input.publicKey);
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Use an Ed25519 public release key.');
  const manifest = secureUrl(input.manifest.replaceAll('{platform}', platform).replaceAll('{arch}', arch));
  return { manifest, publicKey: key.export({ type: 'spki', format: 'pem' }) };
}
function compareVersions(left, right) {
  function parts(version) {
    if (typeof version !== 'string' || !/^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$/.test(version)) throw new Error('Invalid stable release version.');
    return version.split('.').map(Number);
  }
  const a = parts(left), b = parts(right);
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}
function githubPublicKey(value) {
  const raw = Buffer.from(value, 'base64');
  if (raw.length !== 32 || raw.toString('base64') !== value) {
    throw new Error('Expected a base64 Ed25519 update public key.');
  }
  return createPublicKey({format:'jwk', key:{kty:'OKP', crv:'Ed25519', x:raw.toString('base64url')}});
}

// The exact release filename binds version, package type and architecture.
// Use a separate message format from Sparkle's signature over raw ZIP bytes.
function githubUpdatePayload(name, sha256) {
  return Buffer.from(JSON.stringify(['Chaathans stable GitHub update v1', name, sha256]));
}

function verifyGitHubUpdate(publicKey, artifact, signature) {
  if (!/^[A-Za-z0-9+/]{86}==$/.test(signature) ||
      !verify(null, githubUpdatePayload(artifact.name, artifact.sha256), githubPublicKey(publicKey), Buffer.from(signature, 'base64'))) {
    throw new Error('Chaathans could not verify this update. Check again later.');
  }
}

function readRelease(envelope, publicKey, platform, arch) {
  if (typeof envelope?.payload !== 'string' || typeof envelope.signature !== 'string' || envelope.payload.length > manifestLimit) throw new Error('Invalid signed release metadata.');
  const bytes = Buffer.from(envelope.payload, 'base64');
  const key = createPublicKey(publicKey);
  if (key.asymmetricKeyType !== 'ed25519' || !verify(null, bytes, key, Buffer.from(envelope.signature, 'base64'))) throw new Error('The release signature is invalid.');
  const release = JSON.parse(bytes.toString('utf8'));
  compareVersions(release.version, '0.0.0');
  if (release.product !== 'Chaathans' || release.channel !== 'stable' || release.platform !== platform || release.arch !== arch ||
      typeof release.notes !== 'string' || release.notes.length > 32000 || !release.artifact ||
      !Number.isSafeInteger(release.artifact.bytes) || release.artifact.bytes < 1 || release.artifact.bytes > artifactLimit ||
      !/^[0-9a-f]{64}$/.test(release.artifact.sha256)) throw new Error('Release metadata does not match this installation.');
  secureUrl(release.artifact.url);
  return release;
}
async function readMetadata(response, limit = manifestLimit) {
  if (!response.ok || !response.body) throw new Error('The release channel is unavailable.');
  const chunks = [];
  let length = 0;
  for await (const chunk of response.body) {
    length += chunk.length;
    if (length > limit) throw new Error('Release metadata exceeded its size limit.');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}
async function fetchEnvelope(url, fetcher = fetch) {
  const response = await fetcher(secureUrl(url), { redirect: 'error', signal: AbortSignal.timeout(15000) });
  return readMetadata(response);
}
async function downloadArtifact(artifact, target, progress, fetcher = fetch, prepareFile) {
  const response = await fetcher(secureUrl(artifact.url), { redirect: 'error', signal: AbortSignal.timeout(30 * 60 * 1000) });
  if (!response.ok || !response.body) throw new Error('The update download failed.');
  const temporary = target + '.' + randomBytes(8).toString('hex') + '.partial';
  let bytes = 0;
  const hash = createHash('sha256');
  try {
    const meter = new Transform({ transform(chunk, _, done) {
      bytes += chunk.length;
      if (bytes > artifact.bytes) return done(new Error('The update exceeds its expected size.'));
      hash.update(chunk);
      progress(Math.floor(100 * bytes / artifact.bytes));
      done(null, chunk);
    } });
    await pipeline(Readable.fromWeb(response.body), meter, fs.createWriteStream(temporary, { flags: 'wx', mode: 0o600 }));
    if (bytes !== artifact.bytes || hash.digest('hex') !== artifact.sha256) throw new Error('The update file failed verification.');
    if (prepareFile) await prepareFile(temporary);
    await fsp.rename(temporary, target);
  } finally {
    await fsp.rm(temporary, { force: true });
  }
}
async function fileDigest(file, algorithm) {
  const hash = createHash(algorithm);
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
  return hash.digest('hex');
}
function artifactPath(directory, release) {
  const ext = {darwin: '.zip', win32: '-full.nupkg', linux: '.AppImage'}[release.platform];
  return path.join(directory, 'Chaathans-' + release.version + ext);
}
module.exports = { artifactPath, channelConfig, compareVersions, downloadArtifact, fetchEnvelope, fileDigest, githubPublicKey, githubUpdatePayload,
  readMetadata, readRelease, secureUrl, verifyGitHubUpdate };
