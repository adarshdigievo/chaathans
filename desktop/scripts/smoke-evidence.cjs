const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const root = path.resolve(__dirname, '../..');
const { _electron, chromium, expect } = require(require.resolve('@playwright/test',{paths:[path.join(root,'ui')]}));
const python = path.join(root,'.venv',process.platform === 'win32'?'Scripts/python.exe':'bin/python');
const fixture = path.join(root,'ui/playground/assets/retry-delivered.png');

async function main() {
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(),'Chaathans recorded evidence '));
  const project = path.join(temporary,'Project');
  const directory = path.join(temporary,'Data');
  await fs.mkdir(project);
  const site = http.createServer((_req,res) => {res.writeHead(200,{'content-type':'text/html'});res.end('<title>Observed local page</title><h1>Retry delivered</h1><div style="height:2600px"></div>');});
  await new Promise(done=>site.listen(0,'127.0.0.1',done));
  const pageURL = 'http://127.0.0.1:'+site.address().port+'/retry';
  let browser, application, host, exited;
  try {
    const seed = [
      'from chaathans.store import Store', 'from chaathans.browser_evidence import store_image',
      'import base64,json,sys,pathlib', 's=Store(sys.argv[1])',
      'p=s.add("project",name="Recorded preview",path=sys.argv[2],role="Maintainer",initiative="low",is_git=False)',
      'c=s.add("chat",title="Follow the retry",project_id=p["id"],origin="user",provider="codex")',
      'r=s.add("run",chat_id=c["id"],project_id=p["id"],title="Recorded evidence",origin="user",status="completed",outcome="completed",summary="Reported local page "+sys.argv[4]+" and https://example.invalid/results?sort=new and https://example.invalid/private?token=fixture-secret",evidence=[])',
      'e=store_image(s,r["id"],{"type":"tool_image","title":"Retry screenshot","mime":"image/png","data":base64.b64encode(pathlib.Path(sys.argv[3]).read_bytes()).decode()})',
      's.update("run",r["id"],evidence=[e,{"kind":"check","title":"Browser check","content":"Delivered on retry."}])',
      's.add("message",role="assistant",chat_id=c["id"],run_id=r["id"],content="The browser check finished.")',
      'f=s.add("chat",title="Other recorded work",project_id=p["id"],origin="user")',
      'fr=s.add("run",chat_id=f["id"],project_id=p["id"],title="Other recorded evidence",status="completed",origin="user")',
      'store_image(s,fr["id"],{"type":"tool_image","title":"Other screenshot","mime":"image/png","data":base64.b64encode(pathlib.Path(sys.argv[3]).read_bytes()).decode()})',
      'print(json.dumps({"chat":c["id"],"run":r["id"],"digest":e["image_id"],"foreign":fr["id"]}));s.close()',
    ].join('\n');
    const ids=JSON.parse(execFileSync(python,['-c',seed,directory,project,fixture,pageURL],{cwd:root,encoding:'utf8'}));
    let page;
    const web = process.argv[2]==='--web';
    if(web){
      host=spawn(python,['-m','chaathans.cli','serve','--data-dir',directory],{cwd:root,env:{...process.env,CHAATHANS_AGENT_UPDATE_CHECKS:'0',CHAATHANS_DESKTOP_CHILD:'1'},stdio:['pipe','pipe','pipe']});
      exited=once(host,'exit'); const lines=createInterface({input:host.stdout});
      const [line]=await once(lines,'line');lines.close();
      browser=await chromium.launch({channel:'chrome'});page=await browser.newPage({viewport:{width:1180,height:800}});
      await page.goto(JSON.parse(line).url);
    }else{
      const packaged=process.argv[2];
      application=await _electron.launch({executablePath:packaged||require('electron'),args:packaged?[]:[path.join(root,'desktop')],
        env:{...process.env,CHAATHANS_AGENT_UPDATE_CHECKS:'0',CHAATHANS_DATA_DIR:directory},chromiumSandbox:true,timeout:45000});
      page=await application.firstWindow();
    }
    await expect(page.getByRole('button',{name:'New chat',exact:false}).first()).toBeVisible();
    await page.evaluate(chat=>{location.hash='#/chat?id='+chat;},ids.chat);
    const composer=page.getByRole('textbox',{name:'Message',exact:true});
    await composer.fill('Keep my existing draft.');
    const chips=page.getByLabel('Reviewed attachments');
    const savedDraft=()=>page.evaluate(id=>{
      const key='chaathans.draft.'+id;
      return window.chaathansDesktop ? window.chaathansDesktop.draftValue(key) : localStorage.getItem(key);
    },ids.chat);
    let sends=0;
    page.on('request',request=>{if(request.method()==='POST' && request.url().endsWith('/messages'))sends++;});
    async function inspect() {
      const toggle=page.locator('.run-toggle').first();
      if(await toggle.getAttribute('aria-expanded')==='false') await toggle.click();
      await page.getByRole('button',{name:'Inspect run'}).click();
      const panel=page.getByRole('complementary',{name:'Inspector'});
      await expect(panel.getByRole('tab',{name:'Previews'})).toHaveAttribute('aria-selected','true');
      await expect(panel.getByLabel('Preview URL')).toHaveCount(0);
      return panel;
    }
    let inspector=await inspect();
    await inspector.getByRole('tab',{name:'Output'}).click();
    await expect(inspector.getByRole('heading',{name:'Browser check'})).toBeVisible();
    await expect(inspector.getByText('Delivered on retry.')).toBeVisible();
    await inspector.getByRole('tab',{name:'Previews'}).click();
    await expect(inspector.getByRole('img',{name:'Retry screenshot'})).toBeVisible();
    await expect(inspector.getByRole('button',{name:/Retry screenshot/})).toHaveAttribute('aria-pressed','true');
    await inspector.getByRole('button',{name:'Point and ask'}).click();
    const target=inspector.getByRole('button',{name:'Mark a point on the preview'});
    await expect(target).toBeFocused();await target.press('ArrowRight');
    await inspector.getByLabel('What should change?').fill('Increase the contrast of this label.');
    await inspector.getByRole('button',{name:'Add to chat draft'}).click();
    await expect(composer).toBeFocused();
    await expect(composer).toHaveValue('Keep my existing draft.');
    await expect(chips.getByRole('listitem')).toHaveCount(1);
    const thumbnail=chips.getByRole('button',{name:'Preview Retry screenshot',exact:true}).locator('img');
    await expect.poll(()=>thumbnail.evaluate(img=>img.naturalWidth)).toBeGreaterThan(0);
    assert.equal(await thumbnail.getAttribute('src'),'/api/runs/'+ids.run+'/screenshots/'+ids.digest);
    await chips.getByText('Details',{exact:true}).click();
    await expect(chips).toContainText('Increase the contrast');
    const imageDraft=await savedDraft();
    for(const value of ['Keep my existing draft.','Increase the contrast',ids.run,'55%, 50%',`[Chaathans image: ${ids.run}/${ids.digest}]`])assert.ok(imageDraft.includes(value),value);
    inspector=await inspect();
    await expect(inspector.getByRole('button',{name:/fixture-secret|example.invalid\/private/})).toHaveCount(0);
    await inspector.getByRole('button',{name:/example.invalid\/results/}).click();
    await expect(inspector.getByText('Use a screenshot reported by the agent to mark a point on a remote page.')).toBeVisible();
    await expect(inspector.getByRole('button',{name:'Point and ask'})).toHaveCount(0);
    await inspector.getByRole('button',{name:new RegExp('127[.]0[.]0[.]1')}).click();
    if(web){
      await inspector.locator('iframe').waitFor();
      const frame=page.frames().find(f=>f.url()===pageURL);assert.ok(frame);
      await frame.evaluate(()=>{window.scrollTo(0,325);window.fixtureStamp='stable viewport';});
      await inspector.getByRole('button',{name:'Point and ask'}).click();
      await expect(inspector.getByRole('button',{name:'Mark a point on the preview'})).toBeFocused();
      await inspector.getByRole('button',{name:'Cancel',exact:true}).click();
      await expect(inspector.getByRole('button',{name:'Point and ask'})).toBeFocused();
      assert.deepEqual(await frame.evaluate(()=>[window.scrollY,window.fixtureStamp]),[325,'stable viewport']);
    }
    else{
      await expect.poll(()=>application.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].contentView.children.some(view=>view.webContents?.getTitle()==='Observed local page'&&view.getVisible()))).toBe(true);
    }
    await inspector.getByRole('button',{name:'Point and ask'}).click();
    if(!web)await expect(inspector.getByRole('img',{name:'Captured local preview'})).toBeVisible();
    await inspector.getByRole('button',{name:'Mark a point on the preview'}).click({position:{x:48,y:55}});
    await inspector.getByLabel('What should change?').fill('Align the heading here.');
    await inspector.getByRole('button',{name:'Add to chat draft'}).click();
    await expect(composer).toBeFocused();
    await expect(composer).toHaveValue('Keep my existing draft.');
    await expect(chips.getByRole('listitem')).toHaveCount(2);
    const second=chips.getByRole('listitem').nth(1);
    await second.getByText('Details',{exact:true}).click();await expect(second).toContainText('Align the heading');
    const final=await savedDraft();
    assert.ok(final.includes(imageDraft));assert.ok(final.includes('Align the heading'));assert.ok(final.includes(pageURL));assert.equal(sends,0);
    await page.reload();await expect(composer).toHaveValue('Keep my existing draft.');
    await expect(chips.getByRole('listitem')).toHaveCount(2);assert.equal(await savedDraft(),final);
    await chips.getByRole('listitem').first().getByRole('button',{name:/^Remove attachment /}).click();
    await expect(chips.getByRole('listitem')).toHaveCount(1);
    const remaining=await savedDraft();
    assert.ok(remaining.includes('Align the heading'));assert.ok(!remaining.includes(ids.digest));
    const retained=await page.evaluate(async ids=>(await fetch('/api/runs/'+ids.run+'/screenshots/'+ids.digest)).status,ids);
    assert.equal(retained,200);assert.equal(sends,0);
    const foreignLoads=[];
    page.on('request',r=>{if(r.url().includes('/runs/'+ids.foreign+'/screenshots/'))foreignLoads.push(r.url());});
    await page.evaluate(({ids,remaining})=>{
      const extra=['[Reviewed attachment]','Other screenshot','Source: Saved note','[Chaathans image: '+ids.foreign+'/'+ids.digest+']','[/Reviewed attachment]'].join('\n');
      const key='chaathans.draft.'+ids.chat, value=remaining+'\n\n'+extra;
      if(window.chaathansDesktop)window.chaathansDesktop.draftValue(key,value);else localStorage.setItem(key,value);
    },{ids,remaining});
    await page.reload();
    const foreign=chips.getByRole('listitem').filter({hasText:'Other screenshot'});
    await expect(foreign).toBeVisible();await expect(foreign.getByRole('button',{name:/^Preview/})).toHaveCount(0);
    assert.deepEqual(foreignLoads,[]);
    console.log((web?'Browser':'Electron')+' passed recorded image and checks, local preview, two point annotations, correct source chat and preservation of an unsent draft.');
  } finally {
    try{if(application)await application.close();if(browser)await browser.close();if(host){host.stdin.end();await exited;}}
    finally{site.closeAllConnections();await new Promise(done=>site.close(done));await fs.rm(temporary,{recursive:true,force:true});}
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
