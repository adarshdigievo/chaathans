const test = require('node:test');
const assert = require('node:assert/strict');
const { previewTarget, previewRequest, previewBounds, previewLoadFailure } = require('../app/preview.cjs');

test('native preview accepts loopback development servers and excludes all spellings of the host port', () => {
  const host = 'http://127.0.0.1:4321';
  for (const value of ['http://127.0.0.1:3000', 'https://localhost:3000/docs', 'http://[::1]:3000/']) {
    assert.ok(previewTarget(value, host));
  }
  for (const value of [host, 'http://localhost:4321/', 'http://0177.0.0.1:4321/', 'https://[::1]:4321/',
    'http://other.test:3000', 'https://user:secret@localhost:3000/', 'file:///tmp/anything', 'data:text/plain,hi', 'invalid']) {
    assert.equal(previewTarget(value, host), null);
  }
});

test('native preview request policy allows the selected origin and same-port dev websocket', () => {
  const target = new URL('http://localhost:3000');
  for (const value of ['http://localhost:3000/app.js', 'ws://localhost:3000/hmr']) assert.ok(previewRequest(value, target));
  for (const value of ['https://localhost:3000', 'http://127.0.0.1:3000', 'http://localhost:7890',
    'https://example.test/', 'ws://localhost:4000/', 'data:text/plain,hello', 'file:///tmp/example', 'blob:http://localhost:3000/preview']) {
    assert.equal(previewRequest(value, target), false);
  }
});

test('view clips to host window and accounts for renderer zoom', () => {
  const size = [640, 480];
  assert.deepEqual(previewBounds({ x: -10, y: 50, width: 450, height: 500 }, size, 2),
    { x: 0, y: 100, width: 640, height: 380 });
  assert.equal(previewBounds({ x: 700, y: 40, width: 200, height: 200 }, size), null);
  assert.equal(previewBounds({ x: 0, y: Infinity, width: 20, height: 20 }, size), null);
});

test('only an unreachable local server offers the dev-server launch action', () => {
  for (const error of [{code:'ERR_CONNECTION_REFUSED'}, {errno:-102}, {code:'ERR_ADDRESS_UNREACHABLE'}, {errno:-109}]) {
    assert.equal(previewLoadFailure(error).unreachable, true);
  }
  const tls = previewLoadFailure({code:'ERR_CERT_AUTHORITY_INVALID'});
  assert.equal(tls.unreachable, undefined);
  assert.match(tls.message, /HTTPS/);
  for (const code of ['ERR_ABORTED','ERR_BLOCKED_BY_CLIENT','ERR_TIMED_OUT','ERR_HTTP_RESPONSE_CODE_FAILURE']) {
    assert.equal(previewLoadFailure({code}).unreachable, undefined);
  }
});
