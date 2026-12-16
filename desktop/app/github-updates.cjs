const { compareVersions, readMetadata } = require('./release.cjs');
const { writableAppImage } = require('./native-update.cjs');

const repository = 'adarshdigievo/chaathans';
const releases = 'https://github.com/' + repository + '/releases';

function installerName(version, { platform, arch, appImage, executablePath }) {
  if (platform === 'darwin' && ['arm64', 'x64'].includes(arch)) return `Chaathans-${version}-${arch}.dmg`;
  if (platform === 'win32' && arch === 'x64') return `Chaathans-${version}-win-x64-Setup.exe`;
  if (platform === 'linux' && ['arm64', 'x64'].includes(arch)) {
    if (appImage) return `Chaathans-${version}-${arch}.AppImage`;
    if (executablePath === '/usr/lib/chaathans/Chaathans') {
      return `chaathans_${version}_${arch === 'x64' ? 'amd64' : arch}.deb`;
    }
    return `Chaathans-linux-${arch}-${version}.zip`;
  }
  return null;
}

async function updateName(version, { platform, arch, appImage, squirrel, macSigned, sparkle, githubPublicKey }) {
  if (!['arm64', 'x64'].includes(arch)) return null;
  if (platform === 'darwin' && (macSigned || sparkle)) return `Chaathans-darwin-${arch}-${version}.zip`;
  if (!githubPublicKey) return null;
  if (platform === 'win32' && squirrel && arch === 'x64') return `Chaathans-${version}-full.nupkg`;
  if (platform === 'linux' && appImage) {
    try { await writableAppImage(appImage); } catch { return null; }
    return `Chaathans-${version}-${arch}.AppImage`;
  }
  return null;
}

function releaseAsset(record, name, optional = false) {
  if (!name) return null;
  const file = record.assets.find(asset => asset?.name === name && asset.state === 'uploaded');
  if (!file) return null;
  const url = `${releases}/download/${record.tag_name}/${name}`;
  if (file.browser_download_url !== url) {
    if (optional) return null; // Reject just the optional package and keep the validated installer.
    throw new Error('The installer address does not match the Chaathans release.');
  }
  if (typeof file.digest !== 'string' || !/^sha256:[0-9a-f]{64}$/.test(file.digest)
      || !Number.isSafeInteger(file.size) || file.size < 1 || file.size > 2 * 1024 ** 3) return null;
  return { name, url, bytes: file.size, sha256: file.digest.slice(7) };
}

async function latestGitHubRelease(target, fetcher) {
  const response = await fetcher(`https://api.github.com/repos/${repository}/releases/latest`, {
    headers: { Accept: 'application/vnd.github+json', 'User-Agent': 'Chaathans' },
    credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(15000),
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`GitHub could not check for releases (HTTP ${response.status}). Try again later.`);
  const record = await readMetadata(response, 512 * 1024);
  const tag = record?.tag_name;
  if (record?.draft !== false || record.prerelease !== false || typeof tag !== 'string' || !tag.startsWith('v') || !Array.isArray(record.assets)) {
    throw new Error('GitHub returned an invalid stable release.');
  }
  const version = tag.slice(1);
  compareVersions(version, '0.0.0');
  const page = `${releases}/tag/${tag}`;
  if (record.html_url !== page) throw new Error('The release does not belong to the Chaathans repository.');
  const asset = releaseAsset(record, installerName(version, target));
  let update = releaseAsset(record, await updateName(version, target), true);
  if (update && (target.platform !== 'darwin' || target.sparkle)) {
    const signature = releaseAsset(record, update.name + '.sig', true);
    if (signature?.bytes === 88) update.signature = signature;
    else update = null;
  }
  const notes = typeof record.body === 'string'
    ? record.body.slice(0, 32000).replace(/^<!-- chaathans-source [a-f0-9]{40} -->\s*/, '') : '';
  return { version, page, asset, update, notes };
}

module.exports = { latestGitHubRelease };
