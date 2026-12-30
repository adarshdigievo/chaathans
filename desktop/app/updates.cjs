const fs = require('node:fs');
const path = require('node:path');
const { artifactPath, compareVersions, downloadArtifact, fetchEnvelope, fileDigest, readRelease, secureUrl, verifyGitHubUpdate } = require('./release.cjs');
const { stageNative, stageAppImage } = require('./native-update.cjs');
const { latestGitHubRelease } = require('./github-updates.cjs');
const { downloadGitHubAsset, downloadGitHubSignature, saveGitHubInstaller } = require('./github-installer.cjs');

const restartMessage = 'Chaathans will verify the update and back up your workspace. Queued work and automatic reviews resume after restart. Unanswered questions stay saved.';

// GitHub installs require fresh consent after a restart. Only remove our
// automatic staging files, never user downloads or the disk image Finder opens.
function pruneGitHubStaging(cache) {
  const staged = /^Chaathans-\d+\.\d+\.\d+(?:-full\.nupkg|\.zip|\.AppImage)(?:\.[a-f0-9]{16}\.partial)?$/;
  let entries;
  try {
    if (!fs.lstatSync(cache, {throwIfNoEntry:false})?.isDirectory()) return;
    entries = fs.readdirSync(cache, {withFileTypes:true});
  } catch { return; }
  for (const entry of entries) {
    if (!entry.isFile()) continue;
    if (!staged.test(entry.name) && !/^Chaathans\.dmg\.[a-f0-9]{16}\.partial$/.test(entry.name)) continue;
    try { fs.unlinkSync(path.join(cache, entry.name)); } catch { /* Retry locked files on the next launch. */ }
  }
}

