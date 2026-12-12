const {browserShortcut} = require('./browser-shortcuts.cjs');
const { randomUUID } = require('node:crypto');
const { isIP } = require('node:net');
const { previewBounds } = require('./preview.cjs');

const savedPartition = 'persist:chaathans-website-browser';
function websiteURL(value, hostOrigin, subresource = false) {
  try {
    const url = new URL(value);
    const protocols = subresource ? ['https:', 'wss:'] : ['https:'];
    const host = url.hostname.replace(/\.$/, '').toLowerCase();
    // The trusted service uses its own port. Reject it independent of the spelling of the host.
    if (!protocols.includes(url.protocol) || url.username || url.password || url.port ||
        new URL(hostOrigin).port === '443' || !host.includes('.') || isIP(host) || host.startsWith('[') ||
        /(?:^|\.)(localhost|local|localdomain|internal|lan|home|test|invalid|arpa)$/.test(host)) return null;
    return url;
  } catch { return null; }
}

function websiteBrowser(window, hostOrigin, {session, WebContentsView}) {
  let current = null;
  const secured = new WeakSet();
  function secure(partition) {
    if (secured.has(partition)) return;
    secured.add(partition);
    partition.setPermissionRequestHandler((_wc, _permission, reply) => reply(false));
    partition.setPermissionCheckHandler(() => false);
    partition.setDevicePermissionHandler(() => false);
    partition.setDisplayMediaRequestHandler((_req, callback) => callback({}));
    partition.on('will-download', event => event.preventDefault());
    partition.webRequest.onBeforeRequest((details, reply) => reply({cancel: !websiteURL(details.url, hostOrigin, true)}));
  }
  function state() {
    if (!current) return {url:'', back:false, forward:false, loading:false, error:''};
    const wc = current.view.webContents;
    return {url:current.committed, back:wc.navigationHistory.getActiveIndex()>0, forward:wc.navigationHistory.getActiveIndex()+1<wc.navigationHistory.length(),
      loading:wc.isLoadingMainFrame(), error:current.error, status:current.committed ? current.status : undefined};
  }
  function notify() {
    if (!window.isDestroyed()) window.webContents.send('website:state', state());
  }
  function close() {
    const old = current;
    current = null;
    if (!old) return;
    window.contentView.removeChildView(old.view);
    old.view.webContents.close({waitForBeforeUnload:false});
    if (!old.saved) void old.partition.clearData().catch(() => {});
  }
  function make(saved) {
    const partition = session.fromPartition(saved ? savedPartition : 'chaathans-website-' + randomUUID());
    secure(partition);
    const view = new WebContentsView({webPreferences:{session:partition, sandbox:true, contextIsolation:true, nodeIntegration:false,
      webSecurity:true, allowRunningInsecureContent:false, navigateOnDragDrop:false, webviewTag:false, devTools:false, disableDialogs:true}});
    const wc = view.webContents;
    const entry = {view, partition, saved, committed:'', error:'', bounds:null};
    current = entry;
    wc.setWebRTCIPHandlingPolicy('disable_non_proxied_udp');
    wc.setWindowOpenHandler(() => ({action:'deny'}));
    wc.on('will-attach-webview', event => event.preventDefault());
    wc.on('content-bounds-updated', event => event.preventDefault());
    wc.on('will-frame-navigate', event => {
      if (!websiteURL(event.url, hostOrigin)) event.preventDefault();
    });
    wc.on('will-redirect', event => { if (!websiteURL(event.url, hostOrigin)) event.preventDefault(); });
    wc.on('login', (event, _details, _auth, reply) => { event.preventDefault(); reply(); });
    wc.on('before-input-event', (event, input) => {
      const command = browserShortcut(input);
      if (command || (input.type === 'keyDown' && input.key === 'Escape' && input.shift)) {
        event.preventDefault();
        if (!command || command==='address') {window.webContents.focus();window.webContents.send('website:focus-address');}
        else window.webContents.send('browser:shortcut','website',command);
      }
    });
    wc.on('did-start-navigation', event => {
      if (event.isMainFrame) entry.error = '';
    });
    wc.on('did-fail-load', (_event, code, _reason, _url, main) => {
      if (main && code !== -3 && current === entry) {
        entry.committed = '';
        entry.error = 'Could not load this website. Check the address and your connection.';
        notify();
      }
    });
    wc.on('did-navigate', (_event, url, code) => {
      if (websiteURL(url,hostOrigin) && code !== -1) {entry.committed=url;entry.status=code;entry.error='';}
      if(current===entry) notify();
    });
    wc.on('did-navigate-in-page', (_event, url, main) => {
      if(main && websiteURL(url,hostOrigin)) entry.committed=url;
      if(current===entry) notify();
    });
    for (const name of ['did-start-loading','did-stop-loading']) {
      wc.on(name, () => { if (current === entry) notify(); });
    }
    window.contentView.addChildView(view);
    view.setVisible(false);
    return entry;
  }
  async function command(request) {
    switch (request?.action) {
      case 'open': {
        const url = websiteURL(request.url, hostOrigin);
        if (!url) throw Error('Use a public HTTPS website on its standard port.');
        const saved = request.profile === 'saved';
        if (current && current.saved !== saved) close();
        const entry = current || make(saved);
        entry.error = '';
        entry.requested = url.href; entry.committed = '';
        void entry.view.webContents.loadURL(url.href).catch(() => {});
        break;
      }
      case 'bounds': {
        if (!current) break;
        const bounds = previewBounds(request.bounds, window.getContentSize(), window.webContents.getZoomFactor());
        current.bounds = bounds;
        if (bounds) current.view.setBounds(bounds);
        current.view.setVisible(Boolean(bounds));
        break;
      }
      case 'back': if (state().back) { const h=current.view.webContents.navigationHistory; h.goToIndex(h.getActiveIndex()-1); } break;
      case 'forward': if (state().forward) { const h=current.view.webContents.navigationHistory; h.goToIndex(h.getActiveIndex()+1); } break;
      case 'reload': current?.view.webContents.reload(); break;
      case 'close': close(); break;
      case 'clear-profile': {
        if (current?.saved) close();
        const partition = session.fromPartition(savedPartition);
        await partition.closeAllConnections();
        await partition.clearAuthCache();
        await partition.clearData();
        await partition.clearCache();
        break;
      }
      case 'snapshot': {
        const entry = current;
        if (!entry?.bounds || entry.error || entry.view.webContents.isLoadingMainFrame()) throw Error('Wait for the page to finish loading.');
        const wc = entry.view.webContents, at = wc.getURL();
        const image = await wc.capturePage();
        if (current !== entry || wc.getURL() !== at || image.isEmpty()) throw Error('The page changed. Capture it again.');
        const size = image.getSize(), scale = Math.min(1, 1600 / Math.max(size.width, size.height));
        const jpeg = image.resize({width:Math.max(1, Math.round(size.width * scale))}).toJPEG(82);
        if (jpeg.length > 2 * 1024 * 1024) throw Error('The captured page is too large.');
        const source = new URL(at); source.search = ''; source.hash = '';
        if (/(?:^|\/)(?:auth|oauth|token|session|invite|reset-password)(?:\/|$)|[a-z0-9_-]{32,}/i.test(source.pathname)) source.pathname = '/';
        return {src:'data:image/jpeg;base64,' + jpeg.toString('base64'), title:wc.getTitle() || source.hostname, source:source.href, capturedAt:new Date().toISOString()};
      }
      default: throw Error('Unknown browser action.');
    }
    return state();
  }
  window.once('close', close);
  window.webContents.on('render-process-gone', close);
  window.webContents.on('did-start-navigation', event => { if (event.isMainFrame && !event.isSameDocument) close(); });
  function agentGuest(expectedUrl) {
    const requested = new URL(expectedUrl).href;
    if (!current || current.saved || (current.requested !== requested && current.committed !== requested)) return null;
    if (current.error) throw Error(current.error);
    const contents = current.view.webContents;
    if (!current.committed || !current.view.getVisible() || contents.isDestroyed() || contents.isLoadingMainFrame()) return null;
    if (current.status >= 400) throw Error('The website returned HTTP ' + current.status + '.');
    return {contents,url:contents.getURL()};
  }
  return {command, close, state, agentGuest};
}

module.exports = {websiteBrowser, websiteURL};
