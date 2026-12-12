const {AnyMap,originalPositionFor} = require('@jridgewell/trace-mapping');
const path = require('node:path');
const {fileURLToPath} = require('node:url');

const maxMapBytes = 16 * 1024 * 1024;
const loopback = new Set(['localhost','localhost.','127.0.0.1','[::1]']);
const drivePath = /^[a-z]:\//i;

// A source map supplies display labels. Never open a path named in sources or sourceRoot.
function sourceLabel(value, base, projectPath, origin) {
  if (typeof value !== 'string' || !value || value.length > 4096) return;
  let location = value.replaceAll('\\','/').split(/[?#]/,1)[0];
  if (!location) return;
  let filesystem = drivePath.test(location);
  if (!filesystem) {
    const url = new URL(location,base);
    if (url.username || url.password) return;
    if (url.protocol === 'file:') {
      if (url.hostname) return;
      // A bundle can come from a different OS. Keep URL separators until we know the path type.
      location = fileURLToPath(url,{windows:false});
      filesystem = true;
    } else if (['webpack:','webpack-internal:','vite:'].includes(url.protocol) ||
               (url.origin === origin && ['http:','https:'].includes(url.protocol))) {
      location = decodeURIComponent(url.pathname);
    } else return;
  }
  location = location.replaceAll('\\','/');
  if (location.startsWith('/@fs/')) { location = location.slice(4); filesystem = true; }
  if (filesystem && /^\/[a-z]:\//i.test(location)) location = location.slice(1);
  const paths = drivePath.test(location) ? path.win32 : path.posix;
  location = paths.normalize(location).replaceAll('\\','/');
  if (projectPath) {
    const root = projectPath.replaceAll('\\','/');
    if (paths.isAbsolute(root) && drivePath.test(root) === drivePath.test(location)) {
      const relative = paths.relative(root,location).replaceAll('\\','/');
      if (relative && relative !== '..' && !relative.startsWith('../') && !paths.isAbsolute(relative)) location = relative;
    }
  }
  if (filesystem && (location.startsWith('/') || drivePath.test(location)) ||
      /^\/(?:Users|home|private|tmp|var|mnt|Volumes|[a-z]:)\//i.test(location)) location = path.posix.basename(location);
  location = location.replace(/^\/+/, '');
  if (!location || location.length > 400 || location.split('/').some(part=>!part || part === '.' || part === '..') ||
      /[\p{C}?#:%\\]/u.test(location)) return;
  return location;
}

function prepareMap(payload, base, projectPath, origin) {
  if (payload?.version !== 3) throw Error('Invalid map.');
  if (Array.isArray(payload.sections)) {
    return {version:3,sections:payload.sections.map(({offset,map})=>({offset,map:prepareMap(map,base,projectPath,origin)}))};
  }
  if (!Array.isArray(payload.sources) || typeof payload.mappings !== 'string') throw Error('Invalid flat map.');
  const root = payload.sourceRoot ? new URL(payload.sourceRoot.replace(/\/?$/,'/'),base).href : base;
  const sources = payload.sources.map(source=>{try {return sourceLabel(source,root,projectPath,origin) || '';} catch {return '';}});
  return {version:3,sources,names:payload.names || [],mappings:payload.mappings};
}

async function readMap(session, reference, scriptUrl, origin, projectPath, budget) {
  let body, base = scriptUrl;
  if (reference.startsWith('data:')) {
    const comma = reference.indexOf(',');
    if (comma === -1 || reference.length > 3 * maxMapBytes) return;
    const header = reference.slice(0,comma);
    if (!/^data:application\/json(?:;charset=[\w-]+)?(?:;base64)?$/i.test(header)) return;
    const data = reference.slice(comma+1);
    body = /;base64$/i.test(header) ? Buffer.from(data,'base64') : Buffer.from(decodeURIComponent(data));
    if (body.length > budget.remaining) return;
    budget.remaining -= body.length;
  } else {
    const url = new URL(reference,scriptUrl);
    if (url.origin !== origin || url.username || url.password || !loopback.has(url.hostname)) return;
    const response = await session.fetch(url.href,{credentials:'omit',redirect:'error',referrerPolicy:'no-referrer',
      signal:AbortSignal.timeout(1500)});
    if (!response.ok || !response.body || Number(response.headers.get('content-length')) > budget.remaining) {
      await response.body?.cancel(); return;
    }
    const parts = [];
    let size = 0;
    for await (const chunk of response.body) {
      size += chunk.length;
      if (chunk.length > budget.remaining) return;
      budget.remaining -= chunk.length;
      parts.push(chunk);
    }
    base = url.href;
    body = Buffer.concat(parts,size);
  }
  return new AnyMap(prepareMap(JSON.parse(body.toString('utf8').replace(/^\uFEFF/,'')),base,projectPath,origin));
}

function traceMapper(session, pageUrl, scripts, projectPath) {
  const origin = new URL(pageUrl).origin;
  const maps = new Map();
  const budget = {remaining:maxMapBytes};
  return async frame => {
    try {
      const metadata = scripts.get(frame.scriptId);
      const url = new URL(metadata?.url || frame.url);
      if (url.username || url.password || (url.origin !== origin && !['webpack:','webpack-internal:','vite:'].includes(url.protocol))) return;
      const page = new URL(pageUrl);
      const source = sourceLabel(url.href,pageUrl,projectPath,origin) ||
        (url.origin === origin && url.pathname === page.pathname && url.pathname.endsWith('/') ? '(document)' : undefined);
      if (!source || !Number.isSafeInteger(frame.lineNumber) || frame.lineNumber < 0 ||
          !Number.isSafeInteger(frame.columnNumber) || frame.columnNumber < 0) return;
      const generated = {source,line:frame.lineNumber+1,column:frame.columnNumber+1,mapped:false};
      let position;
      if (metadata?.sourceMapURL) {
        if (!maps.has(frame.scriptId)) maps.set(frame.scriptId,
          readMap(session,metadata.sourceMapURL,url.href,origin,projectPath,budget).catch(()=>undefined));
        const map = await maps.get(frame.scriptId);
        // Inline script source maps start at the script's offset in the HTML document.
        const line = frame.lineNumber - (metadata.startLine || 0);
        const column = frame.columnNumber - (line === 0 ? metadata.startColumn || 0 : 0);
        if (map && line >= 0 && column >= 0) {
          try {
            const entry = originalPositionFor(map,{line:line+1,column});
            if (entry.source && entry.source !== '.' && Number.isSafeInteger(entry.line) && entry.line > 0 &&
                Number.isSafeInteger(entry.column) && entry.column >= 0) {
              position = {source:entry.source,line:entry.line,column:entry.column+1,mapped:true};
            }
          } catch { /* A malformed segment still has a generated location. */ }
        }
      }
      const result = position || generated;
      if (typeof frame.functionName === 'string' && /^[\w$.#<>-]{1,96}$/u.test(frame.functionName)) result.function = frame.functionName;
      return result;
    } catch { return; }
  };
}

module.exports = {traceMapper};
