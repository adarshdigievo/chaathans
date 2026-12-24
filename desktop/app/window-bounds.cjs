function overlaps(a, b) {
  return a.x < b.x + b.width && a.x + a.width > b.x &&
    a.y < b.y + b.height && a.y + a.height > b.y;
}

function watchWindowBounds(window, screen) {
  const [minimumWidth, minimumHeight] = window.getMinimumSize();
  let displayPending = false;
  let reducedDisplay;
  function fit() {
    displayPending = false;
    if (window.isDestroyed() || !window.isNormal()) return;
    const bounds = window.getBounds();
    const { id, workArea: area } = screen.getDisplayMatching(bounds);
    if (area.width <= 0 || area.height <= 0) return;

    // Don't pull a window spanning two connected displays onto just one.
    if (screen.getAllDisplays().some(other => other.id !== id && overlaps(bounds, other.bounds))) return;

    // Electron clamps setBounds to the current minimum. Relax it only for
    // small work areas, restoring the configured minimum when space returns.
    const minWidth = Math.min(minimumWidth, area.width);
    const minHeight = Math.min(minimumHeight, area.height);
    reducedDisplay = minWidth < minimumWidth || minHeight < minimumHeight ? id : undefined;
    const [currentWidth, currentHeight] = window.getMinimumSize();
    if (currentWidth !== minWidth || currentHeight !== minHeight) window.setMinimumSize(minWidth, minHeight);
    const width = Math.max(minWidth, Math.min(bounds.width, area.width));
    const height = Math.max(minHeight, Math.min(bounds.height, area.height));
    const x = Math.max(area.x, Math.min(bounds.x, area.x + area.width - width));
    const y = Math.max(area.y, Math.min(bounds.y, area.y + area.height - height));
    if (x === bounds.x && y === bounds.y && width === bounds.width && height === bounds.height) return;

    window.setBounds({ x, y, width, height });
  }

  // macOS may relocate the window after the display notification and leave
  // it as wide as the disconnected monitor. Read the final frame once.
  let timer;
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(fit, 200);
  }
  function displayChanged() {
    displayPending = true;
    schedule();
  }
  function resume() {
    // Ordinary drags stay where the user left them. Only revisit a display
    // change interrupted by the gesture, or a temporarily reduced minimum.
    if (displayPending || (reducedDisplay !== undefined &&
        screen.getDisplayMatching(window.getBounds()).id !== reducedDisplay)) schedule();
  }
  const cancel = () => clearTimeout(timer);
  window.on('will-move', cancel);
  window.on('will-resize', cancel);
  window.on('moved', resume);
  window.on('resized', resume);
  screen.on('display-removed', displayChanged);
  screen.on('display-metrics-changed', displayChanged);
  for (const event of ['show', 'restore', 'unmaximize', 'leave-full-screen']) window.on(event, schedule);
  window.once('closed', () => {
    cancel();
    window.off('will-move', cancel);
    window.off('will-resize', cancel);
    window.off('moved', resume);
    window.off('resized', resume);
    screen.off('display-removed', displayChanged);
    screen.off('display-metrics-changed', displayChanged);
  });
  fit();
}

module.exports = { watchWindowBounds };
