const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { createHash } = require('node:crypto');

function editorId(name, identity) {
  const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || 'app';
  const hash = createHash('sha256').update(identity.toLowerCase()).digest('hex').slice(0, 16);
  return `ide-${slug}-${hash}`;
}

// Run one read-only AppKit query. A registered bundle can live outside the Applications folders.
function macInventory(knownIds) {
  ObjC.import('AppKit');
  $.NSBundle.bundleWithPath('/System/Library/Frameworks/UniformTypeIdentifiers.framework').load;
  const UTType = $.NSClassFromString('UTType');
  const sourceType = UTType.typeWithIdentifier('public.source-code');
  const folderType = UTType.typeWithIdentifier('public.folder');
  const fm = $.NSFileManager.defaultManager;
  const ws = $.NSWorkspace.sharedWorkspace;
  const paths = new Set();
  function scan(dir, depth) {
    const children = ObjC.unwrap(fm.contentsOfDirectoryAtPathError(dir, null)) || [];
    for (const child of children) {
      const name = ObjC.unwrap(child);
      if (name.startsWith('.')) continue;
      const file = dir + '/' + name;
      if (name.endsWith('.app')) paths.add(file);
      else if (depth > 0) scan(file, depth - 1);
    }
  }
  scan('/Applications', 1);
  scan(ObjC.unwrap($.NSHomeDirectory()) + '/Applications', 2);
  for (const id of knownIds) {
    const url = ws.URLForApplicationWithBundleIdentifier(id);
    if (!url.isNil()) paths.add(ObjC.unwrap(url.path));
  }
  for (const type of [folderType, sourceType]) {
    const handlers = ObjC.unwrap(ws.URLsForApplicationsToOpenContentType(type)) || [];
    for (const handler of handlers) paths.add(ObjC.unwrap(handler.path));
  }
  const apps = [];
  for (const file of paths) {
    const bundle = $.NSBundle.bundleWithPath(file);
    if (bundle.isNil()) continue;
    const info = ObjC.deepUnwrap(bundle.infoDictionary);
    if (!info || !info.CFBundleIdentifier || info.LSBackgroundOnly) continue;
    const documents = (Array.isArray(info.CFBundleDocumentTypes) ? info.CFBundleDocumentTypes : [])
      .filter(doc => doc && doc.CFBundleTypeRole === 'Editor');
    const development = info.LSApplicationCategoryType === 'public.app-category.developer-tools';
    const folderEditor = documents.some(doc => {
      const ids = doc.LSItemContentTypes;
      return Array.isArray(ids) && (ids.includes('public.folder') ||
        (ids.includes('public.directory') && !ids.includes('public.data') && !ids.includes('public.item')));
    });
    const matchesSource = type => !type.isNil() && type.conformsToType(sourceType);
    const sourceEditor = development && documents.some(doc =>
      (Array.isArray(doc.LSItemContentTypes) && doc.LSItemContentTypes.some(id =>
        typeof id === 'string' && id && matchesSource(UTType.typeWithIdentifier(id)))) ||
      (Array.isArray(doc.CFBundleTypeExtensions) && doc.CFBundleTypeExtensions.some(ext =>
        typeof ext === 'string' && ext && ext !== '*' && matchesSource(UTType.typeWithFilenameExtension(ext)))));
    const ideManifest = fm.fileExistsAtPath(file + '/Contents/Resources/product-info.json');
    if (!folderEditor && !sourceEditor && !ideManifest && !knownIds.includes(info.CFBundleIdentifier)) continue;
    apps.push({ bundle: info.CFBundleIdentifier, appPath: file, name: info.CFBundleDisplayName || info.CFBundleName || file.split('/').pop().slice(0, -4) });
  }
  return JSON.stringify(apps);
}

async function macEditors(execute, knownIds) {
  const script = 'function run(ids) { return (' + macInventory.toString() + ')(ids); }';
  const { stdout } = await execute('/usr/bin/osascript', ['-l', 'JavaScript', '-e', script, ...knownIds], { timeout: 8000 });
  return JSON.parse(stdout).map(({bundle, name, appPath}) => ({ id: editorId(name, bundle), name, bundle, appPath }));
}

