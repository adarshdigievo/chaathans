const { app, autoUpdater, BrowserWindow, desktopCapturer, globalShortcut, nativeImage, systemPreferences, dialog, ipcMain, Menu, nativeTheme, powerMonitor, powerSaveBlocker, screen, session, shell, Tray, WebContentsView } = require('electron');
const fs = require('node:fs');
const { randomBytes } = require('node:crypto');
const os = require('node:os');
const path = require('node:path');
const { desktopNotices } = require('./notifications.cjs');
const { chimePlayer, desktopSounds } = require('./notification-sounds.cjs');
const { windowsDataDirectory, migrateWindowsData, hostEnv, isTrusted, isWorkspaceDocument, startService, syncAwake, workspaceService } = require('./host.cjs');
const { projectShells, startProjectShell, openSystemTerminal } = require('./project-shell.cjs');
const { projectDevScript, startProjectDevShell } = require('./project-dev-script.cjs');
const { websiteBrowser } = require('./website-browser.cjs');
const { appshots } = require('./appshots.cjs');
const { appshotShortcut } = require('./appshot-shortcut.cjs');
const { createTabExtension } = require('./tab-extension.cjs');
const { composerDrafts } = require('./composer-drafts.cjs');
const { watchChatDownloads } = require('./chat-downloads.cjs');
const { createPreview } = require('./preview.cjs');
const { openInEditor, listEditors } = require('./editor.cjs');
const { updates } = require('./updates.cjs');
const { saveGitHubInstaller } = require('./github-installer.cjs');
const { handleInstaller } = require('./installer.cjs');
const { loadWindow } = require('./load-window.cjs');
const { watchWindowBounds } = require('./window-bounds.cjs');

