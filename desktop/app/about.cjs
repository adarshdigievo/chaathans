const path = require('node:path');
const fs = require('node:fs/promises');
const { app, BrowserWindow, nativeImage, shell } = require('electron');
const manifest = require('../package.json');
const { loadWindow } = require('./load-window.cjs');

const website = 'https://github.com/adarshdigievo/chaathans';
const links = new Set([website, website+'/issues', website+'/blob/main/LICENSE']);
const copyright = 'Copyright © 2026 Chaathans contributors';
const icon = path.join(__dirname, '../assets/chaathans.png');
// The signed development shim lives in its own bundle and loads main.cjs from this checkout.
const packaged = app.isPackaged && path.resolve(app.getAppPath()) === path.resolve(__dirname, '..');
let window;

function configureIdentity() {
  app.setName(manifest.productName);
  app.setAboutPanelOptions({
    applicationName: manifest.productName, applicationVersion: manifest.version,
    copyright, credits: 'MIT License', website, iconPath: icon,
  });
}
function escape(text) {
  return String(text).replace(/[&<>"']/g, c => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]));
}
async function notice(read) {
  try { return await read(); } catch { return ''; }
}
async function showAbout(frontendNotice, offscreen = false) {
  if (window && !window.isDestroyed()) {
    if (!offscreen) { window.show(); window.focus(); }
    return;
  }
  const about = new BrowserWindow({
    width:510, height:540, minWidth:360, minHeight:350, title:'About Chaathans', icon, show:false,
    ...(process.platform==='darwin'?{fullscreenable:false}:{}),
    webPreferences:{partition:'chaathans-about',sandbox:true,contextIsolation:true,nodeIntegration:false,devTools:false},
  });
  window = about;
  about.setMenuBarVisibility(false);
  const contents=about.webContents;
  const partition=contents.session;
  about.on('closed',()=>{
    if(window===about)window=undefined;
    if(partition.protocol.isProtocolHandled('chaathans-info'))partition.protocol.unhandle('chaathans-info');
  });
  contents.session.setPermissionRequestHandler((_wc,_permission,callback)=>callback(false));
  contents.session.setPermissionCheckHandler(()=>false);
  contents.on('will-navigate',event=>event.preventDefault());
  contents.setWindowOpenHandler(({url})=>{
    if(links.has(url))void shell.openExternal(url).catch(()=>{});
    return {action:'deny'};
  });
  const runtime=packaged ? path.join(process.resourcesPath,'runtime') : path.join(__dirname,'../build/runtime');
  const notices=await Promise.all([
    notice(()=>fs.readFile(path.join(runtime,'THIRD-PARTY-NOTICES.txt'),'utf8')),
    notice(frontendNotice),
  ]);
  if(about.isDestroyed())return;
  const credits = ['Desktop and local service','Web client'].map((name,i)=>
    '<details><summary>'+name+'</summary>'+(notices[i]?'<pre>'+escape(notices[i])+'</pre>':'<p>The notice file is unavailable in this build.</p>')+'</details>').join('');
  const document = `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
  <title>About Chaathans</title><style>
  :root{color-scheme:light dark;font:14px/1.5 system-ui,sans-serif}*{box-sizing:border-box}body{margin:0;padding:28px;color:CanvasText;background:Canvas}
  header{display:flex;gap:16px;align-items:center}h1{font-size:24px;letter-spacing:-.04em;margin:0}header p{margin:0;color:GrayText}.legal{margin:22px 0 12px}
  a{color:LinkText}nav{display:flex;gap:16px;flex-wrap:wrap}h2{font-size:15px;margin:24px 0 8px}
  details{border-top:1px solid color-mix(in srgb,CanvasText 19%,Canvas);padding:8px 0}summary{cursor:pointer;font-weight:550}
  pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.45 ui-monospace,monospace;user-select:text}footer{font-size:12px;color:GrayText;margin-top:18px}
  </style><main><header><img alt="" width="64" height="64" src="${nativeImage.createFromPath(icon).toDataURL()}"><div><h1>Chaathans</h1><p>Version ${escape(manifest.version)}${packaged?'':' · Development'}</p></div></header>
  <p class="legal">${copyright}<br>MIT License</p><nav aria-label="Project links"><a target="_blank" href="${website}">Project</a><a target="_blank" href="${website}/issues">Support</a><a target="_blank" href="${website}/blob/main/LICENSE">License</a></nav>
  <h2>Open-source licenses</h2>${credits}<footer>Electron ${escape(process.versions.electron)}</footer></main></html>`;
  // Dependency notices can exceed Chromium's maximum URL length.
  partition.protocol.handle('chaathans-info',request=>
    request.url==='chaathans-info://local/about'
      ? new Response(document,{headers:{'Content-Type':'text/html; charset=utf-8'}})
      : new Response(null,{status:404}));
  try { await loadWindow(about, 'chaathans-info://local/about', !offscreen); }
  catch(error) { if(!about.isDestroyed())about.destroy(); throw error; }
}
module.exports={configureIdentity, packaged, showAbout};
