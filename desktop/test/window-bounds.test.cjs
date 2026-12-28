const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const test = require('node:test');
const { watchWindowBounds, readDragButton } = require('../app/window-bounds.cjs');

const laptop = { x: 0, y: 33, width: 1512, height: 949 };
const external = { x: -1920, y: 24, width: 1920, height: 1056 };

function fixture(t, bounds, workArea = laptop) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const window = Object.assign(new EventEmitter(), {
    normal: true, bounds, changes: [],
    isDestroyed: () => false,
    isNormal() { return this.normal; },
    getBounds() { return this.bounds; },
    minimum: [400, 420],
    getMinimumSize() { return this.minimum; },
    setMinimumSize(w, h) { this.minimum = [w, h]; },
    setBounds(next) {
      const [w, h] = this.minimum;
      this.bounds = { ...next, width: Math.max(next.width, w), height: Math.max(next.height, h) };
      this.changes.push(this.bounds);
    },
  });
  const screen = Object.assign(new EventEmitter(), {
    displays: [{ id: 1, workArea, bounds: workArea }],
    getDisplayMatching(rect) { assert.deepEqual(rect, window.bounds); return this.displays[0]; },
    getAllDisplays() { return this.displays; },
  });
  window.readButton = done => done(false);
  watchWindowBounds(window, screen, done => window.readButton(done));
  return { window, screen, settle: () => t.mock.timers.runAll() };
}

test('disconnecting a larger display fits the relocated workspace to the Mac screen', t => {
  const { window, screen, settle } = fixture(t, external, external);
  assert.deepEqual(window.changes, []);
  screen.emit('display-removed', {}, screen.displays[0]);
  // macOS moves the window and trims its height, but leaves the old width.
  screen.displays = [{ id: 2, workArea: laptop, bounds: laptop }];
  window.bounds = { ...laptop, width: external.width };
  settle();
  assert.deepEqual(window.changes, [laptop]);
});

test('a smaller work area shifts the window just enough to fit on a display left of the primary', t => {
  const bounds = { x: -840, y: 90, width: 800, height: 620 };
  const { window, screen, settle } = fixture(t, bounds, external);
  screen.displays[0].workArea = { ...external, width: 1800 };
  screen.emit('display-metrics-changed', {}, screen.displays[0], ['workArea']);
  settle();
  assert.deepEqual(window.changes, [{ ...bounds, x: -920 }]);
});

test('opening the workspace on a small display respects the menu bar and available height', t => {
  const { window } = fixture(t, { x: 25, y: 0, width: 1280, height: 1050 });
  assert.deepEqual(window.changes, [{ ...laptop, x: 25, width: 1280 }]);
});

test('a window spanning connected displays stays in place', t => {
  const { window, screen, settle } = fixture(t, laptop);
  screen.displays.push({ id: 2, workArea: external, bounds: external });
  window.bounds = { x: -200, y: 50, width: 1080, height: 750 };
  screen.emit('display-metrics-changed', {}, screen.displays[0], ['scaleFactor']);
  settle();
  assert.deepEqual(window.changes, []);
});

test('a window shown after a display change uses the latest usable work area', t => {
  const { window, screen, settle } = fixture(t, external, external);
  screen.displays[0].workArea = { x: 0, y: 0, width: 0, height: 0 };
  screen.emit('display-metrics-changed');
  settle();
  assert.deepEqual(window.changes, []);
  screen.displays = [{ id: 2, workArea: laptop, bounds: laptop }];
  window.emit('show');
  settle();
  assert.deepEqual(window.changes, [laptop]);
});

test('fitting waits until the window returns to normal', t => {
  const { window, screen, settle } = fixture(t, laptop);
  for (const event of ['restore', 'unmaximize', 'leave-full-screen']) {
    window.normal = false;
    window.bounds = external;
    screen.emit('display-removed');
    settle();
    assert.deepEqual(window.bounds, external);
    window.normal = true;
    window.emit(event);
    settle();
    assert.deepEqual(window.bounds, laptop);
  }
});

