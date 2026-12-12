const test = require('node:test');
const assert = require('node:assert/strict');
const {agentTerminal} = require('../app/agent-terminal.cjs');

function fixture() {
  const request = {id:'a'.repeat(32), chat_id:'b'.repeat(32), project_id:'c'.repeat(32),
    expires_at:Date.now()/1000+30, directory:'/test', action:'run_command',
    argv:['npm','test'], label:'npm test'};
  const shown = [], results = [], starts = [], closed = [], detached = [], stops = [];
  const state = {active:true, onExit:null, lease:30, heartbeats:[], resultAttempts:0};
  const controller = agentTerminal({
    post:async (url, body) => {
      if (url.endsWith('/next')) return {request:{...request}};
      if (url.endsWith('/active')) {
        state.heartbeats.push(body.started);
        if (state.heartbeatOffline) throw Error('Host unavailable');
        return {active:state.active, stop_requested:state.stopRequested, expires_at:body.started ? Date.now()/1000 + state.lease : request.expires_at};
      }
      if (url.endsWith('/result')) {
        state.resultAttempts++;
        if (state.deliveryFault === 'before acceptance') throw Error('Host unavailable');
        results.push(body);
        state.active = false;
        if (state.deliveryFault === 'after acceptance') throw Error('Lost response');
      }
    },
    window:() => ({isDestroyed:() => false, webContents:{send:(_channel, item) => shown.push(item)}}),
    shells:{
      openAgent:async (job, _cols, _rows, onExit) => {
        starts.push(job.argv);
        state.onExit = onExit;
        if (state.launchError) throw state.launchError;
        if (state.launching) await state.launching;
        return {id:'session'};
      },
      close:async id => closed.push(id),
      detach:id => detached.push(id),
      stopAgent:id => { stops.push(id); return true; },
    },
  });
  return {controller, request, shown, results, starts, closed, detached, stops, state};
}

test('starts only the claimed argv in its chat and gives the agent only the exit code', async () => {
  const {controller, request, shown, results, starts, state} = fixture();
  controller.setScope(request.chat_id);
  await controller.poll(true);
  assert.deepEqual(shown, [{id:request.id,chat_id:request.chat_id,action:'run_command',label:'npm test',private_input:false}]);
  await assert.rejects(controller.start(request.id, 'other-chat', 80,24), /no longer/);
  assert.deepEqual(await controller.start(request.id,request.chat_id,80,24), {id:'session'});
  await assert.rejects(controller.start(request.id,request.chat_id,80,24), /no longer/);
  state.onExit(7);
  assert.deepEqual(results, [{ok:true, exit_code:7}]);
  assert.deepEqual(starts, [['npm','test']]);
});

test('leaving a private prompt and cancelling a run close the dedicated session exactly once', async () => {
  for (const change of ['scope','run']) {
    const {controller, request, closed, results, state} = fixture();
    if (change === 'scope') request.action = 'save_credential';
    controller.setScope(request.chat_id);
    await controller.poll(true);
    await controller.start(request.id,request.chat_id,80,24);
    if (change === 'scope') controller.setScope(null);
    else { state.active = false; await controller.poll(false); }
    assert.deepEqual(closed, ['session']);
    state.onExit(0);
    assert.equal(results.length, 1);
    assert.equal(results[0].ok, false);
  }
});

test('only the approved diagnostic code can accompany the exit status', async () => {
  for (const [action, optIn, exit, diagnostic, expected] of [
    ['run_command', true, 1, 5, 5], ['run_command', true, 1, 'arbitrary canary', undefined],
    ['run_command', true, 0, 5, undefined], ['run_command', false, 1, 5, undefined],
    ['save_credential', true, 1, 5, undefined], ['pwd', true, 1, 5, undefined],
  ]) {
    const {controller, request, state, results} = fixture();
    request.action = action;
    request.report_failure = optIn;
    controller.setScope(request.chat_id);
    await controller.poll(true);
    await controller.start(request.id,request.chat_id,80,24);
    state.onExit(exit, diagnostic);
    assert.deepEqual(results, [{ok:true, exit_code:exit, ...(expected ? {failure_code:expected} : {})}]);
  }
});

test('missing executable is a start failure with no invented exit status', async () => {
  for (const optIn of [true, false]) {
    const {controller, request, state, results} = fixture();
    request.report_failure = optIn;
    state.launchError = Object.assign(Error('sensitive path'), {code:'CHAATHANS_EXECUTABLE_NOT_FOUND'});
    controller.setScope(request.chat_id);
    await controller.poll(true);
    await assert.rejects(controller.start(request.id, request.chat_id, 80, 24), optIn ? /executable was not found/ : /could not start/);
    assert.deepEqual(results, [optIn ? {ok:false,failure_code:6} : {ok:false}]);
  }
});

