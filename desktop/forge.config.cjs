const path = require('node:path');
const { execFileSync } = require('node:child_process');
const product = require('./package.json');
const { releaseSettings, writePackagedChannel, verifyPackagedApp, finishPublicInstallers, githubUpdatesEnabled } = require('./scripts/native-release.cjs');
const { installSparkle, sparklePlist } = require('./scripts/sparkle.cjs');
const { bundle } = require('./scripts/bundle-service.cjs');
const { buildAppImage } = require('./scripts/appimage.cjs');
const asset = name => path.join(__dirname, 'assets', name);

const settings = releaseSettings(process.env, process.platform);
const { identity: macIdentity, thumbprint } = settings;
const appName = product.productName;
const sparkle = process.platform === 'darwin' && githubUpdatesEnabled(process.env) && process.env.CHAATHANS_SPARKLE_PUBLIC_KEY;
const windowsSign = thumbprint ? { signWithParams: '/sha1 ' + thumbprint + ' /fd sha256 /tr https://timestamp.digicert.com /td sha256' } : undefined;
module.exports = {
  packagerConfig: {
    afterCopy: [writePackagedChannel, ...(sparkle ? [installSparkle] : [])],
    afterExtract: [async options => {
      if (options.platform === 'darwin') await require('./scripts/mac-privacy.cjs').removeUnusedUsageDescriptions(options);
    }],
    asar: true, name: appName, executableName: appName, appBundleId: 'dev.chaathans.desktop',
    appCopyright: product.copyright, appVersion: product.version, buildVersion: product.version,
    win32metadata: { CompanyName: product.author, ProductName: appName, FileDescription: product.description,
      InternalName: appName, OriginalFilename: appName + '.exe' },
    extendInfo: { CFBundleIconFile: 'chaathans.icns', ...sparklePlist(sparkle) },
    ...(settings.publiclyDistributed && process.platform === 'darwin' ? { osxNotarize: { keychainProfile: settings.profile } } : {}),
    icon: asset('chaathans'), appCategoryType: 'public.app-category.developer-tools',
    windowsSign,
    osxSign: {
      identity: macIdentity || '-', identityValidation: Boolean(macIdentity), preAutoEntitlements: false,
      preEmbedProvisioningProfile: false, continueOnError: false,
      // These standalone executables already carry their native signatures.
      ignore: file => !macIdentity && file.includes('/Contents/Resources/runtime/'),
      optionsForFile: file => ({ entitlements: path.basename(file) === 'chaathans-vm'
        ? path.join(__dirname, '../src/chaathans/mac_vm/entitlements.plist') : asset('entitlements.plist'), hardenedRuntime: Boolean(macIdentity) }),
    },
    extraResource: [path.join(__dirname, 'build/runtime'), path.join(__dirname, '../ui/public/tab-share'), path.join(__dirname, '../LICENSE')],
    // Packager prunes development dependencies. Keep production modules and their licenses.
    ignore: entry => !!entry && !/^\/(app|assets|node_modules)(\/|$)|^\/package\.json$/.test(entry),
  },
  hooks: {
    postPackage: async (_config, { platform, outputPaths }) => {
      for (const directory of outputPaths) {
        if (platform === 'linux') await require('./scripts/linux-identity.cjs').prepareLinuxPackage(directory);
        if (platform === 'win32') await require('./scripts/linux-identity.cjs').installPackageLicense(directory);
        verifyPackagedApp(platform, directory, settings);
      }
    },
    postMake: async (_config, results) => {
      if (process.platform === 'linux') {
        const arch = process.arch;
        const dir = path.join(__dirname, 'out', 'Chaathans-linux-' + arch);
        const output = await buildAppImage(dir, path.join(__dirname, 'out/make/appimage', arch), arch);
        results[0].artifacts.push(output);
      }
      finishPublicInstallers(process.platform, results.flatMap(result => result.artifacts), settings);
      return results;
    },
    prePackage: async (_config, platform, arch) => {
      if (platform !== process.platform || arch !== process.arch) throw new Error('Build each installer on its target OS and CPU architecture.');
      execFileSync('uv', ['run', '--no-project', '--python', '3.13', path.join(__dirname, 'scripts/check-release-metadata.py')], { stdio: 'inherit' });
      bundle();
    },
  },
  makers: [
    { name: '@electron-forge/maker-dmg', platforms: ['darwin'], config: { format: 'ULFO', icon: asset('chaathans.icns') } },
    { name: '@electron-forge/maker-zip', platforms: ['darwin', 'linux'] },
    { name: '@electron-forge/maker-squirrel', platforms: ['win32'], config: { name: appName, title: appName, authors: product.author, owners: product.author,
      description: product.description, copyright: product.copyright, exe: appName + '.exe',
      iconUrl: product.homepage + '/raw/refs/tags/v' + product.version + '/desktop/assets/chaathans.ico',
      setupIcon: asset('chaathans.ico'), windowsSign } },
    { name: '@electron-forge/maker-deb', platforms: ['linux'], config: { options: { name: 'chaathans', bin: 'Chaathans', productName: appName, description: product.description, maintainer: product.author,
      homepage: product.homepage, categories: ['Development'], desktopTemplate: asset('chaathans.desktop'),
      scripts: { postinst: asset('deb-postinst'), postrm: asset('deb-postrm') },
      icon: { '1024x1024': asset('chaathans.png'), scalable: asset('chaathans.svg') }, section: 'devel',
      depends: ['libasound2t64 | libasound2'], recommends: ['libsecret-tools'] } } },
  ],
};
