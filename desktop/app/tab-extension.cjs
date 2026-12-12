const fs = require('node:fs/promises');
const { constants } = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { randomUUID } = require('node:crypto');

const browsers = {
  chrome: { name:'Chrome', app:'Google Chrome', windows:['Google','Chrome','Application','chrome.exe'], linux:['/usr/bin/google-chrome','/usr/bin/google-chrome-stable','/usr/bin/chromium','/usr/bin/chromium-browser','/snap/bin/chromium'], url:'chrome://extensions/' },
  edge: { name:'Edge', app:'Microsoft Edge', windows:['Microsoft','Edge','Application','msedge.exe'], linux:['/usr/bin/microsoft-edge','/usr/bin/microsoft-edge-stable'], url:'edge://extensions/' },
  brave: { name:'Brave', app:'Brave Browser', windows:['BraveSoftware','Brave-Browser','Application','brave.exe'], linux:['/usr/bin/brave-browser','/usr/bin/brave-browser-stable','/snap/bin/brave'], url:'brave://extensions/' },
};

async function prepareFolder(source, folder) {
  await fs.mkdir(folder, {recursive:true, mode:0o700});
  // Chrome keeps the chosen directory as the extension's identity across app updates.
  // Publish the manifest after its referenced files are in place.
  for (const file of ['popup.html','popup.js','icon.png','manifest.json']) {
    const target = path.join(folder, file);
    const content = await fs.readFile(path.join(source, file));
    const existing = await fs.readFile(target).catch(error => {
      if (error.code !== 'ENOENT') throw error;
    });
    if (existing?.equals(content)) continue;
    const staging = target+'.'+randomUUID()+'.tmp';
    try {
      await fs.writeFile(staging, content, {flag:'wx', mode:0o600});
      await fs.rename(staging,target);
    } finally { await fs.rm(staging,{force:true}); }
  }
  return folder;
}

async function openManager(id) {
  if (!Object.hasOwn(browsers, id)) throw new Error('Choose Chrome, Edge or Brave.');
  const browser = browsers[id];
  let candidates;
  if (process.platform === 'darwin') {
    const appPath = [browser.app+'.app','Contents','MacOS',browser.app];
    candidates = ['/Applications', path.join(os.homedir(),'Applications')].map(dir => path.join(dir,...appPath));
  } else if (process.platform === 'win32') {
    candidates = [process.env.LOCALAPPDATA,process.env.ProgramFiles,process.env['ProgramFiles(x86)']]
      .filter(Boolean).map(dir => path.join(dir,...browser.windows));
  } else candidates = browser.linux;
  for (const executable of candidates) {
    try { await fs.access(executable, constants.X_OK); } catch { continue; }
    await new Promise((resolve,reject) => {
      // Chromium filters internal settings URLs supplied by another application.
      // Open a tab for the user to paste the address copied by the setup button.
      const child = spawn(executable,['about:blank'],{detached:true,stdio:'ignore',windowsHide:false});
      child.once('error',reject);
      child.once('spawn',() => { child.unref();resolve(); });
    });
    return;
  }
  throw new Error('Could not find '+browser.name+'. Open '+browser.url+' in that browser.');
}

function createTabExtension({app,shell,packaged}) {
  const source = packaged ? path.join(process.resourcesPath,'tab-share') : path.join(__dirname,'../../ui/public/tab-share');
  let preparing;
  function prepare() {
    const folder = path.join(app.getPath('userData'),'browser-extension','Share tab to Chaathans');
    preparing ??= prepareFolder(source,folder).finally(() => { preparing = null; });
    return preparing;
  }
  return {prepare, openManager, async showFolder() {
    const message = await shell.openPath(await prepare());
    if (message) throw new Error(message);
  }};
}

module.exports = {createTabExtension};
