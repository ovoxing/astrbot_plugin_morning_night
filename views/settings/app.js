const bridge = window.AstrBotPluginView;
const $ = (id) => document.getElementById(id);

const els = {
  date: $("date"),
  groupCount: $("groupCount"),
  msgCount: $("msgCount"),
  memCount: $("memCount"),
  status: $("status"),
  fScope: $("fScope"),
  qq: $("fQq"),
  name: $("fName"),
  content: $("fContent"),
  memoList: $("memoList"),
  chatSelect: $("chatSelect"),
  chatActions: $("chatActions"),
  chatMeta: $("chatMeta"),
  msgHint: $("msgHint"),
  msgList: $("msgList"),
  memberHint: $("memberHint"),
  memberList: $("memberList"),
  userHint: $("userHint"),
  userSearch: $("userSearch"),
  userList: $("userList"),
  toast: $("toast"),
};

let toastTimer = 0;
let overview = null;
let conversations = [];
let currentScope = "";
let currentChat = null;
let allUsers = [];
let chatsLoaded = false;
let usersLoaded = false;

function toast(text) {
  els.toast.textContent = text;
  els.toast.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.remove("show"), 2000);
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function pill(label, on) {
  const wrap = el("div", "pill");
  wrap.append(el("span", "dot" + (on ? " on" : "")), document.createTextNode(label));
  return wrap;
}

function empty(text) {
  return el("div", "empty", text);
}

function fillSelect(select, scopes, keepValue) {
  const prev = keepValue ?? select.value;
  select.replaceChildren(
    ...scopes.map((s) => {
      const opt = document.createElement("option");
      opt.value = s.value;
      opt.textContent = s.label;
      return opt;
    }),
  );
  if (prev && scopes.some((s) => s.value === prev)) select.value = prev;
}

// ---------------- 概览与备忘 ----------------

function renderOverview(data) {
  overview = data;
  els.date.textContent = data.date;
  els.groupCount.textContent = data.group_count ?? 0;
  els.msgCount.textContent = data.message_count ?? 0;
  els.memCount.textContent = data.memory_count ?? 0;
  els.status.replaceChildren(
    pill("群早安 今日已发", data.group_morning_sent),
    pill("群晚安 今日已发", data.group_night_sent),
    pill("私聊早安 今日已发", data.private_morning_sent),
    pill("私聊晚安 今日已发", data.private_night_sent),
  );
  fillSelect(els.fScope, data.scopes || [{ value: "global", label: "全局（所有群）" }]);

  const memos = data.memos || [];
  if (!memos.length) {
    els.memoList.replaceChildren(empty("今天还没有备忘，添加一条试试。"));
    return;
  }
  els.memoList.replaceChildren(
    ...memos.map((m) => {
      const li = el("li");
      const who = el("span", "who", m.name || m.qq);
      const scopeTag = el("span", "tag", m.scope_label || "全局");
      const what = el("span", "what", m.content);
      what.title = m.content;
      const del = el("button", "del", "删除");
      del.addEventListener("click", async () => {
        try {
          await bridge.apiPost("memo_del", { key: m.key });
          toast("已删除");
          await loadOverview();
          if (chatsLoaded) await loadConversations();
          if (usersLoaded) await loadUsers();
        } catch (e) {
          toast("删除失败");
        }
      });
      li.append(who, scopeTag, what, del);
      return li;
    }),
  );
}

async function loadOverview() {
  try {
    renderOverview(await bridge.apiGet("memos"));
  } catch (e) {
    toast("读取失败：接口还没就绪，重载插件再试");
  }
}

$("add").addEventListener("click", async () => {
  const qq = els.qq.value.trim();
  const content = els.content.value.trim();
  if (!qq || !content) return toast("QQ 号和内容都要填");
  try {
    const res = await bridge.apiPost("memo_add", {
      qq,
      name: els.name.value.trim(),
      content,
      scope: els.fScope.value || "global",
    });
    if (!res.ok) return toast(res.msg || "添加失败");
    els.name.value = "";
    els.content.value = "";
    toast("已添加");
    await loadOverview();
    if (usersLoaded) await loadUsers();
    if (chatsLoaded) await loadConversations();
  } catch (e) {
    toast("添加失败");
  }
});

// ---------------- 群聊上下文 ----------------

