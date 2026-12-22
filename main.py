# -*- coding: utf-8 -*-
"""我会道早安晚安：按群记录聊天上下文与用户记忆，定时生成互不重复的早晚安问候。"""

import asyncio
import json
import os
import random
import re
import time
from datetime import datetime

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.platform import MessageSession, MessageType
from astrbot.api.star import Context, Star
from astrbot.api.util import get_astrbot_plugin_data_path
from astrbot.api.web import json_response, request

PLUGIN_NAME = "astrbot_plugin_morning_night"
DATA = ""
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

DEFAULT_PROMPTS = {
    "morning": (
        "你是群里的贴心朋友，请根据这个群最近的聊天和今天的备忘，写一段自然、温暖的早安问候。"
        "要自然带出群里聊到的具体事情或某位成员今天的状态，让人感觉你真的在关心大家；"
        "不要官方套话，不要逐条罗列，不要用列表或分点，2到4句话，语气亲切。"
    ),
    "night": (
        "你是群里的贴心朋友，请根据这个群最近的聊天和今天的备忘，写一段自然、温暖的晚安问候。"
        "要关心大家今天过得怎么样、谁累了或不舒服，结合群里聊到的具体事情说一句贴心话；"
        "不要只说一句早点睡，不要官方套话，不要逐条罗列，不要用列表或分点，2到4句话，语气温柔。"
    ),
}

LEGACY_PROMPTS = {
    "morning": "你是亲切的群机器人，生成简短早安问候。有多条用户备忘时简洁汇总，不要长篇大论。",
    "night": "你是亲切的群机器人，生成简短晚安问候。有多条用户备忘时简洁汇总，不要长篇大论。",
}

FALLBACK_GROUP = {
    "morning": [
        "早安呀～新的一天开始啦{mention}。大家记得吃早饭、喝口水，别空着肚子忙一上午。今天也慢慢来，有需要随时在群里喊一声。",
        "早上好～昨天辛苦啦，今天也打起精神来{mention}。愿今天的烦心事少一点、开心多一点，大家都顺顺利利的。",
        "早安，群里的小伙伴们～新的一天先伸个懒腰、照顾好自己，再去做今天的事吧{mention}。祝一切顺利。",
    ],
    "night": [
        "晚安啦～今天大家都辛苦了{mention}。早点放下手机，好好睡一觉，明天醒来又是元气满满的一天。",
        "夜深了，该休息咯{mention}。今天没做完的事就交给明天吧，别熬太晚，做个好梦。",
        "晚安，群里的小伙伴们～{mention}记得盖好被子、别着凉，愿今晚睡个踏实觉，明天见。",
    ],
}

FALLBACK_PERSONAL = {
    "morning": [
        "早安，{name}～新的一天开始啦{memo}。记得吃早饭，别太赶，愿今天顺顺利利。",
        "早上好，{name}{memo}。昨天辛苦了，今天也照顾好自己，有空喝口水歇一歇。",
    ],
    "night": [
        "晚安，{name}～今天辛苦啦{memo}。早点放下手机休息，别熬太晚，做个好梦。",
        "夜深了，{name}{memo}。今天的事先放一放，盖好被子好好睡一觉，明天见。",
    ],
}

AUTO_MEMO_RE = re.compile(
    r"^(?:备忘|记录一下|记录|记住|记一下|帮我记一下|帮我记住|记下来)\s*[:：,，\s]\s*(.{1,120})$"
)


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_hm() -> str:
    return datetime.now().strftime("%H:%M")


def _now_ts() -> int:
    return int(time.time())


def _cfg_bool(cfg, key: str, default: bool) -> bool:
    val = cfg.get(key, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on", "是")
    return bool(val)


def _cfg_int(cfg, key: str, default: int, lo: int, hi: int) -> int:
    try:
        n = int(cfg.get(key, default))
    except Exception:
        n = default
    return max(lo, min(hi, n))


def _read(name: str, default):
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"[早安晚安] 读取 {name} 失败：{e}")
        return default


def _write(name: str, obj) -> None:
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _split_ids(raw: str) -> list[str]:
    if not raw:
        return []
    parts = raw.replace("，", ",").replace(" ", "").split(",")
    return [p for p in parts if p]


def _gscope(platform_id: str, group_id: str) -> str:
    return f"g:{platform_id}:{group_id}"


def _pscope(platform_id: str, qq: str) -> str:
    return f"p:{platform_id}:{qq}"


def _truncate(text: str, limit: int) -> str:
    text = str(text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit] + "…"


