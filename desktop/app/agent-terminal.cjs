const {desktopResults} = require('./desktop-results.cjs');

// Main owns the host request and PTY. The renderer selects a request ID and
// dimensions; it can neither change the executable nor supply a working folder.
function agentTerminal({post, window, shells}) {
  let scope = null, pending = null, polling = false;
  const detached = new Set();
  const endpoint = id => '/api/desktop/terminal/' + id;
  const results = desktopResults(post, endpoint);

  async function finish(job, result) {
    if (pending === job) pending = null;
    else if (!detached.delete(job)) return;
    clearTimeout(job.timeout);
    await results.send(job, result);
  }
  function cancel(job, error) {
    if (pending !== job && !detached.has(job)) return;
    job.cancelled = true;
    void finish(job, {ok:false, error});
    if (job.session) void shells.close(job.session);
  }
  function show(job) {
    window().webContents.send('agent-terminal:show', {id:job.id, chat_id:job.chat_id,
      action:job.action, label:job.label, private_input:job.action === 'save_credential'});
  }
  function setScope(chatId) {
    if (pending && chatId !== scope) {
      if (pending.launching && pending.action !== 'save_credential') background(pending);
      else cancel(pending, 'The originating chat is no longer open.');
    }
    scope = chatId || null;
    if (pending && !pending.started && window() && !window().isDestroyed()) show(pending);
  }
  function expireAt(job, deadline) {
    clearTimeout(job.timeout);
    job.expires_at = deadline;
    job.timeout = setTimeout(() => cancel(job, 'The terminal request expired.'), Math.max(0, deadline * 1000 - Date.now()));
  }
  async function active(job) {
    const owns = () => detached.has(job) || (pending === job && job.chat_id === scope);
    if (!owns() || Date.now() >= job.expires_at * 1000) return false;
    const started = Boolean(job.session);
    const state = await post(endpoint(job.id) + '/active', {
      started, ...(job.started && !started ? {launching: true} : {})
    });
    if (state.active !== true || !owns()) return false;
    if (started) {
      if (!Number.isFinite(state.expires_at) || Date.now() >= state.expires_at * 1000) return false;
      expireAt(job, state.expires_at);
      if (state.stop_requested && job.action === 'run_command' && !job.stopping)
        job.stopping = shells.stopAgent(job.session);
    }
    return true;
  }
  async function check(job) {
    try {
      if (!await active(job)) cancel(job, 'The originating terminal request has ended.');
    } catch { /* The last confirmed lease still sets the local stop deadline. */ }
  }
  async function poll(hasRequests) {
    if (polling) return;
    polling = true;
    try {
      const deliveries = results.retry();
      const heartbeats = [...detached, ...(pending ? [pending] : [])].map(check);
      await Promise.all([deliveries, ...heartbeats]);
      if (pending || !hasRequests) return;
      const {request} = await post(endpoint('next'), {});
      if (!request) return;
      const job = pending = request;
      if (!scope || job.chat_id !== scope || !window() || window().isDestroyed())
        return cancel(job, 'Open the originating chat in Chaathans to run this terminal action.');
      expireAt(job, job.expires_at);
      show(job);
    } finally { polling = false; }
  }
  async function start(id, chatId, cols, rows) {
    const job = pending;
    if (!job || job.id !== id || job.chat_id !== chatId || scope !== chatId || job.started)
      throw Error('This terminal request is no longer available.');
    job.started = true;
    try {
      if (!await active(job) || pending !== job || job.chat_id !== scope) throw Error();
      job.launching = true;
      const {id:session} = await shells.openAgent(job, cols, rows, (code, failureCode) => {
        const result = Number.isInteger(code) ? {ok:true, exit_code:code} : {ok:false,error:'The terminal was closed.'};
        if (result.ok && job.stopping) result.stopped = true;
        else if (result.ok && code !== 0 && job.action === 'run_command' && job.report_failure === true
            && Number.isInteger(failureCode) && failureCode >= 1 && failureCode <= 9) result.failure_code = failureCode;
        void finish(job, result);
      });
      if (job.cancelled) {
        await shells.close(session);
        throw Error();
      }
      job.session = session;
      if (job.detached) shells.detach(session);
      void check(job);
      return {id:session};
    } catch (error) {
      const missing = job.action === 'run_command' && job.report_failure === true && error?.code === 'CHAATHANS_EXECUTABLE_NOT_FOUND';
      const message = missing ? 'The executable was not found in this project or on PATH.' : 'The requested terminal action could not start.';
      await finish(job, {ok:false, ...(missing ? {failure_code:6} : {})});
      throw Error(message);
    }
  }
  function background(job) {
    job.detached = true;
    detached.add(job);
    pending = null;
    if (job.session) shells.detach(job.session);
  }
  function detach(id) {
    if (pending?.session === id) {
      if (pending.action === 'save_credential') cancel(pending, 'The private terminal was closed.');
      else background(pending);
    } else shells.detach(id);
  }
  function close(id) {
    const job = pending?.session === id ? pending : [...detached].find(item => item.session === id);
    if (job) cancel(job, 'The terminal was closed.');
    else return shells.close(id);
  }
  function shutdown() {
    for (const job of [...detached, ...(pending ? [pending] : [])])
      cancel(job, 'The workspace window has closed.');
    scope = null;
  }
  return {poll, setScope, start, close, detach, shutdown};
}

module.exports = {agentTerminal};
