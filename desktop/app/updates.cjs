const fs = require('node:fs');
const path = require('node:path');
const { artifactPath, compareVersions, downloadArtifact, fetchEnvelope, fileDigest, readRelease, secureUrl } = require('./release.cjs');
const { stageNative, stageAppImage } = require('./native-update.cjs');
const { latestGitHubRelease } = require('./github-updates.cjs');

function updates({ version, platform, arch, directory, channel, appImage, msix, executablePath,
  autoUpdater, drain, backup, restart, saveInstaller, openReleasePage, onAvailable, fetcher = fetch }) {
  const configFile = path.join(directory, 'settings.json');
  let saved = {};
  try { saved = JSON.parse(fs.readFileSync(configFile, 'utf8')); } catch { /* First launch or unreadable settings. */ }
  const managed = msix || (platform === 'linux' && !appImage && Boolean(channel.manifest));
  const signed = Boolean(channel.manifest && channel.publicKey) && !managed;
  const github = channel.githubReleases === true && !channel.manifest && !managed;
  const enabled = signed || github;
  const baseMessage = msix ? 'Get updates from the Microsoft Store or the source of your MSIX package.'
    : managed ? 'Install updates with your Linux package manager.' : 'This local build has no release feed.';
  const status = { version, status: enabled ? 'idle' : managed ? 'managed' : 'local', message: enabled ? 'Check for a stable release.' : baseMessage,
    automatic: saved.automatic !== false, lastChecked: saved.lastChecked || null, availableVersion: null, notes: '', progress: null };
  if (github) Object.assign(status, { updateMode: 'github', githubReleasePageOnly: false });
  const state = () => ({ ...status });
  const set = (next, message) => Object.assign(status, { status: next, message });
  function save() {
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    fs.writeFileSync(configFile + '.tmp', JSON.stringify(saved), { mode: 0o600 });
    fs.renameSync(configFile + '.tmp', configFile);
  }
  let release, envelope, githubRelease, work;
  // Remember the offer across launches, but only trust a fresh GitHub response for downloads.
  if (github && saved.githubOffer) {
    try {
      if (compareVersions(saved.githubOffer.version, version) > 0) {
        status.availableVersion = saved.githubOffer.version;
        status.githubReleasePageOnly = saved.githubOffer.pageOnly === true;
        set('available', 'A newer release was found on GitHub.');
      }
    } catch { /* Ignore an invalid version in local settings. */ }
  }
  if (signed && saved.installedVersion === version) {
    status.message = 'Updated to version ' + version + '.';
    status.status = 'current';
  }
  const use = record => {
    const result = readRelease(record, channel.publicKey, platform, arch);
    if (compareVersions(result.version, version) <= 0) return false;
    release = result; envelope = record;
    status.availableVersion = release.version; status.notes = release.notes;
    return true;
  };
  if (signed && saved.envelope) {
    try {
      if (use(saved.envelope) && fs.existsSync(artifactPath(directory, release))) {
        set(saved.waiting ? 'waiting' : 'ready', saved.waiting ? 'Waiting for local work to finish.' : 'The update is ready to install.');
      } else {
        delete saved.envelope; delete saved.waiting; save();
      }
    } catch { delete saved.envelope; delete saved.waiting; save(); }
  }
  let announced = status.availableVersion;
  function once(action) {
    if (!work) work = action().catch(error => {
      if (github && status.status === 'checking') {
        status.availableVersion = null;
        delete saved.githubOffer;
        try { save(); } catch { /* Preserve the original check error. */ }
      }
      set('error', error.message || 'The update failed. Try again.');
      return state();
    }).finally(() => {
      work = undefined;
      if (announced !== status.availableVersion) {
        announced = status.availableVersion;
        onAvailable?.(announced);
      }
    });
    return work;
  }
  async function check() {
    if (!enabled || ['ready', 'waiting', 'installing', 'downloading'].includes(status.status)) return state();
    return once(async () => {
      nextAuto = Date.now() + 6 * 3600 * 1000;
      set('checking', 'Checking for a stable release.');
      if (github) {
        githubRelease = null;
        // A window opening during a refresh should still see the last known version.
        Object.assign(status, { notes: '', progress: null, githubReleasePageOnly: false });
        const latest = await latestGitHubRelease({ platform, arch, appImage, executablePath }, fetcher);
        if (latest && compareVersions(latest.version, version) > 0) {
          githubRelease = latest;
          Object.assign(status, { availableVersion: latest.version, notes: latest.notes, githubReleasePageOnly: !latest.asset });
          set('available', latest.asset ? 'An installer is available on GitHub.' : 'View this release on GitHub to choose a download.');
        } else {
          status.availableVersion = null;
          set('current', latest ? 'There is no newer stable release.' : 'No public release is available on GitHub yet.');
        }
        saved.githubOffer = githubRelease && { version: githubRelease.version, pageOnly: !githubRelease.asset };
      } else {
        const record = await fetchEnvelope(secureUrl(channel.manifest), fetcher);
        if (use(record)) set('available', 'An update is available.');
        else { release = null; envelope = null; status.availableVersion = null; status.notes = ''; set('current', 'You have the latest release.'); }
      }
      saved.lastChecked = status.lastChecked = new Date().toISOString(); save();
      return state();
    });
  }
  async function download() {
    if (github && !githubRelease && status.status === 'available') {
      const { availableVersion, githubReleasePageOnly } = status;
      const refreshed = await check();
      // A changed version or action needs a new click.
      if (refreshed.status !== 'available' || refreshed.availableVersion !== availableVersion ||
          refreshed.githubReleasePageOnly !== githubReleasePageOnly) return refreshed;
    }
    if (github && githubRelease && ['available', 'error'].includes(status.status)) {
      return once(async () => {
        if (githubRelease.asset) {
          set('downloading', 'Downloading the installer.'); status.progress = 0;
          try {
            const downloaded = await saveInstaller(githubRelease.asset, percent => { status.progress = percent; });
            set('available', downloaded ? 'Installer saved and verified. Open it when you are ready to update.' : 'Download canceled.');
          } finally {
            status.progress = null;
          }
        } else {
          await openReleasePage(githubRelease.page);
          set('available', 'Opened the release in your browser.');
        }
        return state();
      });
    }
    if (!enabled || !release || !['available','error'].includes(status.status)) return state();
    return once(async () => {
      set('downloading', 'Downloading the update.'); status.progress = 0;
      fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
      await downloadArtifact(release.artifact, artifactPath(directory, release), n => { status.progress = n; }, fetcher);
      saved.envelope = envelope; save(); set('ready', 'The update is ready to install.');
      return state();
    });
  }
  async function install(whenIdle = false) {
    if (!['ready','waiting'].includes(status.status) || !release) return state();
    return once(async () => {
      try {
        const activity = await drain(true);
        if (activity.active_tasks) {
          const detail = activity.active_titles?.slice(0, 3).join(', ');
          if (whenIdle || saved.waiting) {
            saved.waiting = true; save();
            set('waiting', 'Waiting for local work to finish.' + (detail ? ' ' + detail : ''));
          } else {
            await drain(false);
            set('ready', 'Local work is still running.' + (detail ? ' ' + detail : ''));
          }
          return state();
        }
        set('installing', 'Backing up the workspace and preparing the update.');
        const file = artifactPath(directory, release);
        if (await fileDigest(file, 'sha256') !== release.artifact.sha256) throw new Error('The saved update failed verification. Download it again.');
        const snapshot = await backup();
        if (!snapshot.path) throw new Error('The workspace backup could not be verified.');
        let nextImage;
        if (platform === 'linux') nextImage = await stageAppImage(appImage, file, release.artifact.sha256);
        else await stageNative(autoUpdater, platform, release, file);
        saved.waiting = false; saved.installedVersion = release.version; saved.backup = snapshot.path; save();
        await restart(nextImage);
      } catch (error) {
        saved.waiting = false;
        try { save(); } finally { await drain(false); }
        throw error;
      }
      return state();
    });
  }
  async function cancel() {
    if (status.status === 'waiting' && !work) {
      await drain(false); saved.waiting = false; save(); set('ready', 'The update is ready to install.');
    }
    return state();
  }
  function automatic(value) {
    if (typeof value !== 'boolean') throw new Error('Choose an automatic update setting.');
    saved.automatic = status.automatic = value; save(); return state();
  }
  const tick = async activity => {
    if (work || !enabled) return;
    if (status.status === 'waiting') {
      if (!activity.draining || activity.drain_tasks === 0) await install(true);
    } else if (status.automatic && !['ready','downloading','installing'].includes(status.status) && Date.now() >= nextAuto) {
      await check();
    }
  };
  let nextAuto = saved.lastChecked ? Date.parse(saved.lastChecked) + 6 * 3600 * 1000 || 0 : 0;
  return { state, check, automatic, download, install, cancel, tick };
}
module.exports = { updates };
