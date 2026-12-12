const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const test = require('node:test');
const { loadWindow } = require('../app/load-window.cjs');

function windowFixture() {
  let finish, fail;
  const loaded = new Promise((resolve, reject) => { finish = resolve; fail = reject; });
  const window = Object.assign(new EventEmitter(), {
    reveals: 0,
    show() { this.reveals++; },
    isDestroyed: () => false,
    loadURL: () => loaded,
  });
  return { window, finish, fail };
}

test('a foreground window appears once whether the compositor paints before or after load', async () => {
  for (const paintsEarly of [true, false]) {
    const { window, finish } = windowFixture();
    const pending = loadWindow(window, 'about:blank', true);
    if (paintsEarly) window.emit('ready-to-show');
    assert.equal(window.reveals, Number(paintsEarly));
    finish();
    await pending;
    window.emit('ready-to-show');
    assert.equal(window.reveals, 1);
  }
});

test('background launches and failed loads stay hidden', async () => {
  const background = windowFixture();
  const pending = loadWindow(background.window, 'about:blank', false);
  background.window.emit('ready-to-show');
  background.finish();
  await pending;
  assert.equal(background.window.reveals, 0);

  const broken = windowFixture();
  const failed = loadWindow(broken.window, 'about:blank', true);
  broken.fail(new Error('Disconnected'));
  await assert.rejects(failed, /Disconnected/);
  broken.window.emit('ready-to-show');
  assert.equal(broken.window.reveals, 0);
});
