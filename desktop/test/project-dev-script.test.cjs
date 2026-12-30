const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { projectDevScript, startProjectDevShell } = require('../app/project-dev-script.cjs');
const { projectShells, startProjectShell } = require('../app/project-shell.cjs');

async function project(t) {
  const dir = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(),'Chaathans dev review ')));
  t.after(() => fs.rm(dir,{recursive:true,force:true}));
  return dir;
}
const manifest = (dir, data) => fs.writeFile(path.join(dir,'package.json'),JSON.stringify(data));
const current = () => {};

test('review shows the exact start script and hooks, recognizes the manager and favors dev', async t => {
  const dir = await project(t);
  assert.equal(await projectDevScript('a',dir),null);
  const scripts = {predev:'node prepare.js',dev:'vite --host 127.0.0.1',postdev:'node finish.js',start:'vite'};
  await manifest(dir,{scripts});
  const npm = await projectDevScript('a',dir);
  assert.equal(npm.command,'npm run dev');
  assert.equal(npm.detail,'predev: node prepare.js\ndev: vite --host 127.0.0.1\npostdev: node finish.js');
  await fs.writeFile(path.join(dir,'yarn.lock'),'');
  const yarn = await projectDevScript('a',dir);
  assert.equal(yarn.command,'yarn run dev');
  assert.notEqual(yarn.revision,npm.revision);
  await fs.writeFile(path.join(dir,'pnpm-lock.yaml'),'');
  assert.equal(await projectDevScript('a',dir),null);
  await manifest(dir,{scripts:{start:'node server.js'},packageManager:'pnpm@10.1.2+sha512.1234'});
  assert.equal((await projectDevScript('a',dir)).command,'pnpm run start');
  await manifest(dir,{scripts,packageManager:'npm@1;echo surprise'});
  assert.equal(await projectDevScript('a',dir),null);
  await manifest(dir,{scripts:{dev:'echo\u001b[2J'}});
  assert.equal(await projectDevScript('a',dir),null);
  await manifest(dir,{scripts:{build:'vite build'}});
  assert.equal(await projectDevScript('a',dir),null);
});

test('a stale or cross-project review sends no input and a live project terminal is preserved', async t => {
  const dir = await project(t);
  const original = {scripts:{dev:'node development.js'}};
  await manifest(dir,original);
  const {revision} = await projectDevScript('a',dir);
  const forbidden = () => assert.fail('Should not touch a terminal');
  const off = {open:forbidden, write:forbidden, close:forbidden};
  await assert.rejects(startProjectDevShell(off,'b',dir,revision,80,24,current),/changed/);
  await manifest(dir,{scripts:{...original.scripts,predev:'new-hook'}});
  await assert.rejects(startProjectDevShell(off,'a',dir,revision,80,24,current),/changed/);
  await manifest(dir,original);
  const busy = {...off,open:async () => { throw Error('A project shell is already open.'); }};
  await assert.rejects(startProjectDevShell(busy,'a',dir,revision,80,24,current),/already open/);
  const closed = [];
  const race = {...off,open:async () => {
    await manifest(dir,{scripts:{dev:'changed while terminal started'}});
    return {id:'new-session'};
  },close:id=>closed.push(id)};
  await assert.rejects(startProjectDevShell(race,'a',dir,revision,80,24,current),/changed/);
  assert.deepEqual(closed,['new-session']);
});

test('interactive chat shells close on a changed or unavailable checkout before returning the session', async t => {
  const dir = await project(t);
  const closed = [];
  const shells = {
    open: async (folder, cols, rows) => {
      assert.deepEqual([folder, cols, rows], [dir, 80, 24]);
      return {id:'fresh'};
    },
    close: async id => closed.push(id),
  };
  const start = checkout => startProjectShell(shells,dir,80,24,checkout);
  await assert.rejects(start(async () => dir + '-other'), /checkout changed/);
  await assert.rejects(start(async () => { throw Error('branch changed'); }), /branch changed/);
  assert.equal((await start(async () => dir)).id,'fresh');
  assert.equal((await start()).id,'fresh');
  assert.deepEqual(closed,['fresh','fresh']);
});

test('a chat checkout is verified again after terminal startup before any script input', async t => {
  const dir = await project(t);
  for (const change of ['branch','folder','window','unchanged','script']) {
    await manifest(dir,{scripts:{dev:'node development.js'}});
    const {revision} = await projectDevScript('a',dir);
    const events = [];
    const shells = {
      open: async () => { events.push('open'); return {id:'fresh'}; },
      write: async (id, input) => events.push(['write',id,input.data]),
      close: async id => events.push(['close',id]),
    };
    let closed = false;
    const checkWindow = () => { if (closed) throw Error('window closed'); };
    const checkout = async () => {
      assert.deepEqual(events,['open']);
      await new Promise(resolve => setImmediate(resolve));
      events.push('checked');
      if (change === 'branch') throw Error('branch changed');
      if (change === 'script') await manifest(dir,{scripts:{dev:'changed during checkout verification'}});
      if (change === 'window') closed = true;
      return change === 'folder' ? dir + '-other' : dir;
    };
    const launch = startProjectDevShell(shells,'a',dir,revision,80,24,checkWindow,checkout);
    if (change === 'unchanged') {
      assert.equal((await launch).id,'fresh');
      assert.deepEqual(events,['open','checked',['write','fresh','npm run dev\r']]);
    } else {
      await assert.rejects(launch,/changed|closed/);
      assert.deepEqual(events,['open','checked',['close','fresh']]);
    }
  }
});

test('the reviewed script starts a real loopback server in the project PTY', {skip:process.platform==='win32',timeout:25000}, async t => {
  const dir = await project(t);
  await manifest(dir,{scripts:{start:'node server.cjs'}});
  await fs.writeFile(path.join(dir,'server.cjs'),[
    "const server = require('node:http').createServer((_,res)=>res.end('ready'));",
    "server.listen(0,'127.0.0.1',()=>require('node:fs').writeFileSync('port',String(server.address().port)));",
  ].join('\n'));
  const python = path.resolve(__dirname,'../../.venv/bin/python');
  const shells = projectShells(python,['-m','chaathans.cli'],{...process.env,HOME:dir,SHELL:'/bin/sh'});
  try {
    const {revision} = await projectDevScript('a',dir);
    const session = await startProjectDevShell(shells,'a',dir,revision,80,24,current);
    assert.match(session.id,/^[a-f\d-]+$/);
    let port;
    for (let i=0;i<120&&!port;i++) {
      port = await fs.readFile(path.join(dir,'port'),'utf8').catch(()=>null);
      if (!port) await new Promise(resolve=>setTimeout(resolve,50));
    }
    assert.ok(port,'the reviewed server began listening');
    assert.equal(await (await fetch('http://127.0.0.1:'+port)).text(),'ready');
    await assert.rejects(startProjectDevShell(shells,'a',dir,revision,80,24,current),/already open/);
    assert.equal(await (await fetch('http://127.0.0.1:'+port)).text(),'ready');
    await shells.close(session.id);
    await assert.rejects(fetch('http://127.0.0.1:'+port));
  } finally { await shells.close(); }
});
