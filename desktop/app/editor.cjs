const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { execFile, spawn } = require('node:child_process');
const { promisify } = require('node:util');

const { macEditors, linuxEditors, windowsEditors, xdgRoots } = require('./editor-discovery.cjs');
const execute = promisify(execFile);
const editors = {
  code: { name: 'Visual Studio Code', mac: ['com.microsoft.VSCode'], windows: 'Microsoft VS Code/Code.exe', commands: ['code'] },
  cursor: { name: 'Cursor', mac: ['com.todesktop.230313mzl4w4u92'], windows: 'cursor/Cursor.exe', commands: ['cursor'] },
  zed: { name: 'Zed', mac: ['dev.zed.Zed'], windows: 'Zed/zed.exe', commands: ['zed'] },
  pycharm: { name: 'PyCharm', mac: ['com.jetbrains.pycharm', 'com.jetbrains.pycharm.ce'], windows: 'PyCharm/bin/pycharm64.exe',
    commands: ['pycharm', 'charm', 'pycharm-community', 'pycharm-professional'] },
};

async function executable(file) {
  try {
    if (!(await fs.stat(file)).isFile()) return false;
    await fs.access(file, fs.constants.X_OK);
    return true;
  } catch { return false; }
}

async function editorExecutable(choice) {
  const editor = editors[choice];
  const win = process.platform === 'win32';
  const candidates = [];
  if (win) {
    const programs = path.join(process.env.LOCALAPPDATA || os.homedir(), 'Programs');
    const system = process.env.ProgramFiles || 'C:\\Program Files';
    candidates.push(path.join(programs, editor.windows), path.join(system, editor.windows));
    if (choice === 'pycharm') {
      const directory = path.join(system, 'JetBrains');
      const entries = await fs.readdir(directory, { withFileTypes: true }).catch(() => []);
      for (const entry of entries.filter(e => e.isDirectory() && /^PyCharm\b/i.test(e.name)).reverse()) {
        candidates.push(path.join(directory, entry.name, 'bin', 'pycharm64.exe'));
      }
    }
  }
  const commands = win ? [path.basename(editor.windows)] : editor.commands;
  for (const directory of (process.env.PATH || '').split(path.delimiter).filter(p => path.isAbsolute(p))) {
    for (const name of commands) candidates.push(path.join(directory, name));
  }
  for (const candidate of candidates) if (await executable(candidate)) return candidate;
}

async function linuxLauncher() {
  for (const command of ['gio', 'gtk-launch']) {
    for (const directory of (process.env.PATH || '').split(path.delimiter).filter(p => path.isAbsolute(p))) {
      const file = path.join(directory, command);
      if (await executable(file)) return file;
    }
  }
}

function knownEditor(app) {
  const desktop = app.desktopId?.toLowerCase().replace(/\.desktop$/, '') || '';
  const exe = app.command && path.win32.basename(app.command).toLowerCase();
  return Object.entries(editors).find(([id, editor]) =>
    editor.mac.includes(app.bundle) || editor.mac.some(bundle => bundle.toLowerCase() === desktop) ||
    editor.commands.includes(desktop) || exe === path.win32.basename(editor.windows).toLowerCase() ||
    (id === 'pycharm' && /^jetbrains-pycharm(?:-(?:ce|professional|community))?$/.test(desktop)))?.[0];
}

async function inventory() {
  let native = [], macFailed = false;
  try {
    if (process.platform === 'darwin') native = await macEditors(execute, Object.values(editors).flatMap(app => app.mac));
    else if (process.platform === 'win32') native = await windowsEditors(execute, executable);
    else if (process.platform === 'linux') native = await linuxEditors(xdgRoots(), await linuxLauncher());
  } catch { macFailed = process.platform === 'darwin'; }
  const catalog = new Map();
  for (const app of native) {
    const id = knownEditor(app) || app.id;
    if (!catalog.has(id)) catalog.set(id, { ...app, id, name: editors[id]?.name || app.name, available: true });
  }
  for (const [id, editor] of Object.entries(editors)) {
    if (catalog.has(id)) continue;
    const command = await editorExecutable(id);
    catalog.set(id, { id, name: editor.name, available: command ? true : macFailed ? null : false, command });
  }
  return catalog;
}

let cached;
function catalog() {
  if (!cached || Date.now() >= cached.expires) cached = { expires: Date.now() + 30000, value: inventory() };
  return cached.value;
}

async function listEditors(loadIcon) {
  const entries = [...(await catalog()).values()];
  const items = await Promise.all(entries.map(async entry => {
    const {id, name, available} = entry;
    const iconFile = entry.appPath || (process.platform === 'win32' && entry.command);
    if (!Object.hasOwn(editors, id) && loadIcon && iconFile) {
      entry.icon ??= loadIcon(iconFile).then(image => image.toDataURL()).catch(() => undefined);
    }
    const icon = await entry.icon;
    return { id, name: id === 'code' ? 'VS Code' : name, available, ...(icon && {icon}) };
  }));
  return items.sort((a, b) => Number(b.available === true) - Number(a.available === true) || a.name.localeCompare(b.name));
}

async function openInEditor(folder, choice = 'code') {
  if (typeof choice !== 'string' || (!Object.hasOwn(editors, choice) && !/^ide-[a-z0-9-]{1,48}-[0-9a-f]{16}$/.test(choice))) {
    throw new Error('Choose a supported editor.');
  }
  if (!path.isAbsolute(folder) || !(await fs.stat(folder).catch(() => null))?.isDirectory()) {
    throw new Error('The project folder is unavailable.');
  }
  const editor = (await catalog()).get(choice);
  if (!editor) throw new Error('This editor is no longer installed. Choose another IDE.');
  if (process.platform === 'darwin') {
    const bundles = editor.bundle ? [editor.bundle] : editors[choice]?.mac || [];
    for (const id of bundles) {
      try { await execute('/usr/bin/open', ['-b', id, folder]); return; }
      catch { /* Try another installed edition or the command-line launcher. */ }
    }
  }
  const command = editor.command || (Object.hasOwn(editors, choice) && await editorExecutable(choice));
  if (command) {
    try {
      // GIO/gtk-launch report launch failures before exiting. IDE processes may stay resident.
      if (editor.desktopId) { await execute(command, [...editor.args, folder], { timeout: 10000 }); return; }
      const child = spawn(command, [...(editor.args || []), folder], { stdio: 'ignore', detached: true, windowsHide: true });
      await new Promise((resolve, reject) => {
        child.once('error', reject);
        child.once('spawn', resolve);
      });
      child.unref();
      return;
    } catch { /* Report the same error if the application moved after discovery. */ }
  }
  throw new Error(`Could not open ${editor.name}. Install its desktop app or choose another IDE.`);
}

module.exports = { openInEditor, listEditors };