async function linuxEditors(roots, launcher) {
  if (!launcher) return [];
  const apps = [], seen = new Set();
  async function scan(dir, prefix = '') {
    const files = await fs.readdir(dir, { withFileTypes: true }).catch(() => []);
    for (const file of files) {
      const entryPath = path.join(dir, file.name);
      if (file.isDirectory()) { await scan(entryPath, prefix + file.name + '-'); continue; }
      if (!file.name.endsWith('.desktop')) continue;
      const desktopId = prefix + file.name;
      if (seen.has(desktopId)) continue;
      seen.add(desktopId);
      const contents = await fs.readFile(entryPath, 'utf8').catch(() => '');
      const group = contents.split(/^\[Desktop Entry\]\s*$/m)[1]?.split(/^\[/m)[0] || '';
      const fields = Object.fromEntries([...group.matchAll(/^([A-Za-z]+)=(.*)$/gm)].map(([, k, v]) => [k, v.trim()]));
      if (fields.Type !== 'Application' || !fields.Name || !fields.Exec || fields.Hidden === 'true' ||
          fields.NoDisplay === 'true' || fields.Terminal === 'true') continue;
      const categories = (fields.Categories || '').split(';');
      const handlesFolder = (fields.MimeType || '').split(';').includes('inode/directory');
      const editor = categories.includes('IDE') || categories.includes('TextEditor');
      if (!editor && !(handlesFolder && categories.includes('Development'))) continue;
      if (!handlesFolder && !/%[fFuU]/.test(fields.Exec)) continue;
      if (fields.TryExec) {
        const candidates = path.isAbsolute(fields.TryExec) ? [fields.TryExec] :
          (process.env.PATH || '').split(':').filter(dir => path.isAbsolute(dir)).map(dir => path.join(dir, fields.TryExec));
        const available = await Promise.all(candidates.map(file =>
          fs.access(file, fs.constants.X_OK).then(() => true, () => false)));
        if (!available.includes(true)) continue;
      }
      const args = path.basename(launcher) === 'gio' ? ['launch', entryPath] : [desktopId];
      apps.push({ id: editorId(fields.Name, desktopId), name: fields.Name, desktopId, command: launcher, args });
    }
  }
  for (const root of roots) await scan(path.join(root, 'applications'));
  return apps;
}

function xdgRoots() {
  return [...new Set([process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local/share'),
    ...(process.env.XDG_DATA_DIRS || '/usr/local/share:/usr/share').split(':'),
    path.join(os.homedir(), '.local/share/flatpak/exports/share'), '/var/lib/flatpak/exports/share',
    '/var/lib/snapd/desktop'].filter(p => path.isAbsolute(p)))];
}

// Directory verbs explicitly registered by installers. Resolve registry values as data only.
const windowsInventory = `
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$roots = 'Registry::HKEY_CLASSES_ROOT\\Directory\\shell','Registry::HKEY_CLASSES_ROOT\\Directory\\Background\\shell'
$items = @(foreach ($root in $roots) {
  foreach ($key in Get-ChildItem -LiteralPath $root) {
    $verb = $key.PSChildName
    $label = [string]$key.GetValue('MUIVerb') + ' ' + [string]$key.GetValue('')
    $command = (Get-Item -LiteralPath ($key.PSPath + '\\command')).GetValue('')
    if ($command) { [pscustomobject]@{verb=$verb; label=$label; command=[Environment]::ExpandEnvironmentVariables($command)} }
  }
})
$installed = @(foreach ($key in Get-ItemProperty 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*','HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*','HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*') {
    if ($key.InstallLocation) { ([string]$key.InstallLocation).Trim('"') }
})
@{ verbs=$items; locations=$installed } | ConvertTo-Json -Compress
`;

function windowsEditor({ verb, label, command }) {
  if (!/(?:open|edit).*(?:with|\bin\b)|open.*(?:ide|studio|code)|(?:studio|code).*open/i.test(verb + ' ' + label)) return;
  const match = /^\s*(?:"([^"]+\.exe)"|([^\s"]+\.exe))\s+(?:(--(?:reuse-window|new-window|folder|open-folder)|\/edit)\s+)?"?%(?:1|v|l)"?\s*$/i.exec(command);
  if (!match) return;
  const exe = match[1] || match[2];
  if (!path.win32.isAbsolute(exe) || !/^[a-z]:\\/i.test(exe)) return;
  const base = path.win32.basename(exe, '.exe');
  if (/^(?:cmd|conhost|wt|pwsh|powershell|explorer|rundll32|wscript|cscript|mshta|regedit|windows?terminal)$/i.test(base)) return;
  const caption = label.trim().replace(/&/g, '');
  const name = /^(?:open|edit)(?: folder)? (?:in|with) (.+)$/i.exec(caption)?.[1] || base;
  return { id: editorId(name, 'windows:' + base), name, command: exe, args: match[3] ? [match[3]] : [] };
}

