const fs = require('node:fs');
const path = require('node:path');

function desktopNotices({Notification, directory, navigate, claimAgentUpdate}) {
  const record = path.join(directory, 'notification-receipts.json');
  let seen = new Set();
  try {
    const saved = JSON.parse(fs.readFileSync(record, 'utf8'));
    if (Array.isArray(saved)) seen = new Set(saved.filter(key => typeof key === 'string'));
  } catch { /* No saved receipt yet. */ }
  const active = new Map();
  let targets = new Map();
  const groups = new Map();
  function save(next) {
    if (next.size === seen.size && [...next].every(id => seen.has(id))) return;
    seen = next;
    try {
      fs.writeFileSync(record+'.tmp', JSON.stringify([...seen]), {mode:0o600});
      fs.renameSync(record+'.tmp', record);
    } catch { /* In-memory receipts still prevent duplicates during this session. */ }
  }
  async function update(items) {
    if (!Notification.isSupported()) return;
    if (!Array.isArray(items)) {
      for (const notification of active.values()) notification.close();
      active.clear();
      targets.clear();
      return;
    }
    // A grouped review keeps its receipt while the first pending file changes.
    targets = new Map(items.map(item => [item.id, item.target]));
    const current = new Set(targets.keys());
    for (const [id, notification] of active) {
      if (!current.has(id)) {
        notification.close();
        active.delete(id);
      }
    }
    const fresh = items.filter(item => !seen.has(item.id));
    const grouped = new Map();
    const singles = [];
    for (const item of fresh) {
      if (item.kind === 'suggestion' || item.kind === 'finding') grouped.set(item.kind, item);
      else singles.push(item);
    }
    for (const item of [...singles, ...grouped.values()]) {
      const title = {approval:'Approval requested',question:'An agent needs your answer',reminder:'Follow-up reminder',
        suggestion:'New release suggestion available',finding:'A background finding is ready',
        tonight:'You have work to consider for tonight', agent_updates:'Coding agent updates available'}[item.kind];
      if (!title) continue;
      const retryKey = 'retry:'+item.id;
      if (item.kind === 'agent_updates' && !seen.has(retryKey)) {
        try {
          if (!await claimAgentUpdate(item.id)) continue;
        } catch {
          current.delete(item.id);
          continue;
        }
      }
      const agentNames = item.kind === 'agent_updates' && Array.isArray(item.providers)
        ? item.providers.map(id=>({claude:'Claude Code',codex:'Codex',copilot:'Copilot'})[id]).filter(Boolean) : [];
      const body = agentNames.length ? 'Updates available for '+agentNames.join(', ') : title;
      function failed() {
        current.delete(item.id);
        const next = new Set(seen);
        next.delete(item.id);
        // This desktop already owns today's host claim. Retry only its failed delivery.
        if (item.kind === 'agent_updates') next.add(retryKey);
        save(next);
      }
      let notification;
      try {
        notification = new Notification({title:'Chaathans', body, silent:true});
      } catch {
        failed();
        continue;
      }
      if (grouped.has(item.kind)) {
        groups.get(item.kind)?.close();
        groups.set(item.kind, notification);
      }
      active.set(item.id,notification);
      notification.once('click', () => {
        if (item.kind === 'agent_updates') navigate('settings', 'agent-updates');
        else if (item.kind === 'tonight') navigate('digest', 'tonight');
        else if (item.kind === 'suggestion') navigate('suggestions', item.target);
        else if (item.kind === 'finding') navigate('chat', item.target, item.run);
        else navigate(item.kind === 'reminder' ? 'chat' : 'approvals', targets.get(item.id) ?? item.target);
      });
      const close = () => {
        if (groups.get(item.kind) === notification) groups.delete(item.kind);
        if (active.get(item.id) === notification) active.delete(item.id);
      };
      notification.once('close', close);
      notification.once('failed', () => {
        if (active.get(item.id) !== notification) return;
        close();
        failed();
      });
      try {
        notification.show();
      } catch {
        close();
        failed();
      }
    }
    // Remember recently hidden findings too, so archive/restore and temporary scope
    // changes cannot re-announce the same work.
    const history = [...seen].filter(id => {
      if (id.startsWith('retry:agent-updates-')) return !current.has(id.slice(6));
      return /^(suggestion|finding|agent-updates|tonight)-/.test(id) && !current.has(id);
    }).slice(-64);
    save(new Set([...history, ...current]));
  }
  return update;
}
module.exports = {desktopNotices};
