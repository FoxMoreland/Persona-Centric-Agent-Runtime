const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../persona_runtime/workbench_web/persona_import.js"), "utf8");
const first = source.indexOf("  let filingTimer=");
const last = source.indexOf("  bufferSettings.onclick", first);
assert(first >= 0 && last > first);

const nodes = new Map(), reads = [], timers = [];
let notices = 0;
const mainDialog = {open: false};
const context = {
  active: true, stopped: false, linkState: "online",
  dialog: mainDialog,
  run: fn => fn,
  keyLocked: () => false,
  byId(id) {
    if (!nodes.has(id)) nodes.set(id, {
      open: false, show() {this.open = true; notices++;}, close() {this.open = false;}
    });
    return nodes.get(id);
  },
  panel() {mainDialog.open = true; return {isConnected: true, children: []};},
  el(tag, text, parent) {
    const node = {tag, textContent:text, setAttribute() {}, removeAttribute(key) {delete this[key];}};
    parent.children.push(node); return node;
  },
  button(parent, text, fn) {const node = this.el("button", text, parent); node.onclick = fn; return node;},
  api: () => ({live_run_filing: async () => {
    assert.equal(context.view().runNow.textContent,"正在提交");
    return {...base, can_run_now:false, manual_requested:true, in_progress:0,
            progress:{...run,processed:0,phase:"temporary_cleanup",cleanup:{removed:0}}};
  },live_filing_status: async () => {
    assert(reads.length); return reads.shift();
  }}),
  setTimeout(fn, delay) {
    const timer = {fn, delay, active:true}; timers.push(timer); return timer;
  },
  clearTimeout(timer) {if(timer)timer.active=false;}
};
context.button = context.button.bind(context);
vm.runInNewContext(source.slice(first,last)+"\nthis.view=()=>filingView;", context);
const {openFilingSettings, pollFiling, view, byId} = context;
const base = {enabled:true, can_run_now:false, pending:3, in_progress:1, retryable:0, failed:0, filed:2};
const run = {id:"new-run",state:"running",processed:1,total:5,filed:1,unfiled:0};
async function check(){
  reads.push({...base, progress:{id:"historical",state:"complete",processed:1,total:1,filed:1,unfiled:0}});
  await pollFiling();
  assert.equal(notices,0,"previous completion is not replayed on startup");
  await openFilingSettings({...base,progress:null,can_run_now:true});
  await view().runNow.onclick();
  assert.equal(view().runNow.textContent,"正在整理");
  assert.equal(view().bar.value,undefined);
  assert.match(view().summary.textContent,/正在清除到期临时资料/);
  await openFilingSettings({...base,manual_requested:true,waiting_for_search:true,in_progress:0,progress:{...run,processed:0}});
  assert.match(view().details.textContent,/前台正在联网查找/);
  assert.equal(view().bar.value,0);
  await openFilingSettings({...base,manual_requested:true,progress:run});
  assert.equal(view().runNow.textContent,"正在整理");
  assert.equal(timers.at(-1).delay,500);
  assert.equal(view().bar.value,1);
  assert.equal(view().bar.max,5);
  reads.push({...base,pending:2,progress:{...run,processed:2}});
  await timers.at(-1).fn();
  assert.equal(view().bar.value,2);
  assert.equal(timers.at(-1).delay,500);
  mainDialog.open=false;
  reads.push({...base,pending:1,progress:{...run,processed:3}});
  await timers.at(-1).fn();
  assert.equal(timers.at(-1).delay,2000);
  const done = {...base, pending:0,in_progress:0,retryable:1,progress:{...run,state:"complete",processed:5,filed:4,unfiled:1,cleanup:{removed:9,done:true}}};
  reads.push(done);
  await timers.at(-1).fn();
  assert.equal(notices,1);
  assert.equal(byId("filing-complete-summary").textContent,"临时库清除 9 条到期记录。长期库完成 4 项整理，1 项保留原文或待核对。");
  byId("filing-complete-close").onclick();
  reads.push(done);
  await timers.at(-1).fn();
  assert.equal(notices,1,"completion only appears once per run");
  reads.push({...done,progress:{...done.progress,id:"automatic",notify:false}});
  await timers.at(-1).fn();
  assert.equal(notices,1,"automatic answer extraction does not interrupt chat");
}
check().catch(err=>{console.error(err);process.exitCode=1;});
