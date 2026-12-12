// The Node smoke runner owns this temporary profile until Electron has exited.
const assert = require('node:assert/strict');
const http = require('node:http');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');
const {app, BrowserWindow, session, WebContentsView} = require('electron');
const {agentBrowser} = require('../app/agent-browser.cjs');
const {createPreview} = require('../app/preview.cjs');
const {websiteBrowser} = require('../app/website-browser.cjs');

function fail(error) {
  console.error(error);
  app.exit(1);
}
process.on('uncaughtException', fail);
process.on('unhandledRejection', fail);
app.setPath('userData', process.argv[2]);
if (process.platform === 'darwin') app.setActivationPolicy('prohibited');

async function run() {
  let repaired = false, repairedAssets = false, signInPosts = 0;
  let scriptHadCookie = false, mapHadCredentials = false, mapReads = 0;
  const assetsPath = join(__dirname,'../test/fixtures/mapped-preview/assets');
  const checkout = readFileSync(join(assetsPath,'checkout.js'),'utf8');
  const checkoutMap = readFileSync(join(assetsPath,'checkout.js.map'),'utf8');
  const server = http.createServer((request, response) => {
    switch (new URL(request.url,'http://localhost').pathname) {
      case '/':
        response.writeHead(200,{'content-type':'text/html'});
        return response.end('<h1>Checkout</h1>\n\n<script>'+checkout.replace('checkout.js.map',
          'data:application/json;base64,'+Buffer.from(checkoutMap).toString('base64'))+'\n</script>');
      case '/mapped':
      case '/header-map':
      case '/inline-map':
      case '/broken-map': {
        const name = {'/mapped':'checkout','/header-map':'header','/inline-map':'inline','/broken-map':'broken'}[request.url];
        response.writeHead(200,{'content-type':'text/html','set-cookie':'preview_fixture=active; Path=/; SameSite=Lax'});
        return response.end('<h1>Checkout</h1><script src="/assets/'+name+'.js?session=private-script-marker"></script>');
      }
      case '/assets/checkout.js':
      case '/assets/inline.js':
      case '/assets/header.js':
      case '/assets/broken.js':
        if (request.headers.cookie?.includes('preview_fixture=')) scriptHadCookie = true;
        response.writeHead(200,{'content-type':'application/javascript',
          ...(request.url.startsWith('/assets/header') ? {SourceMap:'checkout.js.map'} : {})});
        if (request.url.startsWith('/assets/header')) return response.end(checkout.replace('//# sourceMappingURL=checkout.js.map',''));
        if (request.url.startsWith('/assets/inline')) return response.end(checkout.replace('checkout.js.map',
          'data:application/json;base64,'+Buffer.from(checkoutMap).toString('base64')));
        return response.end(request.url.startsWith('/assets/broken') ? checkout.replace('checkout.js.map','bad.map') : checkout);
      case '/assets/checkout.js.map':
      case '/assets/bad.map':
        mapReads++;
        if (request.headers.cookie || request.headers.authorization || request.headers.referer) mapHadCredentials = true;
        response.writeHead(200,{'content-type':'application/json'});
        return response.end(request.url.includes('bad.map') ? '{malformed map' : checkoutMap);
      case '/entry':
        response.writeHead(302,{location:'/report?session=fixture-only#main'});
        return response.end();
      case '/report':
        response.writeHead(200,{'content-type':'text/html'});
        return response.end(`<!doctype html><title>Daily export</title><h1>Export queue</h1>
          <a href="/archive">Archives</a><input type="submit" value="Run export">
          <button style="visibility:hidden">Retired action</button>
          <input aria-label="Filter" value="private editable value"><form><input type=password value="private password"></form>
          <main></main><script>fetch('/result').then(r=>r.text()).then(label=>{
            const h=document.createElement('h2'); h.textContent=label; document.querySelector('main').append(h);
            history.replaceState(null,'','/report/ready?session=fixture-only#finished');
          })</script>`);
      case '/result':
        return setTimeout(()=>response.end('Queue ready'),1200);
      case '/gone':
        response.writeHead(404,{'content-type':'text/html'});
        return response.end('<h1>Missing export</h1>');
      case '/health':
        response.writeHead(repaired ? 200 : 503,{'content-type':'text/html'});
        return response.end(repaired ? '<h1>Ready</h1>' : '<h1>Starting</h1>');
      case '/resources':
        response.writeHead(200,{'content-type':'text/html'});
        return response.end(`<!doctype html><title>Build status</title>
          <link rel="stylesheet" href="/private-style/one.css?draft=fixture">
          <link rel="stylesheet" href="/private-style/two.css?draft=fixture">
          <h1>Asset diagnostics</h1><button id="retry">Retry data</button><button id="next">Next view</button>
          <script>const update=async()=>{
            const r=await fetch('/private-report?ticket=fixture',{cache:'no-store'});
            await r.text();document.querySelector('h1').textContent=r.ok?'Data recovered':'Data unavailable';
          };document.querySelector('#retry').onclick=update;
          document.querySelector('#next').onclick=()=>{history.pushState(null,'','/views/next');document.querySelector('h1').textContent='Next view';};
          console.error('private console detail');
          if (!${repairedAssets}) {
            setTimeout(()=>{throw new Error('sensitive exception marker')},0);
            Promise.reject(new Error('fixture rejection detail'));
          }
          update();</script>`);
      case '/board':
        response.writeHead(200,{'content-type':'text/html'});
        return response.end(`<!doctype html><title>Build queue</title><h1>Build queue</h1>
          <form id="schedule"><label>Build label<input disabled type="text" id="label"></label>
            <label>Weight in kg<input type="number" step="any" id="weight"></label>
            <input type="hidden" name="authenticity_token" value="fixture-secret">
            <button>Schedule build</button></form>
          <label><input type="checkbox" id="notify">Notify team</label>
          <button disabled>Paused build</button><button>Duplicate</button><button>Duplicate</button>
          <form id="credentials"><input type="password" aria-label="Dev password">
            <input type="number" aria-label="One-time code" autocomplete="one-time-code">
            <input type="text" aria-label="Account note"><button type="button">Update account</button></form>
          <div id="shadow"></div><h2 id="status"></h2>
          <script>
            const root=document.querySelector('#shadow').attachShadow({mode:'open'});
            root.innerHTML='<button aria-label="Expand details">+</button>';
            root.querySelector('button').onclick=()=>document.querySelector('#status').textContent='Detailed build';
            let draft='',count=0;
            setTimeout(()=>document.querySelector('#label').disabled=false,300);
            document.querySelector('#label').oninput=e=>draft=e.target.value;
            document.querySelector('#schedule').onsubmit=e=>{
              e.preventDefault(); if(draft==='Release <preview>') {
                count++;setTimeout(()=>document.querySelector('#status').textContent='Scheduled '+count,150);
              }
            };
          </script>`);
      case '/private-style/one.css':
      case '/private-style/two.css':
        response.writeHead(repairedAssets ? 200 : 404,{'content-type':'text/css','cache-control':'no-store'});
        return response.end('');
      case '/private-report':
        response.writeHead(repairedAssets ? 200 : 503,{'content-type':'text/plain','cache-control':'no-store'});
        return response.end('private response body');
      case '/admin':
        if (request.headers.cookie !== 'fixture_session=active') {
          response.writeHead(302,{location:'/login'});
          return response.end();
        }
        response.writeHead(200,{'content-type':'text/html'});
        return response.end('<title>Local admin</title><h1>Export administration</h1><button>Sign out</button>');
      case '/login':
        response.writeHead(200,{'content-type':'text/html'});
        return response.end('<form method="post" action="/session"><input required type="email" name="email"><input required type="password" name="password"><button>Sign in</button></form>');
      case '/session': {
        if (request.method !== 'POST') {
          response.writeHead(405);
          return response.end();
        }
        signInPosts++;
        let body = '';
        request.on('data',chunk=>{body+=chunk;});
        return request.on('end',()=>{
          const form = new URLSearchParams(body);
          if (form.get('email') === 'tester@example.org' && form.get('password') === 'fixture-only') {
            response.writeHead(303,{location:'/admin','set-cookie':'fixture_session=active; HttpOnly; SameSite=Strict; Path=/'});
          } else response.writeHead(401);
          response.end();
        });
      }
      case '/archive':
        response.writeHead(200,{'content-type':'text/html'});
        return response.end('<title>Archives</title><h1>Archives</h1>');
      default:
        response.writeHead(404);
        return response.end();
    }
  });
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  const hostOrigin='http://127.0.0.1:1';
  const window=new BrowserWindow({show:false,width:900,height:700});
  const preview=createPreview(window,hostOrigin,{session,WebContentsView});
  // Real Chromium navigation and origin isolation, with synthetic HTTPS responses.
  // Each temporary website session answers every request locally.
  const sessions = new WeakSet();
  const fixtureSessions = {fromPartition(name) {
    const partition = session.fromPartition(name);
    if (sessions.has(partition)) return partition;
    sessions.add(partition);
    partition.protocol.handle('https', request => {
      const url = new URL(request.url);
      const html = url.pathname === '/redirect' ? '<meta http-equiv="refresh" content="0;url=https://users.example.org/profile">' :
        url.hostname === 'users.example.org' ? '<h1>Another account</h1><button>Account controls</button>' :
        '<h1>Report library</h1><a href="/archive">Open archive</a><iframe src="https://users.example.org/profile"></iframe>';
      return new Response(html,{headers:{'Content-Type':'text/html'}});
    });
    return partition;
  }};
  const website=websiteBrowser(window,hostOrigin,{session:fixtureSessions,WebContentsView});
  const bounds={x:0,y:0,width:720,height:480};
  const replies=[];
  let request, sequence=0, loseNextReceipt=false, duringActiveCheck, runIsActive=true;
  const broker=agentBrowser({window:()=>window,hostOrigin,preview:()=>preview,website:()=>website,
    credentials:{get:(project,site)=>project==='report project' && site===origin
      ? {username:'tester@example.org',password:'fixture-only'} : null},
    post:async(route,body)=>{
      if(route.endsWith('/next')) return {request};
      if(route.endsWith('/active')) {
        const beforeReply = duringActiveCheck;
        duringActiveCheck = null;
        await beforeReply?.();
        return {active:runIsActive};
      }
      if(loseNextReceipt) { loseNextReceipt=false; throw Error('Fixture connection lost'); }
      replies.push(body);
    }
  });
  broker.setScope('report chat');
  async function browserAction(action,target,waitFor,onReady,prepare,fields = {}) {
    const before=replies.length;
    request={id:String(++sequence),action,url:target,chat_id:'report chat',project_id:'report project',
      expires_at:Date.now()/1000+45,wait_for:waitFor,...fields};
    await broker.claim();
    if(replies.length>before) return replies[before];
    assert.equal(await broker.accept(request.id),true);
    if (prepare) await prepare();
    else await preview.set({url:target,revision:sequence,bounds});
    const finished=broker.ready(request.id);
    await onReady?.();
    await finished;
    await broker.claim(false);
    assert.equal(replies.length,before+1);
    return replies[before];
  }
  const inspect=(target,waitFor,onReady,prepare)=>browserAction('inspect',target,waitFor,onReady,prepare);
  try {
    const mapped = await inspect(origin+'/mapped','Checkout');
    assert.equal(mapped.uncaught_errors,1);
    const frames = mapped.error_traces?.[0]?.frames;
    assert.ok(scriptHadCookie && mapReads > 0);
    assert.equal(mapHadCredentials,false);
    assert.deepEqual(frames?.slice(0,2),[
      {source:'src/Checkout.ts',line:3,column:24,mapped:true,function:'calculateTotal'},
      {source:'src/Checkout.ts',line:8,column:3,mapped:true,function:'submitOrder'},
    ]);
    for (const route of ['header-map','inline-map','']) {
      const result = await inspect(origin+'/'+route,'Checkout');
      assert.deepEqual(result.error_traces?.[0]?.frames?.slice(0,2),frames.slice(0,2),route);
    }
    const fallback = await inspect(origin+'/broken-map','Checkout');
    assert.equal(fallback.uncaught_errors,1);
    assert.equal(fallback.error_traces?.[0]?.frames[0]?.source,'assets/broken.js');
    assert.equal(fallback.error_traces[0].frames[0].mapped,false);
    assert.doesNotMatch(JSON.stringify([mapped,fallback]),/private-script-marker|private diagnostic detail|Source-content marker|sourcesContent/);
    console.log('Passed bundled TypeScript stack mapping, malformed-map generated fallback and diagnostic redaction.');
    const reserve = http.createServer();
    await new Promise(resolve=>reserve.listen(0,'127.0.0.1',resolve));
    const port = reserve.address().port;
    await new Promise(resolve=>reserve.close(resolve));
    let documentRequests = 0;
    const late = http.createServer((req,res)=>{
      if (req.url === '/app') documentRequests++;
      res.writeHead(200,{'content-type':'text/html'});
      res.end('<title>Late listener</title><h1>Development server ready</h1>');
    });
    const lateUrl = 'http://127.0.0.1:'+port+'/app';
    const start = setTimeout(()=>late.listen(port,'127.0.0.1'),500);
    try {
      const opened = await browserAction('open',lateUrl,null,null,null,{wait_for_server:true});
      assert.equal(opened.ok,true,opened.error);
      assert.equal(opened.url,lateUrl);
      assert.equal(opened.title,'Late listener');
      assert.equal(documentRequests,1);
    } finally {
      clearTimeout(start);
      late.closeAllConnections();
      if (late.listening) await new Promise(resolve=>late.close(resolve));
    }
    let navigated = false;
    const unexpectedNavigation = ()=>{navigated=true;};
    const missed = await browserAction('open',lateUrl,null,null,unexpectedNavigation,{wait_for_server:true});
    assert.match(missed.error,/within eight seconds/);
    assert.equal(navigated,false);
    const switchedDuringStartup = setTimeout(()=>broker.setScope('other chat'),200);
    try {
      const cancelled=await browserAction('open',lateUrl,null,null,unexpectedNavigation,{wait_for_server:true});
      assert.match(cancelled.error,/chat is no longer open/);
      assert.equal(navigated,false);
    } finally { clearTimeout(switchedDuringStartup); broker.setScope('report chat'); }
    const runStopped = setTimeout(()=>{runIsActive=false;},150);
    try {
      const ended=await browserAction('open',lateUrl,null,null,unexpectedNavigation,{wait_for_server:true});
      assert.match(ended.error,/request has ended/);
      assert.equal(navigated,false);
    } finally { clearTimeout(runStopped); runIsActive=true; }
    const listeningButUnavailable = await browserAction('open',origin+'/health',null,null,null,{wait_for_server:true});
    assert.match(listeningButUnavailable.error,/HTTP 503/);
    const forbidden = await browserAction('open','https://reports.example.org',null,null,unexpectedNavigation,{wait_for_server:true});
    assert.match(forbidden.error,/local preview/);
    assert.equal(navigated,false);
    console.log('Passed delayed local server startup, actual page navigation, bounded timeout, switching chats before startup and public target rejection.');
    const redirected=await inspect(origin+'/entry','Queue ready');
    assert.equal(redirected.ok,true,redirected.error);
    assert.equal(redirected.url,origin+'/report/ready');
    assert.deepEqual(redirected.headings,['Export queue','Queue ready']);
    assert.ok(redirected.controls.includes('Archives'));
    assert.ok(redirected.controls.includes('Run export'));
    assert.doesNotMatch(JSON.stringify(redirected),/Retired action|private editable value|private password|session=|#finished/);
    const liveDocument = await inspect(preview.navigation().url,'Queue ready',null,async()=>{});
    assert.deepEqual(liveDocument,redirected);
    const redirectedFill = await browserAction('fill',redirected.url,null,null,async()=>{},
      {role:'textbox',name:'Filter',text:'Active exports'});
    assert.equal(redirectedFill.performed,true,redirectedFill.error);
    assert.doesNotMatch(JSON.stringify(redirectedFill),/session=|#finished|Active exports/);
    const preservedAlias = await inspect(redirected.url,'Queue ready',null,async()=>{});
    assert.equal(preservedAlias.ok,true,preservedAlias.error);
    assert.deepEqual(preservedAlias.headings,redirected.headings);
    const redirectedContents = preview.agentGuest(preview.navigation().url).contents;
    const changedWhileAccepting = await inspect(redirected.url,'Queue ready',null,
      ()=>redirectedContents.executeJavaScript("history.pushState(null,'','?session=other#finished')"));
    assert.match(changedWhileAccepting.error,/preview changed/);
    assert.match((await inspect(redirected.url,null,null,async()=>{})).error,/inspected page changed/);
    const staleAlias = await browserAction('fill',redirected.url,null,null,async()=>{},
      {role:'textbox',name:'Filter',text:'Late edit'});
    assert.match(staleAlias.error,/inspect the exact local preview/);
    console.log('Passed 302, delayed HTTP fetch, SPA route change, native control names and private field filtering.');
    const failed=await inspect(origin+'/gone');
    assert.match(failed.error,/HTTP 404/);
    const unavailable=await inspect(origin+'/health');
    assert.match(unavailable.error,/HTTP 503/);
    assert.equal(preview.navigation().status,503);
    repaired=true;
    const retried=await inspect(origin+'/health');
    assert.deepEqual(retried.headings,['Ready']);
    assert.equal(preview.navigation().status,200);
    const assets = await inspect(origin+'/resources','Data unavailable');
    assert.deepEqual(assets.resource_failures?.sort((a,b)=>a.type.localeCompare(b.type)),[
      {type:'fetch',status:503,count:1},{type:'link',status:404,count:2}]);
    assert.equal(assets.uncaught_errors,2);
    assert.equal(assets.document_error_lines?.length,2);
    assert.ok(assets.document_error_lines.every(n=>Number.isInteger(n) && n > 1));
    assert.doesNotMatch(JSON.stringify(assets),/private-|ticket=|draft=|private console|private response|sensitive exception|fixture rejection/);
    repairedAssets=true;
    const document=preview.agentGuest(origin+'/resources').contents;
    await document.executeJavaScript('document.querySelector("#retry").click()');
    const retry=await inspect(origin+'/resources','Data recovered',null,async()=>{});
    assert.deepEqual(retry.resource_failures,[{type:'link',status:404,count:2}]);
    await document.executeJavaScript('document.querySelector("#next").click()');
    const nextRoute=await inspect(origin+'/resources','Next view',null,async()=>{});
    assert.equal(nextRoute.resource_failures,undefined);
    assert.equal(nextRoute.uncaught_errors,undefined);
    const repairedPage=await inspect(origin+'/resources','Data recovered');
    assert.equal(repairedPage.resource_failures,undefined);
    assert.equal(repairedPage.uncaught_errors,undefined);
    console.log('Passed private local diagnostics: two stylesheet 404s, one fetch 503, successful retry, SPA navigation and clean reload.');
    const recovered=await inspect(origin+'/archive');
    assert.deepEqual(recovered.headings,['Archives']);
    const switched=await inspect(origin+'/report','Queue ready',async()=>{
      await delay(120);
      broker.setScope('other chat');
    });
    assert.deepEqual(switched,{ok:false,error:'The originating chat is no longer open.'});
    broker.setScope('report chat');
    const started=Date.now();
    const timedOut=await inspect(origin+'/archive','Missing heading');
    assert.match(timedOut.error,/did not appear/);
    assert.ok(Date.now()-started<14000);
    const next=await inspect(origin+'/archive','Archives');
    assert.deepEqual(next.headings,['Archives']);
    assert.equal(window.isVisible(),false);
    console.log('Passed HTTP 404, 503 recovery at the same address, switching chats mid-wait, bounded missing-label timeout and a subsequent inspection.');
    const signedIn = await browserAction('sign_in',origin+'/admin');
    assert.deepEqual(signedIn,{ok:true,url:origin+'/admin',title:'Local admin',authenticated:true});
    const admin = await inspect(origin+'/admin','Export administration',null,async()=>{});
    assert.deepEqual(admin.controls,['Sign out']);
    const repeated = await browserAction('sign_in',origin+'/admin',null,null,async()=>{});
    assert.match(repeated.error,/already signed in/);
    assert.equal(signInPosts,1);
    assert.doesNotMatch(JSON.stringify([signedIn,admin,repeated]),/tester@example|fixture_session|fixture-only/);
    console.log('Passed local fixture sign-in via a protected route, post-authentication inspection, and repeat sign-in without another POST.');
    const boardUrl = origin+'/board';
    const stay = async()=>{};
    const control = (action,role,name,options={})=>browserAction(action,options.url||boardUrl,null,options.onReady,
      options.prepare || stay,{role,name,...(action === 'fill' ? {text:options.text} : {})});
    const board = await inspect(boardUrl,'Build label');
    assert.equal(board.ok,true,board.error);
    assert.ok(board.targets.some(t=>t.role==='textbox' && t.name==='Build label'));
    assert.ok(board.targets.some(t=>t.role==='button' && t.name==='Expand details'));
    assert.deepEqual(board.targets.map(t=>t.name).sort(),['Build label','Expand details','Notify team','Schedule build','Weight in kg']);
    const numeric = await inspect(boardUrl,'Weight in kg',null,stay);
    assert.ok(numeric.targets.some(t=>t.role==='spinbutton' && t.name==='Weight in kg'));
    const boardGuest = preview.agentGuest(boardUrl).contents;
    const weight = () => boardGuest.executeJavaScript("document.querySelector('#weight').value");
    for (const text of ['2.5','-1','0','']) {
      const reply = await control('fill','spinbutton','Weight in kg',{text});
      assert.equal(reply.performed,true,reply.error);
      assert.equal(await weight(),text);
    }
    await control('fill','spinbutton','Weight in kg',{text:'2.5'});
    assert.match((await control('fill','spinbutton','Weight in kg',{text:'abc'})).error,/finite number/);
    assert.equal(await weight(),'2.5');
    assert.match((await control('fill','spinbutton','One-time code',{text:'123'})).error,/private form/);
    const filled = await control('fill','textbox','Build label',{text:'Release <preview>'});
    assert.equal(filled.performed,true,filled.error);
    assert.doesNotMatch(JSON.stringify(filled),/Release <preview>|fixture-secret/);
    loseNextReceipt=true;
    const submitted = await control('click','button','Schedule build',{onReady:()=>broker.ready(request.id)});
    assert.equal(submitted.performed,true,submitted.error);
    const scheduleReceipt=await browserAction('inspect',boardUrl,undefined,null,stay,{wait_for_heading_prefix:'Scheduled '});
    assert.ok(scheduleReceipt.headings?.includes('Scheduled 1'));
    assert.ok((await control('click','button','Expand details')).headings.includes('Detailed build'));
    assert.equal((await control('click','checkbox','Notify team')).performed,true);
    assert.equal((await control('fill','textbox','Build label',{text:''})).performed,true);
    assert.match((await control('click','button','Duplicate')).error,/Several controls/);
    assert.match((await control('click','button','Paused build')).error,/disabled/);
    assert.match((await control('click','button','Missing')).error,/No matching/);
    const relabeled = await control('click','button','Schedule build',{prepare:async()=>{
      duringActiveCheck = ()=>boardGuest.executeJavaScript("document.querySelector('#schedule button').textContent='Discard build'");
    }});
    assert.match(relabeled.error,/No matching/);
    await boardGuest.executeJavaScript("document.querySelector('#schedule button').textContent='Schedule build'");
    assert.match((await control('click','button','Update account')).error,/private form/);
    assert.match((await control('fill','textbox','Account note',{text:'should not be written'})).error,/private form/);
    assert.match((await control('fill','textbox','Dev password',{text:'synthetic'})).error,/private form/);
    assert.match((await inspect(boardUrl,'Dev password',null,stay)).error,/did not appear/);
    assert.match((await control('click','button','Expand details',{url:origin+'/archive'})).error,/exact local preview/);
    assert.match((await control('click','button','Expand details',{url:'https://reports.example.org'})).error,/current local preview/);
    const stale = await control('click','button','Schedule build',{prepare:()=>preview.set({url:boardUrl,revision:++sequence,bounds})});
    assert.match(stale.error,/preview (?:changed|is no longer available)/);
    assert.equal(window.isVisible(),false);
    console.log('Passed accessible Chromium fill, click, checkbox, shadow DOM, delayed result, lost delivery, stale document, duplicate and credential-form refusals.');
    const site = 'https://reports.example.org';
    const destination = 'https://users.example.org/profile';
    async function openWebsite(url, profile = 'private') {
      await website.command({action:'open',url,profile});
      await website.command({action:'bounds',bounds});
    }
    const publicPage = await inspect(site+'/reports','Open archive',null,()=>openWebsite(site+'/reports'));
    assert.equal(publicPage.ok,true,publicPage.error);
    assert.deepEqual(publicPage.headings,['Report library']);
    assert.deepEqual(publicPage.controls,['Open archive']);
    const crossOrigin = await inspect(site+'/redirect',null,null,async()=>{
      await openWebsite(site+'/redirect');
      const deadline = Date.now()+6000;
      while (website.state().url !== destination && Date.now() < deadline) await delay(25);
      assert.equal(website.state().url,destination);
    });
    assert.match(crossOrigin.error,/changed origin/);
    assert.doesNotMatch(JSON.stringify(crossOrigin),/Another account|Account controls/);
    const explicit = await inspect(destination,'Another account',null,async()=>{});
    assert.deepEqual(explicit.headings,['Another account']);
    await openWebsite(site+'/reports','saved');
    const deadline = Date.now()+6000;
    while (!website.state().url && Date.now()<deadline) await delay(25);
    assert.equal(website.state().url,site+'/reports');
    assert.equal(website.agentGuest(site+'/reports'),null);
    assert.equal(window.isVisible(),false);
    console.log('Passed public guest inspection, embedded frame exclusion, cross-origin redirect boundary, explicit destination and saved-profile isolation.');
  } finally {
    preview.close();
    website.close();
    window.destroy();
    server.closeAllConnections();
    await new Promise(resolve=>server.close(resolve));
  }
}

app.whenReady().then(run).then(()=>app.exit(0), fail);
