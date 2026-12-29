const { isTrusted } = require('./host.cjs');

function watchChatDownloads(session, origin, warn) {
  session.on('will-download', (event, item) => {
    const url = item.getURL();
    if (!isTrusted(url, origin) ||
        !/^\/api\/chats\/[a-f0-9]{32}\/(?:task-files|files\/[a-f0-9]{32})$/.test(new URL(url).pathname)) return;

    // A link with a download attribute can open a Save dialog even for an
    // API error. Only successful chat file responses are attachments.
    if (!/^attachment\b/i.test(item.getContentDisposition())) {
      event.preventDefault();
      warn('This file is unavailable. Ask the agent to recreate it or share a new link.');
      return;
    }
    // Chromium can retry a truncated response and report success using the
    // new size, even when the original file was replaced with an empty one.
    const expected = item.getTotalBytes();
    let changed = false;
    item.on('updated', () => {
      if (!changed && item.getTotalBytes() !== expected) {
        changed = true;
        item.cancel();
      }
    });
    item.once('done', (_, state) => {
      if (changed || state === 'interrupted' || (state === 'completed' && item.getReceivedBytes() !== expected)) {
        warn('The download was interrupted. Try saving the file again.');
      }
    });
  });
}

module.exports = { watchChatDownloads };
