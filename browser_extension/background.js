let socket = null;
let heartbeat = null;
const tabQueues = new Map();

const FIELDS = {
  snapshot: ['tabId'], tabs: [], open: ['url'], back: ['tabId', 'epoch'], click: ['tabId', 'epoch', 'ref'],
  fill: ['tabId', 'epoch', 'ref', 'text'], press: ['tabId', 'epoch', 'ref', 'key'], scroll: ['tabId', 'epoch', 'amount'],
  extract: ['tabId', 'epoch', 'ref'], check: ['tabId', 'epoch', 'ref', 'checked'],
  select: ['tabId', 'epoch', 'ref', 'value'], upload: ['tabId', 'epoch', 'ref', 'paths']
};

function valid(request) {
  if (!request || typeof request !== 'object' || Array.isArray(request) || typeof request.id !== 'string' || !/^[a-f0-9]{32}$/.test(request.id)) throw new Error('Invalid browser request');
  const fields = FIELDS[request.operation];
  const required = request.operation === 'snapshot' ? [] : fields;
  if (!fields || Object.keys(request).some(k => !['id', 'operation', ...fields].includes(k)) || required.some(k => !(k in request))) throw new Error('Invalid browser arguments');
  if ('tabId' in request && (!Number.isSafeInteger(request.tabId) || request.tabId < 0)) throw new Error('Invalid browser tab');
  if ('epoch' in request && (typeof request.epoch !== 'string' || !/^[a-f0-9-]{36}$/.test(request.epoch))) throw new Error('Invalid page snapshot');
  if ('ref' in request && (!Number.isInteger(request.ref) || request.ref < 0 || request.ref >= 150)) throw new Error('Invalid page reference');
  if (request.operation === 'open') { const u = new URL(request.url); if (!['http:', 'https:'].includes(u.protocol) || request.url.length > 2048) throw new Error('Only http and https pages are supported'); }
  if (request.operation === 'fill' && (typeof request.text !== 'string' || request.text.length > 2000 || /[\r\n\0]/.test(request.text))) throw new Error('Use at most 2000 characters on one line');
  if (request.operation === 'press' && !['Enter', 'Tab', 'Escape'].includes(request.key)) throw new Error('Unsupported browser key');
  if (request.operation === 'scroll' && (!Number.isFinite(request.amount) || Math.abs(request.amount) > 1000)) throw new Error('Scroll is limited to 1000 pixels');
  if (request.operation === 'check' && typeof request.checked !== 'boolean') throw new Error('Invalid checkbox state');
  if (request.operation === 'select' && (typeof request.value !== 'string' || request.value.length > 500)) throw new Error('Invalid option value');
  if (request.operation === 'upload' && (!Array.isArray(request.paths) || request.paths.length < 1 || request.paths.length > 10 || request.paths.some(p => typeof p !== 'string' || !/^[A-Za-z]:\\/.test(p) || p.length > 2048))) throw new Error('Invalid approved file list');
}

async function connect() {
  if (socket && socket.readyState <= 1) return;
  const {clickyToken} = await chrome.storage.local.get('clickyToken');
  if (!clickyToken) return;
  socket = new WebSocket('ws://127.0.0.1:43129/bridge');
  const current = socket;
  current.onopen = () => {
    current.send(JSON.stringify({token: clickyToken}));
    heartbeat = setInterval(() => { if (current.readyState === 1) current.send(JSON.stringify({ping: true})); }, 20000);
  };
  current.onclose = () => { clearInterval(heartbeat); if (socket === current) socket = null; };
  current.onerror = () => {};
  current.onmessage = async ({data}) => {
    let request;
    try {
      request = JSON.parse(data);
      valid(request);
      const result = await queued(request);
      if (current.readyState === 1) current.send(JSON.stringify({id: request.id, result}));
    } catch (error) {
      if (request?.id && current.readyState === 1) current.send(JSON.stringify({id: request.id, error: String(error.message || error).slice(0, 500)}));
    }
  };
}

async function queued(request) {
  const key = request.tabId ?? -1;
  const prior = tabQueues.get(key) || Promise.resolve();
  const task = prior.catch(() => {}).then(() => perform(request));
  tabQueues.set(key, task);
  try { return await task; } finally { if (tabQueues.get(key) === task) tabQueues.delete(key); }
}

