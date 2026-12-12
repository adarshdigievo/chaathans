const assert = require('node:assert/strict');
const test = require('node:test');
const {agentBrowser} = require('../app/agent-browser.cjs');

for (const accepted of [false, true]) {
  test('lost browser reply ' + (accepted ? 'after' : 'before') + ' host acceptance', async () => {
    const url = 'https://example.org/';
    const job = {id:'one', action:'open', chat_id:'chat', url, expires_at:Date.now()/1000 + 45};
    let calls = 0, opened = 0, active = true;
    const received = [];
    const broker = agentBrowser({
      hostOrigin:'http://127.0.0.1:4100',
      window:() => ({isDestroyed:() => false, webContents:{send:() => { opened++; }}}),
      website:() => ({agentGuest:() => ({url, contents:{getTitle:() => 'Example'}})}),
      post:async (route, body) => {
        if (route.endsWith('/next')) return {request:job};
        if (route.endsWith('/active')) return {active};
        calls++;
        if (accepted || calls > 1) { received.push(body); active = false; }
        if (calls === 1) throw new Error('Connection lost');
      },
    });
    broker.setScope('chat');
    await broker.claim();
    assert.ok(await broker.accept(job.id));
    await broker.ready(job.id);
    broker.setScope('another chat');
    await broker.claim(false);
    await broker.claim(false);
    assert.equal(opened, 1);
    assert.equal(calls, accepted ? 1 : 2);
    assert.deepEqual(received, [{ok:true, url, title:'Example'}]);
  });
}
