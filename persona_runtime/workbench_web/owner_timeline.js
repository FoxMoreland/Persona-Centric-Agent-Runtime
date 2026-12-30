/* Deliberately given one read function, never a submitter, presenter or receipt client. */
window.createOwnerTimeline = function (options) {
  "use strict";
  const {context, read, resume, busy} = options;
  const part = name => document.getElementById(name ? "owner-history-" + name : "owner-history");
  const trigger = part("open"), modal = part(""), feed = part("feed"), caption = part("count");
  const older = part("older"), newer = part("newer"), tail = part("tail"), refresh = part("refresh");
  const day = new Intl.DateTimeFormat("zh-CN", {year:"numeric",month:"long",day:"numeric"});
  const time = new Intl.DateTimeFormat("zh-CN", {hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  const channel = {qq:"QQ", desktop:"工作台",codex:"Codex",minecraft:"MC"};
  const notices = {
    pending:"等待发送", offered:"等待回执", partial:"已部分发送", collected:"Codex 已取回，等待转达",
    unknown:"送达结果待核对", not_delivered:"未送达"
  };
  let visit = null;
  function add(parent, tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== null) node.textContent = text;
    if (cls) node.className = cls;
    parent.append(node);
    return node;
  }
  function same(view) {
    const current = context();
    return view === visit && current && view.pid === current.pid && view.sid === current.sid;
  }
  function controls(view) {
    older.disabled = view.loading || !view.older;
    newer.disabled = view.loading || !view.newer;
    tail.disabled = view.loading || !(view.cursor || view.error || view.away);
    refresh.disabled = view.loading;
    feed.setAttribute("aria-busy", String(view.loading));
  }
  function clear(title, hint) {
    feed.replaceChildren();
    const empty = add(feed, "div", null, "oh-empty");
    add(empty, "strong", title);
    if (hint) add(empty, "p", hint);
    caption.textContent = "";
  }
  function render(view, rows, mode) {
    const follow = feed.scrollHeight - feed.clientHeight - feed.scrollTop <= 12;
    const top = feed.getBoundingClientRect().top;
    const anchor = [...feed.querySelectorAll("[data-record]")].find(node => node.getBoundingClientRect().bottom > top);
    const offset = anchor && anchor.getBoundingClientRect().top - top;
    if (!rows.length) {
      clear("还没有聊天记录", "配对后从工作台或 QQ 发来的消息会出现在这里。");
      return;
    }
    const body = document.createDocumentFragment();
    let previous = null, restored = null;
    for (const row of rows) {
      const own = row.role === "user";
      const recorded = new Date(row.recorded_at);
      const date = day.format(recorded);
      if (date !== previous) add(body, "h3", date, "oh-date");
      previous = date;
      const item = add(body, "article", null, "oh-message" + (own ? " own" : ""));
      item.dataset.record = row.id;
      if (anchor?.dataset.record === row.id) restored = item;
      const meta = add(item, "header", null);
      add(meta, "strong", own ? "我" : view.name);
      const source = add(meta, "span", null, "oh-source");
      const symbol = document.createElementNS("http://www.w3.org/2000/svg","svg");
      symbol.setAttribute("class","icon");
      symbol.setAttribute("aria-hidden","true");
      const use = document.createElementNS(symbol.namespaceURI,"use");
      use.setAttribute("href",row.channel === "qq" ? "#i-chat" : "#i-display");
      symbol.append(use);
      source.append(symbol, document.createTextNode(own && row.channel==="codex" ? "Codex 代发" : channel[row.channel]));
      const stamp = add(meta, "time", time.format(recorded));
      stamp.dateTime = row.recorded_at;
      const details = [own ? "受理 " : "生成 ", recorded.toLocaleString("zh-CN")];
      if (row.time_source === "platform" && row.timestamp)
        details.push("\n平台 ",new Date(row.timestamp).toLocaleString("zh-CN"));
      if (row.confirmed_at) details.push("\n确认 ", new Date(row.confirmed_at).toLocaleString("zh-CN"));
      stamp.title = details.join("");
      if (own || row.state === "presented" || row.state === "relayed") {
        const state = own ? (row.reply_channel !== row.channel ? channel[row.reply_channel] + "接续" : "已接收")
          : row.channel === "codex" ? "已转达" : row.channel === "qq" ? "已发送" : row.channel === "minecraft" ? "游戏已显示" : "已显示";
        add(meta, "span", state);
        add(item, "p", row.text, "bubble " + (own ? "own" : "reply"));
      } else {
        const count = row.shown ? " · 已确认 " + row.shown + "/" + row.total + " 段" : "";
        const uncertain = row.state === "unknown";
        const text = row.channel === "desktop" && row.state === "pending" ? "等待在聊天页显示"
          : row.channel === "desktop" && row.state === "partial" ? "已部分显示"
          : row.channel === "minecraft" && row.state === "collected" ? "游戏已收到，等待显示"
          : row.channel === "minecraft" && row.state === "pending" ? "等待在游戏私聊中显示"
          : notices[row.state] || notices.unknown;
        add(item, "p", text + count, "bubble reply oh-unconfirmed" + (uncertain ? " oh-uncertain" : ""));
      }
    }
    feed.replaceChildren(body);
    caption.textContent = (view.newer ? "正在查看历史" : "最新记录") + " · 本页 " + rows.length + " 条";
    if (mode === "newer") feed.scrollTop = 0;
    else if (mode === "keep" && (!follow || view.cursor) && restored)
      feed.scrollTop += restored.getBoundingClientRect().top - top - offset;
    else if (mode !== "keep" || follow) feed.scrollTop = feed.scrollHeight;
    view.away = feed.scrollHeight - feed.clientHeight - feed.scrollTop > 12;
  }
  async function load(view, cursor, mode) {
    if (!view || !same(view) || view.loading || !modal.open) return;
    view.loading = true;
    controls(view);
    try {
      const result = await read(view.pid,view.sid,cursor,mode==="keep" ? view.version : null);
      if (visit !== view || !modal.open) return;
      if (!same(view)) { close(); return; }
      view.cursor = cursor;
      view.version = result.version;
      view.older = result.older;
      view.newer = result.newer;
      view.error = false;
      if (result.messages !== null) render(view, result.messages, mode);
    } catch (error) {
      if (visit !== view || !modal.open) return;
      const detail = String(error?.message || error);
      view.cursor = view.version = view.older = view.newer = null;
      view.error = true;
      const hint = detail.includes("chat_record_recovery_required") ? "归档尚未完成，请稍后刷新。"
        : detail.includes("owner_dialogue_history_disabled") ? "某个入口已关闭历史读取。请先核对这个入口的历史授权。"
        : detail.includes("owner_dialogue_consent_required") ? "某个会话的授权已失效，请先核对会话授权。"
        : detail.includes("owner_timeline_cursor_expired") ? "可读范围已变化，请刷新最新记录。"
        : "请确认本机连接、当前人物和两个会话的授权后再刷新。";
      clear("暂时无法读取记录",hint);
    } finally {
      if (visit === view) {
        view.loading = false;
        controls(view);
      }
    }
  }
  function enter() {
    if (!visit || modal.open || busy()) return;
    if (!same(visit)) { close(); return; }
    part("description").textContent = visit.name + "  ·  各入口私聊";
    clear("正在读取记录");
    modal.showModal();
    feed.focus({preventScroll:true});
    load(visit,null,"tail");
  }
  function close() {
    if (!visit) return;
    visit = null;
    if (modal.open) modal.close();
    feed.replaceChildren();
    part("description").textContent = caption.textContent = "";
    resume();
  }
  trigger.addEventListener("click", () => {
    const owner = context();
    if (!owner || visit || trigger.hidden || trigger.disabled) return;
    visit = {...owner, version:null, cursor:null, loading:false};
    enter();
  });
  modal.addEventListener("cancel",event => { event.preventDefault(); close(); });
  modal.addEventListener("close",() => { if (!modal.open) close(); });
  part("close").addEventListener("click", close);
  older.addEventListener("click",() => load(visit,visit?.older,"older"));
  newer.addEventListener("click",() => load(visit,visit?.newer,"newer"));
  tail.addEventListener("click",() => load(visit,null,"tail"));
  refresh.addEventListener("click",() => load(visit,visit?.cursor,visit?.error ? "tail" : "keep"));
  feed.addEventListener("scroll",() => {
    if (visit) {
      visit.away = feed.scrollHeight - feed.clientHeight - feed.scrollTop > 12;
      controls(visit);
    }
  }, {passive:true});
  return {
    get active() {return visit !== null;},
    update(enabled,disabled) {
      trigger.hidden = !enabled;
      trigger.disabled = disabled;
      if (visit && (!enabled || !same(visit))) close();
    },
    enter, close,
    poll() {
      if (!visit) return;
      if (!same(visit)) { close(); return; }
      if (!modal.open) { enter(); return; }
      if (!visit.error && !document.hidden) return load(visit,visit.cursor,"keep");
    }
  };
};