class MorningNight(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        global DATA
        DATA = os.path.join(str(get_astrbot_plugin_data_path()), PLUGIN_NAME)
        os.makedirs(DATA, exist_ok=True)
        self.memos = self._load_memos()
        self.state = _read("state.json", {})
        self.groups = self._normalize_groups(_read("groups.json", []))
        self.users = _read("users.json", {})
        self.histories = _read("histories.json", {})
        self.memories = _read("memories.json", {})
        self.greetings = _read("greetings.json", {})
        self._prune_histories(force=True)
        context.register_web_api(f"/{PLUGIN_NAME}/memos", self.api_memos, ["GET"], "今日备忘与概览")
        context.register_web_api(f"/{PLUGIN_NAME}/memo_add", self.api_memo_add, ["POST"], "新增备忘")
        context.register_web_api(f"/{PLUGIN_NAME}/memo_del", self.api_memo_del, ["POST"], "删除备忘")
        context.register_web_api(f"/{PLUGIN_NAME}/chats", self.api_chats, ["GET"], "群聊上下文与成员")
        context.register_web_api(f"/{PLUGIN_NAME}/users", self.api_users, ["GET"], "用户记忆")
        context.register_web_api(f"/{PLUGIN_NAME}/memory_add", self.api_memory_add, ["POST"], "新增用户记忆")
        context.register_web_api(f"/{PLUGIN_NAME}/memory_del", self.api_memory_del, ["POST"], "删除用户记忆")
        context.register_web_api(f"/{PLUGIN_NAME}/trigger", self.api_trigger, ["GET", "POST"], "手动推送")
        self._task: asyncio.Task | None = None
        try:
            self._task = asyncio.get_running_loop().create_task(self._scheduler())
        except RuntimeError:
            self._task = None
        logger.info("[早安晚安] 插件已加载")

    # ---------------- 存储 ----------------

    def _load_memos(self) -> dict:
        raw = _read("memos.json", {})
        today = _today()
        clean = {}
        changed = False
        for key, val in (raw.items() if isinstance(raw, dict) else []):
            if not isinstance(val, dict) or val.get("date") != today:
                changed = True
                continue
            if "|" not in str(key):
                qq = str(val.get("qq") or key)
                key = f"global|{qq}"
                val = dict(val, qq=qq, scope="global")
                changed = True
            clean[key] = val
        if changed:
            _write("memos.json", clean)
        return clean

    def _normalize_groups(self, raw) -> list[dict]:
        out = []
        seen = set()
        for g in raw if isinstance(raw, list) else []:
            if not isinstance(g, dict):
                continue
            pid = str(g.get("platform_id") or "")
            gid = str(g.get("group_id") or "")
            if not gid or (pid, gid) in seen:
                continue
            seen.add((pid, gid))
            out.append({
                "platform_id": pid,
                "group_id": gid,
                "message_count": int(g.get("message_count") or 0),
                "last_active": int(g.get("last_active") or 0),
            })
        return out

    def _save_memos(self) -> None:
        _write("memos.json", self.memos)

    def _save_memories(self) -> None:
        _write("memories.json", self.memories)

    def _save_histories(self) -> None:
        _write("histories.json", self.histories)

    def _save_groups(self) -> None:
        _write("groups.json", self.groups)

    def _save_greetings(self) -> None:
        _write("greetings.json", self.greetings)

    def _clean_memos(self) -> dict:
        today = _today()
        clean = {k: v for k, v in self.memos.items() if v.get("date") == today}
        if len(clean) != len(self.memos):
            self.memos = clean
            self._save_memos()
        return self.memos

    def _prune_histories(self, force: bool = False) -> None:
        keep_days = _cfg_int(self.config, "history_keep_days", 3, 1, 30)
        max_n = _cfg_int(self.config, "history_max_messages", 60, 5, 300)
        cutoff = _now_ts() - keep_days * 86400
        changed = False
        for scope, msgs in list(self.histories.items()):
            if not isinstance(msgs, list):
                self.histories.pop(scope, None)
                changed = True
                continue
            kept = [m for m in msgs if isinstance(m, dict) and int(m.get("ts") or 0) >= cutoff]
            kept = kept[-max_n:]
            if len(kept) != len(msgs):
                self.histories[scope] = kept
                changed = True
        if changed or force:
            self._save_histories()

    # ---------------- 作用域与身份 ----------------

    def _scope_label(self, scope: str) -> str:
        if scope == "global":
            return "全局"
        parts = str(scope).split(":", 2)
        if scope.startswith("g:") and len(parts) == 3:
            return f"群 {parts[2]}"
        if scope.startswith("p:") and len(parts) == 3:
            return f"私聊 {parts[2]}"
        return str(scope)

    def _event_scope(self, event: AstrMessageEvent) -> str:
        gid = str(event.get_group_id() or "")
        pid = str(event.get_platform_id() or "")
        if gid:
            return _gscope(pid, gid)
        return _pscope(pid, str(event.get_sender_id()))

    def _touch_group(self, platform_id: str, group_id: str) -> dict:
        for g in self.groups:
            if g.get("platform_id") == platform_id and str(g.get("group_id")) == str(group_id):
                return g
        g = {"platform_id": platform_id, "group_id": str(group_id), "message_count": 0, "last_active": 0}
        self.groups.append(g)
        self._save_groups()
        return g

    def _is_admin(self, event: AstrMessageEvent) -> bool:
        admins = _split_ids(str(self.config.get("admin_qqs", "") or ""))
        if admins:
            return str(event.get_sender_id()) in admins
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    def _at_me(self, event: AstrMessageEvent) -> bool:
        if not event.get_group_id():
            return True
        if getattr(event, "is_at_or_wake_command", False):
            return True
        self_id = str(getattr(event.message_obj, "self_id", "") or "")
        for seg in event.message_obj.message or []:
            if type(seg).__name__ == "At" and str(getattr(seg, "qq", "")) == self_id:
                return True
        return False

    # ---------------- 备忘与记忆 ----------------

    def _mem_key(self, scope: str, qq: str) -> str:
        return f"{scope}|{qq}"

    def _add_memo(self, scope: str, qq: str, name: str, content: str, append: bool = False) -> str:
        key = self._mem_key(scope, qq)
        old = self.memos.get(key)
        if append and old and old.get("date") == _today():
            content = f"{old.get('content', '')}；{content}"[:300]
            name = name or old.get("name") or qq
        self.memos[key] = {
            "qq": qq,
            "name": name or qq,
            "content": content,
            "date": _today(),
            "ts": _now_ts(),
            "scope": scope,
        }
        self._save_memos()
        return key

    def _add_memory(self, scope: str, qq: str, name: str, text: str, source: str = "手动") -> bool:
        text = str(text or "").strip()
        if not text:
            return False
        key = self._mem_key(scope, qq)
        rec = self.memories.get(key)
        if not isinstance(rec, dict):
            rec = {"scope": scope, "qq": qq, "name": name or qq, "items": []}
        rec["scope"] = scope
        rec["qq"] = qq
        if name:
            rec["name"] = name
        items = rec.get("items")
        if not isinstance(items, list):
            items = []
        if any(i.get("text") == text for i in items):
            return False
        items.append({"date": _today(), "ts": _now_ts(), "text": text[:200], "source": source})
        max_items = _cfg_int(self.config, "user_memory_max_items", 20, 3, 100)
        rec["items"] = items[-max_items:]
        self.memories[key] = rec
        self._save_memories()
        return True

    def _scope_memo_lines(self, scope: str, qq: str | None = None) -> list[str]:
        today = self._clean_memos()
        scopes = {scope, "global"} if scope != "global" else {"global"}
        merged: dict[str, dict] = {}
        for key, item in today.items():
            s, q = key.rsplit("|", 1)
            if s not in scopes or (qq and q != qq):
                continue
            cur = merged.setdefault(q, {"name": item.get("name") or q, "parts": []})
            text = str(item.get("content", "")).strip()
            if text and text not in cur["parts"]:
                cur["parts"].append(text)
        return [f"- {v['name']}：{'；'.join(v['parts'])}" for v in merged.values()]

    def _scope_memory_lines(self, scope: str, limit: int = 10, qq: str | None = None) -> list[str]:
        scopes = {scope, "global"} if scope != "global" else {"global"}
        rows = []
        for key, rec in self.memories.items():
            if not isinstance(rec, dict) or "|" not in key:
                continue
            s, q = key.rsplit("|", 1)
            if s not in scopes or (qq and q != qq):
                continue
            for it in rec.get("items") or []:
                if isinstance(it, dict) and it.get("text"):
                    rows.append((int(it.get("ts") or 0), rec.get("name") or q, it.get("date") or "", it.get("text")))
        rows.sort(key=lambda x: x[0], reverse=True)
        return [f"- {name}（{date}）：{text}" for _, name, date, text in rows[:limit]]

    def _recent_messages(self, scope: str, limit: int) -> list[dict]:
        msgs = self.histories.get(scope) or []
        return [m for m in msgs if isinstance(m, dict)][-limit:]

    def _record_message(self, scope: str, uid: str, name: str, text: str) -> None:
        if not _cfg_bool(self.config, "history_enable", True):
            return
        max_n = _cfg_int(self.config, "history_max_messages", 60, 5, 300)
        lst = self.histories.setdefault(scope, [])
        lst.append({
            "ts": _now_ts(),
            "date": _today(),
            "time": _now_hm(),
            "uid": str(uid),
            "name": name or str(uid),
            "text": text[:200],
        })
        if len(lst) > max_n:
            del lst[:-max_n]
        self._save_histories()

    def _maybe_auto_memo(self, scope: str, uid: str, name: str, text: str) -> None:
        if not _cfg_bool(self.config, "auto_memo_enable", True):
            return
        m = AUTO_MEMO_RE.match(text.strip())
        if not m:
            return
        content = m.group(1).strip()
        if not content:
            return
        self._add_memo(scope, uid, name, content, append=True)
        if _cfg_bool(self.config, "user_memory_enable", True):
            self._add_memory(scope, uid, name, content, source="聊天记录")

    # ---------------- 模型调用 ----------------

    async def _provider_id(self, umo: str | None) -> str | None:
        preset = str(self.config.get("llm_name", "") or "").strip()
        if preset:
            return preset
        if umo:
            try:
                return await self.context.get_current_chat_provider_id(umo=umo)
            except Exception:
                pass
        prov = self.context.get_using_provider()
        if prov is not None:
            try:
                return prov.provider_config.get("id")
            except Exception:
                return None
        return None

    async def _persona_prompt(self, umo: str | None) -> str | None:
        try:
            pm = self.context.persona_manager
            persona = None
            if umo:
                persona = await pm.get_default_persona_v3(umo)
            if not persona:
                persona = await pm.get_default_persona_v3()
            text = str((persona or {}).get("prompt", "") or "").strip()
            return text or None
        except Exception as e:
            logger.warning(f"[早安晚安] 读取人设失败，本次不注入：{e}")
            return None

    async def _call_llm(self, prompt: str, umo: str | None) -> str | None:
        pid = await self._provider_id(umo)
        if not pid:
            logger.warning("[早安晚安] 没有可用的对话模型")
            return None
        system_prompt = None
        if _cfg_bool(self.config, "inject_persona", True):
            system_prompt = await self._persona_prompt(umo)
        try:
            resp = await self.context.llm_generate(
                chat_provider_id=pid, prompt=prompt, system_prompt=system_prompt
            )
            text = (resp.completion_text or "").strip()
            return text or None
        except Exception as e:
            logger.error(f"[早安晚安] 模型调用失败：{e}")
            return None

    # ---------------- 提示词 ----------------

    def _base_prompt(self, kind: str) -> str:
        raw = str(self.config.get(f"prompt_{kind}", "") or "").strip()
        if not raw or raw == LEGACY_PROMPTS.get(kind):
            return DEFAULT_PROMPTS[kind]
        return raw

    def _max_chars(self) -> int:
        return _cfg_int(self.config, "greeting_max_chars", 160, 40, 500)

    def _previous_greeting(self, scope: str, kind: str) -> str:
        arr = self.greetings.get(f"{scope}|{kind}") or []
        return str(arr[-1]) if arr else ""

    def _remember_greeting(self, scope: str, kind: str, text: str) -> None:
        key = f"{scope}|{kind}"
        arr = [t for t in (self.greetings.get(key) or []) if isinstance(t, str)]
        arr.append(text)
        self.greetings[key] = arr[-6:]
        self._save_greetings()

    def _build_group_prompt(self, kind: str, scope: str, previous: str = "") -> str:
        max_chars = self._max_chars()
        ref_n = _cfg_int(self.config, "history_prompt_messages", 16, 0, 60)
        lines = [self._base_prompt(kind)]
        lines.append(f"【时间】{_today()} {_now_hm()} {WEEKDAYS[datetime.now().weekday()]}")
        msgs = self._recent_messages(scope, ref_n) if ref_n else []
        if msgs:
            lines.append("【这个群最近的聊天（只作背景，不要逐条复述，不要暴露你在读聊天记录）】")
            for m in msgs:
                lines.append(f"{m.get('time', '')} {m.get('name', '')}：{_truncate(m.get('text', ''), 80)}")
        else:
            lines.append("【这个群最近没有可参考的聊天记录，请写一段真诚自然的问候】")
        memos = self._scope_memo_lines(scope)
        if memos:
            lines.append("【今天群里的备忘（真实信息，自然带进去）】")
            lines.extend(memos[:12])
        if _cfg_bool(self.config, "user_memory_enable", True):
            mems = self._scope_memory_lines(scope, 10)
            if mems:
                lines.append("【成员近期记忆（可自然关心，不要罗列）】")
                lines.extend(mems)
        if previous:
            lines.append(f"【上次发过的内容（不要重复）】{_truncate(previous, 200)}")
        lines.append(
            f"【要求】结合上面的具体信息写一段给这个群的问候，像真的在关心大家；不要空泛套话，不要只说一句早点睡；"
            f"2到4句话，总字数不超过{max_chars}字，不要分点、不要列表、不要标题，只输出问候正文。"
        )
        return "\n".join(lines)

    def _build_personal_prompt(self, kind: str, scope: str, qq: str, name: str, with_group_context: bool) -> str:
        max_chars = self._max_chars()
        lines = [self._base_prompt(kind)]
        lines.append(f"【时间】{_today()} {_now_hm()}")
        lines.append(f"【称呼】{name}")
        memos = self._scope_memo_lines(scope, qq)
        if memos:
            lines.append("【对方今天的备忘】")
            lines.extend(memos)
        mems = self._scope_memory_lines(scope, 6, qq)
        if mems:
            lines.append("【你对对方的记忆】")
            lines.extend(mems)
        if with_group_context:
            ref_n = _cfg_int(self.config, "history_prompt_messages", 16, 0, 60)
            msgs = self._recent_messages(scope, min(ref_n, 8)) if ref_n else []
            if msgs:
                lines.append("【群里最近聊天（背景，不要逐条复述）】")
                for m in msgs:
                    lines.append(f"{m.get('time', '')} {m.get('name', '')}：{_truncate(m.get('text', ''), 60)}")
        lines.append(
            f"【要求】对{name}说一段贴心的{('早安' if kind == 'morning' else '晚安')}，结合上面的信息关心对方；"
            f"2到4句话，不超过{max_chars}字，不要分点、不要列表，只输出正文。"
        )
        return "\n".join(lines)

    def _mention_from_scope(self, scope: str) -> str:
        memos = self._scope_memo_lines(scope)
        if memos:
            first = memos[0][2:].replace("：", "今天", 1)
            return f"，对了，{first}，要记得照顾好自己哦"
        return ""

    def _fallback_group(self, kind: str, scope: str) -> str:
        pool = FALLBACK_GROUP[kind]
        prev = self._previous_greeting(scope, kind)
        options = [t for t in pool if t.format(mention="") != prev] or pool
        tpl = random.choice(options)
        mention = self._mention_from_scope(scope)
        return tpl.format(mention=mention)

    def _fallback_personal(self, kind: str, name: str, memo: str) -> str:
        pool = FALLBACK_PERSONAL[kind]
        tpl = random.choice(pool)
        memo_part = f"。看到你记下的“{_truncate(memo, 40)}”，要多照顾自己呀" if memo else ""
        return tpl.format(name=name or "你", memo=memo_part)

    # ---------------- 指令 ----------------

    @filter.command("早安")
    async def cmd_morning(self, event: AstrMessageEvent):
        """向机器人说早安，模型会结合本群上下文和你今天的备忘来问候。"""
        if not self._at_me(event):
            yield event.plain_result("要 @我 之后再说 /早安 哦～")
            return
        yield event.plain_result(await self._personal_greet("morning", event))

    @filter.command("晚安")
    async def cmd_night(self, event: AstrMessageEvent):
        """向机器人说晚安，模型会结合本群上下文和你今天的备忘来关心你。"""
        if not self._at_me(event):
            yield event.plain_result("要 @我 之后再说 /晚安 哦～")
            return
        yield event.plain_result(await self._personal_greet("night", event))

    async def _personal_greet(self, kind: str, event: AstrMessageEvent) -> str:
        qq = str(event.get_sender_id())
        name = event.get_sender_name() or qq
        scope = self._event_scope(event)
        prompt = self._build_personal_prompt(kind, scope, qq, name, bool(event.get_group_id()))
        text = await self._call_llm(prompt, event.unified_msg_origin)
        memo_item = self.memos.get(self._mem_key(scope, qq)) or self.memos.get(self._mem_key("global", qq))
        memo = (memo_item or {}).get("content", "")
        return text or self._fallback_personal(kind, name, memo)

    @filter.command("添加备忘")
    async def cmd_add_memo(self, event: AstrMessageEvent):
        """管理员：/添加备忘 QQ号 内容"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员可以操作备忘。")
            return
        target, content = self._args(event, 2)
        if not target or not content:
            yield event.plain_result("格式：/添加备忘 QQ号 内容")
            return
        scope = self._event_scope(event) if event.get_group_id() else "global"
        name = self._lookup_name(scope, target) or target
        self._add_memo(scope, target, name, content.strip())
        if _cfg_bool(self.config, "user_memory_enable", True):
            self._add_memory(scope, target, name, content.strip(), source="管理员备忘")
        yield event.plain_result(f"已记录 {target} 的备忘：{content.strip()}")

    @filter.command("查看备忘")
    async def cmd_show_memo(self, event: AstrMessageEvent):
        """管理员：/查看备忘 或 /查看备忘 QQ号"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员可以操作备忘。")
            return
        today = self._clean_memos()
        target = self._args(event, 1)[0]
        scope = self._event_scope(event) if event.get_group_id() else None
        rows = []
        for key, item in today.items():
            s, q = key.rsplit("|", 1)
            if scope and s not in (scope, "global"):
                continue
            if target and q != target:
                continue
            rows.append(f"{q}（{item.get('content', '')}）")
        if target and not rows:
            yield event.plain_result(f"{target} 今天没有备忘。")
        elif not rows:
            yield event.plain_result("今天还没有任何备忘。")
        else:
            yield event.plain_result("今日备忘：\n" + "\n".join(rows))

    @filter.command("清除备忘")
    async def cmd_del_memo(self, event: AstrMessageEvent):
        """管理员：/清除备忘 QQ号"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员可以操作备忘。")
            return
        target = self._args(event, 1)[0]
        if not target:
            yield event.plain_result("格式：/清除备忘 QQ号")
            return
        removed = 0
        if event.get_group_id():
            key = self._mem_key(self._event_scope(event), target)
            if key in self.memos:
                self.memos.pop(key)
                removed += 1
        else:
            for key in list(self.memos.keys()):
                if key.rsplit("|", 1)[-1] == target:
                    self.memos.pop(key)
                    removed += 1
        if removed:
            self._save_memos()
            yield event.plain_result(f"已清除 {target} 的备忘。")
        else:
            yield event.plain_result(f"{target} 今天没有备忘。")

    @filter.command("记住")
    async def cmd_remember(self, event: AstrMessageEvent):
        """记住一件事：/记住 内容"""
        content = self._args(event, 1)[0].strip()
        if not content:
            yield event.plain_result("格式：/记住 想让我记住的事")
            return
        qq = str(event.get_sender_id())
        name = event.get_sender_name() or qq
        scope = self._event_scope(event)
        if not _cfg_bool(self.config, "user_memory_enable", True):
            yield event.plain_result("用户记忆功能已在配置中关闭。")
            return
        ok = self._add_memory(scope, qq, name, content, source="自己记住")
        yield event.plain_result(f"记住啦：{content}" if ok else "这条我已经记着了。")

    @filter.command("我的记忆")
    async def cmd_my_memory(self, event: AstrMessageEvent):
        """查看机器人记得关于你的内容。"""
        qq = str(event.get_sender_id())
        scope = self._event_scope(event)
        lines = []
        memo = self.memos.get(self._mem_key(scope, qq)) or self.memos.get(self._mem_key("global", qq))
        if memo:
            lines.append(f"今日备忘：{memo.get('content', '')}")
        rec = self.memories.get(self._mem_key(scope, qq))
        items = (rec or {}).get("items") or []
        if items:
            lines.append("长期记忆：")
            for i, it in enumerate(items, 1):
                lines.append(f"{i}. [{it.get('date', '')}] {it.get('text', '')}")
        yield event.plain_result("\n".join(lines) if lines else "我还没记下关于你的事，可以说 /记住 内容 告诉我。")

    @filter.command("清除记忆")
    async def cmd_clear_memory(self, event: AstrMessageEvent):
        """清除机器人在当前群/私聊里对你的长期记忆。"""
        qq = str(event.get_sender_id())
        scope = self._event_scope(event)
        key = self._mem_key(scope, qq)
        if key in self.memories and self.memories[key].get("items"):
            self.memories[key]["items"] = []
            self._save_memories()
            yield event.plain_result("已经清掉我在当前会话里对你的记忆。")
        else:
            yield event.plain_result("当前会话里本来就没有关于你的记忆。")

    @staticmethod
    def _args(event: AstrMessageEvent, count: int) -> tuple[str, ...]:
        """按空格拆分指令后的参数，最后一段保留空格。"""
        text = (event.message_str or "").strip()
        parts = text.split(None, 1)
        rest = parts[1].strip() if len(parts) > 1 else ""
        if not rest:
            return ("",) * count
        items = rest.split(None, count - 1)
        while len(items) < count:
            items.append("")
        return tuple(items)

    def _lookup_name(self, scope: str, qq: str) -> str:
        rec = self.memories.get(self._mem_key(scope, qq))
        if isinstance(rec, dict) and rec.get("name"):
            return str(rec["name"])
        for m in reversed(self.histories.get(scope) or []):
            if isinstance(m, dict) and str(m.get("uid")) == str(qq) and m.get("name"):
                return str(m["name"])
        info = self.users.get(qq)
        if isinstance(info, dict) and info.get("name"):
            return str(info["name"])
        return str(qq)

    # ---------------- 记录群聊与私聊 ----------------

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def record_group(self, event: AstrMessageEvent):
        """记录群消息作为上下文，并识别“备忘：xxx”这类自动记忆。"""
        gid = str(event.get_group_id() or "")
        if not gid:
            return
        pid = str(event.get_platform_id() or "")
        g = self._touch_group(pid, gid)
        text = (event.message_str or "").strip()
        uid = str(event.get_sender_id() or "")
        self_id = str(getattr(event.message_obj, "self_id", "") or "")
        if (self_id and uid == self_id) or not text or text.startswith(("/", "／")) or len(text) > 300:
            return
        g["message_count"] = int(g.get("message_count") or 0) + 1
        g["last_active"] = _now_ts()
        self._save_groups()
        scope = _gscope(pid, gid)
        name = event.get_sender_name() or uid
        self._record_message(scope, uid, name, text)
        self._maybe_auto_memo(scope, uid, name, text)

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def record_user(self, event: AstrMessageEvent):
        """记录私聊过机器人的人，供私聊推送使用。"""
        qq = str(event.get_sender_id())
        pid = str(event.get_platform_id() or "")
        name = event.get_sender_name() or qq
        old = self.users.get(qq) if isinstance(self.users.get(qq), dict) else {}
        self.users[qq] = {
            "umo": event.unified_msg_origin,
            "name": name,
            "platform_id": pid,
            "last_seen": _now_ts(),
        }
        _write("users.json", self.users)
        text = (event.message_str or "").strip()
        self_id = str(getattr(event.message_obj, "self_id", "") or "")
        if (self_id and qq == self_id) or not text or text.startswith(("/", "／")) or len(text) > 300:
            return
        scope = _pscope(pid, qq)
        self._record_message(scope, qq, name, text)
        self._maybe_auto_memo(scope, qq, name, text)

    # ---------------- 定时推送 ----------------

    async def _send_group(self, platform_id: str, group_id: str, text: str) -> None:
        session = MessageSession(
            platform_name=platform_id,
            message_type=MessageType.GROUP_MESSAGE,
            session_id=group_id,
        )
        await self.context.send_message(session, MessageChain().message(text))

    async def _target_groups(self, target: str | None = None) -> list[dict]:
        allow = _split_ids(str(self.config.get("target_group_ids", "") or ""))
        groups = list(self.groups)
        if allow:
            groups = [g for g in groups if str(g.get("group_id")) in allow]
        if target:
            groups = [g for g in groups if _gscope(str(g.get("platform_id") or ""), str(g.get("group_id"))) == target]
        return groups

    async def push_group(self, kind: str, target: str | None = None) -> int:
        sent = 0
        seen_texts: set[str] = set()
        for g in await self._target_groups(target):
            scope = _gscope(str(g.get("platform_id") or ""), str(g.get("group_id") or ""))
            prev = self._previous_greeting(scope, kind)
            text = None
            if _cfg_bool(self.config, "llm_generate_enable", True):
                prompt = self._build_group_prompt(kind, scope, prev)
                text = await self._call_llm(prompt, None)
                if text and text in seen_texts:
                    retry = prompt + "\n【注意】刚才别的群已经用了几乎一样的说法，请完全换一个角度和措辞，并结合本群具体信息。"
                    again = await self._call_llm(retry, None)
                    text = again if again and again not in seen_texts else None
                elif text and prev and text.strip() == prev.strip():
                    retry = prompt + "\n【注意】和上次发的内容一样了，请重新写一段不同的。"
                    again = await self._call_llm(retry, None)
                    text = again if again and again.strip() != prev.strip() else None
            if not text:
                text = self._fallback_group(kind, scope)
                if text in seen_texts:
                    text = text + "\n" + ("今天也要好好照顾自己呀。" if kind == "morning" else "今晚好好休息，明天见。")
            seen_texts.add(text)
            try:
                await self._send_group(g["platform_id"], g["group_id"], text)
                self._remember_greeting(scope, kind, text)
                sent += 1
            except Exception as e:
                logger.error(f"[早安晚安] 群 {g.get('group_id')} 推送失败：{e}")
        return sent

    async def push_private(self, kind: str) -> int:
        today = self._clean_memos()
        sent = 0
        seen_texts: set[str] = set()
        for qq, info in list(self.users.items()):
            if not isinstance(info, dict) or not info.get("umo"):
                continue
            pid = str(info.get("platform_id") or "")
            private_scope = _pscope(pid, qq)
            memo_items = [
                v for k, v in today.items()
                if k.rsplit("|", 1)[-1] == qq and k.rsplit("|", 1)[0] in (private_scope, "global")
            ]
            if not memo_items:
                continue
            name = info.get("name") or memo_items[0].get("name") or qq
            memo = "；".join(str(m.get("content", "")) for m in memo_items if m.get("content"))
            text = None
            if _cfg_bool(self.config, "llm_generate_enable", True):
                prompt = self._build_personal_prompt(kind, private_scope, qq, name, False)
                if memo:
                    prompt += f"\n【补充备忘】{memo}"
                text = await self._call_llm(prompt, info.get("umo"))
                if text and text in seen_texts:
                    retry = prompt + "\n【注意】给别人的问候已经用了类似说法，请换一种更贴合这个人的表达。"
                    again = await self._call_llm(retry, info.get("umo"))
                    text = again if again and again not in seen_texts else None
            if not text:
                text = self._fallback_personal(kind, name, memo)
            seen_texts.add(text)
            try:
                await self.context.send_message(info["umo"], MessageChain().message(text))
                sent += 1
            except Exception as e:
                logger.error(f"[早安晚安] 私聊 {qq} 推送失败：{e}")
        return sent

    def _due(self, key: str, enable: bool, hm: str) -> bool:
        if not enable:
            return False
        if _now_hm() != hm.strip():
            return False
        return self.state.get(f"{key}_date") != _today()

    async def _tick(self) -> None:
        self._prune_histories()
        cfg = self.config
        mor_t = str(cfg.get("auto_morning_time", "07:30") or "07:30")
        nig_t = str(cfg.get("auto_night_time", "22:30") or "22:30")

        if self._due("group_morning", _cfg_bool(cfg, "auto_morning_enable", True), mor_t):
            n = await self.push_group("morning")
            self.state["group_morning_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 群早安已推送 {n} 个群")

        if self._due("group_night", _cfg_bool(cfg, "auto_night_enable", True), nig_t):
            n = await self.push_group("night")
            self.state["group_night_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 群晚安已推送 {n} 个群")

        if self._due("private_morning", _cfg_bool(cfg, "private_auto_morning_enable", False), mor_t):
            n = await self.push_private("morning")
            self.state["private_morning_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 私聊早安已推送 {n} 人")

        if self._due("private_night", _cfg_bool(cfg, "private_auto_night_enable", False), nig_t):
            n = await self.push_private("night")
            self.state["private_night_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 私聊晚安已推送 {n} 人")

    async def _scheduler(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[早安晚安] 定时任务异常：{e}")
            await asyncio.sleep(20)

    # ---------------- 页面数据整理 ----------------

    def _all_scopes(self) -> list[dict]:
        out = [{"value": "global", "label": "全局（所有群）", "type": "global"}]
        seen = {"global"}
        for g in self.groups:
            scope = _gscope(str(g.get("platform_id") or ""), str(g.get("group_id") or ""))
            if scope in seen:
                continue
            seen.add(scope)
            out.append({"value": scope, "label": self._scope_label(scope), "type": "group"})
        extra = set()
        for key in list(self.memories.keys()) + list(self.memos.keys()):
            if "|" in str(key):
                extra.add(str(key).rsplit("|", 1)[0])
        for key in self.histories.keys():
            extra.add(str(key))
        for qq, info in self.users.items():
            if isinstance(info, dict) and info.get("umo"):
                pid = str(info.get("platform_id") or "")
                extra.add(_pscope(pid, str(qq)))
        for scope in sorted(extra):
            if scope in seen or not (scope.startswith("g:") or scope.startswith("p:")):
                continue
            seen.add(scope)
            out.append({
                "value": scope,
                "label": self._scope_label(scope),
                "type": "group" if scope.startswith("g:") else "private",
            })
        return out

    def _scope_members(self, scope: str) -> list[dict]:
        members: dict[str, dict] = {}
        for m in self.histories.get(scope) or []:
            if not isinstance(m, dict):
                continue
            uid = str(m.get("uid") or "")
            if not uid:
                continue
            row = members.setdefault(uid, {"qq": uid, "name": m.get("name") or uid, "message_count": 0, "last_seen": 0, "last_text": ""})
            row["message_count"] += 1
            ts = int(m.get("ts") or 0)
            if ts >= row["last_seen"]:
                row["last_seen"] = ts
                row["name"] = m.get("name") or row["name"]
                row["last_text"] = m.get("text") or ""
        today = self._clean_memos()
        for key, item in today.items():
            s, q = key.rsplit("|", 1)
            if s != scope:
                continue
            row = members.setdefault(q, {"qq": q, "name": item.get("name") or q, "message_count": 0, "last_seen": 0, "last_text": ""})
            row["name"] = item.get("name") or row["name"]
        for key, rec in self.memories.items():
            if "|" not in key:
                continue
            s, q = key.rsplit("|", 1)
            if s != scope or not isinstance(rec, dict):
                continue
            row = members.setdefault(q, {"qq": q, "name": rec.get("name") or q, "message_count": 0, "last_seen": 0, "last_text": ""})
            if rec.get("name"):
                row["name"] = rec["name"]
        for q, row in members.items():
            memo = today.get(self._mem_key(scope, q)) or today.get(self._mem_key("global", q))
            row["memo"] = memo.get("content", "") if memo else ""
            rec = self.memories.get(self._mem_key(scope, q))
            row["memories"] = [
                {"index": i, **it} for i, it in enumerate((rec or {}).get("items") or []) if isinstance(it, dict)
            ]
        return sorted(members.values(), key=lambda x: (-x["message_count"], -x["last_seen"], x["qq"]))

    # ---------------- 独立页面接口 ----------------

    async def api_memos(self):
        today = self._clean_memos()
        memos = []
        for key, v in today.items():
            scope = key.rsplit("|", 1)[0]
            memos.append({
                "key": key,
                "qq": v.get("qq") or key.rsplit("|", 1)[-1],
                "name": v.get("name") or v.get("qq") or key.rsplit("|", 1)[-1],
                "content": v.get("content", ""),
                "scope": scope,
                "scope_label": self._scope_label(scope),
                "date": v.get("date", ""),
                "ts": v.get("ts", 0),
            })
        memos.sort(key=lambda x: (-int(x.get("ts") or 0), x["name"]))
        memory_count = sum(len(r.get("items") or []) for r in self.memories.values() if isinstance(r, dict))
        message_count = sum(len(v) for v in self.histories.values() if isinstance(v, list))
        return json_response({
            "date": _today(),
            "memos": memos,
            "group_morning_sent": self.state.get("group_morning_date") == _today(),
            "group_night_sent": self.state.get("group_night_date") == _today(),
            "private_morning_sent": self.state.get("private_morning_date") == _today(),
            "private_night_sent": self.state.get("private_night_date") == _today(),
            "group_count": len(self.groups),
            "user_count": len(self.memories),
            "memory_count": memory_count,
            "message_count": message_count,
            "scopes": self._all_scopes(),
        })

    async def api_memo_add(self):
        body = await request.json(default={})
        qq = str(body.get("qq", "")).strip()
        content = str(body.get("content", "")).strip()
        name = str(body.get("name", "")).strip() or self._lookup_name(str(body.get("scope", "global") or "global"), qq) or qq
        scope = str(body.get("scope", "global") or "global").strip()
        if not qq or not content:
            return json_response({"ok": False, "msg": "QQ号和内容都要填"})
        self._add_memo(scope, qq, name, content)
        if _cfg_bool(self.config, "user_memory_enable", True):
            self._add_memory(scope, qq, name, content, source="网页备忘")
        return json_response({"ok": True})

    async def api_memo_del(self):
        body = await request.json(default={})
        key = str(body.get("key", "") or "").strip()
        if key:
            self.memos.pop(key, None)
            self._save_memos()
            return json_response({"ok": True})
        qq = str(body.get("qq", "")).strip()
        scope = str(body.get("scope", "") or "").strip()
        for k in list(self.memos.keys()):
            s, q = k.rsplit("|", 1)
            if q == qq and (not scope or s == scope):
                self.memos.pop(k, None)
        self._save_memos()
        return json_response({"ok": True})

    async def api_chats(self):
        scope = str(request.query.get("scope", "") or "").strip()
        if scope:
            msgs = [m for m in (self.histories.get(scope) or []) if isinstance(m, dict)]
            limit = 80
            return json_response({
                "scope": scope,
                "label": self._scope_label(scope),
                "type": "group" if scope.startswith("g:") else ("private" if scope.startswith("p:") else "global"),
                "messages": msgs[-limit:],
                "members": self._scope_members(scope),
            })
        conversations = []
        today = self._clean_memos()
        scopes = self._all_scopes()
        for s in scopes:
            if s["value"] == "global":
                continue
            scope_key = s["value"]
            msgs = self.histories.get(scope_key) or []
            members = self._scope_members(scope_key)
            last = max((int(m.get("ts") or 0) for m in msgs if isinstance(m, dict)), default=0)
            memo_n = sum(1 for k in today if k.rsplit("|", 1)[0] == scope_key)
            memory_n = sum(
                len(r.get("items") or []) for k, r in self.memories.items()
                if isinstance(r, dict) and k.rsplit("|", 1)[0] == scope_key
            )
            conversations.append({
                "scope": scope_key,
                "label": s["label"],
                "type": s["type"],
                "message_count": len(msgs),
                "last_active": last,
                "member_count": len(members),
                "memo_count": memo_n,
                "memory_count": memory_n,
            })
        conversations.sort(key=lambda x: (0 if x["type"] == "group" else 1, -x["last_active"], x["scope"]))
        return json_response({"conversations": conversations})

    async def api_users(self):
        scope_filter = str(request.query.get("scope", "") or "").strip()
        today = self._clean_memos()
        rows: dict[str, dict] = {}
        for key, rec in self.memories.items():
            if not isinstance(rec, dict) or "|" not in key:
                continue
            scope, qq = key.rsplit("|", 1)
            if scope_filter and scope != scope_filter:
                continue
            rows[key] = {
                "scope": scope,
                "scope_label": self._scope_label(scope),
                "qq": qq,
                "name": rec.get("name") or qq,
                "memo": "",
                "memories": [{"index": i, **it} for i, it in enumerate(rec.get("items") or []) if isinstance(it, dict)],
                "message_count": 0,
                "last_seen": 0,
            }
        for key, item in today.items():
            scope, qq = key.rsplit("|", 1)
            if scope_filter and scope != scope_filter:
                continue
            row = rows.setdefault(key, {
                "scope": scope, "scope_label": self._scope_label(scope), "qq": qq,
                "name": item.get("name") or qq, "memo": "", "memories": [], "message_count": 0, "last_seen": 0,
            })
            row["memo"] = item.get("content", "")
            row["name"] = item.get("name") or row["name"]
        for scope, msgs in self.histories.items():
            if scope_filter and scope != scope_filter:
                continue
            for m in msgs if isinstance(msgs, list) else []:
                if not isinstance(m, dict):
                    continue
                qq = str(m.get("uid") or "")
                if not qq:
                    continue
                key = self._mem_key(scope, qq)
                row = rows.get(key)
                if not row:
                    continue
                row["message_count"] += 1
                row["last_seen"] = max(row["last_seen"], int(m.get("ts") or 0))
                row["name"] = m.get("name") or row["name"]
        out = sorted(rows.values(), key=lambda x: (-len(x["memories"]), -x["last_seen"], x["qq"]))
        return json_response({"users": out})

    async def api_memory_add(self):
        body = await request.json(default={})
        scope = str(body.get("scope", "") or "").strip()
        qq = str(body.get("qq", "") or "").strip()
        text = str(body.get("text", "") or "").strip()
        if not scope or not qq or not text:
            return json_response({"ok": False, "msg": "作用域、QQ号和记忆内容都要填"})
        name = str(body.get("name", "") or "").strip() or self._lookup_name(scope, qq)
        ok = self._add_memory(scope, qq, name, text, source="网页添加")
        return json_response({"ok": ok, "msg": "" if ok else "这条记忆已经存在"})

    async def api_memory_del(self):
        body = await request.json(default={})
        scope = str(body.get("scope", "") or "").strip()
        qq = str(body.get("qq", "") or "").strip()
        try:
            index = int(body.get("index"))
        except Exception:
            return json_response({"ok": False, "msg": "缺少要删除的记忆编号"})
        key = self._mem_key(scope, qq)
        rec = self.memories.get(key)
        if not isinstance(rec, dict):
            return json_response({"ok": True})
        items = rec.get("items") or []
        if 0 <= index < len(items):
            items.pop(index)
            if items:
                rec["items"] = items
            else:
                self.memories.pop(key, None)
            self._save_memories()
        return json_response({"ok": True})

    async def api_trigger(self):
        kind = str(request.query.get("kind", "morning") or "morning")
        scope = str(request.query.get("scope", "group") or "group")
        target = str(request.query.get("target", "") or "")
        if kind not in ("morning", "night"):
            return json_response({"ok": False, "msg": "kind 只能是 morning 或 night"})
        if scope == "group":
            n = await self.push_group(kind, target or None)
        else:
            n = await self.push_private(kind)
        return json_response({"ok": True, "sent": n})

    async def terminate(self):
        if self._task:
            self._task.cancel()
            self._task = None