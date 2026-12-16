const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');

const version = '2.11.0';
const archive = 'Sparkle-' + version + '.tar.xz';
const sha256 = '34940e60a4f8a0b1c3bcbb8a6ecc15a0708b55d0b667e9a3bfc732df354bb89e';

function sparklePlist(publicKey) {
  if (!publicKey) return {};
  const bytes = Buffer.from(publicKey, 'base64');
  if (bytes.length !== 32 || bytes.toString('base64') !== publicKey) {
    throw new Error('CHAATHANS_SPARKLE_PUBLIC_KEY must contain a base64 Ed25519 public key.');
  }
  // Chaathans owns the schedule and consent. Sparkle only sees a single
  // selected archive served by the main process after a verified backup.
  return { SUPublicEDKey: publicKey, SUEnableAutomaticChecks: false, SUAutomaticallyUpdate: false,
    SUShowReleaseNotes: false, SUVerifyUpdateBeforeExtraction: true, SUAllowsPackageUpdates: false,
    SUAllowsKeyRotationBeforeExtraction: false };
}

function installSparkle({ buildPath }) {
  const cache = path.resolve(__dirname, '../build', archive);
  fs.mkdirSync(path.dirname(cache), { recursive: true });
  if (!fs.existsSync(cache)) {
    const url = 'https://github.com/sparkle-project/Sparkle/releases/download/' + version + '/' + archive;
    execFileSync('/usr/bin/curl', ['--fail', '--silent', '--show-error', '--location', '--proto', '=https',
      '--retry', '2', '--max-time', '180', '--remove-on-error', '-o', cache, url]);
  }
  if (createHash('sha256').update(fs.readFileSync(cache)).digest('hex') !== sha256) {
    throw new Error('Sparkle archive checksum mismatch. Remove the cached archive before rebuilding.');
  }
  const contents = path.resolve(buildPath, '../..');
  const frameworks = path.join(contents, 'Frameworks');
  const helper = path.join(contents, 'Helpers', 'ChaathansUpdater');
  fs.mkdirSync(path.dirname(helper), { recursive: true });
  execFileSync('/usr/bin/tar', ['xf', cache, '-C', frameworks, 'Sparkle.framework']);
  const license = execFileSync('/usr/bin/tar', ['xOf', cache, 'LICENSE']);
  fs.writeFileSync(path.join(contents, 'Resources', 'Sparkle-LICENSE.txt'), license);
  execFileSync('/usr/bin/xcrun', ['clang', '-fobjc-arc', '-Wall', '-Werror', '-mmacosx-version-min=12.0',
    '-F' + frameworks, '-framework', 'Sparkle', '-framework', 'AppKit', '-Wl,-rpath,@executable_path/../Frameworks',
    path.join(__dirname, 'ChaathansUpdater.m'), '-o', helper], { stdio:'inherit' });
}

module.exports = { sparklePlist, installSparkle };
