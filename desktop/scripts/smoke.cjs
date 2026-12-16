const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { web } = require('./bundle-service.cjs');
const { extractFile } = require('@electron/asar');
const { disableAutomaticUpdates } = require('./smoke-profile.cjs');
const { _electron } = require(require.resolve('playwright', { paths: [path.resolve(__dirname, '../../ui')] }));

async function main() {
  const dir = process.argv[2] || path.resolve(__dirname, '..', 'out', `Chaathans-${process.platform}-${process.arch}`);
  const executablePath = fs.statSync(dir).isFile() ? path.resolve(dir) : path.join(dir, ...(process.platform === 'darwin' ? ['Chaathans.app/Contents/MacOS/Chaathans'] :
    [process.platform === 'win32' ? 'Chaathans.exe' : 'Chaathans']));
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'Chaathans smoke '));
  disableAutomaticUpdates(data);
  const project = fs.mkdtempSync(path.join(os.tmpdir(), 'Chaathans project '));
  const spec = path.join(project, 'contract.json');
  fs.writeFileSync(spec, JSON.stringify({ type: 'object' }));
  fs.writeFileSync(path.join(project, 'example.json'), '{}');
  const app = await _electron.launch({ executablePath, args: ['--mute-audio'], timeout: 45000, chromiumSandbox: true,
    env: { ...process.env, CHAATHANS_AGENT_UPDATE_CHECKS: '0', CHAATHANS_DATA_DIR: data } });
  const before = Date.now();
  let origin;
  try {
    const page = await app.firstWindow({ timeout: 45000 });
    await page.getByRole('button').first().waitFor({ timeout: 30000 });
    const view = await page.evaluate(async () => ({
      title: document.title, rendered: document.body.innerText.slice(0, 320),
      native: window.chaathansDesktop.platform, node: typeof window.require,
      api: (await fetch('/api/state')).status, update: await window.chaathansDesktop.getUpdateState(),
    }));
    assert.equal(view.native, process.platform); assert.equal(view.node, 'undefined');
    assert.equal(view.api, 200); assert.ok(view.rendered.length > 20);
    if (process.platform === 'win32') {
      const menu = await app.evaluate(({ BrowserWindow }) => {
        const win = BrowserWindow.getAllWindows()[0];
        return { hidden: !win.isMenuBarVisible(), autoHide: win.isMenuBarAutoHide() };
      });
      assert.deepEqual(menu, { hidden: true, autoHide: true });
      await page.waitForSelector('.windows-overlay .workbar');
      await page.getByRole('button', { name: 'Application menu (F10)' }).waitFor();
    }
    // Exercise the packaged preload and trusted IPC signature with muted output.
    for (const cue of ['input', 'completion']) {
      await page.evaluate(kind => window.chaathansDesktop.previewNotificationSound(kind), cue);
    }
    await assert.rejects(page.evaluate(() => window.chaathansDesktop.previewNotificationSound('unknown')), /Unknown alert sound/);
    const msix = process.argv[3] === '--msix';
    assert.equal(view.update.automatic, false);
    const resources = await app.evaluate(() => process.resourcesPath);
    const channel = msix ? {} : JSON.parse(extractFile(path.join(resources, 'app.asar'), 'app/release.json'));
    if (channel.githubReleases) {
      assert.equal(view.update.updateMode, 'github');
      assert.equal(view.update.status, 'idle');
    } else if (channel.manifest) {
      assert.equal(view.update.status, process.platform === 'linux' && !process.env.APPIMAGE ? 'managed' : 'idle');
    } else {
      assert.equal(view.update.status, msix ? 'managed' : 'local');
    }
    if (msix) assert.equal(await app.evaluate(() => process.windowsStore), true);
    origin = new URL(page.url()).origin;
    const files = ['index.html', 'watchful-imp.svg', ...fs.readdirSync(path.join(web, 'assets')).map(name => 'assets/' + name)];
    for (const file of files) {
      const response = await fetch(origin + '/' + file);
      assert.ok(response.ok);
      assert.deepEqual(Buffer.from(await response.arrayBuffer()), fs.readFileSync(path.join(web, file)), 'Embedded web asset ' + file);
    }
    const permissions = await app.evaluate(({ BrowserWindow }) => {
      const { sandbox, contextIsolation, nodeIntegration, webSecurity } = BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences();
      return { sandbox, contextIsolation, nodeIntegration, webSecurity };
    });
    assert.deepEqual(permissions, { sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true });
    await page.screenshot({ path: path.join(data, 'workspace.png') });
    const health = await fetch(origin + '/api/health');
    assert.ok(health.ok);
    assert.equal((await fetch(origin + '/api/state')).status, 401);
    for (const route of ['update-drain','update-backup']) {
      const status = await page.evaluate(async route => (await fetch('/api/desktop/' + route, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: false }),
      })).status, route);
      assert.equal(status, 403, 'Update maintenance requires the native main process');
    }
    // Simulate the folder the user selected in the OS dialog. The renderer must
    // reach the real scoped IPC handler and pass its value through the form.
    await app.evaluate(({ dialog }, folder) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
    }, project);
    await page.getByRole('button', { name: 'Add project', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('option', { name: /^Local folder/ }).click();
    await dialog.getByRole('button', { name: 'Browse' }).click();
    await page.waitForFunction(expected => document.querySelector('dialog input')?.value === expected, project);
    const [created] = await Promise.all([
      page.waitForResponse(response => response.url() === origin + '/api/projects' && response.request().method() === 'POST'),
      dialog.getByRole('button', { name: 'Open project', exact: true }).click(),
    ]);
    assert.equal(created.status(), 201);
    const {id: projectId} = await created.json();
    assert.ok(projectId, 'Opening a local project must return its ID');
    await page.getByRole('heading', { name: path.basename(project), exact: true }).waitFor();
    if (process.platform === 'win32') {
      const win = await app.browserWindow(page);
      const size = await win.evaluate(w => w.getSize());
      // Project tools add more header buttons. At high zoom they must still
      // clear the native captions, even at the minimum window width.
      const fits = () => {
        const area = navigator.windowControlsOverlay.getTitlebarAreaRect();
        const bar = document.querySelector('.workbar');
        return area.width > 0 && area.right < innerWidth &&
          bar.getBoundingClientRect().bottom >= area.height - 1 &&
          bar.querySelector('.right').getBoundingClientRect().right <= area.right + 1;
      };
      assert.ok(await page.evaluate(fits));
      await win.evaluate(w => { w.setSize(400, 600); w.webContents.setZoomFactor(1.5); });
      await page.waitForFunction(() => innerWidth < 300);
      await page.waitForFunction(fits);
      await win.evaluate((w, [width, height]) => { w.webContents.setZoomFactor(1); w.setSize(width, height); }, size);
      await page.waitForFunction(() => innerWidth > 719);
    }
    await page.getByRole('button', { name: 'New chat in ' + path.basename(project), exact: true }).click();
    await page.getByLabel('Attach', { exact: true }).click();
    const chooser = page.waitForEvent('filechooser');
    await page.getByRole('button', { name: 'Attach files…' }).click();
    await (await chooser).setFiles(spec);
    await page.getByRole('button', { name: 'Remove contract.json', exact: true }).waitFor();
    const watch = await page.evaluate(async id => {
      const reply = await fetch('/api/watches', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_id: id, path: 'contract.json', sample_path: 'example.json', interval_seconds: 5 }) });
      if (!reply.ok) throw new Error(await reply.text());
      return reply.json();
    }, projectId);
    await page.close();
    fs.writeFileSync(spec, JSON.stringify({ type: 'object', required: ['version'], properties: { version: { type: 'integer', default: 1 } } }));
    const outcome = await app.evaluate(async ({ session }, { origin, id }) => {
      const host = session.fromPartition('chaathans-service');
      for (let attempt = 0; attempt < 40; attempt++) {
        const state = await (await host.fetch(origin + '/api/state', { credentials: 'include' })).json();
        const run = state.runs.find(run => run.watch_id === id && run.status === 'completed');
        if (run) return { outcome: run.outcome, evidence: run.evidence.map(item => item.title), origin: run.origin };
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      throw new Error('The packaged watch did not finish while the window was closed.');
    }, { origin, id: watch.id });
    assert.equal(outcome.outcome, 'failed'); assert.equal(outcome.origin, 'watch');
    assert.ok(outcome.evidence.includes('Draft example'));
    assert.equal((await fetch(origin + '/api/health')).status, 200);
    const nextWindow = app.waitForEvent('window');
    await app.evaluate(({ Menu }) => {
      const menu = Menu.getApplicationMenu();
      const show = menu.items.flatMap(item => item.submenu?.items || []).find(item => item.label === 'Show workspace');
      show.click();
    });
    const reopened = await nextWindow;
    await reopened.getByRole('button').first().waitFor();
    assert.equal(await reopened.evaluate(async () => (await fetch('/api/state')).status), 200);
    console.log(JSON.stringify({ ...view, permissions, screenshot: path.join(data, 'workspace.png'),
      reopened: true, embeddedClientFiles: files, backgroundWatch: outcome, elapsedMs: Date.now() - before }));
  } finally {
    await app.close();
  }
  if (origin) await assert.rejects(fetch(origin + '/api/health', { signal: AbortSignal.timeout(2000) }));
}
function reportMsixResult(result) {
  if (process.argv[3] !== '--msix') return;
  const destination = process.argv[4];
  fs.writeFileSync(destination + '.tmp', JSON.stringify(result));
  fs.renameSync(destination + '.tmp', destination);
}
main().then(() => reportMsixResult({ ok: true })).catch(error => {
  console.error(error.message);
  process.exitCode = 1;
  reportMsixResult({ ok: false, error: error.message });
});
