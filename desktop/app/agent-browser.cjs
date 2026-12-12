const { setTimeout: delay } = require('node:timers/promises');
const { previewTarget } = require('./preview.cjs');
const { websiteURL } = require('./website-browser.cjs');
const { desktopResults } = require('./desktop-results.cjs');
const {waitForPreview} = require('./preview-readiness.cjs');
const {previewErrors} = require('./preview-errors.cjs');
const {actionableTargets,fillRoles,interact,isInteraction,validTarget} = require('./preview-interaction.cjs');

const controlRoles = new Set(['button','link','checkbox','radio','switch','tab','menuitem','menuitemcheckbox','menuitemradio']);

// Fixed program for the loopback document's isolated world. Resource URLs are
// compared locally and never leave the page. A successful retry replaces a past failure.
function localResourceFailures(routeStartedAt) {
  const types = new Set(['script','css','link','img','image','fetch','xmlhttprequest','font','audio','video']);
  const resources = performance.getEntriesByType('resource').slice(-250);
  const latest = new Map();
  for (const resource of resources) {
    if (!types.has(resource.initiatorType) || performance.timeOrigin + resource.startTime < routeStartedAt) continue;
    if (new URL(resource.name).origin !== location.origin) continue;
    latest.set(resource.name,resource);
  }
  const groups = new Map();
  for (const {initiatorType:type,responseStatus:status} of latest.values()) {
    if (!Number.isInteger(status) || status < 400 || status > 599) continue;
    const key = type + '-' + status;
    const group = groups.get(key);
    if (group) group.count++;
    else if (groups.size < 12) groups.set(key,{type,status,count:1});
  }
  return [...groups.values()];
}

// Chromium supplies the accessible name for each control, including native submit
// buttons, links and controls inside shadow roots. Never copy editable values or body text.
async function pageLabels(contents, waitFor, local = false, since, headingPrefix = false, projectPath) {
  const client = contents.debugger;
  if (client.isAttached()) return null;
  client.attach('1.3');
  let timer;
  try {
    const deadline = new Promise((_resolve, reject) => {
      timer = setTimeout(() => reject(Error('The page did not respond to inspection.')), 2500);
    });
    const command = (method,params) => Promise.race([client.sendCommand(method,params),deadline]);
    const {nodes} = await command('Accessibility.getFullAXTree');
    const headings = [], controls = [];
    let matched = false;
    // getFullAXTree defaults to the top-level frame. Embedded documents have separate trees.
    for (const node of nodes) {
      const role = node.role?.value;
      if (node.ignored || (role !== 'heading' && !controlRoles.has(role))) continue;
      const name = node.name?.value?.trim();
      if (!name) continue;
      const labels = role === 'heading' ? headings : controls;
      if (labels.length < 12) labels.push(name.slice(0,100));
      if (waitFor && (headingPrefix ? role === 'heading' && name.startsWith(waitFor) : name === waitFor)) {
        matched = true;
        if (!labels.includes(name)) labels[11] = name;
      }
    }
    // Local text fields count after the same visibility and private-form checks
    // as fill. Public inspection continues to expose only headings and controls.
    const fieldNamed = local && waitFor && !headingPrefix && nodes.some(node=>!node.ignored && fillRoles.has(node.role?.value) &&
      node.name?.value?.trim() === waitFor);
    const targets = local && (!waitFor || matched || fieldNamed) ? await actionableTargets(command,nodes,contents.getURL(),waitFor) : [];
    if (fieldNamed && targets.some(target=>target.name === waitFor)) matched = true;
    const errors = local && since !== undefined && (!waitFor || matched)
      ? await previewErrors(client,command,contents.getURL(),since,contents.session,projectPath).catch(()=>undefined) : undefined;
    return {headings, controls, targets, matched, errors};
  } finally {
    clearTimeout(timer);
    if (!contents.isDestroyed() && client.isAttached()) client.detach();
  }
}

