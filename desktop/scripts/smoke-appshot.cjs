const assert = require('node:assert/strict');
const {execFile} = require('node:child_process');
const {promisify} = require('node:util');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const {macCaptureError} = require('../app/appshots.cjs');
const { _electron, expect } = require(require.resolve('@playwright/test',{paths:[path.resolve(__dirname,'../../ui')]}));

async function nativeWindowShot(app, destination) {
  const id=await app.evaluate(({app,BrowserWindow})=>{
    const w=BrowserWindow.getAllWindows()[0];app.focus({steal:true});w.show();w.moveTop();w.focus();
    return w.getMediaSourceId().split(':')[1];
  });
  let last;
  for(let attempt=0;attempt<3;attempt++) {
    await new Promise(done=>setTimeout(done,200*(attempt+1)));
    try {await promisify(execFile)('/usr/sbin/screencapture',['-x','-o','-l'+id,destination]);return;}
    catch(e){last=e;}
  }
  throw last;
}
async function run() {
  const offscreen = process.env.CHAATHANS_TEST_OFFSCREEN === '1';
  if (offscreen && (process.env.CHAATHANS_BROWSER_SHOTS || process.env.CHAATHANS_REQUIRE_OS_CAPTURE)) {
    throw Error('Native window screenshots require a visible test run.');
  }
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'Chaathans capture smoke '));
  const site = http.createServer((_req,res)=>{
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});
    res.end('<title>Example development site</title><h1>Coverage dashboard</h1><button>Filter results</button><a href="/report">Open report</a>');
  });
  await new Promise(done=>site.listen(0,'127.0.0.1',done));
  const local = 'http://127.0.0.1:' + site.address().port + '/';
  let app;
  try {
    const root=path.resolve(__dirname,'../..');
    const sampleDir=path.join(dir,'Juniper SDK');
    await fs.mkdir(sampleDir);
    const seed = [
      'from chaathans.store import Store',
      'from pathlib import Path',
      'import sys',
      's=Store(Path(sys.argv[1]))',
      'p=s.add("project", name="Juniper SDK",path=sys.argv[2],provider=None)',
      'c=s.add("chat",title="Check the transport retry guide",project_id=p["id"],archived=False,origin="user",author="You")',
      's.add("message",chat_id=c["id"],role="user",content="Check that our retry guide agrees with the transport tests.")',
      's.add("message",chat_id=c["id"],role="assistant",content="The transport makes up to three attempts. The guide now distinguishes retryable responses from authentication errors. Review the examples in the browser before merging.")',
      's.add("chat",title="Compare timeout coverage",project_id=p["id"],archived=False,origin="user")',
      'print(c["id"])',
    ].join('\n');
    const seeded=await promisify(execFile)(path.join(root,'.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python'),['-c',seed,dir,sampleDir],{cwd:root});
    const chatId=seeded.stdout.trim();
    const executablePath=process.argv[2];
    app = await _electron.launch({executablePath:executablePath || require('electron'),args:executablePath?[]:[path.resolve(__dirname,'..')],
      chromiumSandbox:true,timeout:45000,env:{...process.env,CHAATHANS_AGENT_UPDATE_CHECKS:'0',CHAATHANS_DATA_DIR:dir}});
    console.log('Desktop process launched.');
    const page=await app.firstWindow({timeout:45000});
    page.setDefaultTimeout(12000);
    await page.getByRole('button',{name:'Open a surface',exact:true}).waitFor();
    await page.evaluate(id=>{location.hash='#/chat?id='+id;},chatId);
    await page.getByRole('textbox',{name:'Message',exact:true}).waitFor();
    console.log('Disposable chat opened.');
    const switchTo=async name=>{
      await page.getByRole('button',{name:/^(Open a surface|Switch surface)$/}).click();
      await page.getByRole('menuitem',{name,exact:true}).click();
    };
    const panel=page.getByRole('complementary',{name:'Inspector'});
    // Deterministic test domains. Requests are answered by the mock origin in this guest's own session.
    await app.evaluate(({app})=>{
      app.on('session-created',session=>{
        session.protocol.handle('https',request=>{
          const path=new URL(request.url).pathname;
          if(path==='/redirect') return new Response(null,{status:302,headers:{location:'https://example.org/navigated'}});
          return new Response(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
            <title>Fixture ${path}</title><style>*{box-sizing:border-box}body{margin:0;background:#fdfcf8;color:#26352f;font:14px/1.55 system-ui,sans-serif}header{padding:17px 22px;border-bottom:1px solid #dcdfd5;font:600 15px system-ui;display:flex;align-items:center;gap:10px}header b{font:italic 700 17px Georgia,serif;color:#116450}header span{margin-left:auto;font-size:11px;color:#526358}main{max-width:640px;margin:0 auto;padding:26px 22px}small,footer{font-size:11px;color:#59675e}h1{font:500 clamp(29px,7vw,42px)/1.06 Georgia,serif;letter-spacing:-.04em;margin:10px 0 13px}p{margin:0 0 17px}h2{font-size:16px;margin:20px 0 8px}pre{font:12px/1.6 ui-monospace,monospace;white-space:pre-wrap;padding:12px;background:#edf2e9;border-left:3px solid #508e72}table{width:100%;border-collapse:collapse;font-size:12px}td,th{text-align:left;padding:7px 0;border-bottom:1px solid #dce0d6}td:last-child,th:last-child{text-align:right}footer{margin-top:22px}</style>
            <header><b>Juniper</b>Developer guide<span>SDK 1.4</span></header><main><small>Reference &nbsp; / &nbsp; Transport</small><h1>Retry behavior</h1>
            <p>The client retries transient failures while keeping the original operation ID. Each request gets up to three attempts.</p>
            <h2>Client configuration</h2><pre>transport = Transport(
    max_attempts=3,
    backoff="exponential",
)</pre><h2>Retryable responses</h2>
            <table><tr><th>Response</th><th>Retry</th></tr><tr><td>408 · Request timeout</td><td>Yes</td></tr><tr><td>429 · Too many requests</td><td>Yes</td></tr><tr><td>401 · Unauthorized</td><td>No</td></tr></table><footer>Generated documentation fixture</footer></main>`,{headers:{'Content-Type':'text/html; charset=utf-8'}});
        });
      });
    });
    await switchTo('Browser');
    const address=panel.getByLabel('Preview URL');
    const visit=async url=>{await address.fill(url);await address.press('Enter');};
    const options=async()=>{await panel.getByRole('button',{name:'Browser options',exact:true}).click();};
    const option=async name=>{await options();await panel.getByRole('menuitem',{name,exact:true}).click();};
    const profile=async saved=>{await options();await panel.getByRole('menuitemradio',{name:saved?'Dedicated sign-in profile':'Private session'}).click();};
    await app.evaluate(({shell})=>{shell.openExternal=async url=>{globalThis.__fixtureExternal=url;};});
    const opened=()=>app.evaluate(()=>globalThis.__fixtureExternal);
    const guestKey=async (url,keyCode,modifiers=[])=>app.evaluate(({webContents},args)=>{
      const w=webContents.getAllWebContents().find(w=>w.getURL()===args.url);
      if(!w) throw Error('The expected test guest was not open.');
      w.focus();w.sendInputEvent({type:'keyDown',keyCode:args.keyCode,modifiers:args.modifiers});
      w.sendInputEvent({type:'keyUp',keyCode:args.keyCode,modifiers:args.modifiers});
    },{url,keyCode,modifiers});
    await visit('https://example.org/one');
    console.log('Public fixture requested.');
    const queryGuest=(expression)=>app.evaluate(async({webContents},js)=>{
      const guest=webContents.getAllWebContents().find(w=>w.getType()==='window' ? false : w.getURL().startsWith('https://example.org/')) ||
        webContents.getAllWebContents().find(w=>w.getURL().startsWith('https://example.org/'));
      if (!guest) throw Error('Waiting for the website guest.');
      return await guest.executeJavaScript(js);
    },expression);
    await expect.poll(()=>queryGuest('document.title').catch(()=>''),{timeout:10000}).toBe('Fixture /one');
    assert.equal(await queryGuest('typeof window.chaathansDesktop'), 'undefined');
    assert.equal(await queryGuest('typeof window.require'), 'undefined');
    await queryGuest('localStorage.setItem("test", "private")');
    await visit('https://example.org/two');
    await expect(address).toHaveValue('https://example.org/two');
    await panel.getByRole('button',{name:'Back',exact:true}).click(); await expect(address).toHaveValue('https://example.org/one');
    if(await panel.getByRole('button',{name:'Forward',exact:true}).isVisible()) await panel.getByRole('button',{name:'Forward',exact:true}).click(); else await option('Forward'); await expect(address).toHaveValue('https://example.org/two');
    await visit('https://example.org/redirect');
    await expect(address).toHaveValue('https://example.org/navigated');
    await guestKey('https://example.org/navigated','L',['meta']);
    await expect(address).toBeFocused({timeout:2500});
    await address.press('Escape');
    await address.fill('https://example.org/unsubmitted');
    await panel.getByRole('link',{name:'Open in browser'}).click();
    await expect.poll(opened).toBe('https://example.org/navigated');
    await address.focus();await address.press('Escape');
    await expect(address).toHaveValue('https://example.org/navigated');
    await panel.getByRole('button',{name:'Reload website'}).click();
    await profile(true);
    await expect.poll(()=>queryGuest('localStorage.getItem("test")').catch(()=> 'loading')).toBe(null);
    await queryGuest('localStorage.setItem("test","dedicated")');
    await profile(false);
    await expect.poll(()=>queryGuest('localStorage.getItem("test")').catch(()=> 'loading')).toBe(null);
    await profile(true);
    await expect.poll(()=>queryGuest('localStorage.getItem("test")').catch(()=> 'loading')).toBe('dedicated');
    await option('Clear saved profile…');
    await panel.getByRole('button',{name:'Clear saved sign-ins and site data'}).click();
    await options();await expect(panel.getByRole('menuitemradio',{name:'Private session'})).toHaveAttribute('aria-checked','true');await page.keyboard.press('Escape');
    await profile(true);
    await expect.poll(()=>queryGuest('localStorage.getItem("test")').catch(()=> 'loading')).toBe(null);
    await option('Annotate page');
    await panel.getByRole('button',{name:'Cancel',exact:true}).click();
    if(process.env.CHAATHANS_BROWSER_SHOTS && process.platform==='darwin') {
      const directory=process.env.CHAATHANS_BROWSER_SHOTS;
      await fs.mkdir(directory,{recursive:true});
      await app.evaluate(({BrowserWindow})=>{
        const w=BrowserWindow.getAllWindows()[0];w.setSize(1290,820);w.center();w.show();w.focus();
      });
      await visit('https://example.org/docs/transport/retries');
      await expect.poll(()=>queryGuest('document.title')).toBe('Fixture /docs/transport/retries');
      const divider=page.getByRole('separator',{name:'Inspector width'});await divider.focus();
      for (const [key,filename] of [['End','browser-native-desktop.png'],['Home','browser-native-320.png']]) {
        await divider.press(key);
        if (key==='End') for(let n=0;n<9;n++) await divider.press('ArrowRight');
        await divider.evaluate(el=>el.blur());
        const panelWidth=await panel.evaluate(p=>Math.round(p.getBoundingClientRect().width)); 
        await expect.poll(()=>app.evaluate(({webContents})=>{
          const g=webContents.getAllWebContents().find(w=>w.getURL().includes('/docs/transport/retries'));return g?.getURL() || '';
        })).toContain('/docs/transport/retries');
        await nativeWindowShot(app,path.join(directory,filename));
        console.log('Captured generated fixture in Electron at panel width',panelWidth,filename);
      }
      await page.evaluate(()=>fetch('/api/preferences',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({theme:'dark'})}));
      await expect.poll(()=>page.evaluate(()=>document.documentElement.dataset.theme),{timeout:12000}).toBe('dark');
      await nativeWindowShot(app,path.join(directory,'browser-native-dark.png'));
      console.log('Captured native dark workspace and independent website theme.');
    }
    console.log('Website guest navigation, separate storage, explicit erase and reviewed capture passed.');

    await visit(local);
    await expect.poll(()=>app.evaluate(({webContents},url)=>webContents.getAllWebContents().some(w=>w.getURL()===url && !w.isLoading()),local)).toBe(true);
    await panel.getByRole('link',{name:'Open in browser'}).click();
    await expect.poll(opened).toBe(local);
    await app.evaluate(({webContents},url)=>webContents.getAllWebContents().find(w=>w.getURL()===url).executeJavaScript('document.querySelector("a").click()'),local);
    await expect(address).toHaveValue(local+'report');
    await panel.getByRole('link',{name:'Open in browser'}).click(); await expect.poll(opened).toBe(local+'report');
    await guestKey(local+'report','Left',['alt']);await expect(address).toHaveValue(local);
    await guestKey(local,'Escape');await expect(panel.getByLabel('Local site preview')).toBeFocused({timeout:2500});
    await option('Inspect elements');
    const elements=panel.getByLabel('Page element');
    await elements.selectOption({label:'button · Filter results'});
    await panel.getByRole('button',{name:'Annotate element'}).click();
    await expect(panel.getByLabel('Captured text')).toHaveValue('button: Filter results');
    await panel.getByRole('button',{name:'Cancel',exact:true}).click();
    console.log('Private local CDP found an actual button and captured the selected element.');

    // The source chooser lists window names. Only the generated fixture supplies pixels.
    const fixture=await app.evaluate(async({BrowserWindow, ipcMain}, {hidden, failure})=>{
      if (hidden) {
        // Exercise screenshot review without ever invoking the system window picker.
        ipcMain.removeHandler('appshot:pick');
        ipcMain.handle('appshot:pick', () => { throw Error(failure); });
        if (process.platform==='darwin') {
          ipcMain.removeHandler('appshot:settings');
          ipcMain.handle('appshot:settings', () => ({screenPermission:'denied'}));
        }
      }
      const w=new BrowserWindow({title:'Chaathans capture fixture',width:620,height:300,show:!hidden,focusable:!hidden,webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}});
      // Loading the document can finish before a hidden window has a frame to capture.
      const painted=new Promise((resolve,reject)=>{
        const timer=setTimeout(()=>reject(Error('Capture fixture did not paint.')),12000);
        w.once('ready-to-show',()=>{clearTimeout(timer);resolve();});
      });
      await Promise.all([painted,w.loadURL('data:text/html,'+encodeURIComponent('<title>Chaathans capture fixture</title><h1>CHAATHANS WINDOW FIXTURE</h1><p>Redact this sample label</p>'))]);
      if (!hidden) {w.show();w.focus();}
      return {id:w.id,source:hidden ? '' : w.getMediaSourceId()};
    }, {hidden:offscreen, failure:process.platform==='darwin' ? macCaptureError(false,'denied').message : 'System window capture is unavailable in offscreen tests.'});
    const file=path.join(dir,'chosen-window.png');
    let osCaptured=false;
    if(process.platform==='darwin' && /^window:\d+:/.test(fixture.source)) {
      try {
        const windowId=fixture.source.split(':')[1];
        await promisify(execFile)('/usr/sbin/screencapture',['-x','-o','-l'+windowId,file],{timeout:5000});
        osCaptured=(await fs.stat(file)).size>0;
      } catch {}
    }
    if (!osCaptured) {
      const pixels=await app.evaluate(async({BrowserWindow},id)=>(await BrowserWindow.fromId(id).webContents.capturePage()).toPNG().toString('base64'),fixture.id);
      await fs.writeFile(file,Buffer.from(pixels,'base64'));
    }
    const review=page.getByRole('dialog',{name:'Appshot',exact:true});
    const launchCapture=async()=>{
      await page.getByLabel('Attach',{exact:true}).click();
      await page.getByRole('button',{name:'Capture a window…'}).click();
      await review.waitFor();
      if (process.platform==='darwin' && !offscreen) {
        // Dismiss the interactive OS picker before selecting the known fixture by its name.
        await page.evaluate(()=>window.chaathansDesktop.cancelCapture());
        await expect(review.getByRole('button',{name:'Select window by name…'})).toBeEnabled();
      }
    };
    const msg=page.getByRole('textbox',{name:'Message',exact:true});
    await msg.fill('Please check the redacted capture.');
    await launchCapture();
    if (process.platform==='darwin' && offscreen) {
      const settings=review.getByRole('button',{name:'Open System Settings'});
      await expect(settings).toBeEnabled();
      await expect(review).not.toContainText('Error invoking remote method');
      const pane='x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture';
      assert.notEqual(await opened(),pane);
      await settings.click();
      await expect.poll(opened).toBe(pane);
      console.log('Appshot permission action requested the macOS Screen Recording pane.');
    }
    if(process.platform==='darwin' && !offscreen) {
      await review.getByRole('checkbox',{name:'Read visible text from the image'}).check();
      await review.getByRole('button',{name:'Select window by name…'}).click();
      const windows=review.getByRole('combobox',{name:'Window',exact:true});
      await windows.selectOption({label:'Chaathans capture fixture'});
      await review.getByRole('button',{name:'Capture selected window'}).click();
      const edit=review.getByRole('button',{name:'Edit details'});
      const alert=review.getByRole('alert');
      await edit.or(alert).first().waitFor({timeout:25000});
      if (await edit.isVisible()) {
        await edit.click();
        await expect(review.getByLabel('Captured text')).toHaveValue(/CHAATHANS WINDOW FIXTURE/i);
        await review.getByRole('button',{name:'Cancel',exact:true}).click();
        await expect(review).not.toBeVisible();
        await launchCapture();
        console.log('Named macOS window capture and OCR passed. Dismissing discarded the result.');
      } else {
        const reason=await alert.innerText();
        assert(!osCaptured && !process.env.CHAATHANS_REQUIRE_OS_CAPTURE,'Named capture failed: '+reason);
        assert.match(reason,/Screen Recording access is unavailable|macOS could not capture the selected window/);
        console.log('Named capture unavailable in this OS session. Verified the error and screenshot fallback.');
      }
    }
    await app.evaluate(({BrowserWindow},id)=>BrowserWindow.fromId(id).destroy(),fixture.id);
    await review.locator('input[type=file][accept*="image/png"]').setInputFiles(file);
    await expect(review.getByRole('button',{name:'Attach',exact:true})).toBeEnabled();
    await expect(review.getByLabel('Captured text')).toBeHidden();
    await review.getByRole('button',{name:'Edit details'}).click();
    await review.getByLabel('Captured text').fill('Private sample label');
    await review.getByRole('button',{name:'Redact',exact:true}).click();
    const image=review.getByRole('button',{name:'Select two corners on the preview'});
    const previewBounds=await image.boundingBox();
    await image.click({position:{x:10,y:12}}); await image.click({position:{x:80,y:30}});
    await expect(review.getByLabel('Captured text')).toHaveValue('');
    await review.getByLabel('What should change?').fill('Review the public heading.');
    await review.getByRole('button',{name:'Attach',exact:true}).click();
    await expect(msg).toHaveValue('Please check the redacted capture.');
    const chips=page.getByLabel('Reviewed attachments');
    await expect(chips.getByRole('listitem')).toHaveCount(1);
    await chips.getByText('Details',{exact:true}).click();
    await expect(chips).toContainText('Review the public heading.');
    const saved=()=>page.evaluate(id=>window.chaathansDesktop.draftValue('chaathans.draft.'+id),chatId);
    const stored=await saved();
    assert.ok(stored.includes('[Chaathans image: chat-'+chatId+'/'));
    assert.ok(stored.includes('Review the public heading.'));
    assert(!stored.includes('Private sample label'));
    const thumbnail=chips.locator('img');
    await expect.poll(()=>thumbnail.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0);
    const color=await thumbnail.evaluate((img,p)=>{
      const canvas=document.createElement('canvas');canvas.width=img.naturalWidth;canvas.height=img.naturalHeight;
      const context=canvas.getContext('2d');context.drawImage(img,0,0);
      return Array.from(context.getImageData(Math.floor(canvas.width*p.x),Math.floor(canvas.height*p.y),1,1).data);
    },{x:45/previewBounds.width,y:21/previewBounds.height});
    assert.deepEqual(color,[0,0,0,255]);
    await page.reload();
    await expect(msg).toHaveValue('Please check the redacted capture.');
    await expect(chips.getByRole('listitem')).toHaveCount(1);
    assert.equal(await saved(),stored);
    await chips.getByRole('button',{name:/^Remove attachment /}).click();
    await expect(chips).toHaveCount(0);assert.equal(await saved(),'Please check the redacted capture.');
    if (offscreen) {
      await page.evaluate(()=>{location.hash='#/new';});
      await expect(msg).toHaveValue('');
      await launchCapture();
      await review.locator('input[type=file][accept*="image/png"]').setInputFiles(file);
      await review.getByRole('button',{name:'Attach',exact:true}).click();
      const files=page.getByLabel('Files to send');
      await expect(files.getByRole('listitem')).toHaveCount(1);
      await page.reload();
      await expect(files.getByRole('listitem')).toHaveCount(1);await expect(msg).toHaveValue('');
      const persisted=await page.evaluate(async()=>{
        const [image]=await window.chaathansDesktop.readDraftFiles('new-general');
        return {key:image.key,bytes:image.bytes.byteLength,metadata:window.chaathansDesktop.draftValue('chaathans.draft.new-general')};
      });
      assert.ok(persisted.bytes>0);assert.ok(persisted.metadata.includes('[Chaathans draft file: '+persisted.key+']'));
      // The real host records the message. Use an unavailable fixture provider to avoid a billed turn.
      await page.evaluate(()=>{
        const real=window.fetch.bind(window);
        window.fetch=(input,init)=>{
          const url=typeof input==='string'?input:input.url;
          if(init?.method==='POST' && /\/api\/chats\/[^/]+\/messages$/.test(url)){
            init={...init,body:JSON.stringify({...JSON.parse(init.body),provider:'unavailable-fixture'})};
          }
          return real(input,init);
        };
      });
      await page.getByRole('button',{name:'Send message'}).click();
      const sent=page.locator('.message.user');
      await expect(sent.getByRole('button',{name:/^Preview /})).toBeVisible();
      await expect.poll(()=>sent.locator('img').evaluate(img=>img.naturalWidth)).toBeGreaterThan(0);
      const delivered=await page.evaluate(async()=>{
        const id=new URLSearchParams(location.hash.split('?')[1]).get('id');
        const detail=await (await fetch('/api/chats/'+id)).json();
        const user=detail.messages.find(m=>m.role==='user');
        return {id,refs:user.image_refs,content:user.content,draft:await window.chaathansDesktop.readDraftFiles('new-general')};
      });
      assert.equal(delivered.refs.length,1);assert.equal(delivered.refs[0][0],'chat-'+delivered.id);
      assert.ok(!delivered.content.includes('[Chaathans draft file:'));assert.equal(delivered.draft.length,0);
      console.log('A plain image restored from native draft storage transferred to a new chat with one preview.');
    }
    console.log('Appshot file review, opaque redaction, text removal and explicit chat draft passed. Window capture method:',osCaptured?'macOS scoped window snapshot':'fixture-only Electron frame');
  } finally {
    if(app) {
      const proc=app.process();
      const deadline=setTimeout(()=>{if(proc.exitCode==null) proc.kill('SIGKILL');},8000);
      try {await app.close();} finally {clearTimeout(deadline);}
    }
    await new Promise(done=>site.close(done));
    await fs.rm(dir,{recursive:true,force:true});
  }
}
run().catch(e=>{console.error(e instanceof Error ? e.message : String(e));process.exitCode=1;});
