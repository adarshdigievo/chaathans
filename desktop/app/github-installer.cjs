const fs = require('node:fs/promises');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { randomUUID, createHash } = require('node:crypto');
const { downloadArtifact } = require('./release.cjs');

const cdnHosts = new Set(['release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github-releases.githubusercontent.com']);
const redirects = new Set([301, 302, 303, 307, 308]);
const execFileAsync = promisify(execFile);

async function fetchAsset(url, options, fetcher) {
  let address = new URL(url);
  for (let hop = 0; hop <= 4; hop++) {
    const response = await fetcher(address.href, { ...options, credentials: 'omit', redirect: 'manual' });
    if (!redirects.has(response.status)) return response;
    await response.body?.cancel();
    const location = response.headers.get('location');
    if (!location) throw new Error('GitHub did not provide a download location.');
    address = new URL(location, address);
    if (address.protocol !== 'https:' || address.username || address.password || address.port ||
        !cdnHosts.has(address.hostname)) throw new Error('GitHub returned an unexpected download location.');
  }
  throw new Error('GitHub redirected the download too many times.');
}

async function prepareInstaller(file, asset) {
  if (process.platform === 'darwin') {
    const timestamp = Math.floor(Date.now() / 1000).toString(16);
    await execFileAsync('/usr/bin/xattr', ['-w', 'com.apple.quarantine', '0081;' + timestamp + ';Chaathans;' + randomUUID(), file]);
  } else if (process.platform === 'win32') {
    await fs.writeFile(file + ':Zone.Identifier', '[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=' + asset.url + '\r\n');
  } else if (asset.name.endsWith('.AppImage')) {
    await fs.chmod(file, 0o700);
  }
}

function validateAsset(asset) {
  const source = new URL(asset.url);
  const expectedPath = /^\/adarshdigievo\/chaathans\/releases\/download\/v\d+\.\d+\.\d+\/([A-Za-z0-9._-]+)$/;
  if (source.origin !== 'https://github.com' || source.username || source.password || source.search || source.hash ||
      source.pathname.match(expectedPath)?.[1] !== asset.name || !/^[A-Za-z0-9][A-Za-z0-9._-]+$/.test(asset.name) ||
      !Number.isSafeInteger(asset.bytes) || asset.bytes < 1 || asset.bytes > 2 ** 31 || !/^[a-f0-9]{64}$/.test(asset.sha256)) {
    throw new Error('Invalid GitHub release asset.');
  }
}

async function downloadGitHubAsset(asset, target, progress, fetcher = fetch, prepare) {
  validateAsset(asset);
  await downloadArtifact(asset, target, progress, (url, options) => fetchAsset(url, options, fetcher), prepare);
}

async function saveGitHubInstaller(asset, progress, { chooseDestination, reveal, fetcher = fetch }) {
  validateAsset(asset);
  const target = await chooseDestination(asset.name);
  if (!target) return false;
  await downloadGitHubAsset(asset, target, progress, fetcher, file => prepareInstaller(file, asset));
  await reveal(target);
  return true;
}

async function downloadGitHubSignature(asset, fetcher) {
  validateAsset(asset);
  const response = await fetchAsset(asset.url, { signal: AbortSignal.timeout(15000) }, fetcher);
  if (!response.ok || !response.body) throw new Error('The update signature could not be downloaded.');
  const chunks = [];
  let size = 0;
  for await (const chunk of response.body) {
    size += chunk.length;
    if (size > 88) throw new Error('Unexpected update signature size.');
    chunks.push(chunk);
  }
  const signature = Buffer.concat(chunks).toString('utf8');
  if (size !== asset.bytes || !/^[A-Za-z0-9+/]{86}==$/.test(signature) ||
      createHash('sha256').update(signature).digest('hex') !== asset.sha256) {
    throw new Error('The update signature failed verification.');
  }
  return signature;
}

module.exports = { downloadGitHubAsset, downloadGitHubSignature, saveGitHubInstaller };