// Only Electron main can claim a command. The workspace renderer opens the inspector
// and reports when it is mounted. Navigation evidence comes from the guest itself.
function agentBrowser({post, window, hostOrigin, preview, website, credentials}) {
  let scope = null, pending = null, claiming = false, lastInspection = null;
  const results = desktopResults(post, id => '/api/desktop/browser/' + id);
  async function finish(job, result) {
    if (pending !== job) return;
    pending = null;
    clearTimeout(job.timeout);
    await results.send(job, result);
  }
  function setScope(chatId) {
    if (scope !== chatId && pending) void finish(pending, {ok:false,error:'The originating chat is no longer open.'});
    if (scope !== chatId) lastInspection = null;
    scope = chatId || null;
  }
  function inspectedGuest(url) {
    const inspected = lastInspection, requested = new URL(url).href;
    if (!inspected || (requested !== inspected.publicUrl && requested !== inspected.url)) return null;
    // The public receipt excludes the query and fragment. Resolve its address
    // only while the exact inspected document is still displayed in this chat.
    try {
      const now = preview().agentGuest(inspected.url);
      if (now?.contents === inspected.contents && now.documentId === inspected.documentId && now.url === inspected.url) return now;
    } catch { /* The preview closed or navigation failed. */ }
    return null;
  }
  async function claim(hasRequests = true) {
    if (claiming) return;
    claiming = true;
    try {
      await results.retry();
      if (pending || !hasRequests) return;
      const {request} = await post('/api/desktop/browser/next', {});
      if (!request) return;
      const job = pending = request;
      if (!window() || window().isDestroyed() || !scope || scope !== job.chat_id) {
        return await finish(job, {ok:false,error:'Open the originating chat in the desktop app and try again.'});
      }
      if (!(previewTarget(job.url, hostOrigin) || websiteURL(job.url, hostOrigin))) {
        return await finish(job, {ok:false,error:'Use a public HTTPS website or a local development server.'});
      }
      if (isInteraction(job.action)) {
        if (!previewTarget(job.url,hostOrigin) || !validTarget(job)) {
          return await finish(job,{ok:false,error:'Choose a named control on the current local preview.'});
        }
        job.guest = inspectedGuest(job.url);
        if (!job.guest) {
          return await finish(job,{ok:false,error:'Open and inspect the exact local preview page before interacting with it.'});
        }
      } else if (job.action === 'inspect' && lastInspection?.publicUrl === job.url && lastInspection.url !== job.url) {
        job.guest = inspectedGuest(job.url);
        if (!job.guest) return await finish(job,{ok:false,error:'The previously inspected page changed. Open its intended address to inspect a new document.'});
      }
      job.timeout = setTimeout(() => void finish(job, {ok:false,error:'The browser did not confirm a loaded page in time.'}), 32000);
      if (job.wait_for_server === true) {
        const target = previewTarget(job.url,hostOrigin);
        if (job.action !== 'open' || !target) return await finish(job,{ok:false,error:'Readiness waiting requires a local preview open request.'});
        try {
          await waitForPreview(target,()=>pending === job && scope === job.chat_id,()=>active(job));
        } catch (error) {
          return await finish(job,{ok:false,error:error.message || 'The local server could not be reached.'});
        }
      }
      window().webContents.send('agent-browser:show', {id:job.id,chat_id:scope,url:job.url,action:job.action,
        ...(job.action === 'inspect' && job.guest ? {preserve:true} : {})});
    } finally { claiming = false; }
  }
  async function active(job) {
    if (pending !== job || scope !== job.chat_id || job.expires_at * 1000 <= Date.now()) return false;
    const state = await post('/api/desktop/browser/' + job.id + '/active', {});
    return state.active && pending === job && scope === job.chat_id;
  }
  async function accept(id) {
    const job = pending;
    if (!job || job.id !== id || job.accepted) return false;
    job.accepted = true;
    try { if (await active(job)) return true; } catch { /* Host is no longer available. */ }
    await finish(job,{ok:false,error:'The originating browser request has ended.'});
    return false;
  }
  async function ready(id) {
    const job = pending;
    if (!job || job.id !== id || !job.accepted || job.started || scope !== job.chat_id) return;
    job.started = true;
    const local = previewTarget(job.url, hostOrigin);
    const surface = local ? preview() : website();
    let inspectionDeadline;
    const waitFor = job.wait_for || job.wait_for_heading_prefix;
    let nextRunCheck = 0;
    try {
      while (pending === job) {
        if (inspectionDeadline && Date.now() >= inspectionDeadline) {
          throw Error(waitFor ? 'The requested heading or control did not appear within eight seconds.' : 'The page is busy. Try inspecting it again.');
        }
        if (job.action === 'inspect' && Date.now() >= nextRunCheck) {
          if (!await active(job)) throw Error('The originating run has ended.');
          nextRunCheck = Date.now() + 1000;
        }
        const guest = surface.agentGuest(job.guest?.url || job.url);
        if (job.guest && (!guest || guest.contents !== job.guest.contents || guest.documentId !== job.guest.documentId)) {
          throw Error('The preview changed. Inspect it before continuing.');
        }
        if (!guest) {
          await delay(100); continue;
        }
        const {contents, url} = guest;
        const safeUrl = new URL(url); safeUrl.hash = ''; safeUrl.search = '';
        const result = {ok:true,url:safeUrl.href,title:contents.getTitle().slice(0,200)};
        if (isInteraction(job.action)) {
          const current = () => {
            if (pending !== job || scope !== job.chat_id || contents.isDestroyed()) return false;
            const now = surface.agentGuest(job.guest.url);
            return now?.contents === job.guest.contents && now.documentId === job.guest.documentId && now.url === job.guest.url;
          };
          if (!current()) throw Error('The preview changed. Inspect it before interacting.');
          await interact(contents,{...job,url:job.guest.url},()=>active(job),current);
          result.performed = true;
          // A successful action can navigate or replace the document. A missed
          // snapshot must never dispatch the same action a second time.
          try {
            const currentUrl = contents.getURL(), after = surface.agentGuest(currentUrl);
            if (after?.contents === contents && previewTarget(currentUrl,hostOrigin)?.origin === local.origin) {
              const labels = await pageLabels(contents,null,true);
              if (pending === job && labels && surface.agentGuest(currentUrl)?.documentId === after.documentId && contents.getURL() === currentUrl) {
                const url = new URL(currentUrl); url.search = ''; url.hash = '';
                lastInspection = {...after,publicUrl:url.href};
                Object.assign(result,{url:url.href,title:contents.getTitle().slice(0,200),
                  headings:labels.headings,controls:labels.controls,targets:labels.targets});
              }
            }
          } catch { /* The next inspect can observe the destination. */ }
        } else if (job.action === 'sign_in') {
          if (!local || !job.project_id) throw Error('Sign-in requires a local project.');
          if (!await active(job)) throw Error('The originating run has ended.');
          const pair = credentials.get(job.project_id, local.origin);
          if (!pair) throw Error('Open Browser options on this project’s local site and choose Local sign-in to add its development credentials.');
          Object.assign(result, await localSignIn(contents, local.origin, pair, () => pending === job && surface.agentGuest(job.url)?.contents === contents, () => active(job)));
        } else if (job.action === 'inspect') {
          if (safeUrl.origin !== new URL(job.url).origin) throw Error('The page changed origin. Inspect its new address to read this page.');
          inspectionDeadline ??= Date.now() + 8000;
          const frame = contents.mainFrame;
          const labels = await pageLabels(contents,waitFor,Boolean(local),guest.routeStartedAt || 0,Boolean(job.wait_for_heading_prefix),job.project_path);
          if (pending !== job) return;
          let failures;
          if (local && labels && (!waitFor || labels.matched)) {
            const since = guest.routeStartedAt || 0;
            failures = await contents.executeJavaScriptInIsolatedWorld(999,[{
              code:'(' + localResourceFailures.toString() + ')(' + since + ')',
            }]).catch(()=>undefined);
          }
          const now = surface.agentGuest(job.guest?.url || job.url);
          if (labels && now?.contents === contents && frame === contents.mainFrame && now.documentId === guest.documentId && now.url === url && (!waitFor || labels.matched)) {
            result.headings = labels.headings;
            result.controls = labels.controls;
            if (local) {
              result.targets = labels.targets;
              lastInspection = {...now,publicUrl:result.url};
            }
            if (failures?.length) result.resource_failures = failures;
            if (labels.errors?.count) {
              result.uncaught_errors = labels.errors.count;
              if (labels.errors.traces.length) result.error_traces = labels.errors.traces;
              if (labels.errors.lines.length) result.document_error_lines = labels.errors.lines;
            }
          } else {
            await delay(250);
            continue;
          }
        }
        return await finish(job, result);
      }
    } catch (error) {
      await finish(job, {ok:false,error:error instanceof Error ? error.message : 'The browser action failed.'});
    }
  }
  return {claim, setScope, accept, ready};
}

