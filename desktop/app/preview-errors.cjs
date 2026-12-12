const {traceMapper} = require('./preview-source-maps.cjs');

// Before a debugger attaches, V8 often retains call sites only in the Error's
// description. Accept location-shaped lines only, then match each to a real
// script in the current main-frame context before using it.
function bufferedFrames(exception) {
  if (exception?.subtype !== 'error' || typeof exception.description !== 'string') return [];
  const result = [];
  const lines = exception.description.slice(-32768).split('\n').slice(1);
  for (const line of lines) {
    const match = /^\s+at (?:(?:async )?([^()]{1,256}) \()?((?:https?|webpack(?:-internal)?|vite):\/\/[^\s]+):(\d+):(\d+)\)?$/.exec(line);
    if (!match) continue;
    result.push({functionName:match[1],url:match[2],lineNumber:Number(match[3])-1,columnNumber:Number(match[4])-1});
    if (result.length === 10) break;
  }
  return result;
}

// Chromium replays buffered exceptions on Runtime.enable. Keep only frame locations
// from the current document. Exception descriptions and object previews can contain secrets.
async function previewErrors(client, command, url, since, session, projectPath) {
  const {frameTree} = await command('Page.getFrameTree');
  const contexts = new Set(), errors = new Map(), scripts = new Map(), wanted = new Set(), byUrl = new Map();
  const origin = new URL(url).origin;
  function observe(_event, method, params) {
    if (method === 'Runtime.executionContextCreated') {
      const ctx = params.context;
      if (ctx.origin === origin && ctx.auxData?.isDefault && ctx.auxData?.frameId === frameTree.frame.id) contexts.add(ctx.id);
    } else if (method === 'Runtime.exceptionThrown' && params.timestamp >= since) {
      const info = params.exceptionDetails;
      if (!contexts.has(info.executionContextId)) return;
      const frames = [];
      for (let stack = info.stackTrace; stack && frames.length < 10; stack = stack.parent) {
        frames.push(...(stack.callFrames || []).slice(0,10-frames.length));
      }
      const fallback = {scriptId:info.scriptId,url:info.url,lineNumber:info.lineNumber,columnNumber:info.columnNumber};
      if (!frames.length) frames.push(...bufferedFrames(info.exception));
      const top = frames[0] || fallback;
      const source = info.url || top.url;
      const number = info.url ? info.lineNumber : top.lineNumber;
      const line = source === url.split('#')[0] && Number.isSafeInteger(number) && number >= 0 ? number + 1 : 0;
      errors.set(info.exceptionId,{context:info.executionContextId,line,frames,fallback});
    } else if (method === 'Debugger.scriptParsed' && contexts.has(params.executionContextId)) {
      const {scriptId,url,sourceMapURL,startLine,startColumn,executionContextId} = params;
      const key = executionContextId+' '+url;
      if (wanted.has(scriptId) || byUrl.has(key)) {
        scripts.set(scriptId,{url,sourceMapURL,startLine,startColumn});
        if (byUrl.has(key)) byUrl.get(key).push({scriptId,startLine,startColumn,endLine:params.endLine,endColumn:params.endColumn});
      }
    } else if (method === 'Runtime.exceptionRevoked') {
      errors.delete(params.exceptionId);
    } else if (method === 'Runtime.executionContextsCleared') {
      contexts.clear();
      errors.clear();
    } else if (method === 'Runtime.executionContextDestroyed') {
      contexts.delete(params.executionContextId);
    }
  }
  client.on('message',observe);
  try {
    await command('Runtime.enable');
    const current = [...errors.values()].filter(item=>contexts.has(item.context));
    const lines = [...new Set(current.map(item=>item.line).filter(Boolean))].slice(0,8).sort((a,b)=>a-b);
    const selected = current.slice(-8);
    for (const {frames,fallback,context} of selected) {
      if (fallback.scriptId) wanted.add(fallback.scriptId);
      for (const frame of frames) {
        if (frame.scriptId) wanted.add(frame.scriptId);
        else byUrl.set(context+' '+frame.url,[]);
      }
    }
    if (wanted.size || byUrl.size) await command('Debugger.enable').catch(()=>{});
    const mapFrame = traceMapper(session,url,scripts,projectPath);
    const traces = await Promise.all(selected.map(async item=>{
      const matched = item.frames.flatMap(frame=>{
        if (frame.scriptId) return [frame];
        const scriptsAtUrl = byUrl.get(item.context+' '+frame.url) || [];
        const script = scriptsAtUrl.find(script=>
          (frame.lineNumber > script.startLine || frame.lineNumber === script.startLine && frame.columnNumber >= script.startColumn) &&
          (frame.lineNumber < script.endLine || frame.lineNumber === script.endLine && frame.columnNumber <= script.endColumn));
        return script ? [{...frame,scriptId:script.scriptId}] : [];
      });
      const frames = await Promise.all((matched.length ? matched : [item.fallback]).map(mapFrame));
      return {frames:frames.filter(Boolean)};
    }));
    return {count:Math.min(current.length,100),lines,traces:traces.filter(trace=>trace.frames.length)};
  } finally {
    client.removeListener('message',observe);
  }
}

module.exports = {previewErrors};
