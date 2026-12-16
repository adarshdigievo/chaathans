const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { channelConfig, githubPublicKey } = require('../app/release.cjs');

function githubUpdatesEnabled(env) {
  if (env.CHAATHANS_RELEASE_CHANNEL) return false;
  if (env.CHAATHANS_GITHUB_UPDATES !== undefined) return env.CHAATHANS_GITHUB_UPDATES === '1';
  return env.CHAATHANS_PUBLIC_BUILD !== '1';
}

async function writePackagedChannel({ buildPath, platform, arch }, env = process.env) {
  let channel;
  if (env.CHAATHANS_RELEASE_CHANNEL) {
    const source = await fs.promises.readFile(path.resolve(env.CHAATHANS_RELEASE_CHANNEL), 'utf8');
    channel = channelConfig(JSON.parse(source), platform, arch);
  } else if (githubUpdatesEnabled(env)) {
    channel = { githubReleases: true };
    if (env.CHAATHANS_SPARKLE_PUBLIC_KEY) {
      githubPublicKey(env.CHAATHANS_SPARKLE_PUBLIC_KEY);
      if (platform === 'darwin') channel.sparkle = true;
      else channel.githubPublicKey = env.CHAATHANS_SPARKLE_PUBLIC_KEY;
    }
    // Only a Developer ID build has a stable publisher identity for Squirrel.Mac.
    if (platform === 'darwin' && env.CHAATHANS_PUBLIC_BUILD === '1') {
      releaseSettings(env, platform);
      channel.macSigned = true;
    }
  } else {
    return;
  }
  await fs.promises.writeFile(path.join(buildPath, 'app/release.json'), JSON.stringify(channel));
}

function releaseSettings(env, platform) {
  if (env.CHAATHANS_PUBLIC_BUILD && !['0', '1'].includes(env.CHAATHANS_PUBLIC_BUILD)) {
    throw Error('CHAATHANS_PUBLIC_BUILD must be 0 or 1.');
  }
  const publiclyDistributed = env.CHAATHANS_PUBLIC_BUILD === '1' || Boolean(env.CHAATHANS_RELEASE_CHANNEL);
  const identity = env.CHAATHANS_MAC_SIGN_IDENTITY;
  const profile = env.CHAATHANS_NOTARY_PROFILE;
  const thumbprint = env.CHAATHANS_WINDOWS_CERT_SHA1;
  if (thumbprint && !/^[A-Fa-f0-9]{40}$/.test(thumbprint)) throw Error('Invalid Windows signing certificate thumbprint.');
  if (publiclyDistributed && platform === 'darwin') {
    if (!identity?.startsWith('Developer ID Application: ') || !profile?.trim()) {
      throw Error('Public macOS packages require a Developer ID Application identity and CHAATHANS_NOTARY_PROFILE.');
    }
  }
  if (publiclyDistributed && platform === 'win32' && !thumbprint) {
    throw Error('Public Windows packages require CHAATHANS_WINDOWS_CERT_SHA1.');
  }
  return { publiclyDistributed, identity, thumbprint, profile };
}

function verifyAuthenticode(file, thumbprint) {
  // Pass the path as data; certificate material stays in the Windows certificate store.
  const script = [
    '$ErrorActionPreference="Stop"',
    '$sig=Get-AuthenticodeSignature -LiteralPath $env:CHAATHANS_VERIFY_FILE',
    'if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Thumbprint -ne $env:CHAATHANS_VERIFY_CERT) { throw "The artifact needs a valid signature from the selected certificate." }',
  ].join('; ');
  execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], {
    stdio: 'inherit', env: { ...process.env, CHAATHANS_VERIFY_FILE: file, CHAATHANS_VERIFY_CERT: thumbprint },
  });
}

function verifyPackagedApp(platform, directory, settings) {
  if (!settings.publiclyDistributed) return;
  if (platform === 'darwin') {
    const app = path.join(directory, 'Chaathans.app');
    execFileSync('codesign', ['--verify', '--deep', '--strict', app], { stdio: 'inherit' });
    execFileSync('xcrun', ['stapler', 'validate', app], { stdio: 'inherit' });
  } else if (platform === 'win32') {
    verifyAuthenticode(path.join(directory, 'Chaathans.exe'), settings.thumbprint);
  }
}

function finishPublicInstallers(platform, artifacts, settings) {
  if (!settings.publiclyDistributed || platform === 'linux') return;
  const files = artifacts.filter(p => platform === 'darwin' ? p.endsWith('.dmg') : /Setup\.exe$/i.test(p));
  if (!files.length) throw Error('Missing installer for public signing verification.');
  for (const file of files) {
    if (!fs.statSync(file).isFile()) throw Error('Expected a regular installer file.');
    if (platform === 'win32') { verifyAuthenticode(file, settings.thumbprint); continue; }
    execFileSync('codesign', ['--force', '--sign', settings.identity, '--timestamp', file], { stdio: 'inherit' });
    const result = execFileSync('xcrun', ['notarytool', 'submit', file, '--keychain-profile', settings.profile,
      '--wait', '--output-format', 'json'], { encoding: 'utf8' });
    if (JSON.parse(result).status !== 'Accepted') throw Error('Apple did not accept the disk image for notarization.');
    execFileSync('xcrun', ['stapler', 'staple', file], { stdio: 'inherit' });
    execFileSync('xcrun', ['stapler', 'validate', file], { stdio: 'inherit' });
    execFileSync('codesign', ['--verify', '--strict', file], { stdio: 'inherit' });
  }
}

module.exports = { releaseSettings, githubUpdatesEnabled, writePackagedChannel, verifyPackagedApp, finishPublicInstallers };
