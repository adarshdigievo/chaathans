const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash } = require('node:crypto');

const lockfiles = [
  ['npm', 'package-lock.json'], ['npm', 'npm-shrinkwrap.json'], ['pnpm', 'pnpm-lock.yaml'],
  ['yarn', 'yarn.lock'], ['bun', 'bun.lock'], ['bun', 'bun.lockb'],
];
const limit = 1024 * 1024;
const changed = 'The project script changed. Review it again before starting.';

async function managerFor(directory, declared) {
  if (declared !== undefined) {
    if (typeof declared !== 'string') return null;
    return /^(npm|pnpm|yarn|bun)@[0-9][A-Za-z0-9.+-]*$/.exec(declared)?.[1] || null;
  }
  const found = new Set();
  for (const [manager, name] of lockfiles) {
    if ((await fs.lstat(path.join(directory, name)).catch(() => null))?.isFile()) found.add(manager);
  }
  if (found.size > 1) return null; // The project needs to declare which manager to use.
  return found.values().next().value || 'npm';
}

async function projectDevScript(projectId, directory) {
  const file = path.join(directory, 'package.json');
  let handle;
  try {
    // A symlink, pipe, or oversized manifest should never stall or redirect discovery.
    if (!(await fs.lstat(file)).isFile()) return null;
    handle = await fs.open(file, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0) | (fs.constants.O_NONBLOCK || 0));
    const stat = await handle.stat();
    if (!stat.isFile() || !stat.size || stat.size > limit) return null;
    const buffer = Buffer.alloc(stat.size + 1);
    const {bytesRead} = await handle.read(buffer, 0, buffer.length, 0);
    if (bytesRead !== stat.size) return null;
    const bytes = buffer.subarray(0, bytesRead);
    const manifest = JSON.parse(bytes.toString('utf8').replace(/^\uFEFF/, ''));
    const scripts = manifest?.scripts;
    if (!scripts || typeof scripts !== 'object' || Array.isArray(scripts)) return null;
    const task = ['dev','start'].find(name => typeof scripts[name] === 'string' && scripts[name].trim());
    if (!task) return null;
    const manager = await managerFor(directory, manifest.packageManager);
    if (!manager) return null;
    const hooks = ['pre' + task, task, 'post' + task].filter(name => Object.hasOwn(scripts, name));
    // Do not truncate or disguise any part of the command the user reviews.
    if (hooks.some(name => typeof scripts[name] !== 'string' || scripts[name].length > 8192 ||
          /[\u0000-\u0008\u000b-\u001f\u007f\u202a-\u202e\u2066-\u2069]/u.test(scripts[name]))) return null;
    const detail = hooks.map(name => name + ': ' + scripts[name]).join('\n');
    const command = manager + ' run ' + task;
    const revision = createHash('sha256').update(JSON.stringify([projectId, directory, command])).update(bytes).digest('hex');
    return {command, detail, revision};
  } catch (error) {
    if (error instanceof SyntaxError || ['ENOENT','EACCES','ENOTDIR','ELOOP','EPERM'].includes(error.code)) return null;
    throw error;
  } finally { await handle?.close(); }
}

async function startProjectDevShell(shells, projectId, directory, revision, cols, rows, checkWindow, checkout) {
  if (typeof revision !== 'string' || !/^[a-f0-9]{64}$/.test(revision)) throw new Error(changed);
  async function reviewed() {
    const script = await projectDevScript(projectId, directory);
    checkWindow();
    if (!script || script.revision !== revision) throw new Error(changed);
    return script.command;
  }
  await reviewed();
  // open rejects when a live project shell already exists. Only close the ID we actually opened.
  const session = await shells.open(directory, cols, rows);
  try {
    // The branch can change while the PTY starts even if package.json
    // stays identical. Recheck the script and window after the host replies.
    if (checkout && await checkout() !== directory) throw new Error('The chat checkout changed. Reopen the chat.');
    const command = await reviewed();
    await shells.write(session.id, {type:'input', data:command + '\r'});
    return session;
  } catch (error) {
    await shells.close(session.id);
    throw error;
  }
}

module.exports = {projectDevScript, startProjectDevShell};
