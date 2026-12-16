// Signing runs in the release job, never during packaging or PR checks.
const fs = require('node:fs');
const path = require('node:path');
const { fileDigest, githubPublicKey, githubUpdatePayload, verifyGitHubUpdate } = require('../app/release.cjs');
const { createPrivateKey, createPublicKey, generateKeyPairSync, sign, verify } = require('node:crypto');

function sparklePublicKey(key) {
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected an Ed25519 signing key.');
  return Buffer.from(key.export({format:'jwk'}).x, 'base64url').toString('base64');
}

function checkSigningKey(key, publicKey) {
  if (sparklePublicKey(createPublicKey(key)) !== publicKey) {
    throw new Error('The signing key does not match CHAATHANS_SPARKLE_PUBLIC_KEY.');
  }
}

async function signGitHubUpdate(file, key, publicKey) {
  checkSigningKey(key, publicKey);
  if (!fs.lstatSync(file).isFile()) throw new Error('Expected a regular desktop update.');
  const payload = githubUpdatePayload(path.basename(file), await fileDigest(file, 'sha256'));
  fs.writeFileSync(file + '.sig', sign(null, payload, key).toString('base64'), { flag:'wx' });
}

function signMacUpdate(file, key, publicKey) {
  checkSigningKey(key, publicKey);
  if (!fs.lstatSync(file).isFile()) throw new Error('Expected a regular Mac update archive.');
  const signature = sign(null, fs.readFileSync(file), key);
  fs.writeFileSync(file + '.sig', signature.toString('base64'), { flag:'wx' });
}

async function main() {
  const [, , command, location, version] = process.argv;
  if (command === 'generate' && location) {
    const pair = generateKeyPairSync('ed25519');
    fs.writeFileSync(location, pair.privateKey.export({format:'pem', type:'pkcs8'}), {mode:0o600, flag:'wx'});
    console.log(sparklePublicKey(pair.publicKey));
  } else if (command === 'verify' && location) {
    const key = githubPublicKey(process.env.CHAATHANS_SPARKLE_PUBLIC_KEY);
    const signature = fs.readFileSync(location + '.sig', 'utf8');
    if (!/^[A-Za-z0-9+/]{86}==$/.test(signature) ||
        !verify(null, fs.readFileSync(location), key, Buffer.from(signature, 'base64'))) {
      throw new Error('Sealed Mac update signature does not match the configured key and ZIP.');
    }
  } else if (command === 'verify-asset' && location?.endsWith('.sig') && /^[a-f0-9]{64}$/.test(version)) {
    const name = path.basename(location, '.sig');
    verifyGitHubUpdate(process.env.CHAATHANS_SPARKLE_PUBLIC_KEY, {name, sha256:version}, fs.readFileSync(location, 'utf8'));
  } else if (command === 'sign' && location && /^\d+\.\d+\.\d+$/.test(version)) {
    const secret = process.env.CHAATHANS_SPARKLE_PRIVATE_KEY;
    if (!secret) throw new Error('Set the CHAATHANS_SPARKLE_PRIVATE_KEY release secret.');
    const key = createPrivateKey(secret);
    const publicKey = process.env.CHAATHANS_SPARKLE_PUBLIC_KEY;
    const product = 'Chaathans-' + version;
    await signGitHubUpdate(path.join(location, 'chaathans-native-windows-x64', product + '-full.nupkg'), key, publicKey);
    for (const arch of ['arm64','x64']) {
      const file = path.join(location, 'chaathans-native-macos-' + arch, 'Chaathans-darwin-' + arch + '-' + version + '.zip');
      signMacUpdate(file, key, publicKey);
      const image = path.join(location, 'chaathans-native-linux-' + arch, product + '-' + arch + '.AppImage');
      await signGitHubUpdate(image, key, publicKey);
    }
  } else throw new Error('Expected generate PRIVATE_KEY_FILE, sign ARTIFACT_DIRECTORY VERSION verify ARCHIVE or verify-asset SIGNATURE SHA256.');
}

if (require.main === module) main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
module.exports = { sparklePublicKey, signMacUpdate, signGitHubUpdate };
