// Forge's stock macOS development executable registers with Launch Services as Electron.
// Cache a branded shell that loads this checkout's current main process on each launch.
const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { spawn } = require('node:child_process');
const desktop = path.resolve(__dirname, '..');
const manifest = require('../package.json');
const { removeUnusedUsageDescriptions } = require('./mac-privacy.cjs');

async function developmentBundle() {
  const version = require('electron/package.json').version;
  const icon = path.join(desktop, 'assets', 'chaathans.icns');
  const stamp = createHash('sha256').update(desktop).update(version).update(manifest.version)
    .update(await fs.readFile(__filename)).update(await fs.readFile(require.resolve('./mac-privacy.cjs'))).update(await fs.readFile(icon)).digest('hex').slice(0, 16);
  const cache = path.join(desktop, 'build', 'dev-shell');
  const ready = path.join(cache, stamp);
  const executable = path.join(ready, 'Chaathans.app', 'Contents', 'MacOS', 'Chaathans');
  try { await fs.access(executable); return executable; } catch { /* First launch of this version. */ }
  await fs.mkdir(cache, { recursive: true });
  const stage = await fs.mkdtemp(path.join(cache, 'prepare-'));
  try {
    const source = path.join(stage, 'source');
    await fs.mkdir(source);
    await fs.writeFile(path.join(source, 'package.json'), JSON.stringify({
      name: 'chaathans-development', productName: 'Chaathans', main: 'start.cjs', version: manifest.version,
    }));
    await fs.writeFile(path.join(source, 'start.cjs'), 'require('+JSON.stringify(path.join(desktop, manifest.main))+');\n');
    const { packager } = await import('@electron/packager');
    const [output] = await packager({
      dir: source, out: path.join(stage, 'out'), name: 'Chaathans', arch: process.arch, platform: 'darwin',
      electronVersion: version, appVersion: manifest.version, appBundleId: 'dev.chaathans.desktop.development',
      icon, extendInfo: { CFBundleIconFile: 'chaathans.icns' }, appCopyright: 'Copyright © 2026 Chaathans contributors',
      osxSign: { identity: '-', identityValidation: false, preAutoEntitlements: false, preEmbedProvisioningProfile: false,
        optionsForFile: () => ({ hardenedRuntime: false, entitlements: path.join(desktop, 'assets', 'entitlements.plist') }) },
      afterExtract: [removeUnusedUsageDescriptions], asar: true, prune: false, quiet: true,
    });
    try { await fs.rename(output, ready); }
    catch (error) { if (!['ENOTEMPTY','EEXIST'].includes(error.code)) throw error; await fs.access(executable); }
    return executable;
  } finally { await fs.rm(stage, {force:true, recursive:true}); }
}
async function main() {
  const args = process.argv.slice(2);
  const mac = process.platform === 'darwin';
  const executable = mac ? await developmentBundle() : process.execPath;
  const cmdArgs = mac ? args : [path.join(desktop, 'node_modules/@electron-forge/cli/dist/electron-forge.js'), 'start', ...args];
  const child = spawn(executable, cmdArgs, { cwd: desktop, stdio: 'inherit' });
  for (const signal of ['SIGINT','SIGTERM']) process.on(signal, () => child.kill(signal));
  child.on('error', error => { console.error(error.message); process.exitCode=1; });
  child.on('exit', (code, signal) => { process.exitCode=code ?? (signal==='SIGINT'?130:1); });
}
if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode=1; });
module.exports = { developmentBundle };
