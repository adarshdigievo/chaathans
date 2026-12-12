const {test} = require('node:test');
const assert = require('node:assert/strict');
const {mkdtempSync,readFileSync,readdirSync,rmSync} = require('node:fs');
const {join} = require('node:path');
const {tmpdir} = require('node:os');
const {agentBrowser} = require('../app/agent-browser.cjs');
const {localCredentials} = require('../app/local-sign-in.cjs');

test('a browser request can only be consumed once by its active chat and live run', async () => {
  const url = 'https://example.org/';
  const request = {id:'job1',action:'open',chat_id:'first',url,expires_at:Date.now()/1000+40};
  const replies = [], shows = [];
  let active = true;
  const broker = agentBrowser({hostOrigin:'http://127.0.0.1:43107',
    post:async (route,body)=>{
      if (route.endsWith('/next')) return {request:{...request}};
      if (route.endsWith('/active')) return {active};
      replies.push(body);
    },
    window:()=>({isDestroyed:()=>false,webContents:{send:(_name,body)=>shows.push(body)}}),
    website:()=>({agentGuest:()=>({url,contents:{getTitle:()=>'Example'}})}),
  });
  broker.setScope('other');
  await broker.claim();
  assert.equal(shows.length,0);
  assert.equal(replies.pop().ok,false);
  broker.setScope('first');
  await broker.claim();
  assert.equal(shows.length,1);
  assert.equal(await broker.accept('job1'),true);
  assert.equal(await broker.accept('job1'),false);
  await broker.ready('job1');
  assert.deepEqual(replies.pop(),{ok:true,url,title:'Example'});
  assert.equal(await broker.accept('job1'),false);
  await broker.claim();
  active=false;
  assert.equal(await broker.accept('job1'),false);
  assert.equal(replies.pop().ok,false);
});

test('development sign-in uses exact project and origin and can be forgotten', () => {
  const directory = mkdtempSync(join(tmpdir(),'chaathans-sign-in-'));
  try {
    const safe = {isEncryptionAvailable:()=>false};
    const logins = localCredentials(directory,safe);
    const project = 'a'.repeat(32), origin='http://localhost:3000', pair={username:'test',password:'fixture'};
    logins.set(project,origin,pair,false);
    assert.deepEqual(logins.get(project,origin),pair);
    assert.equal(logins.get(project,'http://localhost:3001'),null);
    assert.equal(logins.get('b'.repeat(32),origin),null);
    assert.deepEqual(readdirSync(directory),[]);
    assert.throws(()=>logins.set(project,origin,pair,true),/Secure storage/);
    const secure = {isEncryptionAvailable:()=>true,getSelectedStorageBackend:()=>'keychain',
      encryptString:()=>Buffer.from('opaque'),decryptString:()=>JSON.stringify(pair)};
    const saved = localCredentials(directory,secure);
    saved.set(project,origin,pair,true);
    assert.deepEqual(readFileSync(join(directory,readdirSync(directory)[0])),Buffer.from('opaque'));
    assert.deepEqual(localCredentials(directory,secure).get(project,origin),pair);
    saved.set(project,origin,null,false);
    assert.equal(saved.get(project,origin),null);
    assert.deepEqual(readdirSync(directory),[]);
  } finally {rmSync(directory,{recursive:true,force:true});}
});
