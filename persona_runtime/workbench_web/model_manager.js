// Model editor shared by setup and the running workbench. No provider fetches in the browser.
(() => {
  "use strict";
  const by = id => document.getElementById(id);
  const setup = !!by("form"), dlg = by("mc"), body = by("mcBody"), review = by("mcConfirm");
  const tasks = {reply:"日常对话", analysis:"人设分析", action:"游戏动作", contact:"主动联系"};
  const tasksList = Object.keys(tasks);
  const scopes = {persona:"人设", dialogue:"当前与近期对话、引用及相关原话", memories:"已整理的回忆", scene:"游戏现场",
    selected_history:"选定的历史原话", notes:"已完成的分析笔记", instruction:"本轮指令",
    recent_two:"最多两条玩家发言", commission:"委托进度", recent_eighteen:"最多 18 条近期消息"};
  const profiles = {simple:"简易方案", advanced:"高级方案"};
  const optional = {reply:["memories","scene"],analysis:[],action:["recent_two"],contact:["recent_eighteen"]};
  const protocols = {deepseek:"DeepSeek 官方",compatible:"OpenAI 兼容",jev:"Jev SystemOne"};
  const capabilities = {untested:"未验证",passed:"已验证",error:"检测异常",unsupported:"不支持"};
  const fields = {temperature:"温度",top_p:"Top P",max_tokens:"输出上限（Token）",timeout:"总超时（秒）",
    thinking:"思考模式",reasoning_effort:"思考强度"};
  const why = {thinking_on:"思考时忽略",thinking_off:"未开启思考",forced_tool:"动作使用指定工具",
    unsupported:"该接口不支持",systemone:"Jev 不接受此项",scene_deadline:"受现场 12 秒限制",
    fixed_sampling:"当前模式使用固定值",minimum_095:"当前模式最低 0.95",above_limit:"超过接口上限"};
  const errors = {
    invalid_provider_url:"请核对服务地址。远程服务需要 HTTPS，回环地址可用 HTTP。",
    invalid_model_options:"请核对已填写的字段、任务选项与模型名称。",invalid_model_name:"请填写有效的模型 ID。",
    invalid_price:"请填写有效单价和三位币种代码。月度提醒须大于零。",
    new_key_required:"请为该地址填写新的 API Key。",invalid_model_key:"请检查 API Key，不能包含空格。",
    settings_changed:"另一个窗口已保存变更。请先记下草稿，再重新读取当前配置。",
    preview_expired:"预览已过期，请返回并重新预览。",model_in_use:"请先在两套方案中解除该模型的主用或备用分配。",
    model_unavailable:"请先选择一个已登记的模型。",model_task_incompatible:"所选模型不支持该项任务，请重新选择。",
    duplicate_backup:"主用和备用不能选择同一个目标。",connection_disabled:"所选服务已停用，请恢复连接或换用其他模型。",
    model_not_sent:"模型连接失败，请检查网络或服务地址。",missing_model_key:"请先填写正文 API Key。",
    task_permission_required:"请核对资料范围并授权对应任务。",card_busy:"人设分析正在运行，请先暂停或等它结束。",
    model_consent_required:"请逐项核对新增授权。",invalid_usage_filter:"请核对起止日期。",
    limit_confirmation_required:"请确认是否继续使用无法执行指定上限的模型。"
  };
  let state, tab = "tasks", editing, currentConnection, currentModel, dirty = false, busy = false;
  let requestedTab = null;
  let filters = {}, offset = 0, ticket = null;
  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  const group = (cls, ...kids) => {
    const el = node("div", null, cls);
    el.append(...kids.filter(Boolean)); return el;
  };
  const stack = (...xs) => group("mcStack", ...xs);
  const box = (...xs) => group("mcBox mcStack", ...xs);
  const row = (...xs) => group("mcBar", ...xs);
  const between = (...xs) => group("mcBar mcBetween", ...xs);
  const grid = (...xs) => group("mcGrid", ...xs);
  const small = text => node("small", text);
  const warn = text => node("div", text, "mcCallout");
  const title = text => node("h3", text);
  const badge = text => node("span", text, "mcChip");
  function panel(label,...kids) {
    const el = node("details"); el.append(node("summary", label), stack(...kids)); return el;
  }
  function button(text, action, cls) {
    const b = node("button", text, cls); b.type = "button";
    b.onclick = ev => run(() => action(ev)); return b;
  }
  function input(value="", type="text", hint="") {
    const el = node("input"); el.type = type; el.autocomplete = type === "password" ? "new-password" : "off";
    el.value = value ?? ""; el.placeholder = hint; return el;
  }
  function select(items, value) {
    const el = node("select");
    for (const [key, name] of (Array.isArray(items) ? items : Object.entries(items))) el.add(new Option(name, key));
    if (value !== undefined && [...el.options].some(o=>o.value===value)) el.value = value;
    return el;
  }
  function field(label, control) {
    const el = node("label", label); el.append(control); return el;
  }
  function tick(caption) {
    const el = node("label", null, "mcCheck"), check = input("", "checkbox");
    el.append(check,node("span",caption)); return [el,check];
  }
  const taskName = k => (tasks[k.split("_")[0]] || k) + (k.endsWith("_backup") ? " · 备用" : "");
  const summary = v => v ? v.label + " / " + v.name : "未分配";
  const modelName = m => state.connections[m.connection].label + " / " + m.name;
  function message(text, error=false) {
    by("mcMessage").textContent = text; by("mcMessage").dataset.error = String(error);
  }
  function failure(e) {
    if (e.message.startsWith("invalid_model_parameter_")) return "请核对" + fields[e.message.slice(24)] + "的取值。";
    return errors[e.message] || "未完成，请核对设置和本机服务状态。";
  }
  async function run(fn) {
    if (busy) return;
    busy = true; dlg.setAttribute("aria-busy","true");
    try { await fn(); }
    catch (e) {
      if (review.open) by("mcProblem").textContent = failure(e);
      else if (dlg.open) message(failure(e),true);
      else if (by("result")) by("result").textContent = failure(e);
    } finally {
      busy = false; dlg.removeAttribute("aria-busy");
      const next = requestedTab; requestedTab = null;
      if(next && dlg.open && !review.open && next!==tab)await run(()=>jump(next));
    }
  }
  async function intake(method,args={}) {
    const r = await fetch("/intake/"+method,{method:"POST",credentials:"omit",redirect:"error",cache:"no-store",
      headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(args)});
    const json = await r.json(); if (!r.ok) throw Error(json.error || "invalid_request"); return json;
  }
  const rpc = (method,args={}) => setup ? intake(method,args) : api(method,args);
  function allowDiscard(){ return !dirty || confirm("放弃未保存的修改？"); }
  function mark(...els){ for (const el of els) el.addEventListener("input",()=>{
    dirty=true;
    message("有未保存的修改。请预览后确认。");
  }); }
  function jump(next, opts={}) {
    if (!allowDiscard()) return;
    if ("cid" in opts) currentConnection = opts.cid;
    if ("mid" in opts) currentModel = opts.mid;
    if (opts.profile) editing = opts.profile;
    tab = next; return draw();
  }
  function syncSetup() {
    if (!setup) return;
    const chosen = state.effective[state.active], v = chosen.reply[0];
    window.pcarFirst = {revision:state.revision, analysis:chosen.analysis[0], reply:v};
    for(const key of ["key","model_name","base_url","jev_enabled","jev_key","jev_url","jev_model"]){
      const el = by(key); el.disabled = true; if(el.type === "password") el.value = "";
    }
    by("firstMain").hidden = true;
    by("mcFirstState").replaceChildren(node("b",profiles[state.active]),...tasksList.map(k=>small(tasks[k]+"  "+summary(chosen[k][0])+(chosen[k][0].authorized?"":" · 暂未授权"))));
    by("firstConsent").textContent="我同意按上述方案和确认过的用途与范围发送资料，游戏动作需要另行允许。";
    by("mcFirstState").hidden = false;
    by("consent").checked = false;
    by("mcFirstOpen").textContent = "编辑模型方案";
  }
  async function load() {
    state = setup && !window.pcarFirst ? await intake("model_begin",providerValues()) : await rpc("model_settings");
    editing = state.active; syncSetup(); await draw();
  }
  function setTab(name) {
    const strip = by("mcTabs");
    strip.replaceChildren();
    for (const [key, caption] of Object.entries({connections:"服务连接",models:"模型列表",tasks:"任务分配",jobs:"任务进度",usage:"用量与费用"})){
      const el = button(caption,()=>jump(key)); el.dataset.view = key;
      el.onclick=()=>{if(busy)requestedTab=key;else run(()=>jump(key));};
      if (key === name) el.setAttribute("aria-current","page");
      strip.append(el);
    }
    const current = strip.querySelector("[aria-current]");
    if(current) strip.scrollLeft = Math.max(0,current.offsetLeft - strip.clientWidth/2);
  }
  async function draw() {
    dirty = false; body.replaceChildren();by("mcActions").replaceChildren();body.scrollTop = 0;
    message(setup?"创建人物时才正式保存模型方案。":"编辑方案不会更改已经受理的任务。");
    by("mcActive").textContent = (setup?"首次设置 · ":"正在使用 · ") + profiles[state.active];
    setTab(tab);
    await ({connections:connectionsPage, models:modelsPage, tasks:tasksPage, jobs:jobsPage, usage:usagePage})[tab]();
  }
  function openReview(caption, items, active, submit, checks=[]) {
    by("mcPrompt").textContent = caption; by("mcProblem").textContent = "";
    by("mcReview").replaceChildren(...items); by("mcReview").scrollTop=0;
    by("mcApply").textContent=active;
    const validate=()=>{
      const count=checks.filter(x=>!x.checked&&!x.disabled).length;
      by("mcApply").disabled=count>0;
      if(count || by("mcProblem").dataset.hint==="1"){
        by("mcProblem").textContent=count?"还有 "+count+" 项待确认":"";
        by("mcProblem").dataset.hint=count?"1":"0";
      }
    };
    checks.forEach(c=>c.addEventListener("change",validate)); validate();
    by("mcApply").onclick=()=>run(async()=>{
      by("mcApply").disabled=by("mcBack").disabled=true;
      try{await submit();}finally{by("mcBack").disabled=false;validate();}
    });
    review.showModal();
  }
  function editNotice(plan) {
    const lines=[];
    for(const [key,reason] of Object.entries(plan.skipped||{})) lines.push(fields[key]+" · "+(why[reason]||reason));
    return lines.join("，");
  }
  async function preview(change,caption,after) {
    const diff = await rpc("model_preview",{revision:state.revision,change});
    ticket = diff.ticket;
    const content=[title(caption)], checks=[], details=[];
    if (change.kind === "connection") {
      content.push(small(change.label+" · "+change.base_url));
      content.push(small(change.protocol==="jev"?"Jev 使用手填型号。":"保存后会用本连接的 Key 请求一次模型目录，不发送人物资料。"));
    }
    if (change.kind === "profile") {
      content.push(small(change.activate?"将启用"+profiles[change.profile]+"，新任务立即使用下列分配。":
        (change.profile===state.active?"正在修改生效方案，新任务将按修改后的分配运行。":"只保存当前编辑的方案，不改变新任务使用的方案。")));
      const next = diff.state.effective[change.profile];
      const plans = box(...tasksList.map(t=>{
        const changed=diff.changes.find(x=>x.role===t);
        const before=changed&&summary(changed.before)!==summary(next[t][0])?summary(changed.before)+" → ":"";
        return stack(between(node("b",tasks[t]),node("span",before+summary(next[t][0]))),
          small(describe(next[t][0])+(next[t][1]?" · 备用 "+summary(next[t][1]):"")),
          editNotice(next[t][0])?small(editNotice(next[t][0])):null);
      }));
      details.push(plans);
    }
    for (const item of diff.changes){
      if(change.kind==="profile"&&!item.role.endsWith("_backup"))continue;
      details.push(stack(node("b",taskName(item.role)),small(summary(item.before)+" → "+summary(item.after))));
      if(item.after && editNotice(item.after)) details.push(small(editNotice(item.after)));
    }
    if(diff.shared.length){
      for(const share of diff.shared){
        const names=Object.entries(share.used).filter(([,v])=>v.length).map(([k,v])=>profiles[k]+" · "+v.map(taskName).join("、"));
        content.push(warn("共用连接 "+share.label+"　"+(names.join(" / ")||"没有已分配的任务")));
      }
    }
    if(diff.stop_action&&diff.has_control) content.push(warn("将暂停受影响的游戏动作，保留配对和委托进度。请在 Minecraft 配对中重新确认控制权。"));
    const counts=Object.entries(diff.in_progress).filter(([,v])=>v).map(([k,v])=>tasks[k]+" "+v);
    if(counts.length)content.push(small("处理中 · "+counts.join("，")+"。已受理任务沿用原配置，撤权或停用的连接除外。"));
    let finish;
    if(diff.shared.some(x=>x.running)){
      finish=select([["now","立即停用旧 Key"],["finish","允许已受理的任务使用旧 Key 收尾"]]);
      content.push(field("旧 Key 仍关联 "+diff.shared.reduce((n,x)=>n+x.running,0)+" 项任务",finish),small("跨地址更换、停用或撤权时，旧服务不再接收新请求。已发出的部分仍可能计费。"));
    }
    const deferred=new Set();
    for(const [i,v] of diff.permissions.entries()){
      const [line,check]=tick("允许 "+summary(v)+" 用于"+tasks[v.task]+(v.backup?"备用":""));
      const choice=box(line,small(v.base_url),small(v.scopes.map(k=>scopes[k]).join("、")));
      if(change.kind!=="grant"&&(v.task!=="reply"||v.backup)){
        const hold=node("button","暂不授权","mcPlain"); hold.type="button";
        hold.onclick=()=>{
          if(deferred.has(i))deferred.delete(i);else deferred.add(i);
          check.checked=false;check.disabled=deferred.has(i);
          hold.textContent=check.disabled?"已暂停该用途 · 重新选择":"暂不授权";
          check.dispatchEvent(new Event("change"));
        };
        choice.append(row(hold));
      }
      content.push(choice);
      checks.push(check);
    }
    if(diff.warnings.length){
      const [line,check]=tick("确认以下用途的输出上限不能生效，仍然继续 · "+diff.warnings.map(w=>taskName(w.role)).join("、"));
      content.push(warn("实际输出与费用可能超出预期。"),line); checks.push(check);
    }
    if(["revoke","revoke_service"].includes(change.kind)) content.push(warn("停止向该接收方发送本用途的新请求，包括使用旧 Key 收尾的任务。两套方案共用的相同授权会一起撤回，仍可用的本机进度按原期限保留。"));
    if(change.kind==="remove_connection")content.push(warn("该服务的模型与凭据也会移除，操作无法撤销。"));
    content.push(...details);
    openReview("核对变更",content,change.activate?"确认启用":"确认保存",async()=>{
      by("mcProblem").dataset.hint="0";
      by("mcProblem").textContent=change.kind==="connection"?"保存后正在读取服务目录…":"正在保存…";
      state=await rpc("model_apply",{ticket,consent:true,limits:true,finish:finish?.value==="finish",defer:[...deferred]});
      ticket=null;review.close();syncSetup();
      if(after)after(diff);
      await draw();
      message(setup?"方案已更新，创建人物时正式保存。":diff.stop_action&&diff.has_control?"已保存。请核对 Minecraft 游戏控制权。":"已保存 · "+profiles[state.active]+"正在生效。");
      if(!setup) update(await api("health"));
    },checks);
  }

  function pick(label,sub,selected,fn){
    const el=button(label,fn);el.append(small(sub));el.setAttribute("aria-pressed",String(selected));return el;
  }
  function validFields(inputs) {
    for(const input of inputs) if(!input.reportValidity()) return false;
    return true;
  }
  function connectionsPage() {
    const map=state.connections;
    if(currentConnection!==null && !map[currentConnection])currentConnection=Object.keys(map)[0]||null;
    const cid=currentConnection,c=map[cid];
    const menu=group("mcMenu",...Object.entries(map).map(([key,x])=>pick(x.label,
      protocols[x.protocol]+(!x.enabled?" · 已停用":""),cid===key,()=>jump(tab,{cid:key}))),
      button("＋ 新建连接",()=>jump(tab,{cid:null}),"mcPlain"));
    const label=input(c?.label), protocol=select(protocols,c?.protocol);
    protocol.disabled=!!c;label.required=true;label.maxLength=80;
    const base=input(c?.base_url||"https://api.deepseek.com","url");
    const key=input("","password",c?.has_key?"留空沿用当前 Key":"API Key");
    key.required=!c?.has_key; key.maxLength=2048; base.required=true;
    protocol.onchange=()=>{
      base.value=({deepseek:"https://api.deepseek.com",jev:"https://api.typesafe.ai/v1",compatible:""})[protocol.value];
      base.readOnly=protocol.value==="deepseek"; key.value="";
    };
    base.readOnly=protocol.value==="deepseek";
    const budget=input(c?.budget?.monthly,"number","留空关闭");budget.step="any";budget.min="0.0000000001";
    const currency=input(c?.budget?.currency||"CNY");currency.pattern="[A-Za-z]{3}";
    const form=box(between(title(c?"连接设置":"新建服务连接"),c?badge(c.has_key?(c.enabled?"已启用":"已停用"):"需重新填入 Key"):null),
      grid(field("连接名称",label),field("服务协议",protocol)),field("服务地址",base),
      field("API Key",key),small("Key 使用当前 Windows 账户加密，更换地址需重新填写。简易方案的官方 DeepSeek 先直连再试代理。其他远程模型优先系统代理，代理缺失或连接失败时可直连。"),
      panel("每月预算提醒"+(c?.budget?.monthly?" · "+c.budget.monthly+" "+c.budget.currency:" · 未开启"),
        grid(field("月度提醒值",budget),field("币种代码",currency)),small("达到提醒值时通知，不中断任务。不同币种分开统计。")),
      row(button("预览并保存连接",()=>{
        if(!validFields([label,base,key,budget,currency]))return;
        return preview({kind:"connection",id:cid,label:label.value.trim(),protocol:protocol.value,base_url:base.value,
          key:key.value,budget:budget.value?{monthly:budget.value,currency:currency.value.toUpperCase()}:{}},
          "保存服务连接",diff=>{currentConnection=diff.target;});
      },"mcPrimary")));
    mark(form);
    const detail=stack(form);
    if(c){
      const choices=Object.values(state.models).filter(m=>m.connection===cid);
      const assigned=[];
      for (const [p,result] of Object.entries(state.effective)){
        const used=Object.entries(result).filter(([,v])=>v.some(x=>x?.connection===cid)).map(([k])=>tasks[k]);
        if (used.length) assigned.push(profiles[p]+" · "+used.join("、"));
      }
      const info=box(between(title("已登记 "+choices.length+" 个模型"),button("管理模型 →",()=>jump("models",{mid:null}))),
        ...assigned.map(small),directoryPanel(cid));
      const actions=row(button(c.enabled?"停用连接":"启用连接",()=>preview({kind:"enabled",id:cid,enabled:!c.enabled},
        (c.enabled?"停用":"启用")+c.label)),button("删除连接",()=>preview({kind:"remove_connection",id:cid},
          "删除 "+c.label,()=>{currentConnection=undefined;}),"mcDanger"));
      detail.append(info);
      const grants=new Map();
      for(const permission of state.permissions.filter(p=>p.connection===cid)){
        const label=permission.task+"-"+permission.model;
        if(!grants.has(label))grants.set(label,permission);
      }
      if(grants.size){
        const entries=[];
        for(const item of grants.values()){
          const name=tasks[item.task]+" · "+(c.protocol==="deepseek"?"该官方账号":state.models[item.model].name);
          entries.push(between(stack(node("b",name),small(item.scopes.map(k=>scopes[k]).join("、"))),
            button("撤回",()=>{if(allowDiscard())return preview({kind:"revoke_service",task:item.task,model:item.model},
              "撤回 "+c.label+" / "+name);},"mcDanger")));
        }
        detail.append(panel("已授权的用途 · "+grants.size,...entries));
      }
      detail.append(actions);
    }
    body.append(group("mcLayout",menu,detail));
  }
  function directoryPanel(cid) {
    const dir=state.directories[cid], c=state.connections[cid];
    if(c.protocol==="jev")return small("Jev SystemOne · 请在模型列表手动添加型号。");
    const el=stack(), status=node("small");
    status.textContent=dir?.status==="ok"?"目录中有 "+dir.models.length+" 个型号。":
      dir?.status==="catalog_connection_failed"?"目录连接失败。可手动添加型号或检查服务地址后刷新。":
      dir?"目录暂不可用，已有分配保持不变。可以手动添加或稍后重试。":"可读取服务目录，也可以手动添加型号。";
    const add=button("加入所选模型",()=>{
      const chosen=Array.from(list.querySelectorAll("input:checked")).map(z=>z.value);
      if (!chosen.length)return message("请至少勾选一个型号。",true);
      return preview({kind:"add_models",connection:cid,names:chosen},"加入 "+chosen.length+" 个型号");
    },"mcPrimary");
    const filter=input("","search","搜索服务目录");filter.setAttribute("aria-label","搜索服务目录");
    const refresh=button("刷新目录",async()=>{
      if(!allowDiscard())return;
      message("正在获取目录…");state.directories[cid]=await rpc("model_catalog",{connection:cid});await draw();
    });
    refresh.disabled=!c.enabled;
    el.append(between(status,refresh));
    const list=group("mcList");
    if(dir?.models?.length){
      const saved=new Set(Object.values(state.models).filter(m=>m.connection===cid).map(m=>m.name));
      for (const name of dir.models){
        const [line,b]=tick(name+(saved.has(name)?" · 已添加":""));b.value=name;b.disabled=saved.has(name);
        list.append(line);
      }
      filter.oninput=()=>{for(const l of list.children)l.hidden=!l.textContent.toLowerCase().includes(filter.value.toLowerCase());};
      el.append(filter,list,row(add));
      if([...saved].some(id=>!dir.models.includes(id)))el.append(small("部分已登记型号本次未列出，仍保留在模型列表中。"));
    }
    return el;
  }
  function paramEditor(params={},hint="留空继承", jev=false) {
    const controls={};
    const defaults=[["",hint]], fieldsGrid=grid();
    for (const [key,caption] of Object.entries(fields)) {
      let el;
      if(key==="thinking")el=select([...defaults,["on","开启"],["off","关闭"]],
        key in params?(params[key]?"on":"off"):"");
      else if(key==="reasoning_effort")el=select([...defaults,...["minimal","low","medium","high","xhigh","max"].map(v=>[v,v])],params[key]||"");
      else {
        el=input(params[key],"number",hint);
        const [min,max,step]=({temperature:[0,2,"any"],top_p:[.000001,1,"any"],max_tokens:[1,2147483647,1],timeout:[1,3600,1]})[key];
        el.min=min;el.max=max;el.step=step;
      }
      controls[key]=el;el.dataset.param=key;
      const item=field(caption,el);item.hidden=jev && key!=="timeout";fieldsGrid.append(item);
    }
    const all=stack(fieldsGrid,between(small("清空一项即可恢复继承。切换模式时保留暂不适用的原值。"),
      button("全部恢复继承",()=>{for(const c of Object.values(controls)) c.value=""; dirty=true;},"mcPlain")));
    function read(){
      const values={};
      for(const [k,v] of Object.entries(controls)){
        if (!v.checkValidity()) { v.closest("details").open=true; v.reportValidity(); throw Error("invalid_model_parameter_"+k); }
        if(v.value!=="") values[k]=k==="thinking"?v.value==="on":k==="reasoning_effort"?v.value:Number(v.value);
      }
      return values;
    }
    return {all,read};
  }
  function modelsPage(){
    const map=state.models;
    if(currentModel!==null&&!map[currentModel])currentModel=Object.keys(map)[0]||null;
    const mid=currentModel,m=map[mid];
    const search=input("","search","搜索已登记模型");search.setAttribute("aria-label","搜索已登记模型");
    const menu=group("mcMenu",...Object.entries(map).map(([id,v])=>pick(v.name,state.connections[v.connection].label,id===mid,()=>jump(tab,{mid:id}))));
    search.oninput=()=>{for(const child of menu.children)child.hidden=!child.textContent.toLowerCase().includes(search.value.toLowerCase());};
    const sidebar=stack(button("＋ 手动添加模型",()=>jump(tab,{mid:null}),"mcPrimary"),search,menu);
    const conn=select(Object.entries(state.connections).map(([id,c])=>[id,c.label]),
                      m?.connection||currentConnection||Object.keys(state.connections)[0]);
    const name=input(m?.name||"","text","输入服务提供的模型 ID");
    conn.disabled=name.readOnly=!!m;name.required=true;name.maxLength=200;
    const out=select([["max_tokens","max_tokens"],["max_completion_tokens","max_completion_tokens"],["off","不支持输出限制"]],m?.output_field);
    const thinking=select([["effort","reasoning_effort"],["thinking","thinking.type"],["off","不支持手动思考设置"]],m?.thinking_field);
    const compat=panel("兼容接口字段",grid(field("输出上限",out),field("思考开关",thinking)),
      small("按服务说明选择。未配置参数时，不会主动发送这些字段。"));
    const params=paramEditor(m?.params,"跟随服务默认值",state.connections[conn.value]?.protocol==="jev");
    const amount={};
    const prices=grid();
    for(const [key,label] of Object.entries({input:"输入单价",output:"输出单价",cached:"缓存命中输入单价"})){
      amount[key]=input(m?.price?.[key],"number","未设置");amount[key].step="any";amount[key].min=0;prices.append(field(label,amount[key]));
    }
    const currency=input(m?.price?.currency||"CNY");currency.pattern="[A-Za-z]{3}";prices.append(field("币种代码",currency));
    const display=()=>{
      const protocol=state.connections[conn.value].protocol;
      compat.hidden=protocol!=="compatible";
      for(const el of params.all.querySelectorAll("[data-param]")) el.closest("label").hidden=protocol==="jev"&&el.dataset.param!=="timeout";
    };
    conn.onchange=display;display();
    const submit=()=>{
      if(!validFields([name]))return;
      let price={};
      for (const [k,v] of Object.entries(amount)) if(v.value)price[k]=v.value;
      if (Object.keys(price).length)price.currency=currency.value.toUpperCase();
      return preview({kind:"model",connection:conn.value,name:name.value.trim(),params:params.read(),price,
        output_field:out.value,thinking_field:thinking.value},m?"保存模型设置":"登记模型",diff=>{currentModel=diff.target;});
    };
    const form=box(title(m?"模型设置":"手动添加模型"),grid(field("服务连接",conn),field("模型 ID",name)),compat,
      panel("模型通用参数",params.all),panel("费用估算 · 每百万 Token",prices,small("单价只用于估算，调价不会改写以前的账目。")),
      between(button("预览并保存模型",submit,"mcPrimary"),m?button("移除模型",()=>preview({kind:"remove_model",id:mid},
        "移除 "+m.name,()=>{currentModel=undefined;}),"mcDanger"):null));
    mark(form);
    const detail=stack(form);
    if(m){
      const caps=box(title("能力检测"),small("可以直接使用未经验证的模型。检测只发送数字和协议结构，不使用实际聊天或游戏现场。"));
      for(const t of tasksList){
        if(state.connections[m.connection].protocol==="jev"&&t!=="action")continue;
        caps.append(between(stack(node("b",tasks[t]),small(capabilities[m.checks[t]||"untested"])),button("检测"+tasks[t],()=>{
          if(!allowDiscard())return;
          openReview("确认一次能力检测",[title(modelName(m)),small(tasks[t]+" · 将向此连接发出一次请求，可能产生费用。不会执行游戏动作或授权私人资料。")],"开始检测",async()=>{
            by("mcProblem").textContent="正在检测…";
            const answer=await rpc("model_check",{revision:state.revision,model:mid,task:t,consent:true});
            state=answer.settings;syncSetup();review.close();await draw();message(tasks[t]+" · "+(answer.connection_failed?errors.model_not_sent:capabilities[answer.status]),answer.connection_failed);
          });
        })));
      }
      detail.append(caps);
    }
    body.append(group("mcLayout",sidebar,detail));
  }

  function describe(v){
    if(!v)return "";
    const source=k=>({model:"模型通用",task:"任务覆盖"})[v.sources[k]]||"系统默认";
    const items=Object.entries(v.values).map(([k,x])=>fields[k]+" "+(typeof x==="boolean"?(x?"开启":"关闭"):x)+"（"+source(k)+"）");
    items.push("超时 "+v.timeout+" 秒（"+source("timeout")+"）");
    return items.join(" · ");
  }
  function grantButton(t,v){
    if(!v)return;
    return button(v.authorized?"撤回授权":"授权用途",()=>{
      if(!allowDiscard())return;
      return preview({kind:v.authorized?"revoke":"grant",task:t,profile:editing,backup:v.backup},
        (v.authorized?"撤回":"允许")+tasks[t]+(v.backup?"备用":"")+" · "+summary(v));
    },v.authorized?"mcPlain":"mcPrimary");
  }
  function tasksPage(){
    const simple=editing==="simple";
    const toggle=group("mcToggle");
    for (const [id,name] of Object.entries(profiles)){
      const b=button(name,()=>jump("tasks",{profile:id}));
      b.setAttribute("aria-pressed",String(editing===id));toggle.append(b);
    }
    const form=stack(between(row(title("正在编辑"),toggle),
      small(editing===state.active?(setup?"当前选择 · 创建人物时正式保存":"正在生效 · 保存后影响新任务"):"未启用 · 可单独保存")),
      small(simple?"DeepSeek 单 Key 先直连，失败再试代理。自定义服务和独立 Jev 优先代理，无代理或连接失败时直连。":
        "主模型和备用模型各自先试系统代理，未配置或连接失败时直连。主模型无法受理时才切换备用，结果未知不重发。"));
    const read={},cards=group("mcCards");
    form.append(cards);
    for (const t of tasksList) {
      if(simple && !["reply","action"].includes(t)) continue;
      const spec=state.profiles[editing][t], [active,other]=state.effective[editing][t];
      const models=Object.entries(state.models).filter(([id,m])=>{
        const isJev=state.connections[m.connection].protocol==="jev";
        return t==="action"?(!simple||isJev):!isJev;
      }).map(([id,m])=>[id,modelName(m)+(m.checks[t]==="unsupported"?" · 不支持":"")]);
      const choices=t==="reply"?models:[["","跟随正文"],...models];
      const current=select(choices,spec.model||"");
      current.dataset.assignment=t;
      const canBackup=!simple&&["reply","contact"].includes(t);
      const backup=canBackup?select([["","不使用备用模型"],...models],spec.backup||""):null;
      const params=paramEditor(spec.params,"沿用模型通用值");
      const activeStatus=!active.enabled?"连接已停用":!active.authorized?"待授权":capabilities[active.check];
      const chip=badge(activeStatus);
      chip.dataset.state=(!active.enabled||!active.authorized)?"pending":active.check;
      const groupName=between(title(tasks[t]),chip);
      const controls=grid(field(t==="action"&&simple?"动作判断方式":"主模型",current),
        backup?field("备用模型（可选）",backup):null);
      const saved=stack(small("已保存 · "+summary(active)+(other?"　备用 "+summary(other):"")));
      if(!backup)controls.firstElementChild.classList.add("mcCardField");
      const access={},extra=[];
      if(!simple)for(const name of optional[t]){
        const [line,check]=tick("允许发送"+scopes[name]);
        check.checked=!(spec.exclude||[]).includes(name);
        access[name]=check;extra.push(line);
      }
      const details=panel("查看生效值和资料授权",
        small(describe(active)),editNotice(active)?warn(editNotice(active)):null,
        ...extra,extra.length?small("上述范围对主用与备用均有效。扩大范围需要在预览中确认。"):null,
        ...[active,other].filter(Boolean).map(v=>box(
          between(node("b",(v.backup?"备用 · ":"主用 · ")+summary(v)),grantButton(t,v)),
          small(v.base_url),small(v.scopes.map(k=>scopes[k]).join("、")))));
      function refreshParam(){
        const id=current.value||form.querySelector("[data-assignment=reply]")?.value;
        const m=state.models[id], c=m&&state.connections[m.connection];
        for(const el of params.all.querySelectorAll("[data-param]"))el.closest("label").hidden=c?.protocol==="jev"&&el.dataset.param!=="timeout";
        if(t==="reply")form.querySelectorAll("[data-assignment]:not([data-assignment=reply])").forEach(x=>{if(!x.value)x.onchange();});
      }
      current.onchange=refreshParam;
      const card=box(groupName,controls,saved,simple?null:panel("任务参数"+(Object.keys(spec.params||{}).length?" · 已覆盖 "+Object.keys(spec.params).length+" 项":""),params.all),details);
      card.classList.add("mcTask");
      cards.append(card);
      refreshParam();
      read[t]=()=>{
        const item={};if(current.value)item.model=current.value;
        if(backup?.value)item.backup=backup.value;
        if(!simple){
          item.params=params.read();
          item.exclude=Object.keys(access).filter(k=>!access[k].checked);
        }
        return item;
      };
    }
    if(simple){
      const extras=box(title("另两项随正文使用"));
      for(const t of ["analysis","contact"]){
        const v=state.effective.simple[t][0];
        extras.append(between(stack(node("b",tasks[t]+" · "+summary(v)),small(v.scopes.map(k=>scopes[k]).join("、"))),grantButton(t,v)));
      }
      form.append(extras);
    }
    const save=activate=>{
      const assignments=Object.fromEntries(Object.entries(read).map(([k,fn])=>[k,fn()]));
      return preview({kind:"profile",profile:editing,tasks:assignments,activate},(activate?"启用":"保存")+profiles[editing]);
    };
    if(editing!==state.active)by("mcActions").append(button("只保存方案",()=>save(false)));
    by("mcActions").append(button(editing===state.active?"预览并保存":"预览并启用",()=>save(true),"mcPrimary"));
    mark(form);body.append(form);
  }
  function when(n){return new Date(n*1000).toLocaleString("zh-CN",{hour12:false});}
  async function jobsPage(){
    const {items}=await intake("list_progress");
    const layout=stack(between(title("未完成的人设分析"),button("刷新进度",()=>draw())),
      small("每段进度在本机加密保存。连续 7 天无活动后自动清理，查看列表不会续期。"));
    if(!items.length)layout.append(node("div","目前没有待恢复的分析任务。","mcEmpty"));
    for (const item of items){
      const actions=row();
      if (!item.running) {
        actions.append(button(item.batch?"核对后继续":"重新选择原文件",async()=>{
          dlg.close(); await window.pcarResume(item.batch,item.id);
        },"mcPrimary"));
        actions.append(button("放弃并清除",async()=>{
          if(confirm("清除这次分析的临时记录？不影响已确认的人设和聊天。")){
            await intake("discard_progress",{id:item.id});await draw();
          }
        },"mcDanger"));
      } else actions.append(button("暂停",async()=>{await intake("cancel");message("已请求暂停，将保留确认过的分段。");}));
      layout.append(box(between(node("b",item.service.name),badge(item.running?"进行中":"可核对")),
        small(item.service.base_url),
        node("p","已完成 "+item.done+" / "+item.parts+" 步　·　"+when(item.expires)+" 到期"),
        item.pending?warn("第 "+item.pending.index+" 步结果未确认，可能已计费。"):null,
        item.changed?warn("来源已变化，涉及该来源的临时记录已清理。"):null,actions));
    }
    body.append(layout);
  }
  const kinds={...tasks,probe:"能力检测"};
  const outcomes={received:"已收到",unsent:"未发出",refused:"明确未受理",invalid:"格式异常",blocked:"被阻止",unknown:"结果未确认"};
  const modes={primary:"主模型",retry:"重试",backup:"备用"};
  const networks={direct:"直连",proxy:"系统代理",loopback:"本机回环"};
  const money=(n,code)=>Number(n).toLocaleString("zh-CN",{maximumFractionDigits:10})+" "+code;
  function alertText(a){return a.label+" 已达本月提醒值 "+money(a.monthly,a.currency)+"。服务返回 "+money(a.reported||0,a.currency)+
    "，另估算 "+money(a.estimated||0,a.currency)+"，还有 "+a.unknown+" 笔费用未知。任务照常运行。";}
  async function usagePage(){
    const start=input(filters.start,"date"),end=input(filters.end,"date");
    const conn=select([["","全部连接"],...Object.entries(state.connections).map(([k,c])=>[k,c.label])],filters.connection||"");
    const model=select([["","全部模型"],...Object.entries(state.models).map(([k,m])=>[k,modelName(m)])],filters.model||"");
    const task=select([["","全部用途"],...Object.entries(kinds)],filters.task||"");
    const root=stack(between(title("调用明细"),small("日期留空时显示本月至今。未知用量不计作零。")),
      group("mcBar mcInline",field("起始日期",start),field("结束日期",end),field("服务连接",conn),
      field("模型",model),field("任务",task),button("查询",async()=>{
        filters={start:start.value,end:end.value,connection:conn.value,model:model.value,task:task.value};
        offset=0;await draw();
      },"mcPrimary")));
    body.append(root);
    const data=await rpc("model_usage",{...filters,offset});
    for(const a of data.alerts)root.append(warn(alertText(a)));
    const metric=(title,value)=>box(small(title),node("b",value.toLocaleString("zh-CN"),"mcNum"));
    root.append(group("mcMetrics",metric("尝试次数",data.attempts),metric("收到有效结果",data.received),
      metric("已知 Token",data.tokens),metric("费用未知",data.unknown_cost)));
    const totals=box(small("未发出 "+data.unsent+" 次 · 结果未知 "+data.unknown+" 次 · 用量未知 "+data.unknown_tokens+
      " 次 · 重试 "+data.retry+" 次 · 备用成功 "+data.backup_success+" / "+data.backup+" 次"));
    if(data.attempts){
      const n=data.counts;
      totals.append(small("按尝试统计的成功率 "+data.success_rate+"% · 平均耗时 "+(data.mean_ms===null?"未知":data.mean_ms+" ms")),
        small("已知分项 · 输入 "+(n.prompt_tokens??"未知")+"　输出 "+(n.completion_tokens??"未知")+"　缓存命中 "+(n.cached_tokens??"未知")+"　思考 "+(n.reasoning_tokens??"未知")));
    }
    if(filters.job)totals.append(between(badge("正在查看同一任务"),button("返回全部任务",()=>{delete filters.job;offset=0;return draw();})));
    for (const [cur,amount] of Object.entries(data.amounts))totals.append(between(node("b",cur),
      node("span","服务返回 "+money(amount.reported,cur)+"　估算 "+money(amount.estimated,cur))));
    totals.append(small("统计仅覆盖 PCAR 记录的请求。费用以服务商账单为准。"));root.append(totals);
    if(!data.rows.length)root.append(node("div","这段时间没有符合条件的请求。","mcEmpty"));
    const results=box();
    for(const r of data.rows) {
      const u=r.usage;
      const lines=[["输入",u.prompt_tokens],["输出",u.completion_tokens],["缓存命中",u.prompt_cache_hit_tokens??u.cached_tokens],
        ["思考",u.reasoning_tokens],["合计",u.total_tokens]].filter(([,x])=>x!==undefined).map(([k,x])=>k+" "+x);
      const fee=r.amount!==null?(r.method==="estimated"?"估算 ":"服务返回 ")+money(r.amount,r.currency):r.method==="unsent"?"未发出":"费用未知";
      results.append(group("mcRow",between(node("b",kinds[r.kind]+" · "+(state.connections[r.connection]?.label||"已移除")+" / "+r.model),node("span",fee)),
        small([when(r.started),modes[r.mode],networks[r.network],r.step,outcomes[r.outcome],r.duration===null?"等待回执":r.duration+" ms",r.code==="model_not_sent"?"连接失败":r.code].filter(Boolean).join(" · ")),
        between(lines.length?small(lines.join("　")):null,filters.job?null:button("查看同一任务",()=>{
          filters={job:r.job}; offset=0;return draw();
        },"mcPlain"))));
    }
    if(data.rows.length)root.append(results);
    const jumpPage=n=>{offset=n;return draw();};
    root.append(between(offset>0?button("上一页",()=>jumpPage(offset-100)):null,offset+100<data.attempts?button("下一页",()=>jumpPage(offset+100)):null));
  }
  review.oncancel=e=>{if(busy)e.preventDefault();};
  review.onclose=()=>{if(ticket){rpc("model_cancel",{ticket}).catch(()=>{});ticket=null;}};
  by("mcBack").onclick=()=>review.close();
  by("mcReload").onclick=()=>run(async()=>{if(allowDiscard())await load();});
  dlg.oncancel=ev=>{if(busy||!allowDiscard())ev.preventDefault();};
  dlg.onclose=()=>{body.replaceChildren();dirty=false;};
  by("mcClose").onclick=()=>{if(!busy&&allowDiscard())dlg.close();};
  by(setup?"mcFirstOpen":"providersOpen").onclick=()=>run(async()=>{
    if(setup&&!window.pcarFirst&&!by("key").value.trim()){by("key").focus();throw Error("missing_model_key");}
    await load();dlg.showModal();
  });
  if(!setup){
    let checked=new Set();
    async function reminders(){
      if(document.hidden||!token||!desktopOnly)return;
      try {
        const {alerts}=await api("model_reminders");
        for (const alert of alerts){
          const key=alert.month+"-"+alert.id;
          if(!checked.has(key)){by("mcReminder").hidden=false;by("mcReminder").textContent=alertText(alert);checked.add(key);}
        }
      }catch{}
    }
    setTimeout(reminders,4000);setInterval(reminders,60000);
  }
})();
