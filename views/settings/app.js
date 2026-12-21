const bridge = window.AstrBotPluginView;
const $ = (id) => document.getElementById(id);

const els = {
  date: $("date"),
  groupCount: $("groupCount"),
  status: $("status"),
  list: $("list"),
  qq: $("fQq"),
  name: $("fName"),
  content: $("fContent"),
  toast: $("toast"),
};

let toastTimer = 0;

function toast(text) {
  els.toast.textContent = text;
  els.toast.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.remove("show"), 1800);
}

function pill(label, on) {
  const el = document.createElement("div");
  el.className = "pill";
  const dot = document.createElement("span");
  dot.className = "dot" + (on ? " on" : "");
  el.append(dot, document.createTextNode(label));
  return el;
}

function render(data) {
  els.date.textContent = data.date;
  els.groupCount.textContent = data.group_count ?? 0;

  els.status.replaceChildren(
    pill("群早安 今日已发", data.group_morning_sent),
    pill("群晚安 今日已发", data.group_night_sent),
    pill("私聊早安 今日已发", data.private_morning_sent),
    pill("私聊晚安 今日已发", data.private_night_sent),
  );

  const memos = data.memos || [];
  if (!memos.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "今天还没有备忘，添加一条试试。";
    els.list.replaceChildren(empty);
    return;
  }

  els.list.replaceChildren(
    ...memos.map((m) => {
      const li = document.createElement("li");
      const who = document.createElement("span");
      who.className = "who";
      who.textContent = `${m.name || m.qq}`;
      const what = document.createElement("span");
      what.className = "what";
      what.textContent = m.content;
      what.title = m.content;
      const del = document.createElement("button");
      del.className = "del";
      del.textContent = "删除";
      del.addEventListener("click", async () => {
        await bridge.apiPost("memo_del", { qq: m.qq });
        toast("已删除");
        await load();
      });
      li.append(who, what, del);
      return li;
    }),
  );
}

async function load() {
  try {
    render(await bridge.apiGet("memos"));
  } catch (e) {
    toast("读取失败：接口还没就绪，重载插件再试");
  }
}

$("add").addEventListener("click", async () => {
  const qq = els.qq.value.trim();
  const content = els.content.value.trim();
  if (!qq || !content) return toast("QQ 号和内容都要填");
  await bridge.apiPost("memo_add", { qq, name: els.name.value.trim() || qq, content });
  els.name.value = "";
  els.content.value = "";
  toast("已添加");
  await load();
});

$("refresh").addEventListener("click", load);

for (const btn of document.querySelectorAll("[data-kind]")) {
  btn.addEventListener("click", async () => {
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "发送中…";
    try {
      const res = await bridge.apiGet("trigger", { kind: btn.dataset.kind, scope: btn.dataset.scope });
      toast(res.ok ? `已发送 ${res.sent} 条` : res.msg || "发送失败");
      await load();
    } catch (e) {
      toast("发送失败，看日志");
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
  });
}

await bridge.ready();
await load();