test('an authorized command finishes in its originating chat when the owner navigates away', async () => {
  const {controller,request,closed,detached,state,results,shown} = fixture();
  controller.setScope(request.chat_id);
  await controller.poll(true);
  await controller.start(request.id,request.chat_id,80,24);
  controller.setScope('other-chat');
  await controller.poll(false);
  assert.deepEqual(closed, []);
  assert.deepEqual(detached, ['session']);
  assert.equal(shown.length, 1);
  state.onExit(0);
  assert.deepEqual(results, [{ok:true,exit_code:0}]);
});

test('a queued request cannot open a terminal in a different chat', async () => {
  const {controller, results, shown, starts} = fixture();
  controller.setScope('other-chat');
  await controller.poll(true);
  assert.equal(shown.length, 0);
  assert.equal(starts.length, 0);
  assert.equal(results[0].ok, false);
});

test('a lost status or acknowledgement recovers without running the command twice', async () => {
  for (const fault of ['before acceptance', 'after acceptance']) {
    const {controller, request, state, results, starts} = fixture();
    controller.setScope(request.chat_id);
    await controller.poll(true);
    await controller.start(request.id, request.chat_id, 80, 24);
    state.deliveryFault = fault;
    state.onExit(7);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(state.resultAttempts, 1);
    state.deliveryFault = null;
    await controller.poll(false);
    await controller.poll(false);
    assert.equal(state.resultAttempts, fault === 'before acceptance' ? 2 : 1);
    assert.deepEqual(results, [{ok:true, exit_code:7}]);
    assert.equal(starts.length, 1);
  }
});

test('a transient heartbeat failure keeps the running PTY until its confirmed lease expires', async context => {
  context.mock.timers.enable({apis:['Date','setTimeout'], now:Date.now()});
  const {controller, request, state, closed} = fixture();
  state.lease = 10;
  controller.setScope(request.chat_id);
  await controller.poll(true);
  await controller.start(request.id, request.chat_id, 80, 24);
  controller.setScope('other-chat');
  state.heartbeatOffline = true;
  context.mock.timers.tick(4000);
  await controller.poll(false);
  assert.deepEqual(closed, []);
  state.heartbeatOffline = false;
  await controller.poll(false);
  state.heartbeatOffline = true;
  context.mock.timers.tick(9000);
  await controller.poll(false);
  assert.deepEqual(closed, []);
  context.mock.timers.tick(2000);
  assert.deepEqual(closed, ['session']);
});

test('only running terminals renew their lease, including detached jobs', async context => {
  context.mock.timers.enable({apis:['Date','setTimeout'], now:Date.now()});
  for (const leave of [false,true]) {
    const {controller, request, state, results, closed} = fixture();
    request.expires_at = Date.now()/1000 + 4;
    state.lease = 10;
    controller.setScope(request.chat_id);
    await controller.poll(true);
    await controller.poll(false);
    await controller.start(request.id,request.chat_id,80,24);
    if (leave) controller.setScope('other-chat');
    context.mock.timers.tick(6000);
    assert.deepEqual(closed, []);
    await controller.poll(false);
    context.mock.timers.tick(6000);
    assert.deepEqual(closed, []);
    assert.deepEqual(state.heartbeats, [false,false,true,true]);
    // An unrefreshed lease still reaps the orphan when the host goes away.
    context.mock.timers.tick(5000);
    assert.deepEqual(closed, ['session']);
    assert.equal(results.length, 1);
    assert.equal(results[0].ok, false);
  }
});

test('stop only targets a running command and reports exit after the worker is reaped', async () => {
  const {controller, request, state, results, stops} = fixture();
  controller.setScope(request.chat_id);
  await controller.poll(true);
  let ready;
  state.launching = new Promise(resolve => { ready = resolve; });
  const startup = controller.start(request.id, request.chat_id, 80, 24);
  await new Promise(resolve => setImmediate(resolve));
  await controller.poll(false);
  assert.deepEqual(state.heartbeats, [false, false]);
  ready();
  await startup;
  assert.equal(state.heartbeats.at(-1), true);
  controller.setScope('other-chat');
  state.stopRequested = true;
  await controller.poll(false);
  await controller.poll(false);
  assert.deepEqual(stops, ['session']);
  assert.deepEqual(results, []);
  state.onExit(129);
  assert.deepEqual(results, [{ok:true, stopped:true, exit_code:129}]);
});
