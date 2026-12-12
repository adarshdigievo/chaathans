// On macOS: node desktop/scripts/smoke-identity.cjs --dev, or pass an installed .app path.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { _electron } = require(require.resolve('playwright', { paths: [path.resolve(__dirname, '../../ui')] }));
const { productName, version } = require('../package.json');
const { developmentBundle } = require('./start.cjs');
const { unusedUsageDescriptions } = require('./mac-privacy.cjs');

function nativeIdentity(pid) {
  const script = `ObjC.import("AppKit");function run(args){const app=$.NSRunningApplication.runningApplicationWithProcessIdentifier(Number(args[0]));return JSON.stringify([ObjC.unwrap(app.localizedName),ObjC.unwrap(app.bundleIdentifier),ObjC.unwrap(app.bundleURL.path)]);}`;
  return JSON.parse(execFileSync('/usr/bin/osascript',['-l','JavaScript','-e',script,String(pid)],{encoding:'utf8'}));
}
async function main() {
  assert.equal(process.platform,'darwin');
  const dev = process.argv[2] === '--dev';
  const executable = dev ? await developmentBundle() : path.resolve(process.argv[2], 'Contents/MacOS/Chaathans');
  const bundle = path.resolve(executable, '../../..');
  const data = await fs.mkdtemp(path.join(os.tmpdir(),'Chaathans product QA '));
  let instance;
  try {
    const id='dev.chaathans.desktop'+(dev?'.development':'');
    const plist=path.join(bundle,'Contents/Info.plist');
    const value=(key)=>execFileSync('/usr/bin/plutil',['-extract',key,'raw',plist],{encoding:'utf8'}).trim();
    for(const key of ['CFBundleDisplayName','CFBundleName','CFBundleExecutable'])assert.equal(value(key),productName);
    assert.equal(value('CFBundleIdentifier'),id);
    assert.equal(value('CFBundleShortVersionString'),version);
    assert.equal(value('CFBundleIconFile'),'chaathans.icns');
    assert.match(value('NSHumanReadableCopyright'),/2026 Chaathans contributors/);
    const info=JSON.parse(execFileSync('/usr/bin/plutil',['-convert','json','-o','-',plist],{encoding:'utf8'}));
    for(const key of unusedUsageDescriptions)assert(!Object.hasOwn(info,key),key);
    const icon=await fs.readFile(path.join(bundle,'Contents/Resources',value('CFBundleIconFile')));
    assert.deepEqual(icon,await fs.readFile(path.resolve(__dirname,'../assets/chaathans.icns')));
    instance=await _electron.launch({executablePath:executable,env:{...process.env,CHAATHANS_AGENT_UPDATE_CHECKS:'0',CHAATHANS_DATA_DIR:data}});
    const workspace=await instance.firstWindow();
    await workspace.getByRole('button').first().waitFor({timeout:35000});
    const identity=await instance.evaluate(({app,Menu})=>({
      name:app.getName(),version:app.getVersion(),pid:process.pid,firstMenu:Menu.getApplicationMenu().items[0].label,
      helpers:app.getAppMetrics().filter(p=>p.type!=='Browser').map(p=>p.pid),
    }));
    assert.equal(identity.name,productName);assert.equal(identity.version,version);assert.equal(identity.firstMenu,productName);
    const [nativeName,nativeId,nativeBundle]=nativeIdentity(identity.pid);
    assert.equal(nativeName,productName);assert.equal(nativeId,id);
    assert.equal(await fs.realpath(nativeBundle),await fs.realpath(bundle));
    assert(identity.helpers.some(pid=>execFileSync('/bin/ps',['-p',String(pid),'-o','comm='],{encoding:'utf8'}).includes('Chaathans Helper')));
    const popped=instance.waitForEvent('window');
    await instance.evaluate(({Menu})=>Menu.getApplicationMenu().getMenuItemById('about-chaathans').click());
    const about=await popped;
    await about.getByRole('heading',{name:'About Chaathans',exact:true}).or(about.getByRole('heading',{name:'Chaathans',exact:true})).first().waitFor();
    assert.equal(await about.title(),'About Chaathans');
    assert.match(await about.locator('header').innerText(),new RegExp(version.replaceAll('.','\\.')+(dev?' · Development':'')));
    assert.equal(await about.getByRole('link',{name:'Support'}).getAttribute('href'),'https://github.com/adarshdigievo/chaathans/issues');
    for(const label of ['Desktop and local service','Web client']){
      const details=about.locator('details').filter({has:about.getByText(label,{exact:true})});
      await details.locator('summary').click();
      assert(await details.locator('summary').isVisible());
      if(!dev)assert((await details.locator('pre').innerText()).length>100,label);
    }
    assert.equal(await about.evaluate(()=>typeof window.require),'undefined');
    console.log('Verified native name, bundle ID, icon, helper names, product version, application menu, About and acknowledgments:',nativeName,nativeId,version);
  } finally {
    if(instance)await instance.close();
    await fs.rm(data,{recursive:true,force:true});
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
