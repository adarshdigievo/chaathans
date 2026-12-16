const {browserShortcut} = require('./browser-shortcuts.cjs');
const { randomUUID } = require('node:crypto');

function previewTarget(value, hostOrigin) {
  try {
    const url = new URL(value);
    const port = url.port || (url.protocol === 'http:' ? '80' : '443');
    const host = new URL(hostOrigin);
    const servicePort = host.port || (host.protocol === 'http:' ? '80' : '443');
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
        !['localhost', 'localhost.', '127.0.0.1', '[::1]'].includes(url.hostname) ||
        port === servicePort) return null;
    return url;
  } catch { return null; }
}

function previewRequest(value, target) {
  try {
    const url = new URL(value);
    if (!['http:', 'https:', 'ws:', 'wss:'].includes(url.protocol) || url.username || url.password) return false;
    if (url.protocol === 'ws:') url.protocol = 'http:';
    if (url.protocol === 'wss:') url.protocol = 'https:';
    return url.origin === target.origin;
  } catch { return false; }
}

function previewBounds(rect, size, zoom = 1) {
  if (!rect || !['x', 'y', 'width', 'height'].every(key => Number.isFinite(rect[key]))) return null;
  const left = Math.max(0, Math.ceil(rect.x * zoom));
  const top = Math.max(0, Math.ceil(rect.y * zoom));
  const right = Math.min(size[0], Math.floor((rect.x + rect.width) * zoom));
  const bottom = Math.min(size[1], Math.floor((rect.y + rect.height) * zoom));
  return right > left && bottom > top ? { x: left, y: top, width: right - left, height: bottom - top } : null;
}

function previewLoadFailure(error) {
  if (error?.code === 'ERR_CONNECTION_REFUSED' || error?.errno === -102 ||
      error?.code === 'ERR_ADDRESS_UNREACHABLE' || error?.errno === -109) {
    return {ok:false, message:'Could not load this local site. Check that its server is running.', unreachable:true};
  }
  if (typeof error?.code === 'string' && /^(ERR_CERT_|ERR_SSL_)/.test(error.code)) {
    return {ok:false, message:'Could not establish a secure connection to this local site. Check its HTTPS configuration.'};
  }
  return {ok:false, message:'Could not load this local site.'};
}