function renderConversations() {
  if (!conversations.length) {
    els.chatSelect.replaceChildren(el("option", "", "还没有记录到会话"));
    els.chatMeta.textContent = "等机器人收到群消息或私聊后，这里会出现会话。";
    els.msgList.replaceChildren(empty("暂无聊天记录。"));
    els.memberList.replaceChildren(empty("暂无成员记忆。"));
    els.chatActions.replaceChildren();
    return;
  }
  const opts = conversations.map((c) => {
    const opt = document.createElement("option");
    opt.value = c.scope;
    const count = `${c.message_count} 条 · ${c.member_count} 人`;
    opt.textContent = `${c.label}（${count}）`;
    return opt;
  });
  els.chatSelect.replaceChildren(...opts);
  if (!currentScope || !conversations.some((c) => c.scope === currentScope)) {
    currentScope = conversations[0].scope;
  }
  els.chatSelect.value = currentScope;
}

async function loadConversations() {
  try {
    const res = await bridge.apiGet("chats");
    conversations = res.conversations || [];
    chatsLoaded = true;
    renderConversations();
    if (currentScope) await loadChat(currentScope);
  } catch (e) {
    toast("读取会话失败");
  }
}

function renderChat(chat) {
  const isGroup = chat.type === "group";
  const conv = conversations.find((c) => c.scope === chat.scope) || {};
  els.chatMeta.textContent = `${chat.label} · ${chat.messages.length} 条上下文 · 最近活跃 ${fmtTime(conv.last_active) || "未知"}`;

  els.chatActions.replaceChildren();
  if (isGroup) {
    for (const [kind, label] of [["morning", "发早安"], ["night", "发晚安"]]) {
      const btn = el("button", "btn small", label);
      btn.addEventListener("click", () => trigger(kind, "group", chat.scope, btn));
      els.chatActions.append(btn);
    }
  }

  const msgs = chat.messages || [];
  els.msgHint.textContent = `${msgs.length} 条`;
  if (!msgs.length) {
    els.msgList.replaceChildren(empty("这个会话还没有记录到聊天。"));
  } else {
    els.msgList.replaceChildren(
      ...msgs.map((m) => {
        const row = el("div", "msg");
        const head = el("div", "msg-hd");
        head.append(el("span", "msg-name", m.name || m.uid || "未知"), el("span", "msg-time num", `${m.date || ""} ${m.time || ""}`.trim()));
        const body = el("div", "msg-text", m.text || "");
        row.append(head, body);
        return row;
      }),
    );
  }

  const members = chat.members || [];
  els.memberHint.textContent = `${members.length} 人`;
  if (!members.length) {
    els.memberList.replaceChildren(empty("这个会话里还没有可显示的成员记忆。"));
    return;
  }
  els.memberList.replaceChildren(...members.map((m) => renderMember(chat.scope, m)));
}

function renderMember(scope, m) {
  const card = el("div", "member");
  const top = el("div", "member-top");
  const who = el("div", "member-who");
  who.append(el("span", "member-name", m.name || m.qq), el("span", "member-qq num", `QQ ${m.qq}`));
  const meta = el("span", "member-meta num", `发言 ${m.message_count || 0} · ${fmtTime(m.last_seen) || "--"}`);
  top.append(who, meta);
  card.append(top);

  if (m.memo) {
    const memo = el("div", "member-memo");
    memo.append(el("span", "badge", "今日备忘"), el("span", "", m.memo));
    card.append(memo);
  }

  const memories = m.memories || [];
  const chips = el("div", "chips");
  if (!memories.length) {
    chips.append(el("span", "chip-empty", "还没有长期记忆"));
  } else {
    for (const it of memories) {
      const chip = el("span", "chip");
      const text = el("span", "chip-text", `${it.date || ""} ${it.text || ""}`.trim());
      const del = el("button", "chip-x", "×");
      del.title = "删除这条记忆";
      del.addEventListener("click", async () => {
        try {
          await bridge.apiPost("memory_del", { scope, qq: m.qq, index: it.index });
          toast("已删除记忆");
          await loadChat(scope);
          await loadOverview();
          if (usersLoaded) await loadUsers();
        } catch (e) {
          toast("删除失败");
        }
      });
      chip.append(text, del);
      chips.append(chip);
    }
  }
  card.append(chips);

  const addBtn = el("button", "btn tiny ghost", "+ 记一条");
  const form = el("div", "mini-form");
  const input = document.createElement("input");
  input.placeholder = "关于这个人的记忆，例如：最近在准备考试";
  const save = el("button", "btn tiny primary", "保存");
  form.append(input, save);
  addBtn.addEventListener("click", () => {
    form.classList.toggle("open");
    if (form.classList.contains("open")) input.focus();
  });
  save.addEventListener("click", async () => {
    const text = input.value.trim();
    if (!text) return toast("先写点内容");
    try {
      await bridge.apiPost("memory_add", { scope, qq: m.qq, name: m.name, text });
      input.value = "";
      form.classList.remove("open");
      toast("记下了");
      await loadChat(scope);
      await loadOverview();
      if (usersLoaded) await loadUsers();
    } catch (e) {
      toast("保存失败");
    }
  });
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") save.click();
  });
  card.append(addBtn, form);
  return card;
}