function sensitive(tab) {
  return !/^https?:/.test(tab.url || '') || /password|bitwarden|1password|banking|sign\s*in|login|auth|security|payment/i.test(`${tab.title || ''} ${tab.url || ''}`);
}
function usableTab(tab) { return !!tab && !tab.incognito && !sensitive(tab); }
function waitForTab(tabId, timeoutMs=8000) {
  return new Promise((resolve, reject) => {
    let timer;
    const finish = (error, tab) => {
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(onUpdated);
      if (error) reject(error); else resolve(tab);
    };
    const onUpdated = (id, change, tab) => { if (id === tabId && change.status === 'complete') finish(null, tab); };
    chrome.tabs.onUpdated.addListener(onUpdated);
    timer = setTimeout(() => finish(new Error('The page is still loading. The tab was opened; request a fresh snapshot before taking any further action.')), timeoutMs);
    chrome.tabs.get(tabId).then(tab => { if (tab.status === 'complete') finish(null, tab); }, error => finish(error));
  });
}

async function snapshot(tab) {
  if (!tab || tab.incognito || sensitive(tab)) throw new Error('Select an ordinary nonsensitive web page first');
  return await runPage(tab.id,{operation:'snapshot',tabId:tab.id});
}
async function runPage(tabId, request) {
  const results = await chrome.scripting.executeScript({target:{tabId},world:'ISOLATED',func:pageOperation,args:[request]});
  const result = results[0]?.result;
  if (result === undefined) throw new Error('The page did not return an action result; read a fresh snapshot before continuing.');
  if (result && typeof result === 'object' && typeof result.__clickyError === 'string') throw new Error(result.__clickyError.slice(0,500));
  return result;
}

async function perform(request) {
  if (request.operation === 'tabs') return (await chrome.tabs.query({})).filter(usableTab).slice(0,100).map(t => ({id:t.id,title:(t.title || '').slice(0,200),url:(t.url || '').slice(0,2048)}));
  if (request.operation === 'open') {
    const url = new URL(request.url);
    if (url.username || url.password) throw new Error('URLs cannot contain embedded credentials');
    const tab = await chrome.tabs.create({url:url.href});
    return {done:true,snapshot: await snapshot(await waitForTab(tab.id))};
  }
  const tab = Number.isInteger(request.tabId) ? await chrome.tabs.get(request.tabId) : (await chrome.tabs.query({active:true,lastFocusedWindow:true}))[0];
  if (!usableTab(tab)) throw new Error('Select an ordinary nonsensitive web page first');
  if (request.operation === 'snapshot') return await snapshot(tab);
  if (request.operation === 'back') {
    await runPage(tab.id,{operation:'verify',epoch:request.epoch});
    await chrome.tabs.goBack(tab.id);
    await new Promise(resolve => setTimeout(resolve, 250));
    return {done:true,snapshot:await snapshot(await chrome.tabs.get(tab.id))};
  }
  if (request.operation === 'press') {
    await runPage(tab.id,{...request,operation:'focus'});
    await chrome.debugger.attach({tabId:tab.id}, '1.3');
    try {
      if (!usableTab(await chrome.tabs.get(tab.id))) throw new Error('The browser tab changed; read it again before using a key.');
      await runPage(tab.id,{...request,operation:'focus'});
      const keyCode = request.key === 'Enter' ? 13 : request.key === 'Tab' ? 9 : 27;
      const keyEvent = {key:request.key,code:request.key,windowsVirtualKeyCode:keyCode,nativeVirtualKeyCode:keyCode};
      if (request.key === 'Enter') { keyEvent.text='\r'; keyEvent.unmodifiedText='\r'; }
      await chrome.debugger.sendCommand({tabId:tab.id}, 'Input.dispatchKeyEvent', {type:'keyDown',...keyEvent});
      await chrome.debugger.sendCommand({tabId:tab.id}, 'Input.dispatchKeyEvent', {type:'keyUp',key:request.key,code:request.key,windowsVirtualKeyCode:keyCode,nativeVirtualKeyCode:keyCode});
    } finally { try { await chrome.debugger.detach({tabId:tab.id}); } catch (_) {} }
    return {done:true,snapshot:await snapshot(await chrome.tabs.get(tab.id))};
  }
  if (request.operation === 'upload') {
    const marker = crypto.randomUUID();
    await runPage(tab.id,{...request,operation:'markUpload',token:marker});
    let attached = false;
    try {
      await chrome.debugger.attach({tabId:tab.id}, '1.3');
      attached = true;
      if (!usableTab(await chrome.tabs.get(tab.id))) throw new Error('The browser tab changed; read it again before uploading.');
      await runPage(tab.id,{...request,operation:'markUpload',token:marker});
      const root = await chrome.debugger.sendCommand({tabId:tab.id}, 'DOM.getDocument', {depth:-1,pierce:true});
      const node = await chrome.debugger.sendCommand({tabId:tab.id}, 'DOM.querySelector', {nodeId:root.root.nodeId,selector:`input[data-clicky-upload="${marker}"]`});
      if (!node.nodeId) throw new Error('Choose a file upload control first');
      await chrome.debugger.sendCommand({tabId:tab.id}, 'DOM.setFileInputFiles', {nodeId:node.nodeId,files:request.paths});
    } finally {
      if (attached) try { await chrome.debugger.detach({tabId:tab.id}); } catch (_) {}
      try { await chrome.scripting.executeScript({target:{tabId:tab.id},world:'ISOLATED',args:[marker],func:token => document.querySelector(`input[data-clicky-upload="${token}"]`)?.removeAttribute('data-clicky-upload')}); } catch (_) {}
    }
    let freshSnapshot;
    try { freshSnapshot = await snapshot(await chrome.tabs.get(tab.id)); } catch (_) {}
    return {done:true,...(freshSnapshot ? {snapshot:freshSnapshot} : {})};
  }
  if (request.operation === 'scroll') {
    await runPage(tab.id,request);
  } else {
    const value = await runPage(tab.id,request);
    if (request.operation === 'extract') return {done:true,extracted:value,snapshot:await snapshot(await chrome.tabs.get(tab.id))};
  }
  return {done:true,snapshot:await snapshot(await chrome.tabs.get(tab.id))};
}

