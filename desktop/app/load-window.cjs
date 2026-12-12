async function loadWindow(window, url, show) {
  if (!show) return window.loadURL(url);
  let revealed = false;
  function reveal() {
    if (revealed || window.isDestroyed()) return;
    revealed = true;
    window.show();
  }
  window.once('ready-to-show', reveal);
  try {
    await window.loadURL(url);
    // Some Wayland compositors wait for the window to be mapped before its first paint.
    reveal();
  } finally {
    window.removeListener('ready-to-show', reveal);
  }
}

module.exports = { loadWindow };
