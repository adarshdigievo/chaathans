const fs = require('node:fs');
const fsp = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const { randomBytes } = require('node:crypto');
const { fileDigest } = require('./release.cjs');

async function stageNative(autoUpdater, platform, release, file) {
  const token = '/' + randomBytes(24).toString('hex') + '/';
  const name = path.basename(file);
  const sha1 = platform === 'win32' ? await fileDigest(file, 'sha1') : null;
  let origin;
  const server = http.createServer((req, res) => {
    const address = (req.url || '').split('?')[0];
    if (!['GET','HEAD'].includes(req.method) || req.headers.host !== new URL(origin).host) { res.writeHead(403).end(); return; }
    const reply = (type, text) => { res.writeHead(200, { 'Content-Type': type, 'Content-Length': Buffer.byteLength(text) }); res.end(req.method === 'HEAD' ? undefined : text); };
    if (address === token + 'RELEASES.json' && platform === 'darwin') {
      const updateTo = { version: release.version, name: release.version, notes: release.notes, url: origin + token + name,
        pub_date: new Date().toISOString(), sha256: release.artifact.sha256, size: release.artifact.bytes };
      return reply('application/json', JSON.stringify({ currentRelease: release.version, releases: [{ version: release.version, updateTo }] }));
    }
    if (address === token + 'RELEASES' && platform === 'win32') return reply('text/plain', sha1 + ' ' + name + ' ' + release.artifact.bytes + '\n');
    if (address !== token + name) { res.writeHead(404).end(); return; }
    res.writeHead(200, { 'Content-Type': 'application/octet-stream', 'Content-Length': release.artifact.bytes });
    if (req.method === 'HEAD') { res.end(); return; }
    const stream = fs.createReadStream(file);
    stream.on('error', () => res.destroy());
    res.on('close', () => stream.destroy());
    stream.pipe(res);
  });
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
  origin = 'http://127.0.0.1:' + server.address().port;
  const isMac = platform === 'darwin';
  try {
    await new Promise((resolve, reject) => {
      const done = error => {
        clearTimeout(timer);
        autoUpdater.removeListener('update-downloaded', ready);
        autoUpdater.removeListener('update-not-available', unavailable);
        autoUpdater.removeListener('error', failed);
        error ? reject(error) : resolve();
      };
      const ready = () => done(), unavailable = () => done(new Error('The installer rejected this release version.'));
      const failed = () => done(new Error('The operating system could not stage the verified update.'));
      const timer = setTimeout(failed, 120000);
      autoUpdater.once('update-downloaded', ready);
      autoUpdater.once('update-not-available', unavailable);
      autoUpdater.once('error', failed);
      try {
        autoUpdater.setFeedURL({ url: origin + token + (isMac ? 'RELEASES.json' : ''), ...(isMac && { serverType: 'json' }) });
        autoUpdater.checkForUpdates();
      } catch (error) { done(error); }
    });
  } finally { server.close(); server.closeAllConnections(); }
}
async function stageAppImage(image, file, digest) {
  const real = await fsp.realpath(image);
  const stat = await fsp.stat(real);
  if (!stat.isFile() || stat.uid !== process.getuid()) throw new Error('Choose a user-owned AppImage to update.');
  const staging = real + '.' + randomBytes(8).toString('hex') + '.next';
  const previous = staging + '.previous';
  try {
    await fsp.copyFile(file, staging, fs.constants.COPYFILE_EXCL);
    if (await fileDigest(staging, 'sha256') !== digest) throw new Error('The staged AppImage failed its digest check.');
    for (const candidate of [staging, real]) {
      const handle = await fsp.open(candidate, 'r');
      try {
        const header = Buffer.alloc(12); await handle.read(header, 0, header.length, 0);
        if (header.readUInt32BE(0) !== 0x7f454c46 || !header.subarray(8, 11).equals(Buffer.from([65, 73, 2]))) throw new Error('A type 2 AppImage is required for this update.');
      } finally { await handle.close(); }
    }
    await fsp.chmod(staging, 0o755);
    await fsp.copyFile(real, previous, fs.constants.COPYFILE_EXCL);
    await fsp.rename(previous, real + '.previous');
    await fsp.rename(staging, real);
    return real;
  } finally { await Promise.all([staging, previous].map(item => fsp.rm(item, { force: true }))); }
}
module.exports = { stageNative, stageAppImage };
