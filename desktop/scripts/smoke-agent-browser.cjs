const {spawn} = require('node:child_process');
const {mkdtemp, rm} = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

async function runSmoke(executable, fixture, tempDir = os.tmpdir()) {
  const profile = await mkdtemp(path.join(tempDir, 'Chaathans browser qualification '));
  let timer;
  try {
    const child = spawn(executable, [fixture, profile], {
      stdio: 'inherit', windowsHide: true,
    });
    timer = setTimeout(() => child.kill('SIGKILL'), 60_000);
    return await new Promise((resolve, reject) => {
      child.once('error', reject);
      child.once('close', (status, signal) => {
        if (signal) reject(new Error('Browser qualification ended with ' + signal));
        else resolve(status);
      });
    });
  } finally {
    clearTimeout(timer);
    // Chromium can still write profile files during app.quit() and app.exit().
    await rm(profile, {recursive: true, force: true, maxRetries: 6, retryDelay: 100});
  }
}

if (require.main === module) {
  if (process.versions.electron) {
    console.error('Run npm run smoke:agent-browser from the desktop folder.');
    require('electron').app.exit(2);
  } else {
    runSmoke(require('electron'), path.join(__dirname, 'agent-browser-fixture.cjs'))
      .then(code => { process.exitCode = code; })
      .catch(error => { console.error(error); process.exitCode = 1; });
  }
}

module.exports = {runSmoke};
