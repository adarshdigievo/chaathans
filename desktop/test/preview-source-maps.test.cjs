const {test} = require('node:test');
const assert = require('node:assert/strict');
const {traceMapper} = require('../app/preview-source-maps.cjs');

const origin = 'http://127.0.0.1:3000';
const site = origin+'/checkout', bundle = origin+'/assets/bundle.js?session=fixture';
const frame = {scriptId:'7',url:bundle,lineNumber:0,columnNumber:0,functionName:'start'};
const flat = {version:3,sources:['src/App.ts'],names:[],mappings:'AAAA',sourcesContent:['private fixture source']};
const inline = obj=>'data:application/json;charset=utf-8;base64,'+Buffer.from(JSON.stringify(obj)).toString('base64');
function map(sourceMapURL,session,offsets={}) {
  return traceMapper(session,site,new Map([['7',{url:bundle,sourceMapURL,...offsets}]]),'/Users/owner/project');
}
const generated = {source:'assets/bundle.js',line:1,column:1,mapped:false,function:'start'};

test('external maps resolve sources relative to the map and deduplicate fetches across frames',async()=>{
  let fetched=0;
  const session={fetch:async (url, options)=>{
    fetched++;
    assert.equal(url,origin+'/maps/shared.map');
    assert.equal(options.credentials,'omit');
    assert.equal(options.redirect,'error');
    assert.equal(options.referrerPolicy,'no-referrer');
    return Response.json({...flat,sourceRoot:'../sources'});
  }};
  const resolve = map('../maps/shared.map',session);
  assert.deepEqual(await Promise.all([resolve(frame),resolve(frame)]),
    Array(2).fill({source:'sources/src/App.ts',line:1,column:1,mapped:true,function:'start'}));
  assert.equal(fetched,1);
});

test('inline index maps honor section and inline script offsets',async()=>{
  const reference = inline({version:3,sections:[{offset:{line:1,column:0},map:{...flat,sourceRoot:'webpack://site/'}}]});
  const resolve = map(reference,null,{startLine:10,startColumn:4});
  assert.deepEqual(await resolve({...frame,lineNumber:11}),{source:'src/App.ts',line:1,column:1,mapped:true,function:'start'});
  const afterMapping = await resolve({...frame,lineNumber:12});
  assert.equal(afterMapping.mapped,false);
  assert.equal(afterMapping.line,13);
});

test('private paths and queries stay out of results; originals are never opened',async()=>{
  for (const [source,label] of [
    ['file:///Users/owner/project/ui/Receipt.ts?private-fixture','ui/Receipt.ts'],
    ['file:///Users/other/private/Receipt.ts','Receipt.ts'],
    ['/@fs/Users/owner/project/src/Receipt.ts','src/Receipt.ts'],
    ['C:\\Users\\Someone\\Receipt.ts','Receipt.ts'],
  ]) {
    const resolved = await map(inline({...flat,sources:[source]}),null)(frame);
    assert.equal(resolved.source,label);
    assert.equal(resolved.mapped,true);
  }
  for (const source of ['https://elsewhere.invalid/private.ts','https://user:password@localhost/private.ts','data:text/plain,private']) {
    assert.deepEqual(await map(inline({...flat,sources:[source]}),null)(frame),generated);
  }
  assert.deepEqual(await map(inline({...flat,sourceRoot:'https://elsewhere.invalid/'}),null)(frame),generated);
});

test('Windows source maps keep project paths relative and hide other directories on any host',async()=>{
  for (const [source,label] of [
    ['file:///C:/Work/My%20App/ui/Receipt.ts?session=private','ui/Receipt.ts'],
    ['/@fs/C:/Work/My%20App/ui/Receipt.ts','ui/Receipt.ts'],
    ['C:\\Work\\My App\\ui\\Receipt.ts','ui/Receipt.ts'],
    ['file:///C:/Work/My%20App-old/ui/Receipt.ts','Receipt.ts'],
    ['file:///D:/Private/ui/Receipt.ts','Receipt.ts'],
  ]) {
    const sourceMapURL = inline({...flat,sources:[source]});
    const resolve = traceMapper(null,site,new Map([['7',{url:bundle,sourceMapURL}]]),'c:\\work\\My App');
    assert.deepEqual(await resolve(frame),{...generated,source:label,mapped:true},source);
  }
});

test('invalid maps, missing segments and disallowed map URLs yield a generated position',async()=>{
  const untouched = {fetch:()=>assert.fail('Untrusted references must never be requested')};
  for (const ref of ['file:///etc/passwd','http://127.0.0.1:3131/map','https://example.org/private',
    'http://name:secret@127.0.0.1:3000/private', 'data:text/plain;base64,AAAA', 'data:application/json,%', inline({version:3})]) {
    assert.deepEqual(await map(ref,untouched)(frame),generated);
  }
  const noMapping = await map(inline({...flat,mappings:'A'}),null)(frame);
  assert.deepEqual(noMapping,generated);
  assert.deepEqual(await map('./missing.map',{fetch:async()=>new Response('missing',{status:404})})(frame),generated);
  assert.deepEqual(await map('./large.map',{fetch:async()=>new Response('tiny',{headers:{'content-length':'999999999'}})})(frame),generated);
  const symbol = await map(null,null)({...frame,functionName:'Error: private value'});
  assert.ok(!('function' in symbol));
});