function updates({ version, platform, arch, directory, channel, appImage, msix, executablePath, squirrel, macSigned, sparkle,
  customMacWorkspace, autoUpdater, drain, backup, restart, isQuitting = () => false,
  saveInstaller, openDiskImage, openReleasePage, onAvailable, fetcher = fetch }) {
  const configFile = path.join(directory, 'settings.json');
  const cache = path.join(directory, 'github');
  let saved = {};
  try { saved = JSON.parse(fs.readFileSync(configFile, 'utf8')); } catch { /* First launch or unreadable settings. */ }
  const managed = msix || (platform === 'linux' && !appImage && Boolean(channel.manifest));
  const signed = Boolean(channel.manifest && channel.publicKey) && !managed;
  const github = channel.githubReleases === true && !channel.manifest && !managed;
  // Launch Services does not preserve a shell's CHAATHANS_DATA_DIR. Keep
  // these workspaces on the verified DMG path, even for a restored offer.
  if (platform === 'darwin' && customMacWorkspace) {
    macSigned = false;
    sparkle = null;
  }
  const target = { platform, arch, appImage, executablePath, squirrel, macSigned, sparkle, githubPublicKey: channel.githubPublicKey };
  const enabled = signed || github;
  const baseMessage = msix ? 'Get updates from the Microsoft Store or the source of your MSIX package.'
    : managed ? 'Install updates with your Linux package manager.' : 'This local build has no release feed.';
  const status = { version, status: enabled ? 'idle' : managed ? 'managed' : 'local', message: enabled ? 'Check for a stable release.' : baseMessage,
    automatic: saved.automatic !== false, lastChecked: saved.lastChecked || null, availableVersion: null, notes: '', progress: null };
  if (github) Object.assign(status, { updateMode: 'github', githubReleasePageOnly: false, githubUpdateId: null, githubDmgId: null });
  const state = () => ({ ...status });
  const set = (next, message) => Object.assign(status, { status: next, message });
  function save() {
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    fs.writeFileSync(configFile + '.tmp', JSON.stringify(saved), { mode: 0o600 });
    fs.renameSync(configFile + '.tmp', configFile);
  }
  let release, envelope, githubRelease, work, pendingUpdate;
  let cancelRequested = false, resumePending = false;
  if (github) pruneGitHubStaging(cache);
  // Remember the offer across launches, but only trust a fresh GitHub response for downloads.
  if (github && saved.githubOffer) {
    try {
      if (compareVersions(saved.githubOffer.version, version) > 0) {
        status.availableVersion = saved.githubOffer.version;
        if (typeof saved.githubOffer.notes === 'string') status.notes = saved.githubOffer.notes.slice(0, 32000);
        status.githubReleasePageOnly = saved.githubOffer.pageOnly === true;
        if (saved.githubOffer.target === targetKey()) {
          status.githubUpdateId = saved.githubOffer.updateId || null;
          status.githubDmgId = saved.githubOffer.dmgId || null;
        }
        set('available', status.githubUpdateId ? restartMessage : 'A newer release was found on GitHub.');
      }
    } catch { /* Ignore an invalid version in local settings. */ }
  }
  // The helper can accept an install without completing the relaunch. Only
  // the replacement process can confirm that it is running the offered build.
  if (saved.sparkleTarget) {
    if (saved.sparkleTarget === version) saved.installedVersion = version;
    delete saved.sparkleTarget;
    try { save(); } catch { /* A status message cannot block startup. */ }
  }
  if (enabled && !status.availableVersion && saved.installedVersion === version) {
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
  function targetKey() {
    return [platform, arch, Boolean(appImage), Boolean(squirrel), Boolean(macSigned), Boolean(sparkle),
      executablePath === '/usr/lib/chaathans/Chaathans', channel.githubPublicKey || ''].join('/');
  }
  async function refresh() {
    nextAuto = Date.now() + 6 * 3600 * 1000;
    if (status.status !== 'waiting') set('checking', 'Checking for a stable release.');
    if (github) {
      githubRelease = null;
      // A failed check preserves the last known offer, never its download authority.
      const latest = await latestGitHubRelease(target, fetcher);
      Object.assign(status, { notes: '', progress: null, githubReleasePageOnly: false, githubUpdateId: null, githubDmgId: null });
      if (latest && compareVersions(latest.version, version) > 0) {
        githubRelease = latest;
        Object.assign(status, { availableVersion: latest.version, notes: latest.notes, githubReleasePageOnly: !latest.asset,
          githubUpdateId: latest.update ? [latest.version, latest.update.sha256, latest.update.signature?.sha256].filter(Boolean).join(':') : null });
        if (!latest.update && platform === 'darwin' && openDiskImage && latest.asset?.name.endsWith('.dmg')) {
          status.githubDmgId = latest.version + ':' + latest.asset.sha256;
        }
        set('available', latest.update ? restartMessage
          : status.githubDmgId ? 'Chaathans will verify and open the disk image. Finish installing in Finder.'
          : latest.asset ? 'An installer is available on GitHub.' : 'View this release on GitHub to choose a download.');
      } else {
        status.availableVersion = null;
        set('current', latest ? 'There is no newer stable release.' : 'No public release is available on GitHub yet.');
      }
      saved.githubOffer = githubRelease && { version: githubRelease.version, notes: githubRelease.notes, pageOnly: !githubRelease.asset,
        updateId: status.githubUpdateId, dmgId: status.githubDmgId, target: targetKey() };
    } else {
      const record = await fetchEnvelope(secureUrl(channel.manifest), fetcher);
      if (use(record)) set('available', 'An update is available.');
      else { release = null; envelope = null; status.availableVersion = null; status.notes = ''; set('current', 'You have the latest release.'); }
    }
    saved.lastChecked = status.lastChecked = new Date().toISOString(); save();
    return state();
  }
  async function check() {
    if (!enabled || ['ready', 'waiting', 'installing', 'downloading'].includes(status.status)) return state();
    return once(refresh);
  }
  async function download(dmgId) {
    if (dmgId !== undefined) {
      if (!github || !dmgId || dmgId !== status.githubDmgId || !['available', 'error'].includes(status.status)) return state();
      return once(async () => {
        await refresh();
        if (status.githubDmgId !== dmgId) return state();
        set('downloading', 'Downloading and verifying the disk image.');
        status.progress = 0;
        try {
          await fs.promises.mkdir(cache, { recursive: true, mode: 0o700 });
          await saveGitHubInstaller(githubRelease.asset, percent => { status.progress = percent; }, {
            chooseDestination: () => path.join(cache, 'Chaathans.dmg'), reveal: openDiskImage, fetcher,
          });
          set('available', 'Disk image opened. Quit Chaathans, then drag the new app to Applications and reopen it.');
        } finally {
          status.progress = null;
        }
        return state();
      });
    }
    if (github && status.availableVersion && ['available', 'error'].includes(status.status)) {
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
    if (!signed || !release || !['available','error'].includes(status.status)) return state();
    return once(async () => {
      set('downloading', 'Downloading the update.'); status.progress = 0;
      fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
      await downloadArtifact(release.artifact, artifactPath(directory, release), n => { status.progress = n; }, fetcher);
      saved.envelope = envelope; save(); set('ready', 'The update is ready to install.');
      return state();
    });
  }
  async function discardUpdate() {
    if (pendingUpdate) {
      const file = pendingUpdate.file;
      pendingUpdate = null;
      await fs.promises.rm(file, { force: true }).catch(() => {});
    }
  }
  // Only this user action can authorize a GitHub install. The renderer cannot
  // supply a download URL, a destination or a command to execute.
  async function updateAndRestart(id) {
    if (!github || !id || id !== status.githubUpdateId || !['available', 'error'].includes(status.status)) return state();
    return once(async () => {
      await refresh();
      if (id !== status.githubUpdateId) return state();
      const { version, notes, update: artifact } = githubRelease;
      const candidate = { version, platform, notes, artifact };
      const file = artifactPath(cache, candidate);
      await fs.promises.mkdir(cache, { recursive: true, mode: 0o700 });
      set('downloading', 'Downloading and verifying the update.');
      status.progress = 0;
      try {
        if (platform !== 'darwin') {
          const signature = await downloadGitHubSignature(artifact.signature, fetcher);
          verifyGitHubUpdate(channel.githubPublicKey, artifact, signature);
        } else if (artifact.signature) {
          candidate.signature = await downloadGitHubSignature(artifact.signature, fetcher);
        }
        await downloadGitHubAsset(artifact, file, percent => { status.progress = percent; }, fetcher);
      } finally {
        status.progress = null;
      }
      pendingUpdate = { id, file, candidate };
      return finishInstall(true);
    });
  }
  // A failed resume must never turn into another install attempt. Polling
  // retries just the release of the workspace, independently of the offer.
  async function resumeWorkspace(readyRelease) {
    resumePending = { readyRelease };
    await drain(false);
    resumePending = false;
    if (readyRelease && readyRelease === release) set('ready', 'The update is ready to install.');
  }
  function waitingMessage(titles) {
    const detail = titles?.slice(0, 3).join(', ');
    return 'Waiting for local work to finish.' + (detail ? ' ' + detail : '');
  }
  async function finishInstall(whenIdle) {
    cancelRequested = false;
    resumePending = false;
    const candidate = pendingUpdate?.candidate || release;
    const file = pendingUpdate?.file || artifactPath(directory, candidate);
    try {
      const activity = await drain(true);
      if (cancelRequested) return cancelInstall();
      if (activity.active_tasks) {
        if (whenIdle || saved.waiting || activity.pausing_tasks === activity.active_tasks) {
          // A GitHub restart request lasts for this process only.
          if (signed) { saved.waiting = true; save(); }
          set('waiting', activity.pausing_tasks === activity.active_tasks
            ? 'Saving pending work before restart.' : waitingMessage(activity.active_titles));
        } else {
          await resumeWorkspace();
          const detail = activity.active_titles?.slice(0, 3).join(', ');
          set('ready', 'Local work is still running.' + (detail ? ' ' + detail : ''));
        }
        return state();
      }
      if (github) {
        // An offer can be withdrawn or replaced during a download or a long wait.
        await refresh();
        if (status.githubUpdateId !== pendingUpdate.id) {
          await discardUpdate();
          await resumeWorkspace();
          return state();
        }
        if (cancelRequested) return cancelInstall();
      }
      set('installing', 'Backing up the workspace and preparing the update.');
      if (await fileDigest(file, 'sha256') !== candidate.artifact.sha256) throw new Error('The saved update failed verification. Download it again.');
      const snapshot = await backup();
      if (!snapshot.path) throw new Error('The workspace backup could not be verified.');
      saved.waiting = false; saved.backup = snapshot.path; save();
      if (candidate.signature) {
        // Sparkle asks macOS to quit and reopen this app. The existing
        // before-quit handler stops the bundled service gracefully.
        await stageNative(autoUpdater, platform, candidate, file, { helper: sparkle, ready: async () => {
          saved.sparkleTarget = candidate.version; save();
          await discardUpdate();
        } });
        if (!isQuitting()) throw new Error('The update did not close this app. Quit and reopen Chaathans to check the installed version.');
        return state();
      }
      let nextImage;
      if (platform === 'linux') nextImage = await stageAppImage(appImage, file, candidate.artifact.sha256);
      else await stageNative(autoUpdater, platform, candidate, file);
      saved.installedVersion = candidate.version;
      // The native installer has accepted the package or the AppImage has
      // been replaced. Only the status message is optional at this point.
      try { save(); } catch { /* Complete the authorized restart. */ }
      await discardUpdate();
      await restart(nextImage);
    } catch (error) {
      await discardUpdate();
      saved.waiting = false;
      delete saved.sparkleTarget;
      try { save(); } finally { await resumeWorkspace(); }
      throw error;
    }
    return state();
  }
  async function install(whenIdle = false) {
    if (!['ready','waiting'].includes(status.status) || (!release && !pendingUpdate)) return state();
    return once(() => finishInstall(whenIdle));
  }
  async function cancelInstall() {
    let readyRelease;
    try {
      if (github) {
        await discardUpdate();
        set('available', 'Scheduled update canceled.');
      } else {
        saved.waiting = false; save(); readyRelease = release;
      }
    } finally {
      await resumeWorkspace(readyRelease);
    }
    return state();
  }
  async function cancel() {
    if (status.status !== 'waiting') return state();
    // The final idle check and release refresh can still be in flight while
    // Cancel is visible. Revoke consent before waiting for either response.
    cancelRequested = true;
    if (work) await work;
    if (status.status !== 'waiting') return state();
    return once(cancelInstall);
  }
  function automatic(value) {
    if (typeof value !== 'boolean') throw new Error('Choose an automatic update setting.');
    saved.automatic = status.automatic = value; save(); return state();
  }
  const tick = async (activity, terminalsOpen = false) => {
    if (work || !enabled) return;
    if (resumePending) {
      await once(async () => { await resumeWorkspace(resumePending.readyRelease); return state(); });
    } else if (status.status === 'waiting') {
      if (!terminalsOpen && (!activity.draining || activity.drain_tasks === 0)) await install(true);
      else if (activity.drain_titles) {
        const titles = terminalsOpen ? ['Close open terminals to restart', ...activity.drain_titles] : activity.drain_titles;
        set('waiting', waitingMessage(titles));
      }
    } else if (status.automatic && !['ready','downloading','installing'].includes(status.status) && Date.now() >= nextAuto) {
      await check();
    }
  };
  let nextAuto = saved.lastChecked ? Date.parse(saved.lastChecked) + 6 * 3600 * 1000 || 0 : 0;
  if (github && saved.githubOffer && saved.githubOffer.target !== targetKey()) nextAuto = 0;
  return { state, check, automatic, download, updateAndRestart, install, cancel, tick };
}
module.exports = { updates };
