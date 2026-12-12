import { packager } from '@electron/packager';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const desktop = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
if (process.env.CHAATHANS_PUBLIC_BUILD === '1' || process.env.CHAATHANS_RELEASE_CHANNEL) {
  throw new Error('The portable builder produces local packages. Use native Windows Forge to build a signed release.');
}
const [runtime, cache] = process.argv.slice(2);
if (!runtime || !cache) throw new Error('Run the win-portable.py build script.');
const { installPackageLicense } = require('./linux-identity.cjs');
const { packagerConfig } = require('../forge.config.cjs');
const ancillary = packagerConfig.extraResource.filter(file => path.basename(file) !== 'runtime');
const outputPaths = await packager({
  ...packagerConfig, dir: desktop, out: path.join(desktop, 'out'), platform: 'win32', arch: 'x64',
  electronVersion: require('electron/package.json').version, electronZipDir: cache, extraResource: [runtime, ...ancillary],
  tmpdir: path.dirname(runtime), overwrite: true, prune: true, windowsSign: undefined,
});
for (const directory of outputPaths) await installPackageLicense(directory);