// This function runs in a Chromium isolated world. The caller supplies a fixed
// origin and credentials from the desktop, never script or selectors from a model.
function submitLocalForm(origin, username, password) {
  if (location.origin !== origin) return 'wrong-origin';
  const isVisible = field => field.getClientRects().length > 0 && !field.disabled && !field.readOnly;
  const passwords = Array.from(document.querySelectorAll('input[type=password]')).filter(isVisible);
  if (passwords.length !== 1 || passwords[0].autocomplete === 'new-password') return 'no-form';
  const secret = passwords[0], form = secret.form;
  if (!form || form.method.toLowerCase() !== 'post' || new URL(form.action).origin !== origin ||
      (form.target && form.target !== '_self')) return 'unsafe-form';
  const account = Array.from(form.elements).filter(el => el instanceof HTMLInputElement &&
    ['email','text'].includes(el.type) && isVisible(el));
  const user = account.find(el => el.type === 'email' || ['email','username'].includes(el.autocomplete)) || (account.length === 1 && account[0]);
  if (!user) return 'no-form';
  for (const [el,value] of [[user,username],[secret,password]]) {
    el.value = value;
    el.dispatchEvent(new Event('input', {bubbles:true}));
    el.dispatchEvent(new Event('change', {bubbles:true}));
  }
  if (!form.reportValidity()) return 'invalid';
  form.requestSubmit();
  return 'submitted';
}
function signedInView() {
  const controls = document.querySelectorAll('a,button,form[action]');
  return !Array.from(document.querySelectorAll('input[type=password]')).some(e => e.getClientRects().length) &&
    Array.from(controls).some(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden' && /\b(?:sign|log)[\s_-]*out\b/i.test(
      [el.textContent,el.getAttribute('aria-label'),el.getAttribute('href'),el.getAttribute('action')].join(' ')));
}
async function localSignIn(contents, origin, pair, stillCurrent, isRunActive) {
  const execute = code => contents.executeJavaScriptInIsolatedWorld(999, [{code}]);
  const check = () => execute('(' + signedInView.toString() + ')()');
  const verifyScope = () => !contents.isDestroyed() && new URL(contents.getURL()).origin === origin && stillCurrent();
  if (!verifyScope()) throw Error('The local sign-in page changed.');
  if (await check()) throw Error('This local browser is already signed in. Open the protected page to verify the account or role.');
  if (!await isRunActive() || !verifyScope()) throw Error('The local sign-in request has ended.');
  const signInPage = contents.getURL();
  const values = [origin,pair.username,pair.password].map(value=>JSON.stringify(value));
  let outcome;
  try { outcome = await execute('(' + submitLocalForm.toString() + ')(' + values.join(',') + ')'); }
  catch { throw Error('Could not submit the local sign-in form.'); }
  if (outcome !== 'submitted') throw Error('Open the project’s local sign-in page with a username and password form.');
  for (let attempt = 0; attempt < 40; attempt++) {
    await delay(150);
    if (contents.isDestroyed() || new URL(contents.getURL()).origin !== origin) break;
    if (contents.isLoadingMainFrame()) continue;
    if (!verifyScope()) break;
    try {
      if (await check() && verifyScope()) {
        const url = new URL(contents.getURL()); url.search = ''; url.hash = '';
        return {url:url.href,title:contents.getTitle().slice(0,200),authenticated:true};
      }
    } catch { /* A pending same-origin redirect replaced the document. */ }
  }
  if (verifyScope() && !contents.isLoadingMainFrame() && contents.getURL() !== signInPage) {
    const url = new URL(contents.getURL()); url.search = ''; url.hash = '';
    return {url:url.href,title:contents.getTitle().slice(0,200),submitted:true,authenticated:false};
  }
  throw Error('Sign-in was not confirmed. Check the credentials or complete the extra step in the inspector.');
}
module.exports = {agentBrowser, localSignIn};
