// Run with Electron. Both the process and the renderer are muted.
const {app, BrowserWindow, WebContentsView} = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {chimePlayer, desktopSounds} = require('../app/notification-sounds.cjs');

app.commandLine.appendSwitch('mute-audio');
if (process.platform === 'darwin') app.setActivationPolicy('prohibited');
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'chaathans-audio-smoke-'));
app.setPath('userData', profile);
app.enableSandbox();
app.on('window-all-closed', () => {});

function measure() {
  window.measured = {frequencies:[], peak:0};
  const makeGain = AudioContext.prototype.createGain;
  AudioContext.prototype.createGain = function() {
    const gain = makeGain.call(this);
    const analyser = this.createAnalyser();
    analyser.fftSize = 512;
    gain.connect(analyser);
    const values = new Float32Array(analyser.fftSize);
    const sample = setInterval(() => {
      analyser.getFloatTimeDomainData(values);
      for (const n of values) window.measured.peak = Math.max(window.measured.peak, Math.abs(n));
      if (this.state === 'closed') clearInterval(sample);
    }, 10);
    return gain;
  };
  const makeOscillator = AudioContext.prototype.createOscillator;
  AudioContext.prototype.createOscillator = function() {
    const tone = makeOscillator.call(this);
    tone.addEventListener('ended', () => window.measured.frequencies.push(tone.frequency.value));
    return tone;
  };
}

const readings = [];
class MeasuredView {
  constructor(options) {
    this.view = new WebContentsView(options);
    const contents = this.view.webContents;
    this.webContents = new Proxy(contents, {get(target, property) {
      if (property === 'executeJavaScript') return async script => {
        assert.equal(contents.isAudioMuted(),true);
        await contents.executeJavaScript('(' + measure.toString() + ')()');
        await contents.executeJavaScript(script);
        readings.push(await contents.executeJavaScript('window.measured'));
      };
      const value = target[property];
      return typeof value === 'function' ? value.bind(target) : value;
    }});
  }
}

app.whenReady().then(async () => {
  const player = chimePlayer(MeasuredView, true);
  try {
    const automatic = desktopSounds(profile, player);
    // While Sleeping or switched off the host returns an empty list; an explicit
    // Settings preview still shares the same player and succeeds independently.
    await automatic([]);
    assert.equal(readings.length,0);
    await player.play('completion');
    await player.play('input');
    await automatic([]);
    assert.deepEqual(readings.map(read => read.frequencies), [[660,880],[784,659]]);
    assert.ok(readings.every(read => read.peak > 0.01 && read.peak < 0.1), JSON.stringify(readings));
    assert.equal(BrowserWindow.getAllWindows().length,0);
    console.log(JSON.stringify({muted:true, visibleWindows:0, quietPolls:2, previews:2, readings}));
  } finally {
    player.stop();
  }
}).then(() => app.exit(0), error => { console.error(error); app.exit(1); });
app.on('quit', () => {
  try { fs.rmSync(profile,{recursive:true,force:true,maxRetries:4,retryDelay:50}); }
  catch { /* Chromium may briefly retain the disposable profile directory on exit. */ }
});
