const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { appshotShortcut } = require('../app/appshot-shortcut.cjs');

function fixture(t, platform = 'darwin') {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-shortcut-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const registered = new Map();
  const unavailable = new Set();
  const globalShortcut = {
    register(key, cb) {
      if (unavailable.has(key) || registered.has(key)) return false;
      registered.set(key, cb); return true;
    },
    unregister(key) { registered.delete(key); },
  };
  let presses = 0;
  return {directory, registered, unavailable, presses:() => presses,
    launch:() => appshotShortcut({directory, globalShortcut, platform, invoke:() => { presses++; }})};
}

test('Appshot shortcut starts off, is restored after restart and can be removed', t => {
  const f = fixture(t);
  let shortcut = f.launch();
  assert.deepEqual(shortcut.state(), {shortcut:null, shortcutActive:false, shortcutError:null});
  assert.equal(f.registered.size, 0);
  shortcut.set('Shift+Command+7');
  assert.equal(shortcut.set('CommandOrControl+Shift+7').shortcutActive, true);
  f.registered.get('Command+Shift+7')();
  assert.equal(f.presses(), 1);
  shortcut.close();
  assert.equal(f.registered.size, 0);
  shortcut = f.launch();
  assert.equal(shortcut.state().shortcut, 'Command+Shift+7');
  f.registered.get('Command+Shift+7')();
  assert.equal(f.presses(), 2);
  assert.equal(shortcut.set(null).shortcutActive, false);
  assert.equal(f.launch().state().shortcut, null);
});

test('a collision or an invalid accelerator preserves the existing OS and saved binding', t => {
  const f = fixture(t, 'win32');
  const shortcut = f.launch();
  shortcut.set('CommandOrControl+F9');
  f.unavailable.add('Super+F10');
  assert.throws(() => shortcut.set('Super+F10'), /different combination/);
  for (const value of ['A', 'Shift+S', 'Control+Control+K', 'Command+S', 'Control+!', {}, 'Control+']) {
    assert.throws(() => shortcut.set(value));
  }
  assert.deepEqual([...f.registered.keys()], ['Control+F9']);
  shortcut.close();
  assert.equal(f.launch().state().shortcut, 'Control+F9');
});

test('a saved binding taken while closed remains visible and can be retried', t => {
  const f = fixture(t);
  const first = f.launch();
  first.set('F15'); first.close();
  f.unavailable.add('F15');
  const second = f.launch();
  assert.deepEqual(second.state(), {shortcut:'F15', shortcutActive:false, shortcutError:'The saved shortcut could not be registered. Retry or choose another.'});
  f.unavailable.clear();
  assert.equal(second.set('F15').shortcutActive, true);
  assert.equal(second.state().shortcutError, null);
});

test('a failed settings write rolls back the newly registered shortcut', t => {
  const f = fixture(t);
  const shortcut = f.launch();
  shortcut.set('Alt+B');
  const file = path.join(f.directory, 'appshot-shortcut.json');
  fs.unlinkSync(file);
  fs.mkdirSync(file);
  assert.throws(() => shortcut.set('Alt+X'), /Could not save/);
  assert.deepEqual([...f.registered.keys()], ['Alt+B']);
  assert.equal(shortcut.state().shortcut, 'Alt+B');
});
