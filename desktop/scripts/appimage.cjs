const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { execFileSync } = require('node:child_process');
const { version } = require('../package.json');

const runtimeAssets = {
  arm64: [657373827, '9a72a744d221576c9347ec074243acc5c3c7568896b12714e0e82e9f0bf47900'],
  x64: [657374641, '617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46'],
};
async function buildAppImage(packageDir, outDir, arch) {
  const [asset, digest] = runtimeAssets[arch] || [];
  if (!asset) throw new Error('AppImage builds support ARM64 and x64.');
  const build = path.resolve(__dirname, '../build');
  const cache = path.join(build, 'type2-runtime-' + arch);
  const supplied = process.env.APPIMAGETOOL_RUNTIME_FILE;
  let bytes;
  try { bytes = await fs.readFile(supplied || cache); } catch (error) {
    if (supplied) throw error;
    const response = await fetch('https://api.github.com/repos/AppImage/type2-runtime/releases/assets/' + asset,
      { headers: { Accept: 'application/octet-stream' }, signal: AbortSignal.timeout(60000) });
    if (!response.ok) throw new Error('Could not download the pinned AppImage runtime.');
    bytes = Buffer.from(await response.arrayBuffer());
  }
  if (createHash('sha256').update(bytes).digest('hex') !== digest) throw new Error('AppImage runtime digest mismatch.');
  await fs.mkdir(build, { recursive: true }); await fs.writeFile(cache, bytes);
  await fs.mkdir(outDir, { recursive: true });
  const staging = await fs.mkdtemp(path.join(build, 'appimage-'));
  try {
    const dir = path.join(staging, 'Chaathans.AppDir');
    await fs.mkdir(path.join(dir, 'usr/lib'), { recursive: true });
    await fs.cp(packageDir, path.join(dir, 'usr/lib/chaathans'), { recursive: true, verbatimSymlinks: true });
    await fs.copyFile(path.resolve(__dirname, '../assets/chaathans.png'), path.join(dir, 'chaathans.png'));
    await fs.symlink('chaathans.png', path.join(dir, '.DirIcon'));
    await fs.writeFile(path.join(dir, 'AppRun'), '#!/bin/sh\nexec "$APPDIR/usr/lib/chaathans/Chaathans" "$@"\n', { mode: 0o755 });
    const menu = (await fs.readFile(path.join(packageDir, 'chaathans.desktop'), 'utf8'))
      .replace('Exec=/usr/bin/chaathans\n', 'Exec=AppRun\n') + 'X-AppImage-Version=' + version + '\n';
    const desktopName = 'dev.chaathans.Chaathans.desktop';
    await fs.writeFile(path.join(dir, desktopName), menu);
    const applications = path.join(dir, 'usr/share/applications');
    await fs.mkdir(applications, { recursive: true });
    await fs.writeFile(path.join(applications, desktopName), menu);
    for (const [size, ext] of [['1024x1024', 'png'], ['scalable', 'svg']]) {
      const icons = path.join(dir, 'usr/share/icons/hicolor', size, 'apps');
      await fs.mkdir(icons, { recursive: true });
      await fs.copyFile(path.join(packageDir, 'chaathans.' + ext), path.join(icons, 'chaathans.' + ext));
    }
    const squash = path.join(staging, 'payload.squashfs');
    execFileSync('mksquashfs', [dir, squash, '-noappend', '-all-root', '-quiet', '-comp', 'zstd']);
    const output = path.join(outDir, 'Chaathans-' + version + '-' + arch + '.AppImage');
    await fs.writeFile(output, bytes, { mode: 0o755 });
    const { pipeline } = require('node:stream/promises');
    const io = require('node:fs');
    await pipeline(io.createReadStream(squash), io.createWriteStream(output, { flags: 'a' }));
    return output;
  } finally { await fs.rm(staging, { recursive: true, force: true }); }
}
module.exports = { buildAppImage };
