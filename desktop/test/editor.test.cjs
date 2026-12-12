const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const childProcess = require('node:child_process');
const { promisify } = require('node:util');

test('macOS discovers source editors through system file types and excludes document importers',
  { skip: process.platform !== 'darwin' }, async t => {
    const { macEditors } = require('../app/editor-discovery.cjs');
    const exec = promisify(childProcess.execFile);
    const home = await fs.mkdtemp(path.join(os.tmpdir(), 'editor inventory '));
    t.after(() => fs.rm(home, { recursive: true, force: true }));
    const env = { ...process.env, CFFIXED_USER_HOME: home };
    const registrations = [
      ['Assembly Studio', 'developer-tools', 'Editor', {LSItemContentTypes: ['public.assembly-source']}],
      ['Assembler IDE', 'developer-tools', 'Editor', {CFBundleTypeExtensions: ['s']}],
      ['Code Importer', 'developer-tools', 'Viewer', {LSItemContentTypes: ['public.assembly-source']}],
      ['Document Writer', 'productivity', 'Editor', {LSItemContentTypes: ['public.assembly-source']}],
    ];
    for (const [name, category, role, types] of registrations) {
      const contents = path.join(home, 'Applications', name + '.app', 'Contents');
      await fs.mkdir(contents, { recursive: true });
      const info = path.join(contents, 'Info.plist');
      await fs.writeFile(info, JSON.stringify({
        CFBundleIdentifier: 'org.example.' + name.replaceAll(' ', '').toLowerCase(),
        CFBundleName: name,
        CFBundlePackageType: 'APPL',
        LSApplicationCategoryType: 'public.app-category.' + category,
        CFBundleDocumentTypes: [{ CFBundleTypeRole: role, ...types }],
      }));
      await exec('/usr/bin/plutil', ['-convert', 'xml1', info]);
    }
    // Sandboxed builds can read the bundle plists but have no Launch Services type hierarchy.
    const probe = `ObjC.import('AppKit');
      $.NSBundle.bundleWithPath('/System/Library/Frameworks/UniformTypeIdentifiers.framework').load;
      const types = $.NSClassFromString('UTType');
      types.typeWithIdentifier('public.assembly-source').conformsToType(types.typeWithIdentifier('public.source-code'))`;
    const { stdout } = await exec('/usr/bin/osascript', ['-l', 'JavaScript', '-e', probe], { env });
    if (stdout.trim() !== 'true') return t.skip('macOS source-type registry is unavailable');
    const apps = await macEditors((file, args, options) => exec(file, args, { ...options, env }), []);
    const fixtureNames = apps.filter(app => app.appPath.startsWith(home + '/')).map(app => app.name);
    assert.deepEqual(fixtureNames.sort(), ['Assembler IDE', 'Assembly Studio']);
  });

test('the macOS editor launcher uses a supported bundle and passes the project as one argument',
  { skip: process.platform !== 'darwin' }, async t => {
    const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'editor test & spaces '));
    t.after(() => fs.rm(folder, { recursive:true, force:true }));
    const calls = [];
    // Capture the macOS commands without opening a real IDE during the test suite.
    const real = childProcess.execFile;
    const stub = () => assert.fail('expected a promisified command');
    stub[promisify.custom] = async (file,args) => {
      calls.push({file,args});
      return { stdout: file === '/usr/bin/osascript' ? JSON.stringify([
        {bundle:'com.jetbrains.pycharm.ce',name:'PyCharm CE'},
        {bundle:'dev.example.newide',name:'New IDE',appPath:'/Applications/New IDE.app'}
      ]) : '' };
    };
    childProcess.execFile = stub;
    let editor;
    try { editor = require('../app/editor.cjs'); }
    finally { childProcess.execFile = real; }

    await assert.rejects(editor.openInEditor(folder, '/private/tmp/unregistered'), /Choose a supported editor/);
    await assert.rejects(editor.openInEditor(path.join(folder,'missing'),'zed'), /project folder is unavailable/);
    assert.equal(calls.length,0);
    const list = await editor.listEditors(async file => {
      assert.equal(file, '/Applications/New IDE.app');
      return {toDataURL: () => 'data:image/png;base64,aGVsbG8='};
    });
    assert.equal(list.find(app => app.id === 'pycharm').available, true);
    const discovered = list.find(app => app.name === 'New IDE');
    assert.equal(discovered.available, true);
    assert.match(discovered.id, /^ide-new-ide-[0-9a-f]{16}$/);
    assert.match(discovered.icon, /^data:image/);
    assert.equal(calls.length,1);
    assert.equal(calls[0].file,'/usr/bin/osascript');
    await editor.openInEditor(folder,'pycharm');
    assert.deepEqual(calls[1],{file:'/usr/bin/open',args:['-b','com.jetbrains.pycharm.ce',folder]});
    await editor.openInEditor(folder, discovered.id);
    assert.deepEqual(calls[2], {file:'/usr/bin/open',args:['-b','dev.example.newide',folder]});
    await assert.rejects(editor.openInEditor(folder,'ide-unregistered-0000000000000000'), /no longer installed/);
    assert.equal(calls.length, 3);
  });

