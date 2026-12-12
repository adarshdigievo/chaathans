const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { disableAutomaticUpdates } = require('./smoke-profile.cjs');
const { _electron } = require(require.resolve('playwright', { paths: [path.resolve(__dirname, '../../ui')] }));

async function until(check, label, timeout = 9000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await new Promise(done => setTimeout(done, 90));
  }
  throw new Error('Timed out waiting for ' + label);
}

async function main() {
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans terminal GUI '));
  const work = await fs.realpath(temporary);
  const project = path.join(work, 'Terminal project');
  await fs.mkdir(project);
  let app, page;
  try {
    if (process.platform === 'win32') {
      // Keep typed commands short even when the project path wraps in PowerShell.
      await fs.writeFile(path.join(project, 'typed.cjs'), "require('node:fs').writeFileSync('typed.txt', 'typed into shell')");
      await fs.writeFile(path.join(project, 'key.cjs'), `
        const fs = require('node:fs');
        process.stdin.setRawMode(true);
        process.stdin.once('data', bytes => {
          fs.writeFileSync('escape.byte', bytes);
          process.exit(0);
        });
        fs.writeFileSync('ready.txt', '1');
      `);
      await fs.writeFile(path.join(project, 'job.cjs'), `
        require('node:fs').writeFileSync('child.pid', String(process.pid));
        setTimeout(() => {}, 80000);
      `);
    }
    const packaged = process.argv[2];
    const data = path.join(work, 'state');
    disableAutomaticUpdates(data);
    app = await _electron.launch({
      executablePath: packaged || require('electron'), args: packaged ? [] : [path.resolve(__dirname, '..')],
      chromiumSandbox: true, env: { ...process.env, CHAATHANS_AGENT_UPDATE_CHECKS: '0', SHELL: '/bin/sh', CHAATHANS_DATA_DIR: data },
      timeout: 45000,
    });
    page = await app.firstWindow();
    await page.getByRole('button', { name: 'Add project', exact: true }).click();
    assert.equal(await page.evaluate(async () => {
      try { await window.chaathansDesktop.openSystemTerminal('../not-a-project'); return false; }
      catch { return true; }
    }), true);
    await page.getByRole('option', { name: /^Local folder/ }).click();
    await page.getByLabel('Project folder', { exact: true }).fill(project);
    await page.getByRole('dialog').getByRole('button', { name: 'Open project', exact: true }).click();
    await page.getByRole('heading', { name: 'Terminal project', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Open a surface' }).click();
    await page.getByRole('menuitem', { name: 'Terminal', exact: true }).click();
    await page.getByRole('button', { name: 'Project shell', exact: true }).click();
    await page.getByRole('button', { name: 'Open in Terminal', exact: true }).waitFor();
    await page.getByRole('button', { name: 'Start shell', exact: true }).click();
    const end = page.getByRole('button', { name: 'End shell', exact: true });
    await end.waitFor({ timeout: 25000 });
    const terminal = page.locator('.project-shell-screen .xterm-helper-textarea');
    // First command execution on a fresh Windows runner can take over 30 seconds.
    const commandTimeout = process.platform === 'win32' ? 60000 : 9000;
    async function focusPrompt() {
      // The PTY is open before PowerShell has initialized its line editor.
      if (process.platform === 'win32') {
        await page.waitForFunction(() => {
          const rows = document.querySelector('.project-shell-screen .xterm-rows');
          return rows?.textContent.trimEnd().endsWith('>');
        }, null, { timeout: 30000 });
      }
      await terminal.focus();
    }
    await focusPrompt();
    await page.keyboard.type(process.platform === 'win32'
      ? 'node typed.cjs'
      : "printf '%s' 'typed into shell' > typed.txt");
    await page.keyboard.press('Enter');
    await until(async () => (await fs.readFile(path.join(project, 'typed.txt'), 'utf8').catch(() => '')) === 'typed into shell',
      'interactive typed input', commandTimeout);
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(640, 740));
    await page.getByRole('dialog', { name: 'Inspector' }).waitFor();
    await end.waitFor();
    await focusPrompt();
    await page.keyboard.type(process.platform === 'win32'
      ? 'node key.cjs'
      : 'stty -icanon -echo min 1; touch ready.txt; dd bs=1 count=1 of=escape.byte 2>/dev/null; stty sane');
    await page.keyboard.press('Enter');
    await until(() => fs.stat(path.join(project, 'ready.txt')).catch(() => null), 'raw keyboard input', commandTimeout);
    await page.keyboard.press('Escape');
    await until(async () => (await fs.readFile(path.join(project, 'escape.byte')).catch(() => Buffer.alloc(0)))[0] === 27, 'Escape delivered to shell');
    assert.equal(await terminal.evaluate(el => document.activeElement === el), true);
    await page.keyboard.press('Shift+Escape');
    assert.equal(await end.evaluate(el => document.activeElement === el), true);
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1220, 820));
    await page.getByRole('complementary', { name: 'Inspector' }).waitFor();
    await end.waitFor();
    const terminalColor = async () => page.locator('.project-shell-screen').evaluate(el => getComputedStyle(el).backgroundColor);
    const before = await terminalColor();
    const oldTheme = await page.locator('html').getAttribute('data-theme');
    const nextTheme = oldTheme === 'dark' ? 'light' : 'dark';
    await page.evaluate(async theme => {
      await fetch('/api/preferences', { method: 'PATCH', headers:{'Content-Type':'application/json'}, body: JSON.stringify({theme}) });
    }, nextTheme);
    await until(async () => await terminalColor() !== before, 'live terminal theme change');
    await focusPrompt();
    await page.keyboard.type(process.platform === 'win32'
      ? 'node job.cjs'
      : "sh -c 'echo $$ > child.pid; exec sleep 80'");
    await page.keyboard.press('Enter');
    const pid = await until(async () => Number((await fs.readFile(path.join(project, 'child.pid'), 'utf8').catch(() => '')).trim()), 'running foreground job', commandTimeout);
    await page.getByRole('group', { name: 'Workspace tools' }).getByRole('button', { name: 'Activity', exact: true }).click();
    process.kill(pid, 0);
    await page.getByRole('button', { name: 'Close inspector' }).click();
    await until(() => { try { process.kill(pid, 0); return false; } catch { return true; } }, 'foreground job cleanup on closing inspector');
    console.log('Passed native xterm typing, project cwd, responsive sheet and dock, Escape/Shift+Escape, live theme, surface switch and disconnect cleanup.');
  } catch (error) {
    if (page && !page.isClosed() && process.env.GITHUB_ACTIONS === 'true') {
      const screen = await page.locator('.project-shell').evaluate(panel => ({
        rows: panel.querySelector('.xterm-rows')?.textContent.trimEnd().slice(-800),
        status: panel.querySelector('.meta, .inline-error')?.textContent,
        focused: document.activeElement?.className,
      }), null, { timeout: 2000 }).catch(() => null);
      console.error('Test project terminal', JSON.stringify(screen));
    }
    throw error;
  } finally { try { if (app) await app.close(); } finally { await fs.rm(work, { recursive: true, force: true }); } }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
