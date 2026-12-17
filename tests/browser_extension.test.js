const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const nodeCrypto = require('node:crypto');
let clicks=0, events=[], cdpEvents=[], formControls=[];
const rect={width:100,height:30,top:10,left:10,bottom:40,right:110};
const inputPrototype={}, selectPrototype={};
Object.defineProperty(inputPrototype,'value',{set(v){this._value=v;}});
Object.defineProperty(inputPrototype,'checked',{set(v){this._checked=v;}});
Object.defineProperty(selectPrototype,'value',{set(v){this._value=v;}});
let buttonLabel='Save';
const button={tagName:'BUTTON',type:'button',isConnected:true,disabled:false,innerText:'Save',readOnly:false,getAttribute:n=>n==='aria-label'?buttonLabel:'',getBoundingClientRect:()=>rect,click:()=>{clicks++;}};
const input={tagName:'INPUT',type:'text',name:'search',isConnected:true,disabled:false,readOnly:false,value:'',getAttribute:n=>({name:'search',type:'text',autocomplete:''}[n]||''),getBoundingClientRect:()=>rect,dispatchEvent:e=>events.push(e.type),focus(){this.focused=true;}};
const checkbox={tagName:'INPUT',type:'checkbox',isConnected:true,disabled:false,checked:false,getAttribute:n=>n==='type'?'checkbox':'',getBoundingClientRect:()=>rect,dispatchEvent:e=>events.push(e.type)};
const option={label:'Two',textContent:'Two',value:'2',selected:false};
const select={tagName:'SELECT',type:'select-one',isConnected:true,disabled:false,readOnly:false,options:[option],value:'',getAttribute:()=>'',getBoundingClientRect:()=>rect,dispatchEvent:e=>events.push(e.type)};
const fileInput={tagName:'INPUT',type:'file',name:'upload',isConnected:true,disabled:false,getAttribute:n=>({type:'file',name:'upload'}[n]||''),getBoundingClientRect:()=>rect,setAttribute(n,v){this[n]=v;},removeAttribute(n){delete this[n];}};
let internalMessageListener;
const context={console,URL,crypto:{getRandomValues:values=>nodeCrypto.webcrypto.getRandomValues(values),randomUUID:()=>nodeCrypto.randomUUID()},innerWidth:800,innerHeight:600,
  document:{title:'Owned test page',body:{innerText:'Test content'},querySelectorAll:selector=>selector==='input,textarea,select'?[input,checkbox,select,fileInput,...formControls]:[button,input,checkbox,select,fileInput,...formControls],querySelector:()=>fileInput},
  location:{href:'https://owned.example/'},getComputedStyle:()=>({visibility:'visible',display:'block'}),
  HTMLInputElement:{prototype:inputPrototype},
  HTMLTextAreaElement:{prototype:inputPrototype},HTMLSelectElement:{prototype:selectPrototype},
  Event:class{constructor(type){this.type=type;}},
  chrome:{runtime:{id:'abcdefghijklmnopabcdefghijklmnop',getURL:p=>`chrome-extension://abcdefghijklmnopabcdefghijklmnop/${p}`,onMessage:{addListener:fn=>{internalMessageListener=fn;}}},storage:{local:{get:async()=>({})}},
    tabs:{get:async id=>({id,url:'https://owned.example/',title:'Owned test page',incognito:false})},
    scripting:{executeScript:async options=>[{result:context.pageOperation(options.args[0])}]},
    debugger:{attach:async()=>cdpEvents.push({action:'attach'}),detach:async()=>cdpEvents.push({action:'detach'}),sendCommand:async(_target,method,params)=>{
      cdpEvents.push({method,params});
      if(method==='DOM.getDocument')return {root:{nodeId:1}};
      if(method==='DOM.querySelector')return {nodeId:2};
      if(method==='DOM.setFileInputFiles')formControls.push({tagName:'INPUT',type:'password',value:'secret-after-upload',isConnected:true,disabled:false,getAttribute:n=>n==='type'?'password':'',getBoundingClientRect:()=>rect});
      return {};
    }},
    alarms:{create:()=>{},onAlarm:{addListener:()=>{}}}},
  setInterval:()=>0,clearInterval:()=>{},scrollBy:()=>{},WebSocket:class{}};
