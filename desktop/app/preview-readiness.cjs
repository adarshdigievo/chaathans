const net = require('node:net');
const {setTimeout:delay} = require('node:timers/promises');

function connect(host,port,timeout) {
  return new Promise(resolve=>{
    const socket = net.createConnection({host,port});
    const finish = ready => { socket.destroy(); resolve(ready); };
    socket.setTimeout(timeout);
    socket.once('connect',()=>finish(true));
    socket.once('error',()=>finish(false));
    socket.once('timeout',()=>finish(false));
  });
}

// previewTarget validated the origin and excluded the workspace service port.
// Use literal loopback addresses for localhost; probes never send application data.
async function waitForPreview(target,current,active) {
  const addresses = {'127.0.0.1':['127.0.0.1'],'[::1]':['::1'],localhost:['::1','127.0.0.1'],'localhost.':['::1','127.0.0.1']};
  const hosts = addresses[target.hostname];
  if (!Array.isArray(hosts)) throw Error('Wait for a local development server.');
  const port = Number(target.port || (target.protocol === 'https:' ? 443 : 80));
  const deadline = Date.now()+8000;
  let checkAt = 0;
  while (Date.now() < deadline) {
    if (!current()) break;
    if (Date.now() >= checkAt) {
      if (!await active() || !current()) break;
      checkAt = Date.now()+900;
    }
    const remaining = deadline-Date.now();
    if (remaining <= 0) break;
    const reachable = await Promise.all(hosts.map(host=>connect(host,port,Math.min(350,remaining))));
    if (reachable.some(Boolean)) {
      if (current() && await active() && current()) return;
      break;
    }
    await delay(Math.min(200,Math.max(0,deadline-Date.now())));
  }
  if (!current() || !await active()) throw Error('The originating browser request has ended.');
  throw Error('The local server did not accept a connection within eight seconds. Check its terminal output and try again.');
}

module.exports = {waitForPreview};
