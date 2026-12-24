const { execFile } = require('node:child_process');

// On macOS "moved" aliases "move", including frames before mouse-up.
// Query AppKit only when a pending adjustment overlaps a manual drag.
function readDragButton(done) {
  const query = "ObjC.import('AppKit'); String($.NSEvent.pressedMouseButtons & 1)";
  execFile('/usr/bin/osascript', ['-l', 'JavaScript', '-e', query], { timeout: 2000 }, (error, output) => {
    const value = output.trim();
    done(error || !/^[01]$/.test(value) ? undefined : value === '1');
  });
}

function overlaps(a, b) {
  return a.x < b.x + b.width && a.x + a.width > b.x &&
    a.y < b.y + b.height && a.y + a.height > b.y;
}

function watchWindowBounds(window, screen, readButton = readDragButton) {
  const [minimumWidth, minimumHeight] = window.getMinimumSize();
  let displayPending = false;
  let restorePending = false;
  let reducedDisplay;
  let timer;
  let moving = false;
  let resizing = false;
  let manualDrag = false;

  function fit() {
    timer = undefined;
    if (window.isDestroyed() || !window.isNormal()) return;
    const bounds = window.getBounds();
    const { id, workArea: area } = screen.getDisplayMatching(bounds);
    if (area.width <= 0 || area.height <= 0) return;

    // Keep a skipped display adjustment pending until the window leaves the seam.
    const spanning = screen.getAllDisplays().some(other => other.id !== id && overlaps(bounds, other.bounds));
    const clamp = !spanning && (displayPending || restorePending);
    if (clamp) displayPending = restorePending = false;

    // A drag off a small display restores the minimum without undoing the drag.
    const minWidth = Math.min(minimumWidth, area.width);
    const minHeight = Math.min(minimumHeight, area.height);
    reducedDisplay = minWidth < minimumWidth || minHeight < minimumHeight ? id : undefined;
    const [currentWidth, currentHeight] = window.getMinimumSize();
    if (currentWidth !== minWidth || currentHeight !== minHeight) window.setMinimumSize(minWidth, minHeight);
    const width = Math.max(minWidth, clamp ? Math.min(bounds.width, area.width) : bounds.width);
    const height = Math.max(minHeight, clamp ? Math.min(bounds.height, area.height) : bounds.height);
    const x = clamp ? Math.max(area.x, Math.min(bounds.x, area.x + area.width - width)) : bounds.x;
    const y = clamp ? Math.max(area.y, Math.min(bounds.y, area.y + area.height - height)) : bounds.y;
    if (x === bounds.x && y === bounds.y && width === bounds.width && height === bounds.height) return;
    window.setBounds({ x, y, width, height });
  }

  function cancel() {
    clearTimeout(timer);
    timer = undefined;
  }
  function schedule(delay = 200, retry = true) {
    cancel();
    if (moving || resizing) return;
    const pending = setTimeout(() => {
      if (!manualDrag) return fit();
      readButton(held => {
        // Discard stale results after another frame, gesture or close.
        if (timer !== pending) return;
        // Retry a transient failure once. Keep the fit pending on persistent errors.
        if (held === undefined) return retry ? schedule(500, false) : cancel();
        if (held) return schedule(500);
        manualDrag = false;
        fit();
      });
    }, delay);
    timer = pending;
  }
  function displayChanged() {
    displayPending = true;
    schedule();
  }
  function resume() {
    if (displayPending || restorePending || (reducedDisplay !== undefined &&
        screen.getDisplayMatching(window.getBounds()).id !== reducedDisplay)) schedule();
  }
  function willMove() {
    moving = manualDrag = true;
    restorePending = false;
    cancel();
  }
  function willResize() {
    resizing = true;
    restorePending = false;
    cancel();
  }
  function moved() { moving = false; resume(); }
  function resized() { resizing = false; resume(); }
  function restored() {
    // Hiding or minimising the window can interrupt the native gesture.
    moving = resizing = manualDrag = false;
    restorePending = true;
    schedule();
  }
  const events = {
    'will-move': willMove, 'will-resize': willResize, moved, resized,
    show: restored, restore: restored, unmaximize: restored, 'leave-full-screen': restored,
  };
  for (const [event, handler] of Object.entries(events)) window.on(event, handler);
  screen.on('display-removed', displayChanged);
  screen.on('display-metrics-changed', displayChanged);
  window.once('closed', () => {
    cancel();
    for (const [event, handler] of Object.entries(events)) window.off(event, handler);
    screen.off('display-removed', displayChanged);
    screen.off('display-metrics-changed', displayChanged);
  });
  restorePending = true;
  fit();
}

module.exports = { watchWindowBounds, readDragButton };
