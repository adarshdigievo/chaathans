const fs = require('node:fs/promises');
const path = require('node:path');

const desktop = path.resolve(__dirname, '..');

async function installPackageLicense(directory) {
  const product = await fs.readFile(path.resolve(desktop, '../LICENSE'));
  const filename = path.join(directory, 'LICENSE');
  const upstream = await fs.readFile(filename);
  const notice = path.join(directory, 'LICENSE.electron.txt');
  if (!upstream.equals(product)) {
    if (!/Electron contributors/.test(upstream.toString('utf8'))) {
      throw new Error('Unrecognized license in the Electron distribution');
    }
    await fs.copyFile(filename, notice);
    await fs.writeFile(filename, product);
  }
  await fs.access(notice);
}

async function prepareLinuxPackage(directory) {
  await installPackageLicense(directory);
  for (const name of ['chaathans.desktop', 'chaathans.png', 'chaathans.svg']) {
    await fs.copyFile(path.join(desktop, 'assets', name), path.join(directory, name));
  }
  // The Debian maker fixes the menu entry name to the package name. Give
  // Wayland's GlobalShortcuts portal a reverse-DNS ID without a second menu item.
  const menu = await fs.readFile(path.join(directory, 'chaathans.desktop'), 'utf8');
  await fs.writeFile(path.join(directory, 'dev.chaathans.Chaathans.desktop'), menu + 'NoDisplay=true\n');
  await fs.copyFile(path.join(desktop, 'scripts/portable-menu.py'), path.join(directory, 'portable-menu.py'));

  // Forge copies the builder's file modes. Debian installs the tree as root,
  // so a private build directory can make the bundled service inaccessible.
  // Normalize only the packaged copy, leaving symlink targets untouched.
  await fs.chmod(directory, 0o755);
  for await (const entry of await fs.opendir(directory, { recursive: true })) {
    if (!entry.isDirectory() && !entry.isFile()) continue;
    const filename = path.join(entry.parentPath, entry.name);
    const { mode } = await fs.lstat(filename);
    const wanted = entry.isDirectory() || (mode & 0o100) ? 0o755 : 0o644;
    if ((mode & 0o777) !== wanted) await fs.chmod(filename, wanted);
  }
}

module.exports = { installPackageLicense, prepareLinuxPackage };
