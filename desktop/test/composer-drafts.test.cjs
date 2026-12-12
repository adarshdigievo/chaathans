const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { composerDrafts } = require('../app/composer-drafts.cjs');

test('an unsent desktop draft reopens only in its original scope and preserves file bytes', t => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-test-drafts-'));
  t.after(()=>fs.rmSync(profile,{recursive:true,force:true}));
  const id = 'b'.repeat(32), text = 'chaathans.draft.' + id;
  const store = composerDrafts(profile);
  const file = {key:'local-attachment', name:'paper.csv', type:'text/csv', lastModified:28, bytes:new Uint8Array([0,23,255])};
  store.value(text, 'Read on Friday');
  store.files(id,[file]);
  const reopened = composerDrafts(profile);
  assert.equal(reopened.value(text),'Read on Friday');
  assert.deepEqual(reopened.files(id)[0],file);
  assert.equal(reopened.value('chaathans.draft.new-general'),null);
  assert.deepEqual(reopened.files('new-general'),[]);
  assert.throws(()=>reopened.files('outside', [file]));
  assert.throws(()=>reopened.value('unrelated.setting','oops'));
  reopened.value(text,null);
  reopened.files(id,[]);
  assert.deepEqual(fs.readdirSync(profile),[]);
});
