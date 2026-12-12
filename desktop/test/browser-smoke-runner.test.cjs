const assert = require('node:assert/strict');
const {mkdtemp, readdir, rm, writeFile} = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {runSmoke} = require('../scripts/smoke-agent-browser.cjs');

test('removes the profile after a child writes during exit, including a failing run', async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'browser-runner-test-'));
  t.after(() => rm(root, {recursive: true, force: true}));
  const fixture = path.join(root, 'late-write.cjs');
  for (const code of [0, 13]) {
    await writeFile(fixture, `process.on('exit', () => {
      require('node:fs').writeFileSync(require('node:path').join(process.argv[2], 'last-write'), 'done');
    });
    process.exitCode = ${code};`);
    assert.equal(await runSmoke(process.execPath, fixture, root), code);
    assert.deepEqual(await readdir(root), ['late-write.cjs']);
  }
  await assert.rejects(runSmoke(path.join(root, 'missing'), fixture, root), {code: 'ENOENT'});
  assert.deepEqual(await readdir(root), ['late-write.cjs']);
});
