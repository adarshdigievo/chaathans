const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {desktopSounds, chimePlayer} = require('../app/notification-sounds.cjs');

test('batches new events, prioritizes questions and preserves receipts across restart', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-sounds-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const played = [];
  const player = {play:async kind => played.push(kind)};
  const update = desktopSounds(directory, player);
  const question = {id:'question:23',kind:'input'};
  const complete = {id:'run:1',kind:'completion'};
  await update(null);
  await update([]);
  await update([null, {id:'other',kind:'update'}]);
  await update([complete, question, complete]);
  await update([question]);
  await update([]);
  await desktopSounds(directory, player)([question, complete, {id:'run:2',kind:'completion'}]);
  await desktopSounds(directory, player)([question, complete]);
  assert.deepEqual(played, ['input','completion']);
});

test('failed playback can be retried without replaying already delivered IDs', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-sounds-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const attempts = [];
  let fail = false;
  const player = {play:async kind => {
    attempts.push(kind);
    if (fail) throw new Error('No audio output');
  }};
  const update = desktopSounds(directory, player);
  const old = {id:'input:1',kind:'input'};
  const next = {id:'run:5',kind:'completion'};
  await update([old]);
  fail = true;
  await assert.rejects(update([next, old]), /No audio output/);
  fail = false;
  await desktopSounds(directory, player)([old,next]);
  assert.deepEqual(attempts,['input','completion','completion']);
});

test('rejects unknown preview cues before starting an audio renderer', async () => {
  const player = chimePlayer(class { constructor() { throw Error('Unexpected renderer'); } });
  for (const kind of ['toString', 'invalid', null, 17, ['input']]) {
    await assert.rejects(player.play(kind), /Unknown alert sound/);
  }
});
