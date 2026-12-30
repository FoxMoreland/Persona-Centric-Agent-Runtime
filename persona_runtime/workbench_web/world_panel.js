{
  const bar=document.querySelector(".title-actions");
  const worlds={absent:"未进档",loading:"正在加载",paused:"世界暂停",disconnected:"连接中断",unloaded:"女仆未加载",
    wrong_world:"非绑定存档",multiplayer:"非独占单人世界",mismatch:"绑定不符",owner_missing:"主人不在场",
    wrong_dimension:"维度不符",inactive:"未启用",closed:"已退出",running:"世界运行中",unavailable:"不可用",
    dead:"实体已死亡",stalled:"等待游戏刻",rollback:"进度回退待核对"};
  const actions={sit:"坐下",stand:"站起",follow:"跟随",home:"驻守",day:"日间",night:"夜间",all:"全天"};
  const label={waiting:"等待游戏接收",issued:"已取得执行许可",verified:"游戏已读回",refused:"已拒绝",expired:"已过期",
    unchanged:"已经是目标状态",unknown:"结果待核对"};
  function node(parent,tag,text,cls=""){
    const el=document.createElement(tag);
    el.textContent=text;
    el.className=cls;
    if(tag==="button")el.type="button";
    parent.append(el);
    return el;
  }
  const link=node(bar,"button","MC · 等待连接","button ghost");
  link.id="wf-world";
  const stop=node(bar,"button","停止控制","button");
  stop.id="wf-stop";
  let info=null,panel=null,pending=null,polling=false,sending=false,latest="";
  function show(message){
    latest=message;
    if(current())panel.result.textContent=message;
  }
  const current=()=>panel?.box.isConnected && dialog.open;
  const summary=()=>worlds[info?.state]||"未连接";
  const kindName={cow:"牛",sheep:"羊",either:"牛羊"};
  const phases={searching:"在附近找",approaching:"正赶过去",attacking:"追猎中",resting:"歇一会儿",no_target:"附近没有合适的目标",
    no_path:"暂时过不去",stuck:"在找路",in_menu:"物品栏打开中",sleeping:"在休息",sitting:"坐着",occupied:"正在忙",
    no_weapon:"需要剑或斧",new_connection:"重连后等待继续",service_restart:"重启后等待继续",motion:"换了动作",operator_stop:"已停止控制"};
  function draw(){
    const task=info?.commission;
    const counter=task?kindName[task.animal]+" "+task.done+" / "+task.goal:"";
    link.textContent="MC · "+(task?.active?counter+" · "+(task.status==="paused"?"已暂停":phases[task.phase]||"进行中"):summary());
    stop.disabled=info?.active===false;
    if(!current())return;
    const {status,details,buttons,start,technical}=panel;
    const w=info?.observed;
    panel.hunt.hidden=!task;
    if(task){
      const label={paused:"已暂停",cancelled:"已取消",completed:"已完成"}[task.status]||phases[task.phase]||"进行中";
      panel.job.textContent=counter+"　"+label;
      panel.job.title=task.id;
      panel.meter.setAttribute("aria-label",counter+" "+label);
      panel.meter.max=task.goal;
      panel.meter.value=task.done;
      panel.toggle.hidden=panel.cancel.hidden=!task.active;
      panel.toggle.textContent=task.status==="paused"?"继续":"暂停";
      panel.toggle.disabled=task.status==="paused"&&!info?.controllable;
    }
    start.textContent=info?.active?"停止控制":"开启本次控制";
    start.disabled=!info?.active&&!info?.current;
    for(const b of buttons)b.disabled=!info?.controllable||!!pending;
    status.textContent=summary()+" · "+(info?.active?"控制已开启":"只读");
    if(!w){
      technical.textContent="";
      details.textContent="现在可以在工作台聊天。进入单人存档 WineFox-TLM-Check，就能和角色一起玩。";
      return;
    }
    const zone=w.area?.configured?"已配置驻守点":"未固定驻守点";
    details.textContent=[
      (info.current?"此刻":"上次见到她时")+"    "+(w.sitting?"坐着":w.home?"在这里看家":"跟随中")+"    距主人 "+w.distance.toFixed(1)+" 格",
      ...(w.nearby?["附近    牛 "+w.nearby.cow+" 头    羊 "+w.nearby.sheep+" 只"]:[]),
      "生命值 "+w.health+"    饥饿值 "+w.hunger+"    "+(actions[w.schedule.toLowerCase()]||w.schedule)+"工作"
    ].join("\n");
    technical.textContent=[
      "最近更新  "+new Date(info.seen_ms).toLocaleTimeString("zh-CN"),
      "坐标  "+w.position.map(x=>x.toFixed(1)).join("  ")+"    "+zone,
      "工作  "+w.task+"    主手  "+w.main_hand,
      "世界刻  "+w.game_time+"    实体刻  "+w.maid_tick
    ].join("\n");
  }
  async function update(){
    if(polling||document.hidden)return;
    polling=true;
    try{
      info=await call("world",{});
      if(pending&&!sending){
        const op=pending;
        try{
          const record=await call("operation",{op});
          if(op!==pending)return;
          show(actions[record.action]+" · "+label[record.state]+(record.reason?" · "+record.reason:"")+"\n编号 "+op);
          if(!["waiting","issued"].includes(record.state))pending=null;
        }catch(err){
          if(err.message==="world_operation_missing"){
            show("本机未受理此操作，未补发。编号 "+op);
            pending=null;
          }else show("操作结果待核对。编号 "+op);
        }
      }
    }catch{
      info=null;
      if(pending)show("连接中断，恢复后按原编号核对。编号 "+pending);
    }
    finally{polling=false;draw();}
  }
  async function control(enable){
    try{info=await call("control",{enabled:enable,epoch:info?.epoch});}
    catch{info=null;notify("控制状态待核对，请刷新本机连接。");}
    draw();
  }
  stop.onclick=()=>control(false);
  link.onclick=()=>{
    present("角色的 Minecraft 世界","");
    const box=node(dialogBody,"div","");
    box.style.cssText="display:grid;gap:14px";
    const status=node(box,"strong","");
    const hunt=node(box,"section","");
    hunt.id="wf-hunt";
    hunt.style.cssText="border-left:3px solid var(--accent);padding:6px 12px";
    const row=node(hunt,"div","");
    row.style.cssText="display:flex;align-items:center;gap:8px";
    const job=node(row,"strong","");
    job.id="wf-job";job.style.flex="1";
    const toggle=node(row,"button","暂停","button ghost");
    toggle.id="wf-toggle";
    const cancel=node(row,"button","取消委托","button ghost");
    cancel.id="wf-cancel";
    const meter=node(hunt,"progress","");
    meter.style.cssText="width:100%;height:8px;accent-color:var(--accent)";
    async function change(action){
      if(!info?.commission?.active)return;
      try{
        await call("task_control",{id:info.commission.id,op:crypto.randomUUID(),action});
        await update();
      }catch{notify("请核对这次委托的最新状态。");}
    }
    toggle.onclick=()=>change(info?.commission?.status==="paused"?"resume":"pause");
    cancel.onclick=()=>change("cancel");
    const details=node(box,"div","");
    details.style.cssText="white-space:pre-wrap;line-height:1.95;color:var(--muted);font-size:13px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums";
    const start=node(box,"button","","button primary");
    start.id="wf-enable";
    start.onclick=()=>control(!info?.active);
    const summaryText=node(box,"div","在私聊里直接告诉角色想做什么就好。");
    summaryText.style.cssText="color:var(--muted);font-size:13px";
    const extra=node(box,"details","");
    const heading=node(extra,"summary","手动操作与游戏详情");
    heading.style.cssText="cursor:pointer;font-size:14px;line-height:26px";
    const tools=node(extra,"div","");
    tools.style.cssText="display:grid;gap:10px;padding-top:10px";
    const technical=node(tools,"div","");
    technical.style.cssText=details.style.cssText;
    const group=node(tools,"div","");
    group.style.cssText="display:flex;gap:7px;flex-wrap:wrap";
    const buttons=[];
    const result=node(tools,"div",latest||"暂停或切换存档后，之前没执行的动作会停下。");
    result.style.cssText="white-space:pre-line;overflow-wrap:anywhere;font-size:13px;line-height:1.8";
    result.setAttribute("role","status");
    for(const [kind,text] of Object.entries(actions)){
      const button=node(group,"button",text,"button");
      button.id="wf-"+kind;
      buttons.push(button);
      button.onclick=async()=>{
        if(pending||!info?.controllable)return;
        pending=crypto.randomUUID();
        const op=pending;
        sending=true;
        show(text+" · 正在提交");
        draw();
        try{
          const receipt=await call("act",{op,action:kind});
          show(text+" · "+label[receipt.state]+"\n编号 "+op);
        }catch{show("操作结果待核对。编号 "+op);}
        finally{sending=false;}
        await update();
      };
    }
    const check=node(tools,"div","");
    check.style.cssText="display:flex;gap:8px;align-items:center;border-top:1px solid var(--line);padding-top:12px";
    const idInput=node(check,"input","");
    idInput.id="wf-operation-id";
    idInput.placeholder="按操作编号查看原结果";
    idInput.setAttribute("aria-label","MC 操作编号");
    idInput.maxLength=120;
    idInput.autocomplete="off";
    idInput.spellcheck=false;
    idInput.style.cssText="flex:1;min-width:0;padding:9px;border:1px solid var(--line-strong);background:transparent;border-radius:8px;color:inherit";
    const lookup=node(check,"button","查结果","button");
    lookup.id="wf-lookup";
    const receipt=node(tools,"div","");
    receipt.id="wf-receipt";
    receipt.setAttribute("aria-live","polite");
    receipt.style.cssText="white-space:pre-line;overflow-wrap:anywhere;font-size:13px;line-height:1.7";
    let lookupSeq=0;
    idInput.oninput=()=>{lookupSeq++;receipt.textContent="";};
    idInput.onkeydown=e=>{
      if(e.key==="Enter"&&!e.isComposing){e.preventDefault();lookup.click();}
    };
    lookup.onclick=async()=>{
      const op=idInput.value.trim(),seq=++lookupSeq;
      if(!/^[0-9a-zA-Z_-]{1,120}$/.test(op)){receipt.textContent="请填入原操作编号。";return;}
      try{
        const r=await call("operation",{op});
        if(seq!==lookupSeq)return;
        const when=new Date(r.finished_ms??r.created_ms).toLocaleString("zh-CN");
        const summary=[actions[r.action]+" · "+label[r.state]+" · "+when];
        if(r.after&&["verified","unchanged"].includes(r.state)){
          const value=r.after;
          summary.push("当时的状态  "+(value.sitting?"坐下":"站立")+" · "+(value.home?"驻守":"跟随")+" · "+
            actions[value.schedule.toLowerCase()]+" · 世界刻 "+value.game_time);
        }
        receipt.textContent=summary.join("\n");
      }catch(err){
        if(seq===lookupSeq)receipt.textContent=err.message==="world_operation_missing"?"没有这个操作编号。":"暂时无法核对。";
      }
    };
    panel={box,status,details,buttons,start,result,hunt,job,toggle,cancel,meter,technical};
    draw();
    update();
  };
  update();
  const watch=setInterval(update,600);
  window.addEventListener("pagehide",()=>clearInterval(watch),{once:true});
}
