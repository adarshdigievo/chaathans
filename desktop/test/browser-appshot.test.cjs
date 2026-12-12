const test = require('node:test');
const assert = require('node:assert/strict');
const {websiteURL} = require('../app/website-browser.cjs');
const {browserShortcut} = require('../app/browser-shortcuts.cjs');
const {appshots, macCaptureError} = require('../app/appshots.cjs');

test('public website browsing excludes service addresses, embedded credentials and reserved names',()=>{
  const service='http://127.0.0.1:45001';
  assert.equal(websiteURL('https://example.org/docs?q=term',service).pathname,'/docs');
  for(const url of ['file:///tmp/test','https://127.0.0.1','https://[::1]','https://example.org:45001','http://example.org',
    'https://user@example.org','https://test.localhost','https://local','https://host.home.arpa']) assert.equal(websiteURL(url,service),null);
  assert.equal(websiteURL('wss://example.org/live',service),null);
  assert.equal(websiteURL('wss://example.org/live',service,true).protocol,'wss:');
});

test('scoped native guest shortcuts include native history, reload and the address field',()=>{
  const input=(key,flags={})=>browserShortcut({type:'keyDown',key,...flags});
  assert.equal(input('[',{meta:true}),'back'); assert.equal(input(']',{meta:true}),'forward');
  assert.equal(input('Left',{alt:true}),'back'); assert.equal(input('ArrowRight',{alt:true}),'forward');
  assert.equal(input('r',{control:true}),'reload');assert.equal(input('l',{meta:true}),'address');
  assert.equal(input('r'),null);
});

test('window choices identify the portal selection and distinguish unnamed alternatives', async t => {
  const oldType = process.env.XDG_SESSION_TYPE;
  process.env.XDG_SESSION_TYPE = 'wayland';
  t.after(() => {
    if (oldType === undefined) delete process.env.XDG_SESSION_TYPE;
    else process.env.XDG_SESSION_TYPE = oldType;
  });
  const sources = [{id:'window:1:0', name:''}, {id:'screen:9:0', name:'Monitor'}];
  const capture = appshots({desktopCapturer:{getSources:async () => sources}}, () => null);
  const choices = () => capture.listWindows().then(rows => rows.map(row => row.name));
  assert.deepEqual(await choices(), [process.platform === 'linux' ? 'Selected window' : 'Window']);
  sources.push({id:'window:2:0', name:'  '}, {id:'window:3:0', name:'Notes'});
  assert.deepEqual(await choices(), ['Window 1', 'Window 2', 'Notes']);
});

test('window choice lists titles without image pixels and grants one explicit requesting frame', async()=>{
  const frame={}, window={webContents:{mainFrame:frame}}, sources=[{id:'window:5:0',name:'Controlled fixture'}, {id:'screen:2:0',name:'Display'}];
  const capture=appshots({desktopCapturer:{async getSources(options){
    assert.deepEqual(options,{types:['window'],thumbnailSize:{width:0,height:0},fetchWindowIcons:false});return sources;
  }}},()=>window);
  const [selection,...other]=await capture.listWindows();
  assert.deepEqual(other,[]); assert.equal(selection.name,'Controlled fixture'); assert.notEqual(selection.id,sources[0].id);
  assert.throws(()=>capture.arm('unlisted'));
  const [second]=await capture.listWindows(); capture.arm(second.id);
  const grant=request=>{let result;capture.grant(request,value=>{result=value;});return result;};
  assert.deepEqual(grant({frame:{},userGesture:true,videoRequested:true}),{});
  const [third]=await capture.listWindows(); capture.arm(third.id);
  assert.deepEqual(grant({frame,userGesture:true,videoRequested:true}),{video:sources[0]});
  assert.deepEqual(grant({frame,userGesture:true,videoRequested:true}),{});
  const [fourth]=await capture.listWindows();capture.arm(fourth.id);capture.reset();
  assert.deepEqual(grant({frame,userGesture:true,videoRequested:true}),{});
});

test('macOS capture failure preserves the distinction between a selected window, a permission refusal and a cancelled picker',()=>{
  assert.match(macCaptureError(true,'granted').message,/system capture service/);
  assert.doesNotMatch(macCaptureError(true,'granted').message,/cancelled/);
  assert.match(macCaptureError(true,'denied').message,/Screen Recording access/);
  assert.match(macCaptureError(false,'granted').message,/picker was cancelled/);
});

test('closing or replacing the picker invalidates a window list still being fetched', async()=>{
  const requests=[];
  const capture=appshots({desktopCapturer:{getSources:()=>new Promise(done=>requests.push(done))}},()=>null);
  const source=[{id:'window:5:0',name:'Fixture'}];
  const first=capture.listWindows(), second=capture.listWindows();
  requests[1](source);
  const [choice]=await second;
  requests[0](source);
  assert.deepEqual(await first,[]);
  capture.arm(choice.id);
  const third=capture.listWindows();
  capture.reset();
  requests[2](source);
  assert.deepEqual(await third,[]);
});

test('a named Mac capture can be cancelled while the OS revalidates the window', {skip:process.platform!=='darwin'},async()=>{
  let finishLookup;
  const lookup=new Promise(done=>{finishLookup=done;});
  const source=[{id:'window:5:0',name:'Fixture'}];
  let first=true;
  const capture=appshots({desktopCapturer:{getSources:()=>{
    if (first) { first=false; return Promise.resolve(source); }
    return lookup;
  }}},()=>null);
  const [choice]=await capture.listWindows();
  const running=capture.captureMac(false,choice.id);
  await assert.rejects(capture.captureMac(false,'unlisted'),/Finish the open window picker first/);
  capture.reset();
  finishLookup([]);
  await assert.rejects(running,{name:'AbortError'});
  await assert.rejects(capture.captureMac(false,choice.id),/Choose a window again/);
});

test('tab sharing prepares a stable folder across updates and opens only supported browser managers', async (t) => {
  const fs = require('node:fs/promises');
  const os = require('node:os');
  const path = require('node:path');
  const {createTabExtension} = require('../app/tab-extension.cjs');
  const userData = await fs.mkdtemp(path.join(os.tmpdir(), 'Chaathans tab extension '));
  t.after(()=>fs.rm(userData, {recursive:true,force:true}));
  const opened = [];
  const helper = createTabExtension({app:{getPath:()=>userData},shell:{openPath:async folder=>{opened.push(folder);return '';}},packaged:false});
  const [folder, concurrent] = await Promise.all([helper.prepare(),helper.prepare()]);
  assert.equal(folder,concurrent);
  const manifest = JSON.parse(await fs.readFile(path.join(folder,'manifest.json')));
  assert.equal(manifest.manifest_version,3);
  assert.deepEqual(manifest.permissions,['activeTab','scripting']);
  await fs.access(path.join(folder,manifest.action.default_popup));
  await fs.access(path.join(folder,manifest.icons['128']));
  const file = path.join(folder,'popup.js');
  const original = await fs.readFile(file);
  await fs.writeFile(file,'previous release');
  assert.equal(await helper.prepare(),folder);
  assert.deepEqual(await fs.readFile(file),original);
  await helper.showFolder();
  assert.deepEqual(opened,[folder]);
  await assert.rejects(helper.openManager('file:///untrusted'),/Choose Chrome, Edge or Brave/);
});
