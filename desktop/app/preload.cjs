const { contextBridge, ipcRenderer } = require('electron');

// The workspace theme can differ from the system theme, including after startup.
if (process.platform === 'win32') {
  window.addEventListener('DOMContentLoaded', () => {
    const root = document.documentElement;
    // Electron exposes the overlay geometry even when the CSS display mode is browser.
    const overlay = navigator.windowControlsOverlay;
    const layout = () => root.classList.toggle('windows-overlay', !!overlay?.visible);
    overlay?.addEventListener('geometrychange', layout);
    layout();
    const update = () => {
      if (!root.dataset.theme) return;
      const style = getComputedStyle(root);
      void ipcRenderer.invoke('workspace:caption-theme', style.backgroundColor, style.color);
    };
    new MutationObserver(update).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    update();
  }, { once: true });
}

let captureListener, capturePending = false;
ipcRenderer.on('appshot:shortcut', () => {
  if (captureListener) captureListener();
  else capturePending = true;
});

ipcRenderer.on('notifications:focus-agent-updates', () => {
  window.dispatchEvent(new Event('chaathans:focus-agent-updates'));
});

contextBridge.exposeInMainWorld('chaathansDesktop', Object.freeze({
  platform: process.platform,
  ...(process.platform === 'win32' ? { showApplicationMenu: () => ipcRenderer.invoke('workspace:application-menu') } : {}),
  toggleWindowMaximized: () => ipcRenderer.invoke('workspace:toggle-maximized'),
  reconnectWorkspace: () => ipcRenderer.invoke('workspace:reconnect'),
  previewNotificationSound: kind => ipcRenderer.invoke('notifications:preview-sound', kind),
  draftValue: (key, value) => {
    const result = ipcRenderer.sendSync('drafts:value', key, value);
    if (!result?.ok) throw Error('The workspace could not access this draft.');
    return result.value;
  },
  readDraftFiles: scope => ipcRenderer.invoke('drafts:files', scope),
  writeDraftFiles: (scope, files) => ipcRenderer.invoke('drafts:files', scope, files),
  openSystemTerminal: (id, chatId) => ipcRenderer.invoke('shell:system', id, chatId),
  startShell: (projectId, cols, rows, chatId) => ipcRenderer.invoke('shell:start', projectId, cols, rows, chatId),
  projectDevScript: (projectId, chatId) => ipcRenderer.invoke('shell:dev-script', projectId, chatId),
  startProjectDevShell: (projectId, revision, cols, rows, chatId) => ipcRenderer.invoke('shell:start-dev', projectId, revision, cols, rows, chatId),
  startActionTerminal: (id, cols, rows, expected) => ipcRenderer.invoke('shell:action', id, cols, rows, expected),
  setTerminalChat: chatId => ipcRenderer.invoke('agent-terminal:scope', chatId),
  startAgentTerminal: (id, chatId, cols, rows) => ipcRenderer.invoke('agent-terminal:start', id, chatId, cols, rows),
  detachAgentTerminal: id => ipcRenderer.invoke('agent-terminal:detach', id),
  onTerminalRequest: callback => {
    const listener = (_event, request) => callback(request);
    ipcRenderer.on('agent-terminal:show', listener);
    return () => ipcRenderer.removeListener('agent-terminal:show', listener);
  },
  readShell: id => ipcRenderer.invoke('shell:read', id),
  writeShell: (id, command) => ipcRenderer.invoke('shell:write', id, command),
  closeShell: id => ipcRenderer.invoke('shell:close', id),
  onBrowserShortcut: callback => {
    const listener=(_event,mode,action)=>callback(mode,action);
    ipcRenderer.on('browser:shortcut',listener);
    return ()=>ipcRenderer.removeListener('browser:shortcut',listener);
  },
  setBrowserChat: chatId => ipcRenderer.invoke('agent-browser:scope', chatId),
  acceptBrowserRequest: id => ipcRenderer.invoke('agent-browser:accept', id),
  browserRequestReady: id => ipcRenderer.invoke('agent-browser:ready', id),
  onBrowserRequest: callback => {
    const listener = (_event, request) => callback(request);
    ipcRenderer.on('agent-browser:show', listener);
    return () => ipcRenderer.removeListener('agent-browser:show', listener);
  },
  setLocalLogin: (projectId, url, pair, remember) => ipcRenderer.invoke('browser:local-login', projectId,url,pair,remember),
  openBrowserPage: mode => ipcRenderer.invoke('browser:external', mode),
  openPullRequest: url => ipcRenderer.invoke('github:open-pull-request', url),
  navigatePreview: action => ipcRenderer.invoke('preview:navigate',action),
  onPreviewState: callback => {
    const listener = (_event, state) => callback(state);
    ipcRenderer.on('preview:state', listener);
    return () => ipcRenderer.removeListener('preview:state', listener);
  },
  website: request => ipcRenderer.invoke('website:command', request),
  onWebsiteState: callback => {
    const listener = (_event, state) => callback(state);
    ipcRenderer.on('website:state', listener);
    return () => ipcRenderer.removeListener('website:state', listener);
  },
  onWebsiteAddress: callback => {
    const listener = () => callback();
    ipcRenderer.on('website:focus-address', listener);
    return () => ipcRenderer.removeListener('website:focus-address', listener);
  },
  captureWindow: (withText,token) => ipcRenderer.invoke('appshot:pick', withText === true,token),
  listWindows: () => ipcRenderer.invoke('appshot:windows'),
  armWindow: id => ipcRenderer.invoke('appshot:arm', id),
  cancelCapture: () => ipcRenderer.invoke('appshot:cancel'),
  getAppshotSettings: () => ipcRenderer.invoke('appshot:settings'),
  setAppshotShortcut: accelerator => ipcRenderer.invoke('appshot:set-shortcut', accelerator),
  openScreenRecordingSettings: () => ipcRenderer.invoke('appshot:screen-settings'),
  onAppshotShortcut: callback => {
    captureListener = callback;
    void ipcRenderer.invoke('appshot:shortcut-ready').catch(() => {});
    if (capturePending) { capturePending = false; callback(); }
    return () => { if (captureListener === callback) captureListener = undefined; };
  },
  prepareTabExtension: () => ipcRenderer.invoke('tab-extension:prepare'),
  showTabExtensionFolder: () => ipcRenderer.invoke('tab-extension:show-folder'),
  openSetupBrowser: browserName => ipcRenderer.invoke('tab-extension:open-browser', browserName),
  inspectPreview: (url, element) => ipcRenderer.invoke('preview:inspect', url, element),
  onPreviewReturn: callback => {
    const listener = () => callback();
    ipcRenderer.on('preview:focus-return', listener);
    return () => ipcRenderer.removeListener('preview:focus-return', listener);
  },
  capturePreview: url => ipcRenderer.invoke('preview:capture', url),
  setPreview: request => ipcRenderer.invoke('preview:set', request),
  pickFolder: () => ipcRenderer.invoke('chooser:folder'),
  pickFolders: () => ipcRenderer.invoke('chooser:folders'),
  listEditors: () => ipcRenderer.invoke('editor:list'),
  openInEditor: (projectId, editor) => ipcRenderer.invoke('editor:project', projectId, editor),
  getUpdateState: () => ipcRenderer.invoke('updates:state'),
  onUpdateAvailable: callback => {
    const listener = (_event, version) => callback(version);
    ipcRenderer.on('updates:available', listener);
    return () => ipcRenderer.removeListener('updates:available', listener);
  },
  setAutomaticUpdates: enabled => ipcRenderer.invoke('updates:automatic', enabled),
  checkForUpdates: () => ipcRenderer.invoke('updates:check'),
  downloadUpdate: dmgId => ipcRenderer.invoke('updates:download', dmgId),
  updateAndRestart: id => ipcRenderer.invoke('updates:restart', id),
  installUpdate: whenIdle => ipcRenderer.invoke('updates:install', whenIdle),
  cancelPendingUpdate: () => ipcRenderer.invoke('updates:cancel'),
}));
