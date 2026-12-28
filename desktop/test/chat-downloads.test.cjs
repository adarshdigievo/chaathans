const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const test = require('node:test');
const { watchChatDownloads } = require('../app/chat-downloads.cjs');

const origin = 'http://127.0.0.1:5353';
const chat = origin + '/api/chats/' + 'a'.repeat(32);
const archive = chat + '/task-files?path=review.zip';

function download(url, disposition) {
  const session = new EventEmitter();
  const warnings = [];
  watchChatDownloads(session, origin, detail => warnings.push(detail));
  const event = new Event('will-download', { cancelable: true });
  const item = Object.assign(new EventEmitter(), {
    getURL: () => url,
    getContentDisposition: () => disposition,
    getTotalBytes: () => 4096,
    getReceivedBytes: () => 4096,
    cancel() { this.emit('done', {}, 'cancelled'); },
  });
  session.emit('will-download', event, item);
  return { item, event, warnings };
}

test('a failed chat file request warns instead of saving the error response', () => {
  for (const url of [archive, chat + '/files/' + 'b'.repeat(32)]) {
    const { event, warnings } = download(url, '');
    assert.ok(event.defaultPrevented);
    assert.equal(warnings.length, 1);
  }
});

test('allow the native save dialog and warn only if the transfer was interrupted', () => {
  for (const state of ['completed', 'cancelled', 'interrupted']) {
    const { item, event, warnings } = download(archive, "attachment; filename*=UTF-8''review.zip");
    assert.equal(event.defaultPrevented, false);
    item.emit('done', {}, state);
    assert.equal(warnings.length, state === 'interrupted' ? 1 : 0);
  }
});

test('cancel a retry that changes the expected size before it can save an empty file', () => {
  const { item, warnings } = download(archive, 'attachment');
  let finalState;
  item.once('done', (_, state) => { finalState = state; });
  item.emit('updated', {}, 'progressing');
  assert.equal(finalState, undefined);
  item.getTotalBytes = () => 0;
  item.emit('updated', {}, 'progressing');
  assert.equal(finalState, 'cancelled');
  assert.equal(warnings.length, 1);
});

test('warn if a completed transfer received fewer bytes than the original attachment', () => {
  const { item, warnings } = download(archive, 'attachment');
  item.getReceivedBytes = () => 2048;
  item.emit('done', {}, 'completed');
  assert.equal(warnings.length, 1);
});

test('leave unrelated downloads alone', () => {
  for (const url of [origin + '/api/browser-extension/download', archive.replace('5353', '5959')]) {
    const { item, event, warnings } = download(url, '');
    assert.equal(event.defaultPrevented, false);
    item.emit('done', {}, 'interrupted');
    assert.deepEqual(warnings, []);
  }
});