test('closing the workspace cancels pending updates and removes display listeners', t => {
  const { window, screen, settle } = fixture(t, laptop);
  window.bounds = external;
  screen.emit('display-metrics-changed');
  window.emit('closed');
  settle();
  assert.deepEqual(window.bounds, external);
  assert.equal(screen.listenerCount('display-removed'), 0);
  assert.equal(screen.listenerCount('display-metrics-changed'), 0);
  for (const event of ['will-move', 'moved', 'will-resize', 'resized', 'show', 'restore', 'unmaximize', 'leave-full-screen']) {
    assert.equal(window.listenerCount(event), 0);
  }
});

test('the normal minimum follows the available work area and is restored', t => {
  const small = { x: 10, y: 40, width: 380, height: 390 };
  const { window, screen, settle } = fixture(t, laptop, small);
  assert.deepEqual(window.bounds, small);
  assert.deepEqual(window.minimum, [380, 390]);
  screen.emit('display-metrics-changed');
  settle();
  assert.equal(window.changes.length, 1);
  screen.displays[0].workArea = laptop;
  screen.emit('display-metrics-changed');
  settle();
  assert.deepEqual(window.minimum, [400, 420]);
  assert.deepEqual(window.bounds, { ...small, width: 400, height: 420 });
});

test('restoring waits for the final relocation frame after a display change while minimized', t => {
  const { window, screen, settle } = fixture(t, external, external);
  window.normal = false;
  screen.displays = [{ id: 2, workArea: laptop, bounds: laptop }];
  screen.emit('display-removed');
  settle();
  window.normal = true;
  window.emit('restore');
  t.mock.timers.tick(190);
  window.bounds = { ...laptop, x: 90 };
  window.emit('moved');
  t.mock.timers.tick(30);
  assert.deepEqual(window.changes, []);
  window.bounds = { ...laptop, width: external.width, height: 650 };
  window.emit('moved');
  t.mock.timers.tick(199);
  assert.deepEqual(window.changes, []);
  t.mock.timers.tick(1);
  assert.deepEqual(window.changes, [{ ...laptop, height: 650 }]);
});

test('a manual drag stays put until the next show fits the workspace again', t => {
  const { window, settle } = fixture(t, laptop);
  window.emit('will-move');
  window.bounds = { ...laptop, x: 90 };
  window.emit('moved');
  settle();
  assert.deepEqual(window.changes, []);
  window.emit('show');
  settle();
  assert.deepEqual(window.changes, [laptop]);
});

test('restoring a window recovers a fit after an interrupted gesture', t => {
  const { window, screen, settle } = fixture(t, laptop);
  window.emit('will-resize');
  window.bounds = external;
  screen.emit('display-removed');
  window.emit('restore');
  settle();
  assert.deepEqual(window.changes, [laptop]);
});

test('moving off a tiny display restores the minimum without another screen event', t => {
  const small = { x: -380, y: 40, width: 380, height: 390 };
  const { window, screen, settle } = fixture(t, small, small);
  screen.displays.unshift({ id: 2, workArea: laptop, bounds: laptop });
  window.emit('will-move');
  window.bounds = { ...small, x: 40 };
  window.emit('moved');
  settle();
  assert.deepEqual(window.minimum, [400, 420]);
  assert.deepEqual(window.bounds, { x: 40, y: 40, width: 400, height: 420 });
});

for (const [before, after] of [['will-move', 'moved'], ['will-resize', 'resized']]) {
  test(before + ' cancels a pending fit without disabling later display changes', t => {
    const { window, screen, settle } = fixture(t, laptop);
    window.emit('show');
    window.emit(before);
    window.bounds = { ...laptop, x: 80 };
    settle();
    assert.deepEqual(window.changes, []);
    window.emit(after);
    settle();
    assert.deepEqual(window.changes, []);
    screen.emit('display-removed');
    settle();
    assert.deepEqual(window.changes, [laptop]);
  });

  test('a display change during ' + before + ' waits for the updated frame', t => {
    const { window, screen, settle } = fixture(t, external, external);
    window.emit(before);
    screen.displays = [{ id: 2, workArea: laptop, bounds: laptop }];
    window.bounds = { ...laptop, width: external.width };
    screen.emit('display-removed');
    screen.emit('display-metrics-changed');
    // Resizing from the left can also change the origin.
    if (before === 'will-resize') window.emit('moved');
    settle();
    assert.deepEqual(window.changes, []);
    window.bounds = { ...laptop, width: external.width, height: 640 };
    window.emit(after);
    settle();
    assert.deepEqual(window.changes, [{ ...laptop, height: 640 }]);
  });

  test(after + ' resumes an interrupted display fit but leaves subsequent drags alone', t => {
    const { window, screen, settle } = fixture(t, external, external);
    screen.displays = [{ id: 2, workArea: laptop, bounds: laptop }];
    screen.emit('display-removed');
    window.emit(before);
    window.bounds = { ...laptop, width: external.width };
    settle();
    assert.deepEqual(window.changes, []);
    window.emit(after);
    settle();
    assert.deepEqual(window.changes, [laptop]);
    window.emit(before);
    window.bounds = { ...laptop, x: 120 };
    window.emit(after);
    settle();
    assert.equal(window.bounds.x, 120);
  });
}