test('Linux discovers available launchers and opens the project in the chosen IDE',
  { skip: process.platform !== 'linux' }, async t => {
    const editor = require('../app/editor.cjs');
    const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'editor test & spaces '));
    const previous = process.env.PATH;
    t.after(async () => { process.env.PATH = previous; await fs.rm(folder,{recursive:true,force:true}); });
    process.env.PATH = folder;
    const receipt = path.join(folder,'received');
    await fs.writeFile(path.join(folder,'zed'), '#!/bin/sh\nprintf "%s" "$1" > "$1/received"\n', {mode:0o700});
    const options = await editor.listEditors();
    assert.deepEqual(Object.fromEntries(options.map(({id,available}) => [id,available])),{code:false,cursor:false,zed:true,pycharm:false});
    await assert.rejects(editor.openInEditor(folder,'cursor'), /Could not open Cursor/);
    await editor.openInEditor(folder,'zed');
    for (let i=0; i<100 && !(await fs.stat(receipt).catch(()=>null))?.size; i++) {
      await new Promise(resolve=>setTimeout(resolve,10));
    }
    assert.equal(await fs.readFile(receipt,'utf8'),folder);
  });

test('Linux respects XDG overrides and opens unfamiliar registered IDEs with the desktop launcher', async t => {
  const {linuxEditors} = require('../app/editor-discovery.cjs');
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'editor dirs '));
  t.after(() => fs.rm(root, { recursive: true, force: true }));
  const roots = ['user', 'system'].map(dir => path.join(root, dir));
  for (const dir of roots) await fs.mkdir(path.join(dir, 'applications'), { recursive: true });
  const write = (dir, id, fields) => fs.writeFile(path.join(dir,'applications',id), '[Desktop Entry]\n' + fields.join('\n') + '\n');
  const fields = ['Type=Application','Name=Future Studio','Categories=Development;IDE;','Exec=studio %F'];
  await write(roots[1], 'studio.desktop', fields);
  await write(roots[0], 'old.desktop', ['Hidden=true']);
  await write(roots[1], 'old.desktop', fields);
  await write(roots[1], 'moved.desktop', [...fields, 'TryExec=' + path.join(root, 'missing')]);
  await write(roots[0], 'browser.desktop', fields.map(line => line.startsWith('Categories=') ? 'Categories=WebBrowser;' : line));
  const apps = await linuxEditors(roots, '/usr/bin/gio');
  assert.deepEqual(apps.map(app => app.name), ['Future Studio']);
  assert.equal(apps[0].command, '/usr/bin/gio');
  assert.deepEqual(apps[0].args, ['launch', path.join(roots[1], 'applications/studio.desktop')]);
  const gtk = await linuxEditors(roots, '/usr/bin/gtk-launch');
  assert.equal(gtk[0].id, apps[0].id);
  assert.deepEqual(gtk[0].args, ['studio.desktop']);
});

test('Windows discovers registered folder verbs and passes the folder to the GUI executable directly', () => {
  const {windowsEditor} = require('../app/editor-discovery.cjs');
  const verb = {verb:'futureide', label:'Open in Future Studio', command:'"C:\\Program Files\\Future Studio\\studio.exe" --reuse-window "%V"'};
  const app = windowsEditor(verb);
  assert.equal(app.name, 'Future Studio');
  assert.equal(app.command, 'C:\\Program Files\\Future Studio\\studio.exe');
  assert.deepEqual(app.args, ['--reuse-window']);
  assert.equal(windowsEditor({...verb, command:'cmd.exe /c editor "%1"'}), undefined);
  assert.equal(windowsEditor({...verb, command:'"C:\\Windows\\System32\\cmd.exe" "%1"'}), undefined);
  assert.equal(windowsEditor({...verb, command:verb.command + ' & echo surprise'}), undefined);
  assert.equal(windowsEditor({...verb, verb:'compress', label:'Compress directory'}), undefined);
});

test('Windows recognizes IDE product manifests even without a folder context menu', async t => {
  const {installedWindowsEditors} = require('../app/editor-discovery.cjs');
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'editor products '));
  t.after(() => fs.rm(root, {recursive:true,force:true}));
  const jetbrains = path.join(root, 'Rider'), fork = path.join(root, 'Studio');
  await fs.mkdir(path.join(jetbrains,'bin'), {recursive:true});
  await fs.mkdir(path.join(fork,'resources/app'), {recursive:true});
  await fs.writeFile(path.join(jetbrains,'product-info.json'), JSON.stringify({name:'Rider',productCode:'RD',
    launch:[{os:'Windows',launcherPath:'bin/rider64.exe'}]}));
  await fs.writeFile(path.join(fork,'resources/app/product.json'), JSON.stringify({nameShort:'Studio',
    applicationName:'studio',serverApplicationName:'studio-server',dataFolderName:'.studio'}));
  await fs.writeFile(path.join(jetbrains,'bin/rider64.exe'), '');
  await fs.writeFile(path.join(fork,'Studio.exe'), '');
  const check = file => fs.stat(file).then(stat=>stat.isFile()).catch(()=>false);
  const apps = await installedWindowsEditors([jetbrains,fork],check);
  assert.deepEqual(apps.map(app=>app.name), ['Rider','Studio']);
  assert.deepEqual(apps.map(app=>app.command), [path.join(jetbrains,'bin/rider64.exe'), path.join(fork,'Studio.exe')]);
});
