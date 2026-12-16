// Signing runs in the release job, never during packaging or PR checks.
const fs = require('node:fs');
const path = require('node:path');
const { createPrivateKey, createPublicKey, generateKeyPairSync, sign } = require('node:crypto');

function sparklePublicKey(key) {
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected an Ed25519 signing key.');
  return Buffer.from(key.export({format:'jwk'}).x, 'base64url').toString('base64');
}

function signMacUpdate(file, key, publicKey) {
  if (sparklePublicKey(createPublicKey(key)) !== publicKey) {
    throw new Error('The signing key does not match CHAATHANS_SPARKLE_PUBLIC_KEY.');
  }
  if (!fs.lstatSync(file).isFile()) throw new Error('Expected a regular Mac update archive.');
  const signature = sign(null, fs.readFileSync(file), key);
  fs.writeFileSync(file + '.sig', signature.toString('base64'), { flag:'wx' });
}

if (require.main === module) {
  const [, , command, location, version] = process.argv;
  if (command === 'generate' && location) {
    const pair = generateKeyPairSync('ed25519');
    fs.writeFileSync(location, pair.privateKey.export({format:'pem', type:'pkcs8'}), {mode:0o600, flag:'wx'});
    console.log(sparklePublicKey(pair.publicKey));
  } else if (command === 'sign' && location && /^\d+\.\d+\.\d+$/.test(version)) {
    const secret = process.env.CHAATHANS_SPARKLE_PRIVATE_KEY;
    if (!secret) throw new Error('Set the CHAATHANS_SPARKLE_PRIVATE_KEY release secret.');
    const key = createPrivateKey(secret);
    for (const arch of ['arm64','x64']) {
      const file = path.join(location, 'chaathans-native-macos-' + arch, 'Chaathans-darwin-' + arch + '-' + version + '.zip');
      signMacUpdate(file, key, process.env.CHAATHANS_SPARKLE_PUBLIC_KEY);
    }
  } else throw new Error('Expected generate PRIVATE_KEY_FILE or sign ARTIFACT_DIRECTORY VERSION.');
}

module.exports = { sparklePublicKey, signMacUpdate };