const { configureIdentity, packaged, showAbout } = require('./about.cjs');
const offscreenTest = process.env.CHAATHANS_TEST_OFFSCREEN === '1';
const backgroundLaunch = process.argv.includes('--background');
if (offscreenTest) {
  const profile = process.env.CHAATHANS_DATA_DIR;
  const roots = [os.tmpdir(), ...(process.platform === 'darwin' ? ['/tmp'] : [])].map(p => fs.realpathSync(p));
  // Offscreen tests get a disposable workspace and a separate singleton lock.
  const target = profile && (fs.existsSync(profile) ? fs.realpathSync(profile)
    : path.join(fs.realpathSync(path.dirname(profile)), path.basename(profile)));
  if (!target || !roots.some(root => target.startsWith(root + path.sep))) {
    console.error('Offscreen desktop tests require a separate profile in the temporary directory.');
    process.exit(2);
  }
  if (process.platform === 'darwin') app.setActivationPolicy('prohibited');
}
configureIdentity();
if (process.platform === 'linux') app.setDesktopName('dev.chaathans.Chaathans.desktop');
let squirrel = false;
if (process.platform === 'win32' && !process.windowsStore) {
  const directory = path.dirname(process.execPath);
  squirrel = packaged && path.basename(directory) === 'app-' + app.getVersion() && fs.existsSync(path.join(directory, '..', 'Update.exe'));
  app.setAppUserModelId(squirrel ? 'com.squirrel.Chaathans.Chaathans' : 'dev.chaathans.desktop');
}
app.enableSandbox();
const root = path.resolve(__dirname, '../..');
const resources = process.resourcesPath;
const embeddedPython = path.join(resources, 'runtime/python/python.exe');
const portable = packaged && process.platform === 'win32' && fs.existsSync(embeddedPython);
const executable = portable ? embeddedPython : packaged
  ? path.join(resources, 'runtime', process.platform === 'win32' ? 'chaathans-service.exe' : 'chaathans-service')
  : path.join(root, '.venv', ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']));
const serviceArgs = portable ? ['-I', '-m', 'chaathans.cli'] : packaged ? [] : ['-m', 'chaathans.cli'];

function windowsWorkspace() {
  const local = process.env.LOCALAPPDATA || app.getPath('appData');
  return windowsDataDirectory(local, folder => {
    migrateWindowsData(executable, serviceArgs, folder, !offscreenTest && !backgroundLaunch);
  }, process.windowsStore ? undefined : process.argv[1]);
}

let dataDir;
try {
  dataDir = process.env.CHAATHANS_DATA_DIR || (
    process.platform === 'darwin' ? path.join(os.homedir(), 'Library/Application Support', packaged ? 'Chaathans' : 'Chaathans Development') :
    process.platform === 'win32' ? windowsWorkspace() :
    path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local/share'), 'chaathans')
  );
  // Create the chat database's parent privately before Chromium creates its profile.
  fs.mkdirSync(dataDir, { recursive: true, mode: 0o700 });
  app.setPath('userData', path.join(dataDir, 'desktop'));
} catch {
  if (offscreenTest || backgroundLaunch) console.error('Chaathans could not open the workspace.');
  else dialog.showErrorBox('Chaathans could not open the workspace', dataDir ? `Check that you can write to this folder:
${dataDir}` : 'Could not copy the existing workspace to ChaathansData. Close other Chaathans hosts, check disk space and make sure the destination is empty. The original workspace was kept.');
  app.exit(1);
}
let win, trustedSession, origin, initialUrl, host, updater, timer, tray;
let preview, browser, shells, shellGeneration = 0, blocker = null;
let captureShortcut, captureRequested = false, captureListenerReady = false;
let quitting = false;
let exited = false;
let initialized = false;
let pendingReveal = false;
let claimAgentUpdate, agentBrowsing, agentTerminals;
let lastActivity = null, awakeDeadline, suspended = false;

function applyPowerState(activity, onBattery) {
  clearTimeout(awakeDeadline);
  lastActivity = activity;
  if (activity?.tonight_awake_until && onBattery === undefined) {
    try { onBattery = powerMonitor.isOnBatteryPower(); } catch { /* Power source unavailable. */ }
  }
  blocker = syncAwake(powerSaveBlocker, blocker, activity, onBattery);
  const remaining = Date.parse(activity?.tonight_awake_until) - Date.now();
  if (remaining > 0 && onBattery === false) {
    awakeDeadline = setTimeout(() => applyPowerState(lastActivity), Math.min(remaining, 2147483647));
  }
}

function stopPolling() {
  clearTimeout(timer);
  chimes.stop();
  applyPowerState(null);
}
async function getApi(route, timeout = 5000, options = {}) {
  const response = await trustedSession.fetch(origin + route, { ...options, credentials: 'include', signal: AbortSignal.timeout(timeout) });
  if (!response.ok) throw new Error('The local service is unavailable.');
  return response.json();
}
const notifyDesktop = desktopNotices({
  Notification: require('electron').Notification, directory: dataDir,
  claimAgentUpdate: id => claimAgentUpdate(id),
  navigate: (view, id, run) => {
    void openWindow().then(() => {
      if (!win || win.isDestroyed()) return;
      const params = view === 'digest' ? { message:id } : run ? {id, run} : {id};
      const target = origin + '/#/' + view + '?' + new URLSearchParams(params);
      // Clicking the same destination again does not emit a hashchange.
      if (view === 'settings' && id === 'agent-updates' && win.webContents.getURL() === target)
        return win.webContents.send('notifications:focus-agent-updates');
      return win.loadURL(target);
    }).catch(fatal);
  },
});
const chimes = chimePlayer(WebContentsView, offscreenTest);
const notifySound = desktopSounds(dataDir, chimes);
async function poll() {
  try {
    const activity = await getApi('/api/desktop/activity');
    if (!quitting && !suspended) {
      void agentBrowsing?.claim(activity.browser_pending).catch(() => {});
      void agentTerminals?.poll(activity.terminal_pending).catch(() => {});
      applyPowerState(activity);
      if (updater.state().status !== 'waiting' || !shells.busy()) void updater.tick(activity).catch(() => {});
      // Offscreen workspaces exercise the normal sound path using a hard-muted player.
      await Promise.allSettled([
        offscreenTest ? undefined : notifyDesktop(activity.notifications),
        notifySound(activity.sound_events),
      ]);
    }
  } catch { applyPowerState(null); }
  if (!quitting) timer = setTimeout(poll, 4000);
}
const captures = appshots({desktopCapturer, nativeImage, systemPreferences}, () => win);
function trustedSender(event) {
  return !!win && event.sender === win.webContents && event.senderFrame === win.webContents.mainFrame &&
    isTrusted(event.senderFrame.url, origin);
}
function trustedHandler(name, handler) {
  ipcMain.handle(name, (event, ...args) => {
    if (!trustedSender(event)) throw new Error('This window cannot use desktop controls.');
    return handler(...args);
  });
}
async function openExternalLink(url) {
  let target;
  try { target = new URL(url); } catch { return; }
  if (!['https:', 'http:'].includes(target.protocol) || target.username || target.password ||
      isTrusted(url, origin) || !win || win.isDestroyed()) return;
  const result = await dialog.showMessageBox(win, { type: 'question', buttons: ['Cancel', 'Open link'],
    defaultId: 0, cancelId: 0, message: 'Open this link in your browser?', detail: target.href });
  if (result.response === 1) await shell.openExternal(target.href);
}
async function openWindow({background = false} = {}) {
  if (!origin || quitting) return;
  background ||= offscreenTest;
  if (!win && initialized) await host.reconnect();
  if (quitting) return;
  if (win) {
    if (!background) { if (win.isMinimized()) win.restore(); win.show(); win.focus(); }
    return;
  }
  const window = new BrowserWindow({
    title: 'Chaathans', width: 1280, height: 850, minWidth: 400, minHeight: 420,
    show: false, ...(offscreenTest ? {focusable:false, skipTaskbar:true} : {}),
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#181715' : '#faf9f7',
    ...(process.platform === 'darwin' ? { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 16, y: 13 } } : {}),
    ...(process.platform === 'win32' ? {
      titleBarStyle: 'hidden', autoHideMenuBar: true,
      titleBarOverlay: { height: 40, color: 'transparent', symbolColor: nativeTheme.shouldUseDarkColors ? '#ffffff' : '#000000' },
    } : {}),
    icon: path.join(__dirname, '../assets/chaathans.png'),
    webPreferences: { session: trustedSession, preload: path.join(__dirname, 'preload.cjs'),
      sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true, webviewTag: false,
      ...(offscreenTest ? {backgroundThrottling:false} : {}), navigateOnDragDrop: false, devTools: !packaged },
  });
  win = window;
  if (process.platform === 'darwin') watchWindowBounds(window, screen);
  preview = createPreview(window, origin, { session, WebContentsView });
  browser = websiteBrowser(window, origin, { session, WebContentsView });
  const disconnectShell = () => { agentTerminals?.shutdown(); shellGeneration++; shells?.close(); };
  window.once('closed', () => { agentBrowsing?.setScope(null); disconnectShell(); captures.reset(); captureListenerReady = false; captureRequested = false; preview = null; browser = null; win = null; });
  window.webContents.on('render-process-gone', () => { agentBrowsing?.setScope(null); disconnectShell(); captures.reset(); captureListenerReady = false; });
  window.webContents.on('did-start-navigation', event => {
    if (event.isMainFrame && !event.isSameDocument) { agentBrowsing?.setScope(null); disconnectShell(); captures.reset(); captureListenerReady = false; }
  });
  window.webContents.setWindowOpenHandler(({ url }) => { void openExternalLink(url); return { action: 'deny' }; });
  window.webContents.on('will-navigate', event => {
    if (!isTrusted(event.url, origin)) { event.preventDefault(); void openExternalLink(event.url); }
  });
  window.webContents.on('will-frame-navigate', event => {
    if (!event.isMainFrame && !isWorkspaceDocument(event.url, origin)) event.preventDefault();
  });
  window.webContents.on('will-attach-webview', e => e.preventDefault());
  await loadWindow(window, initialUrl || origin + '/', !background);
  initialUrl = undefined;
}
function showWindow() { openWindow().catch(fatal); }
function requestWorkspace() {
  if (initialized) showWindow();
  else pendingReveal = true;
}
function deliverCaptureShortcut() {
  if (!captureRequested || !captureListenerReady || !win || win.isDestroyed() || !isTrusted(win.webContents.getURL(), origin)) return;
  captureRequested = false;
  win.webContents.send('appshot:shortcut');
}
function startShortcutCapture() {
  if (quitting || !origin) return;
  captureRequested = true;
  // The macOS system picker should open over the app the user is looking at.
  void openWindow({background:process.platform === 'darwin'}).then(deliverCaptureShortcut).catch(fatal);
}
function fatal(error) {
  if (quitting) return;
  const detail = String(error.message || error).replace(/\/auth\/[A-Za-z0-9_-]+/g, '/auth/[redacted]');
  if (initialized) {
    if (offscreenTest || (backgroundLaunch && !win?.isVisible())) console.error('Could not open the workspace.');
    else void dialog.showMessageBox({type:'warning', message:'Could not open the workspace.',
      detail:'Choose Show workspace to try again.', buttons:['OK']});
    return;
  }
  if (offscreenTest || (backgroundLaunch && !win?.isVisible())) console.error('Chaathans could not start:', detail);
  else dialog.showErrorBox('Chaathans could not start', detail);
  app.quit();
}
async function setup() {
  if (process.platform === 'darwin' && process.defaultApp) {
    app.dock.setIcon(nativeImage.createFromPath(path.join(__dirname, '../assets/chaathans.png')));
  }
  trustedHandler('notifications:preview-sound', kind => chimes.play(kind));
  const node = process.platform === 'win32' ? 'node.exe' : 'node';
  const env = hostEnv(packaged ? path.join(resources, 'runtime/agents') : path.join(root, 'agents'),
    packaged ? path.join(resources, 'runtime', node) : path.join(root, 'desktop/node_modules/node/bin', node), dataDir);
  const desktopProof = randomBytes(32).toString('hex');
  env.CHAATHANS_DESKTOP_PROOF = desktopProof;
  shells = projectShells(executable, serviceArgs, env);
  trustedSession = session.fromPartition('chaathans-service');
  host = workspaceService(port => startService(executable, serviceArgs, env, dataDir, port), async url => {
    const response = await trustedSession.fetch(url, {credentials:'include', signal:AbortSignal.timeout(10000)});
    if (!response.ok) throw new Error('Could not reconnect to the local workspace.');
    await response.body?.cancel();
    await getApi('/api/desktop/activity');
  }, () => applyPowerState(null));
  const connection = await host.ready;
  origin = connection.origin;
  initialUrl = connection.url;
  watchChatDownloads(trustedSession, origin, detail => {
    if (quitting || !win || win.isDestroyed()) return;
    void dialog.showMessageBox(win, { type: 'warning', message: 'Could not save the chat file.', detail });
  });
  const drafts = composerDrafts(path.join(app.getPath('userData'), 'composer-drafts'));
  ipcMain.on('drafts:value', (event, key, value) => {
    try {
      if (!trustedSender(event)) throw Error('Untrusted window.');
      event.returnValue = {ok:true, value:drafts.value(key,value)};
    } catch { event.returnValue = {ok:false}; }
  });
  trustedHandler('drafts:files', (scope, entries) => drafts.files(scope, entries));
  trustedHandler('workspace:reconnect', async () => { await host.reconnect(); });
  if (process.platform === 'win32') {
    trustedHandler('workspace:application-menu', () => {
      Menu.getApplicationMenu()?.popup({ window: win, x: 8, y: 40 });
    });
    trustedHandler('workspace:caption-theme', (color, symbolColor) => {
      const rgb = value => typeof value === 'string' && /^rgb\(\d{1,3}, \d{1,3}, \d{1,3}\)$/.test(value);
      if (rgb(color) && rgb(symbolColor)) win.setTitleBarOverlay({ color, symbolColor });
    });
  }
  trustedHandler('workspace:toggle-maximized', () => {
    if (win.isFullScreen()) return;
    if (win.isMaximized()) win.unmaximize();
    else win.maximize();
  });
  trustedSession.setPermissionRequestHandler((wc, permission, answer) => answer(permission === 'display-capture' && captures.permitted(wc)));
  trustedSession.setPermissionCheckHandler((wc, permission) => permission === 'display-capture' && captures.permitted(wc));
  trustedSession.setDisplayMediaRequestHandler(captures.grant);
  trustedSession.webRequest.onBeforeRequest((details, callback) => {
    callback({ cancel: !host.acceptingRequests() || !isTrusted(details.url, origin) });
  });
  trustedSession.webRequest.onBeforeSendHeaders((details, callback) => {
    // These user actions can request an idle-sleep blocker on this desktop.
    const activityRoute = /^\/api\/(?:chats\/[a-f0-9]{32}\/messages|runs\/[a-f0-9]{32}\/retry|tonight)$/;
    if (details.method === 'POST' && isTrusted(details.url, origin) && activityRoute.test(new URL(details.url).pathname)) {
      details.requestHeaders['X-Chaathans-Desktop'] = desktopProof;
    }
    callback({ requestHeaders: details.requestHeaders });
  });
  const post = (url, value) => getApi(url, 20000, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Chaathans-Desktop': desktopProof }, body: JSON.stringify(value) });
  const credentials = require('./local-sign-in.cjs').localCredentials(path.join(dataDir,'local-browser-sign-ins'),require('electron').safeStorage);
  agentBrowsing = require('./agent-browser.cjs').agentBrowser({post, window:()=>win, hostOrigin:origin,
    preview:()=>preview, website:()=>browser, credentials});
  agentTerminals = require('./agent-terminal.cjs').agentTerminal({post, window:()=>win, shells});
  trustedHandler('agent-terminal:scope', chatId => agentTerminals.setScope(chatId));
  trustedHandler('agent-terminal:start', (id, chatId, cols, rows) => agentTerminals.start(id, chatId, cols, rows));
  trustedHandler('agent-terminal:detach', id => agentTerminals.detach(id));
  trustedHandler('agent-browser:scope', chatId => agentBrowsing.setScope(chatId));
  trustedHandler('agent-browser:accept', id => agentBrowsing.accept(id));
  trustedHandler('agent-browser:ready', id => agentBrowsing.ready(id));
  trustedHandler('browser:local-login', async (projectId, address, pair, persist) => {
    await projectFolder(projectId);
    const target = require('./preview.cjs').previewTarget(address,origin);
    const displayed = preview.navigation().url;
    if (!target || !displayed || target.origin !== new URL(displayed).origin) throw Error('Open the local site in this project first.');
    credentials.set(projectId,target.origin,pair,persist === true);
  });
  claimAgentUpdate = async id => (await post('/api/agents/updates/notice/seen', {id, surface:'desktop'})).claimed;
  const channel = packaged ? require('./release.json') : {};
  const sparkle = process.platform === 'darwin' && channel.sparkle === true &&
    require('./native-update.cjs').sparkleHelper(process.execPath);
  const appImage = process.platform === 'linux' && process.env.APPDIR &&
    process.execPath === path.join(process.env.APPDIR, 'usr/lib/chaathans/Chaathans') ? process.env.APPIMAGE : undefined;
  updater = updates({ version: app.getVersion(), platform: process.platform, arch: process.arch,
    onAvailable: version => {
      if (win && !win.isDestroyed()) win.webContents.send('updates:available', version);
    },
    directory: path.join(app.getPath('userData'), 'updates'), channel, squirrel, sparkle,
    // The offscreen update fixture embeds its disposable profile in both apps.
    customMacWorkspace: !offscreenTest && Boolean(process.env.CHAATHANS_DATA_DIR),
    macSigned: process.platform === 'darwin' && channel.macSigned === true && app.isInApplicationsFolder(),
    executablePath: process.execPath, openReleasePage: url => shell.openExternal(url),
    openDiskImage: async file => {
      if (process.platform !== 'darwin' || path.extname(file) !== '.dmg' || await shell.openPath(file)) {
        throw new Error('Could not open the disk image. Save the installer and open it in Finder.');
      }
    },
    saveInstaller: (asset, progress) => saveGitHubInstaller(asset, progress, {
      chooseDestination: async name => {
        const options = { defaultPath: path.join(app.getPath('downloads'), name) };
        const result = win && !win.isDestroyed() ? await dialog.showSaveDialog(win, options) : await dialog.showSaveDialog(options);
        return result.canceled ? null : result.filePath;
      },
      reveal: file => shell.showItemInFolder(file),
    }),
    appImage, msix: process.windowsStore, autoUpdater,
    drain: async enabled => {
      if (!enabled) shells.pauseStarts(false);
      const activity = await post('/api/desktop/update-drain', { enabled });
      if (enabled && shells.busy()) {
        activity.active_tasks++;
        activity.active_titles.unshift('Close open terminals to restart');
      }
      if (enabled && !activity.active_tasks) shells.pauseStarts(true);
      return activity;
    },
    backup: () => post('/api/desktop/update-backup', {}),
    isQuitting: () => quitting,
    restart: async nextImage => {
      quitting = true; stopPolling(); await host.stop(); exited = true;
      if (nextImage) {
        // The current AppDir vanishes on exit. Start the verified replacement
        // directly, outside the old mount, after releasing the workspace lock.
        const args = backgroundLaunch ? ['--background'] : [];
        if (path.basename(process.env.APPDIR || '').startsWith('appimage_extracted_')) {
          args.unshift('--appimage-extract-and-run');
        }
        const env = { ...process.env };
        delete env.APPIMAGE;
        delete env.APPDIR;
        delete env.ARGV0;
        app.releaseSingleInstanceLock();
        const child = require('node:child_process').spawn(nextImage, args, {
          cwd: path.dirname(nextImage), detached: true, stdio: 'ignore', env,
        });
        child.once('error', () => {
          if (!offscreenTest) dialog.showErrorBox('Open Chaathans manually', 'The updated AppImage could not be launched.');
          app.quit();
        });
        child.once('spawn', () => { child.unref(); app.quit(); });
      } else autoUpdater.quitAndInstall();
    },
  });
  async function projectFolder(id, chatId) {
    if (typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id)) throw new Error('Choose an existing project.');
    const generation = shellGeneration;
    if (chatId !== undefined && (typeof chatId !== 'string' || !/^[a-f0-9]{32}$/.test(chatId)))
      throw new Error('Choose an existing chat.');
    const project = await getApi('/api/projects/' + id + (chatId ? '?chat_id=' + chatId : ''));
    if (generation !== shellGeneration) throw new Error('The workspace window has closed.');
    return project.path;
  }
  trustedHandler('shell:start', async (id, cols, rows, chatId) => {
    const directory = await projectFolder(id, chatId);
    const checkout = chatId ? () => projectFolder(id, chatId) : undefined;
    return startProjectShell(shells, directory, cols, rows, checkout);
  });
  trustedHandler('shell:dev-script', async (id, chatId) => projectDevScript(id, await projectFolder(id, chatId)));
  trustedHandler('shell:start-dev', async (id, revision, cols, rows, chatId) => {
    const generation = shellGeneration;
    const directory = await projectFolder(id, chatId);
    const checkWindow = () => {
      if (generation !== shellGeneration) throw new Error('The workspace window has closed.');
    };
    const checkout = chatId ? () => projectFolder(id, chatId) : undefined;
    return startProjectDevShell(shells, id, directory, revision, cols, rows, checkWindow, checkout);
  });
  trustedHandler('shell:action', async (id, cols, rows, expected) => {
    const generation = shellGeneration;
    if (typeof id === 'string' && id.startsWith('gh.') && !(await getApi('/api/builtins/github-watcher')).enabled)
      throw new Error('Enable GitHub Watcher in Settings to use its setup commands.');
    if (generation !== shellGeneration) throw new Error('The workspace window has closed.');
    return shells.openAction(id, cols, rows, expected);
  });
  trustedHandler('shell:system', async (id, chatId) => openSystemTerminal(await projectFolder(id, chatId)));
  trustedHandler('shell:read', id => shells.read(id));
  trustedHandler('shell:write', (id, command) => shells.write(id, command));
  trustedHandler('shell:close', id => typeof id === 'string' ? agentTerminals.close(id) : undefined);
  trustedHandler('preview:navigate', action => preview.navigate(action));
  trustedHandler('github:open-pull-request', async url => {
    if (typeof url !== 'string' || !/^https:\/\/github\.com\/[A-Za-z0-9_-]{1,39}\/[A-Za-z0-9_.-]{1,100}\/pull\/[1-9]\d{0,14}$/.test(url)
        || new URL(url).href !== url) throw Error('Choose a GitHub pull request.');
    await shell.openExternal(url);
  });
  trustedHandler('browser:external', async mode => {
    const url = mode === 'local' ? preview.navigation().url : mode === 'website' ? browser.state().url : '';
    let target;
    try { target = new URL(url); } catch { throw Error('Open a page first.'); }
    if (!['https:', 'http:'].includes(target.protocol) || target.username || target.password ||
        target.port === new URL(origin).port || /^(?:auth|oauth|token|session|invite|reset-password)$/i.test(target.pathname.split('/').at(-2) || '') ||
        [...target.searchParams.keys()].some(key => /token|secret|pass|authorization|api[_-]?key|^code$/i.test(key))) throw Error('This address cannot be shared with another browser.');
    await shell.openExternal(target.href);
  });
  trustedHandler('website:command', request => browser.command(request));
  trustedHandler('appshot:pick', async (withText,token) => {
    const owner = win;
    try {
      const image = await captures.captureMac(withText,token);
      if (image && win === owner) showWindow();
      return image;
    } catch (error) {
      if (win === owner && error.name !== 'AbortError') showWindow();
      throw error;
    }
  });
  trustedHandler('appshot:windows', () => captures.listWindows());
  trustedHandler('appshot:arm', id => captures.arm(id));
  trustedHandler('appshot:cancel', () => captures.reset());
  captureShortcut = appshotShortcut({directory:app.getPath('userData'), globalShortcut, invoke:startShortcutCapture});
  function captureSettings() {
    return {...captureShortcut.state(), screenPermission:process.platform === 'darwin' ? systemPreferences.getMediaAccessStatus('screen') : 'unavailable'};
  }
  trustedHandler('appshot:settings', captureSettings);
  trustedHandler('appshot:set-shortcut', value => { captureShortcut.set(value); return captureSettings(); });
  trustedHandler('appshot:shortcut-ready', () => { captureListenerReady = true; deliverCaptureShortcut(); });
  trustedHandler('appshot:screen-settings', () => {
    if (process.platform !== 'darwin') throw Error('Screen Recording settings are available on macOS.');
    return shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture');
  });
  const tabExtension = createTabExtension({app, shell, packaged});
  trustedHandler('tab-extension:prepare', () => tabExtension.prepare());
  trustedHandler('tab-extension:show-folder', () => tabExtension.showFolder());
  trustedHandler('tab-extension:open-browser', browserName => tabExtension.openManager(browserName));
  trustedHandler('preview:inspect', (url, element) => preview.inspect(url, element));
  trustedHandler('preview:capture', url => preview.capture(url));
  trustedHandler('preview:set', request => preview.set(request));
  trustedHandler('chooser:folder', async () => {
    const result = await dialog.showOpenDialog(win, { title: 'Choose a project folder', properties: ['openDirectory', 'createDirectory'] });
    return result.canceled ? null : result.filePaths[0];
  });
  trustedHandler('chooser:folders', async () => {
    const result = await dialog.showOpenDialog(win, { title: 'Choose project folders', properties: ['openDirectory', 'multiSelections'] });
    return result.canceled ? [] : result.filePaths;
  });
  trustedHandler('editor:list', () => listEditors(file => app.getFileIcon(file, { size: 'small' })));
  trustedHandler('editor:project', async (id, editor) => {
    const folder = await projectFolder(id);
    const preferred = editor === undefined
      ? (await getApi('/api/state', 5000, { headers: { 'X-Chaathans-View': 'summary' } })).preferences.editor
      : editor;
    await openInEditor(folder, preferred || 'code');
  });
  trustedHandler('updates:state', () => updater.state());
  trustedHandler('updates:check', () => updater.check());
  trustedHandler('updates:automatic', value => updater.automatic(value));
  trustedHandler('updates:download', dmgId => updater.download(dmgId));
  trustedHandler('updates:restart', id => updater.updateAndRestart(id));
  trustedHandler('updates:install', whenIdle => updater.install(whenIdle === true));
  trustedHandler('updates:cancel', () => updater.cancel());
  const appItems = [
    { id:'about-chaathans', label:'About Chaathans', click:()=>showAbout(async()=>{
      const response=await trustedSession.fetch(origin+'/licenses/frontend.txt', {credentials:'include',signal:AbortSignal.timeout(3000)});
      if(!response.ok || !response.headers.get('content-type')?.includes('text/plain'))return '';
      return response.text();
    }, offscreenTest).catch(error=>{
      if (offscreenTest) console.error(error.message);
      else dialog.showErrorBox('Could not show About Chaathans', error.message);
    }) }, { type: 'separator' }, { label: 'Show workspace', click: showWindow },
    ...(process.platform === 'darwin' ? [{ type: 'separator' }, { role: 'hide' }, { role: 'hideOthers' }, { role: 'unhide' }] : []),
    { type: 'separator' }, { role: 'quit', label: 'Quit Chaathans' },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: 'Chaathans', submenu: appItems }, { label: 'File', submenu: [{ role: 'close' }] }, { role: 'editMenu' },
    { label: 'View', submenu: [{ role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' }, { role: 'togglefullscreen' },
      {type:'separator'}, {label:'Manage interface customizations', accelerator:'CmdOrCtrl+Alt+,', click:async()=>{
        await openWindow();
        if(win && origin) await win.loadURL(origin+'/#/settings?id=interface-recovery');
      }}] },
    { role: 'windowMenu' },
  ]));
  if (process.platform !== 'darwin' && !offscreenTest) {
    tray = new Tray(path.join(__dirname, '../assets/chaathans.png'));
    tray.setToolTip('Chaathans · Local service running');
    tray.setContextMenu(Menu.buildFromTemplate([{ label: 'Show workspace', click: showWindow }, { role: 'quit' }]));
    tray.on('click', showWindow);
  }
  await openWindow({ background: backgroundLaunch });
  powerMonitor.on('on-battery', () => applyPowerState(lastActivity, true));
  powerMonitor.on('on-ac', () => applyPowerState(lastActivity, false));
  powerMonitor.on('suspend', () => { suspended = true; chimes.stop(); applyPowerState(null); });
  powerMonitor.on('resume', () => { suspended = false; });
  initialized = true;
  if (backgroundLaunch && pendingReveal) showWindow();
  void poll();
}
app.on('window-all-closed', () => { /* Dock or tray reopens the workspace while watches keep running. */ });
app.on('activate', () => {
  // Launch Services can send an initial activation for a background launch.
  if (backgroundLaunch && process.platform === 'darwin' && !app.isActive()) return;
  requestWorkspace();
});
app.on('before-quit', e => {
  captureShortcut?.close();
  agentTerminals?.shutdown();
  const terminalShutdown = shells?.close();
  quitting = true;
  stopPolling();
  if (host && !exited) {
    e.preventDefault();
    Promise.all([host.stop(), terminalShutdown]).finally(() => { exited = true; app.quit(); });
  }
});
if (handleInstaller(process.argv, () => app.quit())) { /* Installer owns this launch. */ }
else if (!app.requestSingleInstanceLock({background: backgroundLaunch})) app.quit();
else {
  app.on('second-instance', (_event, _argv, _cwd, request) => {
    if (!request?.background) requestWorkspace();
  });
  app.whenReady().then(setup).catch(fatal);
}
