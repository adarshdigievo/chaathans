const {test} = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {desktopNotices} = require('../app/notifications.cjs');

test('daily agent updates share a receipt with the app, group providers, and open CLI updates', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-cli-updates-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const shown = [], destinations = [], calls = [];
  class Notification extends EventEmitter {
    static isSupported() { return true; }
    constructor(options) { super(); this.options = options; }
    show() { shown.push(this); }
    close() { this.emit('close'); }
  }
  const seenByApp = 'agent-updates-2026-11-22';
  let offline = true;
  const options = {Notification, directory, navigate:(...args)=>destinations.push(args), claimAgentUpdate:async id=>{
    calls.push(id);
    if (id===seenByApp) return false;
    if (offline) throw Error('host offline');
    return true;
  }};
  const poll = desktopNotices(options);
  const notice = {id:seenByApp,kind:'agent_updates',target:'agents',providers:['codex','copilot']};
  await poll([notice]);
  assert.equal(shown.length, 0);
  const tomorrow={...notice,id:'agent-updates-2026-11-23'};
  await poll([tomorrow]); assert.equal(shown.length,0);
  offline=false;
  await poll([tomorrow]); await poll([tomorrow]);
  assert.equal(shown.length,1);
  assert.equal(shown[0].options.body,'Updates available for Codex, Copilot');
  shown[0].emit('click');
  assert.deepEqual(destinations,[['settings','agent-updates']]);
  await poll([]); await desktopNotices(options)([tomorrow]);
  assert.deepEqual(calls,[seenByApp,tomorrow.id,tomorrow.id]);
  assert.equal(shown.length,1);
});

test('partial file decisions keep one alert that opens the remaining review', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-issue-notices-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const shown = [], targets = [];
  class Notification extends EventEmitter {
    static isSupported() { return true; }
    show() { shown.push(this); }
    close() { this.emit('close'); }
  }
  const update = desktopNotices({Notification, directory, navigate:(...args) => targets.push(args)});
  const notice = {id:'issue-files-run', kind:'approval', target:'approval-first'};
  await update([notice]);
  await update([{...notice, target:'approval-last'}]);
  assert.equal(shown.length, 1);
  shown[0].emit('click');
  assert.deepEqual(targets, [['approvals','approval-last']]);
});

test('desktop notices open the selected decision, disappear on resolution and survive a restart without repeating', t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-notices-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const shown = [], targets = [];
  class Notification extends EventEmitter {
    static isSupported() { return true; }
    constructor(options) { super(); this.options = options; }
    show() { shown.push(this); }
    close() { this.closed = true; this.emit('close'); }
  }
  const options = {Notification, directory, navigate:(...args) => targets.push(args)};
  const update = desktopNotices(options);
  const item = {id:'approval-file', kind:'approval', target:'approval-file'};
  update([item]);
  assert.equal(shown.length, 1);
  assert.equal(shown[0].options.body, 'Approval requested');
  shown[0].emit('click');
  assert.deepEqual(targets, [['approvals', 'approval-file']]);
  desktopNotices(options)([item]);
  assert.equal(shown.length, 1);
  update([]);
  assert.equal(shown[0].closed, true);
  update([{id:'reminder-12', kind:'reminder', target:'chat-4'}]);
  shown[1].emit('click');
  assert.deepEqual(targets[1], ['chat', 'chat-4']);
  update(null);
  assert.equal(shown[1].closed, true);
  const evening = {id:'tonight-2026-11-23', kind:'tonight', target:'tonight'};
  update([evening]);
  shown[2].emit('click');
  assert.deepEqual(targets[2], ['digest', 'tonight']);
  update([]);
  desktopNotices(options)([evening]);
  assert.equal(shown.length, 3);
});

test('failed OS deliveries retry across restart without repeating a successful notice or a daily host claim', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-notice-retry-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  let claims = 0;
  const shown = [];
  class Notification extends EventEmitter {
    static isSupported() { return true; }
    constructor(options) { super(); this.body = options.body; }
    show() { shown.push(this); }
    close() { this.emit('close'); }
  }
  const options = {directory, Notification, navigate() {}, claimAgentUpdate:async () => ++claims === 1};
  const items = [{id:'approval-one',kind:'approval'}, {id:'question-one',kind:'question'},
    {id:'agent-updates-2026-11-23',kind:'agent_updates',providers:['codex']}];
  await desktopNotices(options)(items);
  shown[0].emit('failed', {}, 'OS rejected the notification');
  shown[1].close();
  shown[2].emit('failed', {}, 'OS rejected the notification');
  const retry = desktopNotices(options);
  await retry(items);
  await retry(items);
  await desktopNotices(options)(items);
  assert.equal(claims, 1);
  assert.deepEqual(shown.map(n => n.body), ['Approval requested', 'An agent needs your answer',
    'Updates available for Codex', 'Approval requested', 'Updates available for Codex']);
});

test('new findings are grouped, use private previews and open their scoped targets only once', t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-proactive-'));
  t.after(() => fs.rmSync(directory, {recursive:true, force:true}));
  const shown = [], destinations = [];
  class Notification extends EventEmitter {
    static isSupported() { return true; }
    constructor(options) { super(); this.options = options; }
    show() { shown.push(this); }
    close() { this.emit('close'); }
  }
  const options = {Notification, directory, navigate:(...args) => destinations.push(args)};
  const poll = desktopNotices(options);
  const offer = {id:'suggestion-1', kind:'suggestion', target:'private-chat'};
  const first = {id:'finding-source1', kind:'finding', target:'private-project-chat', run:'first-run'};
  const second = {...first, id:'finding-source2', run:'second-run'};
  poll([offer, first, second]);
  assert.equal(shown.length, 2);
  assert.deepEqual(shown.map(n => n.options), [
    {title:'Chaathans',body:'New release suggestion available',silent:true},
    {title:'Chaathans',body:'A background finding is ready',silent:true},
  ]);
  shown.forEach(n => n.emit('click'));
  assert.deepEqual(destinations, [['suggestions','private-chat'],['chat','private-project-chat','second-run']]);
  poll([]);
  poll([offer, first, second]);
  desktopNotices(options)([offer, first, second]);
  assert.equal(shown.length, 2);
});