test('a drag paused across a display change waits for release and uses the final frame', t => {
  const { window, screen } = fixture(t, laptop);
  let held = true;
  window.readButton = done => done(held);
  window.emit('will-move');
  window.bounds = { ...laptop, x: 80 };
  screen.emit('display-removed');
  window.emit('moved');
  t.mock.timers.tick(250);
  assert.deepEqual(window.changes, []);
  window.bounds = { ...laptop, x: 40, height: 600 };
  window.emit('moved');
  t.mock.timers.tick(250);
  assert.deepEqual(window.changes, []);
  held = false;
  t.mock.timers.tick(1000);
  assert.deepEqual(window.changes, [{ ...laptop, height: 600 }]);
});

test('a transient button read failure retries without assuming release', t => {
  const { window, screen } = fixture(t, laptop);
  let count = 0;
  window.readButton = done => done(++count === 1 ? undefined : false);
  window.emit('will-move');
  window.bounds = { ...laptop, x: 90 };
  screen.emit('display-removed');
  window.emit('moved');
  t.mock.timers.tick(250);
  assert.deepEqual(window.changes, []);
  t.mock.timers.tick(1000);
  assert.deepEqual(window.changes, [laptop]);
});

test('a late button result cannot move a closed window', t => {
  const { window, screen, settle } = fixture(t, laptop);
  let reply;
  window.readButton = done => { reply = done; };
  window.emit('will-move');
  window.bounds = external;
  screen.emit('display-removed');
  window.emit('moved');
  settle();
  window.emit('closed');
  reply(false);
  assert.deepEqual(window.changes, []);
});

test('moving off a small display restores only the minimum and preserves the chosen position', t => {
  const small = { x: -380, y: 40, width: 380, height: 390 };
  const { window, screen, settle } = fixture(t, small, small);
  screen.displays.unshift({ id: 2, workArea: laptop, bounds: laptop });
  window.emit('will-move');
  window.bounds = { ...small, x: 1400 };
  window.emit('moved');
  settle();
  assert.deepEqual(window.minimum, [400, 420]);
  assert.deepEqual(window.bounds, { x: 1400, y: 40, width: 400, height: 420 });
});

test('a spanning window regains the normal minimum and retries a display fit off the seam', t => {
  const small = { x: -380, y: 40, width: 380, height: 390 };
  const { window, screen, settle } = fixture(t, small, small);
  screen.displays.unshift({ id: 2, workArea: laptop, bounds: laptop });
  window.bounds = { ...laptop, x: -30, width: 1760 };
  screen.emit('display-metrics-changed');
  settle();
  assert.deepEqual(window.changes, []);
  assert.deepEqual(window.minimum, [400, 420]);
  window.bounds = { ...window.bounds, x: 10 };
  window.emit('moved');
  settle();
  assert.deepEqual(window.changes, [laptop]);
});

test('AppKit reports the current drag button state', { skip: process.platform !== 'darwin' }, async () => {
  assert.equal(typeof await new Promise(readDragButton), 'boolean');
});

test('a reduced minimum does not snap ordinary drags on the same display', t => {
  const small = { x: 0, y: 24, width: 380, height: 390 };
  const { window, settle } = fixture(t, small, small);
  window.emit('will-move');
  window.bounds = { ...small, x: 30 };
  window.emit('moved');
  settle();
  assert.equal(window.bounds.x, 30);
});