async function loadChat(scope) {
  if (!scope) return;
  try {
    const chat = await bridge.apiGet("chats", { scope });
    currentChat = chat;
    renderChat(chat);
  } catch (e) {
    toast("读取聊天上下文失败");
  }
}

els.chatSelect.addEventListener("change", async () => {
  currentScope = els.chatSelect.value;
  await loadChat(currentScope);
});

// ---------------- 用户记忆 ----------------

function renderUsers() {
  const q = els.userSearch.value.trim().toLowerCase();
  const list = allUsers.filter((u) => {
    if (!q) return true;
    return [u.name, u.qq, u.scope_label, u.memo, ...(u.memories || []).map((x) => x.text)]
      .join(" ")
      .toLowerCase()
      .includes(q);
  });
  els.userHint.textContent = `${list.length} / ${allUsers.length} 位`;
  if (!list.length) {
    els.userList.replaceChildren(empty(q ? "没有匹配的用户。" : "还没有任何用户记忆。"));
    return;
  }
  els.userList.replaceChildren(
    ...list.map((u) => {
      const card = el("div", "member");
      const top = el("div", "member-top");
      const who = el("div", "member-who");
      who.append(el("span", "member-name", u.name || u.qq), el("span", "member-qq num", `QQ ${u.qq}`));
      const scope = el("span", "tag", u.scope_label || u.scope);
      top.append(who, scope);
      card.append(top);

      if (u.memo) {
        const memo = el("div", "member-memo");
        memo.append(el("span", "badge", "今日备忘"), el("span", "", u.memo));
        card.append(memo);
      }
      const chips = el("div", "chips");
      if (!(u.memories || []).length) {
        chips.append(el("span", "chip-empty", "还没有长期记忆"));
      } else {
        for (const it of u.memories) {
          const chip = el("span", "chip");
          chip.append(el("span", "chip-text", `${it.date || ""} ${it.text || ""}`.trim()));
          chips.append(chip);
        }
      }
      card.append(chips);

      const foot = el("div", "member-foot");
      const addBtn = el("button", "btn tiny ghost", "+ 记一条");
      const form = el("div", "mini-form");
      const input = document.createElement("input");
      input.placeholder = "添加一条记忆";
      const save = el("button", "btn tiny primary", "保存");
      form.append(input, save);
      addBtn.addEventListener("click", () => {
        form.classList.toggle("open");
        if (form.classList.contains("open")) input.focus();
      });
      save.addEventListener("click", async () => {
        const text = input.value.trim();
        if (!text) return toast("先写点内容");
        try {
          await bridge.apiPost("memory_add", { scope: u.scope, qq: u.qq, name: u.name, text });
          input.value = "";
          form.classList.remove("open");
          toast("记下了");
          await loadUsers();
          await loadOverview();
          if (chatsLoaded) await loadConversations();
        } catch (e) {
          toast("保存失败");
        }
      });
      foot.append(el("span", "member-meta num", `发言 ${u.message_count || 0} · ${fmtTime(u.last_seen) || "--"}`), addBtn);
      card.append(foot, form);
      return card;
    }),
  );
}

async function loadUsers() {
  try {
    const res = await bridge.apiGet("users");
    allUsers = res.users || [];
    usersLoaded = true;
    renderUsers();
  } catch (e) {
    toast("读取用户记忆失败");
  }
}

els.userSearch.addEventListener("input", renderUsers);

// ---------------- 手动推送 ----------------

async function trigger(kind, scope, target, btn) {
  const label = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "发送中…";
  }
  try {
    const res = await bridge.apiGet("trigger", { kind, scope, target: target || "" });
    toast(res.ok ? `已发送 ${res.sent} 条` : res.msg || "发送失败");
    await loadOverview();
  } catch (e) {
    toast("发送失败，看日志");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = label;
    }
  }
}

for (const btn of document.querySelectorAll("[data-kind]")) {
  btn.addEventListener("click", () => trigger(btn.dataset.kind, btn.dataset.scope, "", btn));
}

// ---------------- 标签页与初始化 ----------------

for (const tab of document.querySelectorAll(".tab")) {
  tab.addEventListener("click", async () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
    const name = tab.dataset.tab;
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${name}`));
    if (name === "chats" && !chatsLoaded) await loadConversations();
    if (name === "users" && !usersLoaded) await loadUsers();
  });
}

$("refresh").addEventListener("click", async () => {
  await loadOverview();
  if (chatsLoaded) await loadConversations();
  if (usersLoaded) await loadUsers();
  toast("已刷新");
});

await bridge.ready();
await loadOverview();