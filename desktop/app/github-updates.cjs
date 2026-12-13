const { compareVersions, readMetadata } = require('./release.cjs');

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
  }
  return null;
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
  const name = installerName(version, target);
  const file = name && record.assets.find(asset => asset?.name === name && asset.state === 'uploaded');
  let asset = null;
  if (file) {
    const url = `${releases}/download/${tag}/${name}`;
    if (file.browser_download_url !== url) throw new Error('The installer address does not match the Chaathans release.');
    if (typeof file.digest === 'string' && /^sha256:[0-9a-f]{64}$/.test(file.digest)
        && Number.isSafeInteger(file.size) && file.size > 0 && file.size <= 2 * 1024 ** 3) {
      asset = { name, url, bytes: file.size, sha256: file.digest.slice(7) };
    }
  }
  const notes = typeof record.body === 'string'
    ? record.body.slice(0, 32000).replace(/^<!-- chaathans-source [a-f0-9]{40} -->\s*/, '') : '';
  return { version, page, asset, notes };
}

module.exports = { latestGitHubRelease };