function pageOperation(request) {
  try {
  const visible = element => { const r=element.getBoundingClientRect(); const s=getComputedStyle(element); return r.width>0 && r.height>0 && r.bottom>0 && r.right>0 && r.top<innerHeight && r.left<innerWidth && s.visibility!=='hidden' && s.display!=='none'; };
  const hasCredentialForm = () => [...document.querySelectorAll('input,textarea,select')].some(element => {
    if (!visible(element)) return false;
    const tokens = (element.getAttribute('autocomplete') || '').toLowerCase().split(/\s+/);
    return element.type === 'password' || tokens.some(token => ['current-password','new-password','one-time-code','username'].includes(token));
  });
  const label = e => (e.getAttribute('aria-label') || e.innerText || e.getAttribute('placeholder') || e.getAttribute('name') || '').trim().slice(0,160);
  const role = e => (e.getAttribute('role') || e.tagName.toLowerCase()).slice(0,32);
  const fingerprint = e => JSON.stringify([role(e),label(e),e.getAttribute('name') || '',e.getAttribute('type') || '',e.getAttribute('href') || '']);
  if (hasCredentialForm()) throw new Error('This page contains visible sign-in or verification fields; browser actions are disabled.');
  if (request.operation === 'snapshot') {
    const elements = [...document.querySelectorAll('button,a[href],input,textarea,select,[role="button"]')].filter(e => visible(e) && e.type !== 'password').slice(0,150);
    globalThis.__clickyRefs = elements;
    globalThis.__clickyFingerprints = elements.map(fingerprint);
    // randomUUID is unavailable on ordinary HTTP pages. getRandomValues is
    // available there too, and still supplies a cryptographically random ID.
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('');
    globalThis.__clickyEpoch = `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
    globalThis.__clickyUrl = location.href;
    return {tabId:request.tabId ?? null,epoch:globalThis.__clickyEpoch,title:document.title.slice(0,200),url:location.href.slice(0,2048),identity:{tabId:request.tabId ?? null,url:location.href.slice(0,2048)},text:(document.body?.innerText || '').slice(0,12000),elements:elements.map((e,ref) => ({ref,role:role(e),label:label(e),type:(e.getAttribute('type') || '').slice(0,32),name:(e.getAttribute('name') || '').slice(0,100),href:(e.getAttribute('href') || '').slice(0,512),checked:['checkbox','radio'].includes(e.type) ? !!e.checked : undefined,disabled:!!e.disabled,fingerprint:fingerprint(e),options:e.tagName==='SELECT' ? [...e.options].slice(0,40).map(o=>({label:(o.label || o.textContent || '').trim().slice(0,120),value:o.value.slice(0,200),selected:o.selected})) : undefined}))};
  }
  if (request.operation === 'verify' && request.epoch === globalThis.__clickyEpoch && location.href === globalThis.__clickyUrl) return {done:true};
  if (request.epoch !== globalThis.__clickyEpoch || location.href !== globalThis.__clickyUrl) throw new Error('Read this page again before using an element');
  if (request.operation === 'scroll') { scrollBy(0,request.amount); return {done:true}; }
  if (request.operation === 'markUpload') {
    const element = globalThis.__clickyRefs?.[request.ref];
    if (request.epoch !== globalThis.__clickyEpoch || !element?.isConnected || !visible(element) || element.type === 'password' || element.disabled || element.tagName !== 'INPUT' || element.type !== 'file' || fingerprint(element) !== globalThis.__clickyFingerprints?.[request.ref]) throw new Error('That upload control changed; read the page again');
    element.setAttribute('data-clicky-upload',request.token); return true;
  }
  if (request.epoch !== globalThis.__clickyEpoch || !Number.isInteger(request.ref)) throw new Error('Read this page again before using an element');
  const element = globalThis.__clickyRefs?.[request.ref];
  if (!element?.isConnected || !visible(element) || element.type === 'password' || element.disabled || fingerprint(element) !== globalThis.__clickyFingerprints?.[request.ref]) throw new Error('That element changed or is protected');
  if (request.operation === 'focus') { if (['password','file','hidden'].includes(element.type)) throw new Error('That control cannot receive browser keys'); element.focus(); return {done:true}; }
  if (request.operation === 'click') { element.click(); return {done:true}; }
  if (request.operation === 'extract') return {text:(element.innerText || element.textContent || '').trim().slice(0,4000),checked:['checkbox','radio'].includes(element.type) ? !!element.checked : undefined};
  if (request.operation === 'fill') {
    if (!['INPUT','TEXTAREA'].includes(element.tagName) || ['password','file','hidden'].includes(element.type) || element.readOnly) throw new Error('Choose an editable nonpassword field');
    const prototype = element.tagName === 'INPUT' ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
    Object.getOwnPropertyDescriptor(prototype,'value').set.call(element,request.text);
    element.dispatchEvent(new Event('input',{bubbles:true})); element.dispatchEvent(new Event('change',{bubbles:true})); return {done:true};
  }
  if (request.operation === 'check') {
    if (!['checkbox','radio'].includes(element.type)) throw new Error('Choose a checkbox or radio control');
    const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'checked').set; setter.call(element,request.checked);
    element.dispatchEvent(new Event('input',{bubbles:true})); element.dispatchEvent(new Event('change',{bubbles:true})); return {done:true};
  }
  if (request.operation === 'select') {
    if (element.tagName !== 'SELECT' || ![...element.options].some(o => o.value === request.value)) throw new Error('Choose an available select option');
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(element,request.value);
    element.dispatchEvent(new Event('input',{bubbles:true})); element.dispatchEvent(new Event('change',{bubbles:true})); return {done:true};
  }
  throw new Error('Unsupported page operation');
  } catch (error) {
    return {__clickyError:String(error?.message || error).slice(0,500)};
  }
}

chrome.runtime.onMessage.addListener((message,sender,reply) => {
  const ownPopup = sender?.id === chrome.runtime.id && sender.url === chrome.runtime.getURL('popup.html');
  if (!ownPopup) { reply({error:'Internal extension message rejected'}); return false; }
  if (message.disconnect) {
    chrome.storage.local.remove('clickyToken'); socket?.close(); reply({connected:false}); return false;
  }
  if (message.connect) connect();
  reply({connected:socket?.readyState===1}); return false;
});
chrome.alarms.create('clicky-reconnect',{periodInMinutes:1});
chrome.alarms.onAlarm.addListener(() => connect());
connect();
