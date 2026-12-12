const clickRoles = new Set(['button','checkbox','radio','switch','tab']);
const fillRoles = new Set(['textbox','searchbox','spinbutton']);

function isInteraction(action) {
  return action === 'click' || action === 'fill';
}

function validTarget({action,role,name,text}) {
  if (typeof name !== 'string' || !name.trim() || name.length > 100) return false;
  if (action === 'fill') return fillRoles.has(role) && typeof text === 'string' && text.length <= 2000;
  return action === 'click' && clickRoles.has(role) && text == null;
}

function targetRole(role) {
  return clickRoles.has(role) || fillRoles.has(role);
}

// Called on a DOM node resolved from Chromium's accessibility tree in an isolated world.
// No page scripts, selectors or coordinates are accepted from the caller.
function interactWithControl(action, expectedUrl, name, text, role, probe = false) {
  const el = this;
  if (!(el instanceof HTMLElement) || !el.isConnected || el.ownerDocument !== document ||
      window !== window.top || location.href !== expectedUrl) return 'The preview document changed. Inspect it again.';
  if (!el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
      el.closest('[inert], [aria-disabled="true"], [aria-hidden="true"]') || el.matches(':disabled')) {
    return 'The requested control is hidden or disabled.';
  }
  const sensitive = value => /(?:pass(?:word|phrase|code)|credential|secret|token|api[\s_-]*key|private[\s_-]*key|one[\s_-]*time|otp|credit[\s_-]*card|card[\s_-]*(?:number|code)|cvc|cvv|sign[\s_-]*in|log[\s_-]*in|webauthn|username)/i.test(value);
  const privateField = field => (field instanceof HTMLInputElement && ['password','file'].includes(field.type)) ||
    sensitive([field.name,field.id,field.getAttribute('aria-label'),field.getAttribute('placeholder'),
      ...(field.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
        .map(id=>field.getRootNode().getElementById(id)?.textContent),
      ...(field.labels ? Array.from(field.labels,label=>label.textContent) : [])].join(' ')) ||
    /(?:password|username|one-time-code|webauthn|cc-[a-z]+)/i.test(field.getAttribute('autocomplete') || '');
  const form = el.form || el.closest('form,[role="form"]');
  const fields = form ? Array.from(form.elements || form.querySelectorAll('input,textarea')) :
    Array.from(el.getRootNode().querySelectorAll('input,textarea')).filter(field=>!field.form && !field.closest('[role="form"]'));
  const privateForm = fields.some(field => {
    if (field instanceof HTMLInputElement && field.type === 'hidden' &&
        /^(?:csrf(?:middleware)?token|csrf_token|_csrf|authenticity_token|__requestverificationtoken)$/i.test(field.name)) return false;
    return privateField(field);
  });
  if (sensitive(name) || privateField(el) || privateForm ||
      (form && sensitive([form.id,form.getAttribute('action'),form.getAttribute('aria-label')].join(' ')))) {
    return 'This control belongs to a sign-in or private form. Use Local sign-in for development credentials.';
  }
  if (action === 'fill') {
    const numeric = el instanceof HTMLInputElement && el.type === 'number';
    const plain = el instanceof HTMLTextAreaElement || (el instanceof HTMLInputElement && ['text','search'].includes(el.type));
    if (!(role === 'spinbutton' ? numeric : plain) || el.readOnly || el.getAttribute('aria-readonly') === 'true') {
      return 'Choose an editable text, search or number field from the current preview.';
    }
    if (probe) return '';
    if (numeric && text !== '') {
      // The browser silently clears invalid number strings. Check without touching the form.
      const test = document.createElement('input');
      test.type = 'number';
      test.value = text;
      if (!Number.isFinite(test.valueAsNumber)) return 'Enter a finite number, or an empty string to clear the field.';
    }
    el.value = text;
    el.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
    el.dispatchEvent(new Event('change',{bubbles:true,composed:true}));
    return '';
  }
  if (el instanceof HTMLInputElement && !['button','submit','checkbox','radio'].includes(el.type)) return 'This input cannot be clicked.';
  if (el.closest('a[href], label') && !(el instanceof HTMLInputElement)) return 'Use Open for navigation and target the labeled control directly.';
  // A label or wrapper with a button role could otherwise invoke a file chooser.
  if (el instanceof HTMLLabelElement || el.querySelector('input[type=file], input[type=password]')) return 'This control cannot be clicked.';
  if (probe) return '';
  el.click();
  return '';
}

async function isolateTarget(command,frameId) {
  const {executionContextId} = await command('Page.createIsolatedWorld',{frameId,worldName:'chaathans-preview-controls'});
  return async backendNodeId => {
    const {object} = await command('DOM.resolveNode',{backendNodeId,executionContextId});
    return object.objectId;
  };
}

function callControl(command,objectId,values) {
  return command('Runtime.callFunctionOn',{objectId,functionDeclaration:interactWithControl.toString(),returnByValue:true,
    arguments:values.map(value=>({value}))});
}

async function actionableTargets(command,nodes,href,priorityName) {
  const unique = new Map();
  for (const node of nodes) {
    const role = node.role?.value, name = node.name?.value?.trim();
    if (node.ignored || !targetRole(role) || !name || name.length > 100) continue;
    const key = role + '\n' + name;
    // An exact locator cannot distinguish duplicate controls.
    unique.set(key, unique.has(key) ? null : {role,name,node:node.backendDOMNodeId});
  }
  const available = [...unique.values()].filter(item=>item?.node);
  if (priorityName) available.sort((a,b)=>Number(b.name === priorityName)-Number(a.name === priorityName));
  const candidates = available.slice(0,64);
  if (!candidates.length) return [];
  const {frameTree} = await command('Page.getFrameTree');
  const resolveNode = await isolateTarget(command,frameTree.frame.id);
  const targets = await Promise.all(candidates.map(async ({node,role,name}) => {
    try {
      const objectId = await resolveNode(node);
      const action = fillRoles.has(role) ? 'fill' : 'click';
      const {result,exceptionDetails} = await callControl(command,objectId,[action,href,name,'',role,true]);
      if (!exceptionDetails && result.value === '') return {role,name};
    } catch { /* The control or its document disappeared during inspection. */ }
  }));
  return targets.filter(Boolean).slice(0,32);
}

async function interact(contents, job, isActive, current) {
  const client = contents.debugger;
  if (client.isAttached()) throw Error('The preview is busy. Inspect it again.');
  client.attach('1.3');
  let timer, dispatched = false;
  try {
    const deadline = new Promise((_resolve,reject) => {
      timer = setTimeout(()=>reject(Error('The preview did not respond in time.')),3500);
    });
    const command = (method,params) => Promise.race([client.sendCommand(method,params),deadline]);
    const findControl = async () => {
      const {nodes} = await command('Accessibility.getFullAXTree');
      const matches = nodes.filter(node=>!node.ignored && node.role?.value === job.role && node.name?.value?.trim() === job.name);
      if (matches.length !== 1 || !matches[0].backendDOMNodeId) throw Error(matches.length > 1
        ? 'Several controls have that role and name. Give the controls distinct accessible names.'
        : 'No matching control is available. Inspect the current preview.');
      return matches[0].backendDOMNodeId;
    };
    const backendNodeId = await findControl();
    const {frameTree} = await command('Page.getFrameTree');
    const resolveNode = await isolateTarget(command,frameTree.frame.id);
    const objectId = await resolveNode(backendNodeId);
    // The host may take time to confirm the run. A framework can relabel or
    // replace the same button while we wait.
    if (!objectId || !await isActive() || await findControl() !== backendNodeId || !current()) {
      throw Error('The originating run or preview changed.');
    }
    dispatched = true;
    const {result,exceptionDetails} = await callControl(command,objectId,[job.action,new URL(job.url).href,job.name,job.text ?? '',job.role]);
    if (exceptionDetails || typeof result.value !== 'string') throw Error('No receipt.');
    dispatched = false;
    if (result.value) throw Error(result.value);
  } catch (error) {
    if (dispatched) throw Error('The control may have been activated. Inspect the preview before taking another action.');
    throw error;
  } finally {
    clearTimeout(timer);
    if (!contents.isDestroyed() && client.isAttached()) client.detach();
  }
}

module.exports = {actionableTargets,fillRoles,interact,isInteraction,validTarget};
