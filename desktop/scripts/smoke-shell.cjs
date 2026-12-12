const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { disableAutomaticUpdates } = require('./smoke-profile.cjs');
const { _electron } = require(require.resolve('playwright', { paths: [path.resolve(__dirname, '../../ui')] }));

async function until(check, label) {
  for (let n = 0; n < 100; n++) {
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
  let app;
  try {
    const packaged = process.argv[2];
    const data = path.join(work, 'state');
    disableAutomaticUpdates(data);
    app = await _electron.launch({
      executablePath: packaged || require('electron'), args: packaged ? [] : [path.resolve(__dirname, '..')],
      chromiumSandbox: true, env: { ...process.env, CHAATHANS_AGENT_UPDATE_CHECKS: '0', SHELL: '/bin/sh', CHAATHANS_DATA_DIR: data },
      timeout: 45000,
    });
    const page = await app.firstWindow();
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
    async function focusPrompt() {
      // The PTY is open before PowerShell has initialized its line editor.
      if (process.platform === 'win32') {
        await page.waitForFunction(name => {
          const rows = document.querySelector('.project-shell-screen .xterm-rows');
          return rows?.textContent.replace(/\s/g, '').endsWith(name + '>');
        }, path.basename(project).replace(/\s/g, ''), { timeout: 30000 });
      }
      await terminal.focus();
    }
    await focusPrompt();
    await page.keyboard.type(process.platform === 'win32'
      ? "Set-Content -Path typed.txt -Value 'typed into shell' -NoNewline"
      : "printf '%s' 'typed into shell' > typed.txt");
    await page.keyboard.press('Enter');
    await until(async () => (await fs.readFile(path.join(project, 'typed.txt'), 'utf8').catch(() => '')) === 'typed into shell', 'interactive typed input');
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(640, 740));
    await page.getByRole('dialog', { name: 'Inspector' }).waitFor();
    await end.waitFor();
    await focusPrompt();
    await page.keyboard.type(process.platform === 'win32'
      ? '[IO.File]::WriteAllText((Join-Path (Get-Location) "ready.txt"),"1"); $k=[Console]::ReadKey($true); [IO.File]::WriteAllBytes((Join-Path (Get-Location) "escape.byte"),[byte[]]@([byte]$k.KeyChar))'
      : 'stty -icanon -echo min 1; touch ready.txt; dd bs=1 count=1 of=escape.byte 2>/dev/null; stty sane');
    await page.keyboard.press('Enter');
    await until(() => fs.stat(path.join(project, 'ready.txt')).catch(() => null), 'raw keyboard input');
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
      ? '$PID | Set-Content child.pid; Start-Sleep -Seconds 80'
      : "sh -c 'echo $$ > child.pid; exec sleep 80'");
    await page.keyboard.press('Enter');
    const pid = await until(async () => Number((await fs.readFile(path.join(project, 'child.pid'), 'utf8').catch(() => '')).trim()), 'running foreground job');
    await page.getByRole('group', { name: 'Workspace tools' }).getByRole('button', { name: 'Activity', exact: true }).click();
    process.kill(pid, 0);
    await page.getByRole('button', { name: 'Close inspector' }).click();
    await until(() => { try { process.kill(pid, 0); return false; } catch { return true; } }, 'foreground job cleanup on closing inspector');
    console.log('Passed native xterm typing, project cwd, responsive sheet and dock, Escape/Shift+Escape, live theme, surface switch and disconnect cleanup.');
  } finally { try { if (app) await app.close(); } finally { await fs.rm(work, { recursive: true, force: true }); } }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