vm.createContext(context);
vm.runInContext(fs.readFileSync('browser_extension/background.js','utf8'),context);
const injected=context.pageOperation, validate=context.valid;
const page=request=>{const reply=injected(request);if(reply.__clickyError)throw new Error(reply.__clickyError);return reply;};
assert.equal(context.usableTab({id:0,url:'https://owned.example',title:'Owned'}),true);
assert.equal(context.usableTab({id:1,url:'https://owned.example',title:'Owned',incognito:true}),false);
let snapshot=page({operation:'snapshot',tabId:0});
assert.match(snapshot.epoch,/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
const firstEpoch=snapshot.epoch;
snapshot=page({operation:'snapshot',tabId:0});
assert.notEqual(snapshot.epoch,firstEpoch);
assert.equal(snapshot.tabId,0);
assert.equal(snapshot.elements[0].label,'Save');
assert.throws(()=>page({operation:'click',ref:0,epoch:'stale'}));
assert.match(injected({operation:'click',ref:0,epoch:'stale'}).__clickyError,/Read this page again/);
assert.equal(clicks,0);
assert.throws(()=>validate({id:'a'.repeat(32),operation:'click',tabId:0,epoch:snapshot.epoch,ref:0,extra:'inject'}));
assert.equal(page({operation:'click',ref:0,epoch:snapshot.epoch}).done,true);
assert.equal(clicks,1);
button.isConnected=false;
assert.throws(()=>page({operation:'click',ref:0,epoch:snapshot.epoch}));
button.isConnected=true; buttonLabel='Renamed';
assert.throws(()=>page({operation:'click',ref:0,epoch:snapshot.epoch}));
buttonLabel='Save';
assert.equal(page({operation:'fill',ref:1,epoch:snapshot.epoch,text:'query'}).done,true);
assert.equal(input._value,'query');
input.readOnly=true;
assert.throws(()=>page({operation:'fill',ref:1,epoch:snapshot.epoch,text:'unsafe'}));
assert.equal(page({operation:'check',ref:2,epoch:snapshot.epoch,checked:true}).done,true);
assert.equal(checkbox._checked,true);
assert.equal(page({operation:'select',ref:3,epoch:snapshot.epoch,value:'2'}).done,true);
assert.equal(select._value,'2');
assert.throws(()=>page({operation:'select',ref:3,epoch:snapshot.epoch,value:'missing'}));
button.type='password';
assert.throws(()=>page({operation:'click',ref:0,epoch:snapshot.epoch}));
assert.equal(clicks,1);
let rejectedMessage;
internalMessageListener({connect:true},{id:'other-extension'},value=>{rejectedMessage=value;});
assert.equal(rejectedMessage.error,'Internal extension message rejected');
(async()=>{
  let current=page({operation:'snapshot',tabId:0});
  let keyRef=current.elements.find(e=>e.name==='search').ref;
  let result=await context.perform({operation:'press',tabId:0,epoch:current.epoch,ref:keyRef,key:'Enter'});
  const keyDown=cdpEvents.find(e=>e.method==='Input.dispatchKeyEvent'&&e.params.type==='keyDown');
  assert.equal(keyDown.params.text,'\r');
  assert.equal(keyDown.params.unmodifiedText,'\r');
  assert.equal(keyDown.params.windowsVirtualKeyCode,13);
  assert.equal('keyCode' in keyDown.params,false);
  current=result.snapshot;
  keyRef=current.elements.find(e=>e.name==='search').ref;
  result=await context.perform({operation:'press',tabId:0,epoch:current.epoch,ref:keyRef,key:'Tab'});
  current=result.snapshot; keyRef=current.elements.find(e=>e.name==='search').ref;
  await context.perform({operation:'press',tabId:0,epoch:current.epoch,ref:keyRef,key:'Escape'});
  assert.equal(cdpEvents.filter(e=>e.method==='Input.dispatchKeyEvent').length,6);
  assert.equal(events.length>0,true);
  button.type='button';
  buttonLabel='Sign in';
  assert.equal(page({operation:'snapshot',tabId:0}).elements.some(e=>e.label==='Sign in'),true);
  buttonLabel='Save';
  for (const marker of ['password','current-password','new-password','one-time-code','username']) {
    const field={tagName:'INPUT',type:marker==='password'?'password':'text',name:'credential',value:'super-secret-value',isConnected:true,disabled:false,
      getAttribute:n=>({type:marker==='password'?'password':'text',autocomplete:marker,name:'credential'}[n]||''),getBoundingClientRect:()=>rect};
    formControls.push(field);
    const blocked=injected({operation:'snapshot',tabId:0});
    assert.match(blocked.__clickyError,/visible sign-in or verification fields/);
    assert.doesNotMatch(JSON.stringify(blocked),/super-secret-value/);
    await assert.rejects(context.perform({operation:'click',tabId:0,epoch:current.epoch,ref:keyRef}),/visible sign-in or verification fields/);
    formControls.pop();
  }
  current=page({operation:'snapshot',tabId:0});
  const uploadRef=current.elements.find(element=>element.type==='file').ref;
  const uploadResult=await context.perform({operation:'upload',tabId:0,epoch:current.epoch,ref:uploadRef,paths:['C:\\private\\approved.txt']});
  assert.equal(uploadResult.done,true);
  assert.equal('snapshot' in uploadResult,false); // upload succeeded even though a fresh sensitive-page snapshot was refused
  assert.doesNotMatch(JSON.stringify(uploadResult),/private|secret-after-upload/);
  console.log('Browser extension: validation, stale refs, credential-page refusal, form actions, popup gate, and CDP keys passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
