const { randomUUID } = require('node:crypto');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { mkdtemp, rm, stat } = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const execute = promisify(execFile);

const recognize = `ObjC.import('Vision');
function run(args) {
  const handler = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(args[0]), $({}));
  const req = $.VNRecognizeTextRequest.alloc.init;
  req.recognitionLevel = 1;
  req.usesLanguageCorrection = false;
  req.usesCPUOnly = true;
  if (!handler.performRequestsError($([req]), null)) return '';
  const lines = [], observations = req.results;
  for (let i = 0; i < Math.min(observations.count, 160); i++) {
    const result = observations.objectAtIndex(i).topCandidates(1).firstObject;
    if (result) lines.push(ObjC.unwrap(result.string));
  }
  return lines.join('\\n').slice(0,12000);
}`;

function frameImage(image) {
  if (image.isEmpty()) throw Error('The selected window did not return an image.');
  const size = image.getSize();
  const scale = Math.min(1, 1800 / Math.max(size.width,size.height));
  const bounded = scale < 1 ? image.resize({width:Math.max(1,Math.round(size.width*scale))}) : image;
  const jpeg = bounded.toJPEG(82);
  if (!jpeg.length || jpeg.length > 2 * 1024 * 1024) throw Error('Choose a smaller window to capture.');
  return 'data:image/jpeg;base64,' + jpeg.toString('base64');
}

async function readText(file) {
  const {stdout} = await execute('/usr/bin/osascript', ['-l','JavaScript','-e',recognize,file], {timeout:18000, maxBuffer:128*1024});
  return stdout.trim().slice(0,12000);
}

function macCaptureError(named, permission) {
  if (permission === 'denied' || permission === 'restricted') {
    return new Error('Screen Recording access is unavailable. Check Chaathans in System Settings, or choose a screenshot file.');
  }
  return new Error(named
    ? 'macOS could not capture the selected window. It may be protected or the system capture service may be unavailable. Choose another window or a screenshot file.'
    : 'The window picker was cancelled or macOS could not capture the selected window. You can choose a screenshot file.');
}

function appshots({desktopCapturer, nativeImage, systemPreferences}, getWindow) {
  let active = null, choices = new Map(), armed = null;
  function reset() { choices = new Map(); armed = null; active?.abort(); }
  async function captureMac(withText, token) {
    if (process.platform !== 'darwin') throw Error('Use the window chooser on this desktop.');
    if (active) throw Error('Finish the open window picker first.');
    const controller = new AbortController();
    active = controller;
    let directory;
    try {
      let selected;
      if (token!==undefined) {
        const choice=choices.get(token);
        choices.clear();
        if (!choice || choice.until<Date.now()) throw Error('Choose a window again.');
        const id=choice.source.id;
        const match=/^window:(\d+):/.exec(id);
        if (!match) throw Error('The selected item is not a window.');
        const available=await desktopCapturer.getSources({types:['window'],thumbnailSize:{width:0,height:0},fetchWindowIcons:false});
        controller.signal.throwIfAborted();
        if(!available.some(w=>w.id===id && w.name===choice.source.name)) throw Error('The selected window changed or closed.');
        selected={id:match[1],name:choice.source.name};
      }
      directory = await mkdtemp(path.join(os.tmpdir(), 'chaathans-window-'));
      controller.signal.throwIfAborted();
      const file = path.join(directory,'selected.png');
      try { await execute('/usr/sbin/screencapture',[...(selected?['-l'+selected.id]:['-i','-w']),'-o','-a','-x','-t','png',file], {signal:controller.signal, timeout:90000}); }
      catch { throw macCaptureError(!!selected, systemPreferences?.getMediaAccessStatus('screen')); }
      const info = await stat(file).catch(() => null);
      controller.signal.throwIfAborted();
      if (!info?.isFile() || !info.size) {
        if (selected) throw macCaptureError(true,systemPreferences?.getMediaAccessStatus('screen'));
        return null;
      }
      if (info.size > 48 * 1024 * 1024) throw Error('Choose a smaller window to capture.');
      const src = frameImage(nativeImage.createFromPath(file));
      const accessibleText = withText === true ? await readText(file).catch(() => '') : '';
      if (controller.signal.aborted) return null;
      return {src, title:selected?.name || 'Selected window', source:'macOS window picker', capturedAt:new Date().toISOString(), accessibleText};
    } catch (error) {
      controller.signal.throwIfAborted();
      throw error;
    } finally { active = null; if (directory) await rm(directory,{recursive:true,force:true}); }
  }
  async function listWindows() {
    // A reset or a newer picker invalidates this list, including while the OS enumerates windows.
    const listing = new Map();
    choices = listing;
    armed = null;
    const sources = await desktopCapturer.getSources({types:['window'], thumbnailSize:{width:0,height:0}, fetchWindowIcons:false});
    if (choices !== listing) return [];
    const windows = sources.filter(source => /^window:/.test(source.id));
    // A Wayland portal returns the one window the user already chose and can omit its title.
    const portalSelection = windows.length === 1 && process.platform === 'linux' &&
      (process.env.XDG_SESSION_TYPE === 'wayland' || Boolean(process.env.WAYLAND_DISPLAY));
    const result = [];
    for (const [index, source] of windows.entries()) {
      const token = randomUUID();
      choices.set(token,{source,until:Date.now()+120000});
      let name = source.name;
      if (!name?.trim()) {
        name = windows.length === 1 ? 'Window' : `Window ${index + 1}`;
        if (portalSelection) name = 'Selected window';
      }
      result.push({id:token,name});
    }
    return result;
  }
  function arm(id) {
    const choice = choices.get(id); choices.clear(); armed = null;
    if (!choice || choice.until < Date.now()) throw Error('Choose a window again.');
    armed = {source:choice.source, until:Date.now()+10000};
  }
  function permitted(contents) { return !!armed && armed.until >= Date.now() && contents === getWindow()?.webContents; }
  function grant(request, callback) {
    const contents = getWindow()?.webContents;
    const valid = permitted(contents) && request.frame === contents?.mainFrame && request.userGesture && request.videoRequested;
    const choice = armed; armed = null;
    callback(valid ? {video:choice.source} : {});
  }
  return {captureMac, listWindows, arm, grant, permitted, reset};
}
module.exports = {appshots, frameImage, readText, macCaptureError};