async function installedWindowsEditors(roots, isExecutable) {
  const apps = [];
  for (const root of new Set(roots.filter(p => path.isAbsolute(p)).map(p => path.resolve(p)))) {
    const visualStudio = path.join(root, 'Common7', 'IDE', 'devenv.exe');
    if (await isExecutable(visualStudio)) {
      const name = 'Visual Studio ' + path.basename(root);
      apps.push({id: editorId(name, visualStudio), name, command: visualStudio, args: []});
    }
    try {
      // JetBrains publishes a standard product manifest for each installed IDE.
      const product = JSON.parse(await fs.readFile(path.join(root, 'product-info.json'), 'utf8'));
      const launch = product.launch?.find(entry => entry.os === 'Windows' && entry.launcherPath);
      if (launch && product.productCode && product.name) {
        const command = path.resolve(root, launch.launcherPath);
        if (command.startsWith(root + path.sep) && /\.exe$/i.test(command) && await isExecutable(command)) {
          apps.push({id: editorId(product.name, 'jetbrains:' + product.productCode), name: product.name, command, args: []});
        }
      }
    } catch { /* Other applications do not provide this manifest. */ }
    try {
      // VS Code distributions retain their editor product metadata and ship a GUI executable.
      const product = JSON.parse(await fs.readFile(path.join(root, 'resources', 'app', 'product.json'), 'utf8'));
      if (!product.applicationName || !product.dataFolderName || !product.serverApplicationName || !product.nameShort) continue;
      for (const basename of [product.nameShort, product.applicationName]) {
        if (!basename || /[\\/:]/.test(basename)) continue;
        const command = path.join(root, basename + '.exe');
        if (await isExecutable(command)) {
          apps.push({id: editorId(product.nameShort, 'windows:' + path.basename(command, '.exe')), name: product.nameShort, command, args: []});
          break;
        }
      }
    } catch { /* Other applications do not provide this manifest. */ }
  }
  return apps;
}

async function windowsEditors(execute, isExecutable) {
  const shell = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const { stdout } = await execute(shell, ['-NoProfile', '-NonInteractive', '-Command', windowsInventory], { timeout: 8000 });
  const { verbs, locations } = JSON.parse(stdout);
  const programs = path.join(process.env.LOCALAPPDATA || os.homedir(), 'Programs');
  const system = process.env.ProgramFiles || 'C:\\Program Files';
  for (const dir of [programs, path.join(system, 'JetBrains')]) {
    const children = await fs.readdir(dir, {withFileTypes: true}).catch(() => []);
    for (const child of children) if (child.isDirectory()) locations.push(path.join(dir, child.name));
  }
  const vswhere = path.join(process.env['ProgramFiles(x86)'] || system, 'Microsoft Visual Studio', 'Installer', 'vswhere.exe');
  if (await isExecutable(vswhere)) {
    try {
      const result = await execute(vswhere, ['-all', '-products', '*', '-property', 'installationPath'], {timeout: 4000});
      locations.push(...result.stdout.split(/\r?\n/).filter(Boolean));
    } catch { /* Directory verbs and registered installers still cover other products. */ }
  }
  const apps = await installedWindowsEditors(locations.filter(root => /^[a-z]:\\/i.test(root)), isExecutable);
  const commands = new Set(apps.map(entry => entry.command.toLowerCase()));
  for (const app of verbs.map(windowsEditor).filter(Boolean)) {
    const key = app.command.toLowerCase();
    if (!commands.has(key) && await isExecutable(app.command)) { apps.push(app); commands.add(key); }
  }
  return apps;
}

module.exports = { macEditors, linuxEditors, windowsEditors, windowsEditor, installedWindowsEditors, xdgRoots };
