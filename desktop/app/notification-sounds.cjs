const fs = require('node:fs');
const path = require('node:path');

// Original two-note cues, synthesized locally under the project's MIT license.
const pitches = Object.freeze({completion: [660, 880], input: [784, 659]});

// Executed only in the private audio renderer. The short attack and decay avoid clicks.
async function playNotes(frequencies) {
  const context = new AudioContext();
  try {
    await context.resume();
    const start = context.currentTime + 0.02;
    const ended = frequencies.map((frequency, index) => {
      const tone = context.createOscillator();
      const gain = context.createGain();
      const at = start + index * 0.135;
      tone.frequency.value = frequency;
      gain.gain.setValueAtTime(0, at);
      gain.gain.linearRampToValueAtTime(0.085, at + 0.012);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.20);
      gain.gain.linearRampToValueAtTime(0, at + 0.21);
      tone.connect(gain);
      gain.connect(context.destination);
      const done = new Promise(resolve => { tone.onended = () => resolve(); });
      tone.start(at);
      tone.stop(at + 0.21);
      return done;
    });
    await Promise.all(ended);
  } finally {
    await context.close();
  }
}

function chimePlayer(WebContentsView, muted = false) {
  let active, generation = 0, pending = Promise.resolve();
  async function sound(kind) {
    const view = new WebContentsView({webPreferences:{
      partition:'chaathans-audio', sandbox:true, nodeIntegration:false, contextIsolation:true,
      devTools:false, backgroundThrottling:false, autoplayPolicy:'no-user-gesture-required',
    }});
    const contents = view.webContents;
    active = view;
    let timeout;
    try {
      contents.setAudioMuted(muted);
      contents.setWindowOpenHandler(() => ({action:'deny'}));
      contents.on('will-navigate', event => event.preventDefault());
      // No workspace session, page scripts, network access or visible window.
      const document = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">';
      const playback = contents.loadURL('data:text/html,' + encodeURIComponent(document))
        .then(() => contents.executeJavaScript('(' + playNotes.toString() + ')(' + JSON.stringify(pitches[kind]) + ')'));
      await Promise.race([playback, new Promise((_, reject) => {
        timeout = setTimeout(() => reject(new Error('Audio output did not respond.')), 5000);
      })]);
    } finally {
      clearTimeout(timeout);
      if (!contents.isDestroyed()) contents.close();
      if (active === view) active = undefined;
    }
  }
  return {
    play(kind) {
      if (typeof kind !== 'string' || !Object.hasOwn(pitches, kind)) return Promise.reject(new Error('Unknown alert sound.'));
      const epoch = generation;
      const next = pending.then(() => {
        if (epoch !== generation) throw new Error('Sound playback was interrupted.');
        return sound(kind);
      });
      pending = next.catch(() => {});
      return next;
    },
    stop() {
      generation++;
      if (active && !active.webContents.isDestroyed()) active.webContents.close();
    },
  };
}

function desktopSounds(directory, player) {
  const record = path.join(directory, 'sound-receipts.json');
  let seen = new Set();
  try {
    const saved = JSON.parse(fs.readFileSync(record, 'utf8'));
    if (Array.isArray(saved)) seen = new Set(saved.filter(id => typeof id === 'string'));
  } catch { /* The first delivery creates the receipt file. */ }
  return async function update(items) {
    if (!Array.isArray(items)) return;
    const valid = items.filter(item => typeof item?.id === 'string' && typeof item.kind === 'string' && Object.hasOwn(pitches, item.kind));
    const fresh = valid.filter(item => !seen.has(item.id));
    if (!fresh.length) return;
    // One cue per poll. A request needing action takes precedence over a completion.
    await player.play(fresh.some(item => item.kind === 'input') ? 'input' : 'completion');
    const current = new Set(valid.map(item => item.id));
    const previous = [...seen].filter(id => !current.has(id)).slice(-128);
    seen = new Set([...previous, ...current]);
    try {
      fs.writeFileSync(record + '.tmp', JSON.stringify([...seen]), {mode:0o600});
      fs.renameSync(record + '.tmp', record);
    } catch { /* The in-memory receipts still cover this session. */ }
  };
}

module.exports = {chimePlayer, desktopSounds};
