function fixture(root, next = '0.0.2') {
  // A native updater can start the replacement with a new environment. Pin both
  // copies to a disposable workspace before loading the real entry point.
  const fs = require('node:fs');
  const path = require('node:path');
  const { app } = require('electron');
  fs.appendFileSync(path.join(root, 'launches.txt'), app.getVersion() + '\n');
  process.env.CHAATHANS_DATA_DIR = path.join(root, 'data');
  process.env.CHAATHANS_TEST_OFFSCREEN = '1';
  process.env.CHAATHANS_AGENT_UPDATE_CHECKS = '0';
  const fetchLocal = globalThis.fetch;
  globalThis.fetch = (url, options) => {
    if (new URL(url).hostname === '127.0.0.1') return fetchLocal(url, options);
    const release = JSON.parse(fs.readFileSync(path.join(root, 'release.json')));
    if (url === 'https://api.github.com/repos/adarshdigievo/chaathans/releases/latest') return Response.json(release);
    const asset = release.assets.find(a => a.browser_download_url === url);
    if (!asset) throw Error('Unexpected network request in update smoke test');
    const stream = fs.createReadStream(path.join(root, asset.name));
    return new Response(require('node:stream').Readable.toWeb(stream));
  };
  if (app.getVersion() === next) app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', async () => {
      const health = await win.webContents.executeJavaScript("fetch('/api/health').then(r => r.status)");
      const record = path.join(root, 'reopened.json');
      fs.writeFileSync(record + '.tmp', JSON.stringify({
        version:app.getVersion(), health, pid:process.pid, execPath:process.platform === 'linux' ? process.env.APPIMAGE : process.execPath,
        profile:app.getPath('userData'),
      }));
      fs.renameSync(record + '.tmp', record);
      app.quit();
    });
  });
}

module.exports = { fixture };
