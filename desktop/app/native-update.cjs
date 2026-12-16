const fs = require('node:fs');
const fsp = require('node:fs/promises');
const http = require('node:http');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const path = require('node:path');
const { createHash, randomBytes } = require('node:crypto');
const { fileDigest } = require('./release.cjs');

function sparkleHelper(executable) {
  const bundle = path.resolve(executable, '../../..');
  const helper = path.join(bundle, 'Contents/Helpers/ChaathansUpdater');
  try {
    if (!bundle.endsWith('.app') || bundle.includes('/AppTranslocation/')) return null;
    fs.accessSync(helper, fs.constants.X_OK);
    fs.accessSync(bundle, fs.constants.W_OK);
    fs.accessSync(path.dirname(bundle), fs.constants.W_OK);
    return helper;
  } catch { return null; }
}

function runSparkle({ helper, ready }, feed, version) {
  return new Promise((resolve, reject) => {
    const child = spawn(helper, [feed, version], { stdio: ['pipe', 'pipe', 'inherit'] });
    let installing = false;
    const fail = () => reject(new Error('Sparkle could not verify or install the update. Your workspace backup was saved.'));
    const timeout = setTimeout(() => { child.kill(); fail(); }, 180000);
    child.once('error', fail);
    child.stdin.on('error', fail);
    child.once('close', code => {
      clearTimeout(timeout);
      if (code === 0 && installing) resolve();
      else fail();
    });
    createInterface({ input: child.stdout }).once('line', async line => {
      if (line !== 'ready') { child.stdin.end(); fail(); return; }
      try {
        // The download timer cannot interrupt an authorized installation.
        // From readiness onward the native driver owns the relaunch.
        clearTimeout(timeout);
        await ready();
        installing = true;
        child.stdin.end('install\n');
      } catch (error) {
        child.stdin.end();
        reject(error);
      }
    });
  });
}

// Squirrel consumes SHA-1. Only publish a digest of the exact bytes whose
// SHA-256 matches the offer, even if the cache changed during backup.
async function squirrelDigest(file, expected) {
  const sha1 = createHash('sha1');
  const sha256 = createHash('sha256');
  for await (const chunk of fs.createReadStream(file)) {
    sha1.update(chunk);
    sha256.update(chunk);
  }
  if (sha256.digest('hex') !== expected) throw new Error('The saved update failed verification. Download it again.');
  return sha1.digest('hex');
}

async function stageNative(autoUpdater, platform, release, file, sparkle) {
  const token = '/' + randomBytes(24).toString('hex') + '/';
  const name = sparkle ? 'update.zip' : path.basename(file);
  const sha1 = platform === 'win32' ? await squirrelDigest(file, release.artifact.sha256) : null;
  let origin;
  const server = http.createServer((req, res) => {
    const address = (req.url || '').split('?')[0];
    if (!['GET','HEAD'].includes(req.method) || req.headers.host !== new URL(origin).host) { res.writeHead(403).end(); return; }
    const reply = (type, text) => { res.writeHead(200, { 'Content-Type': type, 'Content-Length': Buffer.byteLength(text) }); res.end(req.method === 'HEAD' ? undefined : text); };
    if (sparkle && address === token + 'appcast.xml') {
      // Only validated numeric versions, lengths and base64 signatures enter XML.
      return reply('application/xml', '<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>' +
        '<title>Chaathans</title><item><sparkle:version>' + release.version + '</sparkle:version>' +
        '<enclosure type="application/octet-stream" url="' + origin + token + name + '" length="' + release.artifact.bytes +
        '" sparkle:edSignature="' + release.signature + '"/></item></channel></rss>');
    }
    if (!sparkle && address === token + 'RELEASES.json' && platform === 'darwin') {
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
    if (sparkle) return await runSparkle(sparkle, origin + token + 'appcast.xml', release.version);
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
async function writableAppImage(image) {
  const real = await fsp.realpath(image);
  const stat = await fsp.stat(real);
  if (!stat.isFile() || stat.uid !== process.getuid()) throw new Error('Choose a user-owned AppImage to update.');
  await fsp.access(path.dirname(real), fs.constants.W_OK);
  return real;
}
async function stageAppImage(image, file, digest) {
  const real = await writableAppImage(image);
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
module.exports = { stageNative, stageAppImage, writableAppImage, sparkleHelper };
