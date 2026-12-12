const { execFileSync } = require('node:child_process');
const path = require('node:path');

const unusedUsageDescriptions = [
  'NSAudioCaptureUsageDescription',
  'NSBluetoothAlwaysUsageDescription',
  'NSBluetoothPeripheralUsageDescription',
  'NSCameraUsageDescription',
  'NSMicrophoneUsageDescription',
];

// Electron ships generic prompts for opt-in APIs. Chaathans only requests an
// explicitly selected window for Appshot, without an audio input or camera.
async function removeUnusedUsageDescriptions({ platform, buildPath }) {
  if (platform !== 'darwin') return;
  const plist = path.join(buildPath, 'Electron.app', 'Contents', 'Info.plist');
  const info = JSON.parse(execFileSync('/usr/bin/plutil', ['-convert', 'json', '-o', '-', plist], { encoding: 'utf8' }));
  for (const key of unusedUsageDescriptions) {
    if (Object.hasOwn(info, key)) execFileSync('/usr/bin/plutil', ['-remove', key, plist]);
  }
}

module.exports = { removeUnusedUsageDescriptions, unusedUsageDescriptions };
