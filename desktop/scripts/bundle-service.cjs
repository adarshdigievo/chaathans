const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const desktop = path.resolve(__dirname, '..');
const root = path.dirname(desktop);
const build = path.join(desktop, 'build');
const runtime = path.join(build, 'runtime');
const run = (exe, args, cwd) => execFileSync(exe, args, { cwd, stdio: 'inherit', windowsHide: true });

function npm(args, cwd) {
  // Forge invokes this script from npm, including npm.cmd on Windows.
  if (!process.env.npm_execpath) throw new Error('Use npm run bundle:service or npm run make.');
  run(process.execPath, [process.env.npm_execpath, ...args], cwd);
}

function bundle() {
  fs.mkdirSync(runtime, { recursive: true });
  // Source and wheel builds can regenerate their frontend while Forge is collecting its assets.
  const web = path.join(build, 'web');
  npm(['run', 'build', '--', '--outDir', web], path.join(root, 'ui'));
  const agents = path.join(runtime, 'agents');
  fs.mkdirSync(agents, { recursive: true });
  for (const name of ['package.json', 'package-lock.json']) {
    fs.copyFileSync(path.join(root, 'agents', name), path.join(agents, name));
  }
  npm(['ci', '--omit=optional', '--ignore-scripts', '--no-audit', '--no-fund'], agents);
  // The adapters use their JS entry points directly. Omit npm's disposable bin links.
  fs.rmSync(path.join(agents, 'node_modules/.bin'), { recursive: true, force: true });
  const nodeName = process.platform === 'win32' ? 'node.exe' : 'node';
  const nodePackage = path.join(desktop, 'node_modules/node');
  fs.copyFileSync(path.join(nodePackage, 'bin', nodeName), path.join(runtime, nodeName));
  // The Windows npm binary omits LICENSE. Use the matching official distribution notice on every OS.
  const {version} = JSON.parse(fs.readFileSync(path.join(nodePackage, 'package.json'), 'utf8'));
  fs.copyFileSync(path.join(desktop, 'licenses', `node-v${version}-LICENSE.txt`), path.join(runtime, 'Node-LICENSE'));
  // Electron downloads its platform archive on first use. The release includes that archive's notices.
  require('electron');
  const python = ['run', '--locked', '--isolated', '--no-dev', '--python', '3.13', '--with', 'pyinstaller==6.19.0'];
  run('uv', [...python, 'python', path.join(__dirname, 'release-notices.py'), '--runtime', runtime, '--frontend-license', path.join(web, 'licenses/frontend.txt')], root);
  const apple = path.join(root, 'src/chaathans/mac_vm');
  if (process.platform === 'darwin') {
    run('/bin/sh', [path.join(apple, 'build.sh'), path.join(runtime, 'chaathans-vm')], root);
  }
  const pyWork = path.join(build, 'pyinstaller');
  run('uv', [...python, 'pyinstaller',
    '--noconfirm', '--onefile', '--name', 'chaathans-service', '--log-level', 'WARN',
    ...(process.platform === 'darwin' && process.env.CHAATHANS_MAC_SIGN_IDENTITY ? ['--codesign-identity', process.env.CHAATHANS_MAC_SIGN_IDENTITY] : []),
    '--workpath', pyWork, '--specpath', pyWork, '--distpath', runtime,
    '--paths', path.join(root, 'src'), '--additional-hooks-dir', path.join(__dirname, 'pyinstaller-hooks'),
    ...(process.platform === 'darwin' ? ['provision.sh', 'uv.txt'].flatMap(name => ['--add-data', path.join(apple, name) + ':chaathans/mac_vm']) : []),
    '--add-data', web + ':chaathans/web', ...['Dockerfile', 'guest.py', 'gateway.py', 'install.py'].flatMap(name => ['--add-data', path.join(root, 'src/chaathans/review_image', name) + ':chaathans/review_image']), '--collect-submodules', 'chaathans', '--collect-submodules', 'uvicorn',
    ...(['darwin', 'win32'].includes(process.platform) ? ['--collect-all', 'keyring'] : []),
    '--collect-all', 'tzdata', '--collect-all', 'croniter', '--collect-data', 'jsonschema_specifications', '--copy-metadata', 'chaathans',
    path.join(__dirname, 'service.py')], root);
  const service = path.join(runtime, process.platform === 'win32' ? 'chaathans-service.exe' : 'chaathans-service');
  run('uv', [...python, 'python', path.join(__dirname, 'verify-service-web.py'), service, web], root);
}
if (require.main === module) bundle();
module.exports = { bundle };
