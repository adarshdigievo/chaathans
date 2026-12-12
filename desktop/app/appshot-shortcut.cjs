const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

function accelerator(value, platform) {
  if (value === null) return null;
  const invalid = () => new Error('Choose a letter or number with Control, Command, Super or Alt, or use a function key.');
  if (typeof value !== 'string' || value.length > 64) throw invalid();
  const parts = value.split('+');
  const key = parts.pop().toUpperCase();
  const functionKey = /^F([1-9]|1[0-9]|2[0-4])$/.test(key);
  if (!functionKey && !/^[A-Z0-9]$/.test(key)) throw invalid();
  const modifiers = parts.map(part => part === 'CommandOrControl' ? (platform === 'darwin' ? 'Command' : 'Control') : part);
  const order = ['Control', platform === 'darwin' ? 'Command' : 'Super', 'Alt', 'Shift'];
  if (modifiers.some(part => !order.includes(part)) || new Set(modifiers).size !== modifiers.length ||
      (!functionKey && !modifiers.some(part => part !== 'Shift'))) throw invalid();
  return [...order.filter(part => modifiers.includes(part)), key].join('+');
}

function appshotShortcut({directory, globalShortcut, invoke, platform = process.platform}) {
  const file = path.join(directory, 'appshot-shortcut.json');
  let saved = null;
  let active = null;
  let error = null;
  function register(key) {
    if (!globalShortcut.register(key, invoke)) throw new Error('The system could not register this shortcut. Try a different combination.');
  }
  function state() {
    return {shortcut:saved, shortcutActive:active !== null, shortcutError:error};
  }
  try {
    saved = accelerator(JSON.parse(fs.readFileSync(file, 'utf8')).shortcut, platform);
    if (saved) { register(saved); active = saved; }
  } catch (cause) {
    if (cause.code !== 'ENOENT') error = saved ? 'The saved shortcut could not be registered. Retry or choose another.' : 'Could not load the saved shortcut. Choose it again.';
  }
  function set(value) {
    const next = accelerator(value, platform);
    if (next === saved && next === active && !error) return state();
    // Keep the working binding until its replacement is registered and saved.
    if (next) register(next);
    const temp = file + '.' + randomUUID() + '.tmp';
    try {
      fs.mkdirSync(directory, {recursive:true, mode:0o700});
      fs.writeFileSync(temp, JSON.stringify({shortcut:next}), {flag:'wx', mode:0o600});
      fs.renameSync(temp, file);
    } catch {
      if (next) globalShortcut.unregister(next);
      throw new Error('Could not save the Appshot shortcut. Check the desktop settings folder.');
    } finally {
      try { fs.unlinkSync(temp); } catch { /* Already renamed or never created. */ }
    }
    if (active) globalShortcut.unregister(active);
    saved = active = next;
    error = null;
    return state();
  }
  function close() {
    if (active) globalShortcut.unregister(active);
    active = null;
  }
  return {state, set, close};
}

module.exports = {appshotShortcut};
