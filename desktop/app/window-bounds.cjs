function overlaps(a, b) {
  return a.x < b.x + b.width && a.x + a.width > b.x &&
    a.y < b.y + b.height && a.y + a.height > b.y;
}

function watchWindowBounds(window, screen) {
  function fit() {
    if (window.isDestroyed() || !window.isNormal()) return;
    const bounds = window.getBounds();
    const { id, workArea: area } = screen.getDisplayMatching(bounds);
    if (area.width <= 0 || area.height <= 0) return;

    const width = Math.min(bounds.width, area.width);
    const height = Math.min(bounds.height, area.height);
    const x = Math.max(area.x, Math.min(bounds.x, area.x + area.width - width));
    const y = Math.max(area.y, Math.min(bounds.y, area.y + area.height - height));
    if (x === bounds.x && y === bounds.y && width === bounds.width && height === bounds.height) return;

    // Don't pull a window spanning two connected displays onto just one.
    if (screen.getAllDisplays().some(other => other.id !== id && overlaps(bounds, other.bounds))) return;
    window.setBounds({ x, y, width, height });
  }

  // macOS may relocate the window after the display notification and leave
  // it as wide as the disconnected monitor. Read the final frame once.
  let timer;
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(fit, 200);
  }
  screen.on('display-removed', schedule);
  screen.on('display-metrics-changed', schedule);
  for (const event of ['show', 'restore', 'unmaximize', 'leave-full-screen']) window.on(event, schedule);
  window.once('closed', () => {
    clearTimeout(timer);
    screen.off('display-removed', schedule);
    screen.off('display-metrics-changed', schedule);
  });
  fit();
}

module.exports = { watchWindowBounds };
