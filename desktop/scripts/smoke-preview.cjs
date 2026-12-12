const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { _electron } = require(require.resolve('playwright', { paths: [path.resolve(__dirname, '../../ui')] }));

async function waitFor(check) {
  const deadline = Date.now() + 12000;
  do {
    const value = await check();
    if (value) return value;
    await new Promise(done => setTimeout(done, 90));
  } while (Date.now() < deadline);
  throw new Error('Timed out waiting for native preview');
}

async function main() {
  const work = await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans native preview '));
  const folder = path.join(work, 'Demo site');
  await fs.mkdir(folder);
  await fs.writeFile(path.join(folder, 'example.txt'), 'Sample website');
  let receivedCookie = false;
  const server = http.createServer((request, response) => {
    if (request.headers.cookie) receivedCookie = true;
    response.writeHead(200, { 'content-type': 'text/html' });
    response.end('<!doctype html><title>Local preview fixture</title><button onclick="this.textContent=\'Clicked\'">Try preview</button>');
  });
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const url = 'http://127.0.0.1:' + server.address().port + '/';
  let app;
  try {
    const executablePath = process.argv[2];
    app = await _electron.launch({
      ...(executablePath ? { executablePath, args: [] } : { executablePath: require('electron'), args: [path.resolve(__dirname, '..')] }),
      chromiumSandbox: true, timeout: 45000, env: { ...process.env, CHAATHANS_AGENT_UPDATE_CHECKS: '0', CHAATHANS_DATA_DIR: path.join(work, 'state') },
    });
    const page = await app.firstWindow({ timeout: 45000 });
    await page.getByRole('button', { name: 'Add project', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('option', { name: /^Local folder/ }).click();
    await app.evaluate(({ dialog }, folder) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
    }, folder);
    await dialog.getByRole('button', { name: 'Browse' }).click();
    await dialog.getByRole('button', { name: 'Open project', exact: true }).click();
    await page.getByRole('heading', { name: 'Demo site', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Open a surface', exact: true }).click();
    await page.getByRole('menuitem', { name: 'Browser', exact: true }).click();
    const inspector = page.getByRole('complementary', { name: 'Inspector' });
    await inspector.getByLabel('Preview URL').fill(url);
    await inspector.getByRole('button', { name: 'Preview', exact: true }).click();
    const nativeState = () => app.evaluate(({ BrowserWindow }) => {
      const main = BrowserWindow.getAllWindows()[0];
      const child = main.contentView.children.find(view => view.webContents && view.webContents !== main.webContents);
      return child ? { id: child.webContents.id, visible: child.getVisible(), bounds: child.getBounds(), title: child.webContents.getTitle() } : null;
    });
    const ready = await waitFor(async () => { const s = await nativeState(); return s?.visible && s.title === 'Local preview fixture' && s; });
    assert.ok(ready.bounds.width > 100 && ready.bounds.height > 100);
    const checks = await app.evaluate(async ({ BrowserWindow, webContents }, id) => {
      const child = webContents.fromId(id);
      const host = BrowserWindow.getAllWindows()[0].webContents;
      const prefs = child.getLastWebPreferences();
      const globals = await child.executeJavaScript('({bridge:typeof window.chaathansDesktop, node:typeof window.require})');
      const button = await child.executeJavaScript('document.querySelector("button").getBoundingClientRect().toJSON()');
      const x = Math.round(button.x + button.width / 2), y = Math.round(button.y + button.height / 2);
      child.focus();
      child.sendInputEvent({ type: 'mouseDown', button: 'left', x, y, clickCount: 1 });
      child.sendInputEvent({ type: 'mouseUp', button: 'left', x, y, clickCount: 1 });
      return { globals, separateSession: host.session !== child.session, emptyCookies: (await child.session.cookies.get({})).length === 0,
        prefs: [prefs.sandbox, prefs.contextIsolation, prefs.nodeIntegration, prefs.webSecurity], persistent: child.session.isPersistent() };
    }, ready.id);
    assert.deepEqual(checks, { globals: { bridge: 'undefined', node: 'undefined' }, separateSession: true,
      emptyCookies: true, prefs: [true, true, false, true], persistent: false });
    await waitFor(() => app.evaluate(async ({ webContents }, id) =>
      await webContents.fromId(id).executeJavaScript('document.querySelector("button").textContent') === 'Clicked', ready.id));
    assert.equal(receivedCookie, false);
    await page.getByRole('button', { name: 'Add project', exact: true }).click();
    await page.getByRole('dialog', { name: 'Add project' }).waitFor();
    await waitFor(async () => (await nativeState())?.visible === false);
    await page.getByRole('dialog', { name: 'Add project' }).getByRole('button', { name: 'Close', exact: true }).click();
    await waitFor(async () => (await nativeState())?.visible === true);
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1120, 740));
    await waitFor(async () => { const s = await nativeState(); return s?.visible && s.bounds.x !== ready.bounds.x; });
    // Revisit the fixture at a new address after temporarily stopping its listener.
    const recovery = http.createServer((_request, response) => response.end('<title>Recovered preview</title>'));
    await new Promise(done => recovery.listen(0, '127.0.0.1', done));
    const port = recovery.address().port;
    await new Promise(done => recovery.close(done));
    try {
      await inspector.getByLabel('Preview URL').fill('http://127.0.0.1:' + port);
      await inspector.getByRole('button', { name: 'Preview', exact: true }).click();
      await inspector.getByRole('alert').filter({ hasText: 'Could not load this local site' }).waitFor();
      await new Promise(done => recovery.listen(port, '127.0.0.1', done));
      await inspector.getByRole('button', { name: 'Retry preview' }).click();
      await waitFor(async () => { const s = await nativeState(); return s?.visible && s.title === 'Recovered preview'; });
      const denied = await app.evaluate(async ({ BrowserWindow }) => {
        const host = BrowserWindow.getAllWindows()[0];
        const child = host.contentView.children.find(view => view.webContents && view.webContents !== host.webContents);
        const authority = new URL(host.webContents.getURL());
        authority.hostname = 'localhost';
        authority.pathname = '/api/health';
        try { await child.webContents.session.fetch(authority.href); return false; } catch { return true; }
      });
      assert.ok(denied, 'Preview cannot reach the service, including its localhost alias');
    } finally {
      recovery.closeAllConnections();
      if (recovery.listening) await new Promise(done => recovery.close(done));
    }
    await inspector.getByRole('button', { name: 'Close inspector' }).click();
    await waitFor(async () => await nativeState() === null);
    console.log('Passed native folder picker, interactive preview, ephemeral session isolation, modal overlay, resize, offline retry, service-port isolation and disposal.');
  } finally {
    try { if (app) await app.close(); } finally {
      server.closeAllConnections();
      await new Promise(done => server.close(done));
      await fs.rm(work, { recursive: true, force: true });
    }
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
