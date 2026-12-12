// Sign one finished update artifact on disk. The release operator supplies its public channel.
const fs = require('node:fs');
const path = require('node:path');
const { createPrivateKey, createPublicKey, sign } = require('node:crypto');
const { channelConfig, fileDigest, readRelease, secureUrl } = require('../app/release.cjs');
const product = require('../package.json');

async function writeManifest(args, channelFile) {
  const [platform, arch, version, artifactFile, downloadUrl, notesFile, signingKeyFile, outputFile] = args;
  if (args.length !== 8 || !['darwin', 'win32', 'linux'].includes(platform) || !['arm64', 'x64'].includes(arch)) {
    throw Error('Expected PLATFORM ARCH VERSION ARTIFACT URL NOTES_FILE KEY_FILE OUTPUT.');
  }
  if (version !== product.version) throw Error('Choose the version in desktop/package.json.');
  const filename = {
    darwin: `${product.productName}-darwin-${arch}-${version}.zip`,
    win32: `${product.productName}-${version}-full.nupkg`,
    linux: `${product.productName}-${version}-${arch}.AppImage`,
  }[platform];
  if (path.basename(artifactFile) !== filename) throw Error('This target requires the native update artifact ' + filename + '.');
  if (!channelFile) throw Error('Set CHAATHANS_RELEASE_CHANNEL to the public channel configuration used by the build.');
  const channel = channelConfig(JSON.parse(fs.readFileSync(channelFile, 'utf8')), platform, arch);
  const key = createPrivateKey(fs.readFileSync(signingKeyFile));
  if (createPublicKey(key).export({ type: 'spki', format: 'pem' }) !== channel.publicKey) {
    throw Error('The release key does not match the configured public update key.');
  }
  const payload = Buffer.from(JSON.stringify({ product: product.productName, channel: 'stable', platform, arch, version,
    notes: fs.readFileSync(notesFile, 'utf8'), artifact: { url: secureUrl(downloadUrl), bytes: fs.statSync(artifactFile).size,
      sha256: await fileDigest(artifactFile, 'sha256') } }));
  const signed = { payload: payload.toString('base64'), signature: sign(null, payload, key).toString('base64') };
  readRelease(signed, channel.publicKey, platform, arch);
  fs.writeFileSync(outputFile, JSON.stringify(signed) + '\n', { flag: 'wx' });
}
if (require.main === module) writeManifest(process.argv.slice(2), process.env.CHAATHANS_RELEASE_CHANNEL)
  .then(() => console.log('Wrote ' + path.basename(process.argv.at(-1))))
  .catch(error => { console.error(error.message); process.exitCode = 1; });
module.exports = { writeManifest };