function createPreview(window, hostOrigin, { session, WebContentsView }) {
  let current;
  function close() {
    const old = current;
    if (!old) return;
    current = null;
    if (!window.isDestroyed()) window.contentView.removeChildView(old.view);
    old.view.webContents.close({ waitForBeforeUnload: false });
    void old.partition.closeAllConnections().catch(() => {});
    void old.partition.clearStorageData().catch(() => {});
  }
  function open(target) {
    close();
    const partition = session.fromPartition('preview-' + randomUUID(), { cache: false });
    partition.setPermissionRequestHandler((_contents, _permission, reply) => reply(false));
    partition.setPermissionCheckHandler(() => false);
    partition.setDevicePermissionHandler(() => false);
    partition.setDisplayMediaRequestHandler((_request, reply) => reply({}));
    partition.on('will-download', event => event.preventDefault());
    partition.webRequest.onBeforeRequest((details, reply) => {
      reply({ cancel: !previewRequest(details.url, target) });
    });
    partition.webRequest.onHeadersReceived((details, reply) => {
      const headers = details.responseHeaders || {};
      const key = Object.keys(headers).find(name => name.toLowerCase() === 'content-security-policy') || 'Content-Security-Policy';
      // Keep the site's own policies and bound worker, frame and form activity.
      const policy = "object-src 'none'; worker-src 'none'; frame-src 'none'; form-action 'self'; base-uri 'self'";
      reply({ responseHeaders: { ...headers, [key]: [...(headers[key] || []), policy] } });
    });
    const view = new WebContentsView({ webPreferences: {
      session: partition, sandbox: true, contextIsolation: true, nodeIntegration: false,
      webSecurity: true, webviewTag: false, navigateOnDragDrop: false,
      devTools: false, disableDialogs: true,
    } });
    const contents = view.webContents;
    contents.setWindowOpenHandler(() => ({ action: 'deny' }));
    contents.setWebRTCIPHandlingPolicy('disable_non_proxied_udp');
    contents.on('will-attach-webview', event => event.preventDefault());
    contents.on('will-frame-navigate', event => {
      if (!event.isMainFrame || !previewRequest(event.url, target)) event.preventDefault();
    });
    contents.on('will-redirect', event => {
      if (!previewRequest(event.url, target)) event.preventDefault();
    });
    contents.on('content-bounds-updated', event => event.preventDefault());
    contents.on('login', (event, _response, _auth, reply) => { event.preventDefault(); reply(); });
    contents.on('before-input-event', (event, input) => {
      const command = browserShortcut(input);
      if (command || (input.type==='keyDown' && input.key==='Escape')) {
        event.preventDefault();
        if (!command || command==='address') {window.webContents.focus();window.webContents.send(command ? 'website:focus-address':'preview:focus-return');}
        else window.webContents.send('browser:shortcut','local',command);
      }
    });
    window.contentView.addChildView(view);
    view.setVisible(false);
    const entry = { view, partition, href: target.href, committed:'', loaded: false, bounds: null, ready: null, documentId:0 };
    current = entry;
    contents.on('did-navigate',(_event,url,code)=>{
      entry.documentId++;
      if(code!==-1 && previewTarget(url,hostOrigin)){entry.committed=url;entry.status=code;entry.routeStartedAt=0;}
    });
    contents.on('did-navigate-in-page',(_event,url,main)=>{
      if(main && previewTarget(url,hostOrigin)) {
        entry.documentId++;
        if (entry.committed && entry.committed.split('#')[0] !== url.split('#')[0]) entry.routeStartedAt=Date.now();
        entry.committed=url;
      }
    });
    contents.on('did-fail-load',(_event,code,_reason,_url,main)=>{if(main && code!==-3)entry.committed='';});
    for (const name of ['did-navigate','did-navigate-in-page','did-start-loading','did-stop-loading','did-fail-load']) contents.on(name, () => {
      if (current === entry && !window.isDestroyed()) window.webContents.send('preview:state', navigation());
    });
    load(entry, target);
    return entry;
  }
  function load(entry, target) {
    const {view} = entry, contents = view.webContents;
    entry.href = target.href;
    entry.loaded = false;
    entry.failure = '';
    entry.committed = '';
    const href = entry.href;
    const timeout = setTimeout(() => { if (!contents.isDestroyed() && entry.href === href) contents.stop(); }, 15000);
    entry.ready = contents.loadURL(target.href).then(() => {
      if (entry.href !== href) return {ok:false};
      entry.loaded = true;
      if (current === entry) view.setVisible(Boolean(entry.bounds));
      return { ok: true };
    }, error => {
      const failure = previewLoadFailure(error);
      if (entry.href === href && current === entry) { view.setVisible(false); entry.failure = failure.message; }
      return failure;
    }).finally(() => clearTimeout(timeout));
  }
  function navigation() {
    if (!current || current.view.webContents.isDestroyed()) return {url:'', back:false, forward:false, loading:false, error:''};
    const wc = current.view.webContents, history = wc.navigationHistory;
    const active = history.getActiveIndex();
    return {url:current.committed, back:active > 0, forward:active >= 0 && active < history.length()-1,
      loading:wc.isLoadingMainFrame(), error:'', status:current.committed ? current.status : undefined};
  }
  function navigate(action) {
    if (!current) return navigation();
    const wc = current.view.webContents, history = wc.navigationHistory;
    const index = history.getActiveIndex();
    if (action === 'back' && index > 0) history.goToIndex(index-1);
    if (action === 'forward' && index+1 < history.length()) history.goToIndex(index+1);
    if (action === 'reload') wc.reload();
    return navigation();
  }
  function set(request) {
    if (request == null) { close(); return { ok: true }; }
    const target = previewTarget(request.url, hostOrigin);
    if (!target) { close(); return { ok: false, message: 'Choose a local development server on a different port.' }; }
    const bounds = previewBounds(request.bounds, window.getContentSize(), window.webContents.getZoomFactor());
    if (!bounds && !current) return { ok: true };
    let entry = current;
    if (!entry || new URL(entry.href).origin !== target.origin) entry = open(target);
    // Showing the recovery controls changes the bounds. Only navigation or an
    // explicit retry should start another request, never that layout change.
    else if (entry.href !== target.href || entry.revision !== request.revision) load(entry,target);
    entry.revision = request.revision;
    entry.bounds = bounds;
    if (bounds) entry.view.setBounds(bounds);
    entry.view.setVisible(Boolean(bounds) && entry.loaded);
    return entry.ready;
  }
  function visibleEntry(expectedUrl) {
    const entry = current;
    const selected = previewTarget(expectedUrl, hostOrigin);
    if (!entry || !selected || entry.href !== selected.href || !entry.loaded || !entry.view.getVisible())
      throw new Error('Open the recorded local preview before marking a point.');
    const contents = entry.view.webContents;
    const url = previewTarget(contents.getURL(), hostOrigin);
    if (!url || url.origin !== selected.origin) throw new Error('The local preview changed.');
    return {entry, contents, url};
  }
  async function capture(expectedUrl) {
    const {entry, contents, url} = visibleEntry(expectedUrl);
    const bounds = entry.view.getBounds();
    const capture = await contents.capturePage();
    if (current !== entry || contents.isDestroyed() || contents.getURL() !== url.href || capture.isEmpty())
      throw new Error('The local preview changed. Try marking it again.');
    const size = capture.getSize();
    const scale = Math.min(1, 1400 / size.width, 1400 / size.height);
    const image = scale < 1 ? capture.resize({width: Math.max(1,Math.round(size.width * scale)),height: Math.max(1,Math.round(size.height * scale))}) : capture;
    const jpeg = image.toJPEG(86);
    if (jpeg.length > 2 * 1024 * 1024) throw new Error('This preview is too large to mark.');
    url.search = ''; url.hash = '';
    return { src:'data:image/jpeg;base64,' + jpeg.toString('base64'), url:url.href,
      width:bounds.width, height:bounds.height };
  }
  async function inspect(expectedUrl, element) {
    const {entry, contents, url} = visibleEntry(expectedUrl);
    const client = contents.debugger;
    if (client.isAttached()) throw Error('A preview inspection is already in progress.');
    const href = url.href;
    client.attach('1.3');
    let timer;
    try {
      const deadline = new Promise((_resolve,reject) => { timer = setTimeout(() => reject(Error('The local preview did not respond.')), 3500); });
      const command = (method, params) => Promise.race([client.sendCommand(method, params), deadline]);
      if (element) {
        const item = entry.elements?.get(element);
        if (!item || entry.elementsUrl !== href) throw Error('Inspect the current page again.');
        await command('DOM.scrollIntoViewIfNeeded', {backendNodeId:item.node});
        await command('DOM.enable');
        await command('Overlay.enable');
        await command('Overlay.highlightNode', {backendNodeId:item.node, highlightConfig:{
          borderColor:{r:30,g:182,b:155,a:1}, contentColor:{r:30,g:182,b:155,a:0.18}
        }});
        if (current !== entry || contents.getURL() !== href) throw Error('The local preview changed.');
        const picture = await capture(expectedUrl);
        return {src:picture.src, title:item.role + ' · ' + item.name, source:picture.url,
          capturedAt:new Date().toISOString(), accessibleText:item.role + ': ' + item.name};
      }
      const {nodes} = await command('Accessibility.getFullAXTree',{depth:8});
      if (current !== entry || contents.getURL() !== href) throw Error('The local preview changed.');
      entry.elements = new Map(); entry.elementsUrl = href;
      const displayRoles = new Set(['button','link','heading','checkbox','radio','tab','menuitem','combobox','img','listitem']);
      for (const node of nodes) {
        const role = node.role?.value, name = node.name?.value;
        if (node.ignored || !displayRoles.has(role) || typeof name !== 'string' || !name.trim() || !node.backendDOMNodeId) continue;
        entry.elements.set(randomUUID(),{role, name:name.trim().slice(0,160), node:node.backendDOMNodeId});
        if (entry.elements.size === 100) break;
      }
      return [...entry.elements].map(([id,{role,name}])=>({id,role,name}));
    } finally {
      clearTimeout(timer);
      if (!contents.isDestroyed() && client.isAttached()) client.detach();
    }
  }
  window.once('close', close);
  window.webContents.on('did-start-navigation', event => {
    if (event.isMainFrame && !event.isSameDocument) close();
  });
  window.webContents.on('render-process-gone', close);
  function agentGuest(expectedUrl) {
    const entry = current;
    const requested = new URL(expectedUrl).href;
    if (!entry || (entry.href !== requested && entry.committed !== requested)) return null;
    if (entry.failure) throw Error(entry.failure);
    const contents = entry.view.webContents;
    if (contents.isDestroyed() || !entry.loaded || !entry.view.getVisible() || contents.isLoadingMainFrame() || !entry.committed) return null;
    if (entry.status >= 400) throw Error('The local page returned HTTP ' + entry.status + '.');
    if (!previewRequest(contents.getURL(), new URL(expectedUrl))) throw Error('The local page changed origin.');
    return {contents,url:contents.getURL(),documentId:entry.documentId,routeStartedAt:entry.routeStartedAt || 0};
  }
  return { set, close, capture, inspect, navigate, navigation, agentGuest };
}

module.exports = { createPreview, previewTarget, previewRequest, previewBounds, previewLoadFailure };
