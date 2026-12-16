const path = require('node:path');
const { spawn } = require('node:child_process');

function isInstallerEvent(event) {
  return ['--squirrel-install', '--squirrel-updated', '--squirrel-uninstall', '--squirrel-obsolete'].includes(event);
}

// Squirrel starts the app during install, update and uninstall, before ordinary launches.
function handleInstaller(args, quit) {
  if (process.platform !== 'win32' || process.windowsStore) return false;
  const event = args[1];
  if (!isInstallerEvent(event)) return false;
  if (event === '--squirrel-obsolete') { quit(); return true; }
  const updater = path.resolve(path.dirname(process.execPath), '..', 'Update.exe');
  const command = event === '--squirrel-uninstall' ? '--removeShortcut' : '--createShortcut';
  const child = spawn(updater, [command, path.basename(process.execPath)], { windowsHide: true, stdio: 'ignore' });
  child.once('error', quit);
  child.once('close', quit);
  return true;
}
module.exports = { handleInstaller, isInstallerEvent };
