# -*- coding: utf-8 -*-
"""我会道早安晚安：@机器人发 /早安 /晚安，交给模型生成问候，并带上当日备忘。"""

import asyncio
import json
import os
from datetime import datetime

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.platform import MessageSession, MessageType
from astrbot.api.star import Context, Star
from astrbot.api.util import get_astrbot_plugin_data_path
from astrbot.api.web import json_response, request

PLUGIN_NAME = "astrbot_plugin_morning_night"
DATA = ""


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_hm() -> str:
    return datetime.now().strftime("%H:%M")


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


class MorningNight(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        global DATA
        DATA = os.path.join(str(get_astrbot_plugin_data_path()), PLUGIN_NAME)
        os.makedirs(DATA, exist_ok=True)
        self.memos = self._clean_memos(_read("memos.json", {}))
        self.state = _read("state.json", {})
        self.groups = _read("groups.json", [])
        self.users = _read("users.json", {})
        context.register_web_api(f"/{PLUGIN_NAME}/memos", self.api_memos, ["GET"], "今日备忘列表")
        context.register_web_api(f"/{PLUGIN_NAME}/memo_add", self.api_memo_add, ["POST"], "新增备忘")
        context.register_web_api(f"/{PLUGIN_NAME}/memo_del", self.api_memo_del, ["POST"], "删除备忘")
        context.register_web_api(f"/{PLUGIN_NAME}/trigger", self.api_trigger, ["GET", "POST"], "手动推送")
        self._task: asyncio.Task | None = None
        try:
            self._task = asyncio.get_running_loop().create_task(self._scheduler())
        except RuntimeError:
            self._task = None
        logger.info("[早安晚安] 插件已加载")

    # ---------------- 基础存储 ----------------

    def _clean_memos(self, memos: dict) -> dict:
        today = _today()
        clean = {k: v for k, v in memos.items() if v.get("date") == today}
        if len(clean) != len(memos):
            _write("memos.json", clean)
        return clean

    def _save_memos(self) -> None:
        _write("memos.json", self.memos)

    def _is_admin(self, event: AstrMessageEvent) -> bool:
        admins = _split_ids(str(self.config.get("admin_qqs", "") or ""))
        if admins:
            return str(event.get_sender_id()) in admins
        try:
            return bool(event.is_admin())
        except Exception:
            return False

    # ---------------- 触发校验 ----------------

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

    async def _generate(self, prompt: str, umo: str | None) -> str:
        pid = await self._provider_id(umo)
        if not pid:
            return "没有找到可用的对话模型，请先在 WebUI 里配置模型提供商。"
        system_prompt = None
        if bool(self.config.get("inject_persona", True)):
            system_prompt = await self._persona_prompt(umo)
        try:
            resp = await self.context.llm_generate(
                chat_provider_id=pid, prompt=prompt, system_prompt=system_prompt
            )
            text = (resp.completion_text or "").strip()
            return text or "模型没有返回内容，稍后再试试。"
        except Exception as e:
            logger.error(f"[早安晚安] 模型调用失败：{e}")
            return "问候生成失败了，请稍后再试。"

    def _prompt(self, kind: str, memo_lines: list[str], nickname: str | None = None) -> str:
        default = (
            "你是亲切的群机器人，生成简短早安问候。有多条用户备忘时简洁汇总，不要长篇大论。"
            if kind == "morning"
            else "你是亲切的群机器人，生成简短晚安问候。有多条用户备忘时简洁汇总，不要长篇大论。"
        )
        base = str(self.config.get(f"prompt_{kind}", "") or "").strip() or default
        lines = [base]
        if nickname:
            lines.append(f"称呼：{nickname}")
        if memo_lines:
            lines.append("今天的备忘（真实信息，自然带进去，不要逐条罗列）：")
            lines.extend(memo_lines)
            lines.append("要求：一条消息说完，最多三句，总字数不超过80字，不要分人分段，不要用列表。")
        else:
            lines.append("要求：一条消息，最多两句，直接给出问候，不要多余的客套和解释。")
        return "\n".join(lines)

    def _memo_lines(self, limit: int) -> list[str]:
        today = self._clean_memos(self.memos)
        self.memos = today
        lines = []
        for qq, item in list(today.items())[:limit]:
            name = item.get("name") or qq
            lines.append(f"- {name}：{item.get('content', '')}")
        return lines

    # ---------------- 指令 ----------------

    @filter.command("早安")
    async def cmd_morning(self, event: AstrMessageEvent):
        """向机器人说早安，模型会结合你今天的备忘来问候。"""
        if not self._at_me(event):
            yield event.plain_result("要 @我 之后再说 /早安 哦～")
            return
        qq = str(event.get_sender_id())
        name = event.get_sender_name()
        memo = self.memos.get(qq, {}).get("content", "")
        lines = [f"- {name}：{memo}"] if memo else []
        text = await self._generate(self._prompt("morning", lines, name), event.unified_msg_origin)
        yield event.plain_result(text)

    @filter.command("晚安")
    async def cmd_night(self, event: AstrMessageEvent):
        """向机器人说晚安，模型会结合你今天的备忘来关心你。"""
        if not self._at_me(event):
            yield event.plain_result("要 @我 之后再说 /晚安 哦～")
            return
        qq = str(event.get_sender_id())
        name = event.get_sender_name()
        memo = self.memos.get(qq, {}).get("content", "")
        lines = [f"- {name}：{memo}"] if memo else []
        text = await self._generate(self._prompt("night", lines, name), event.unified_msg_origin)
        yield event.plain_result(text)

    @filter.command("添加备忘")
    async def cmd_add_memo(self, event: AstrMessageEvent):
        """管理员：/添加备忘 QQ号 内容"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员可以操作备忘。")
            return
        target, content = self._args(event, 1)
        if not target or not content:
            yield event.plain_result("格式：/添加备忘 QQ号 内容")
            return
        self.memos[target] = {"date": _today(), "name": target, "content": content.strip()}
        self._save_memos()
        yield event.plain_result(f"已记录 {target} 的备忘：{content.strip()}")

    @filter.command("查看备忘")
    async def cmd_show_memo(self, event: AstrMessageEvent):
        """管理员：/查看备忘 或 /查看备忘 QQ号"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员可以操作备忘。")
            return
        today = self._clean_memos(self.memos)
        self.memos = today
        target, _ = self._args(event, 1)
        if target:
            item = today.get(target)
            if not item:
                yield event.plain_result(f"{target} 今天没有备忘。")
            else:
                yield event.plain_result(f"{target} 今天的备忘：{item.get('content', '')}")
            return
        if not today:
            yield event.plain_result("今天还没有任何备忘。")
            return
        lines = [f"{k}（{v.get('content', '')}）" for k, v in today.items()]
        yield event.plain_result("今日备忘：\n" + "\n".join(lines))

    @filter.command("清除备忘")
    async def cmd_del_memo(self, event: AstrMessageEvent):
        """管理员：/清除备忘 QQ号"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员可以操作备忘。")
            return
        target, _ = self._args(event, 1)
        if not target:
            yield event.plain_result("格式：/清除备忘 QQ号")
            return
        if target in self.memos:
            self.memos.pop(target, None)
            self._save_memos()
            yield event.plain_result(f"已清除 {target} 的备忘。")
        else:
            yield event.plain_result(f"{target} 今天没有备忘。")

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

    # ---------------- 记录群与私聊会话 ----------------

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def record_group(self, event: AstrMessageEvent):
        """记录收到过消息的群，供全群推送使用。"""
        gid = str(event.get_group_id() or "")
        if not gid:
            return
        pid = event.get_platform_id()
        for g in self.groups:
            if g.get("group_id") == gid and g.get("platform_id") == pid:
                return
        self.groups.append({"platform_id": pid, "group_id": gid})
        _write("groups.json", self.groups)

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def record_user(self, event: AstrMessageEvent):
        """记录私聊过机器人的人，供私聊推送使用。"""
        qq = str(event.get_sender_id())
        self.users[qq] = {
            "umo": event.unified_msg_origin,
            "name": event.get_sender_name(),
        }
        _write("users.json", self.users)

    # ---------------- 定时推送 ----------------

    async def _send_group(self, platform_id: str, group_id: str, text: str) -> None:
        session = MessageSession(
            platform_name=platform_id,
            message_type=MessageType.GROUP_MESSAGE,
            session_id=group_id,
        )
        await self.context.send_message(session, MessageChain().message(text))

    async def _target_groups(self) -> list[dict]:
        allow = _split_ids(str(self.config.get("target_group_ids", "") or ""))
        if not allow:
            return list(self.groups)
        return [g for g in self.groups if str(g.get("group_id")) in allow]

    async def push_group(self, kind: str) -> int:
        limit = 8  # 群人多时强制收敛条数，避免刷屏
        lines = self._memo_lines(limit)
        text = await self._generate(self._prompt(kind, lines), None)
        sent = 0
        for g in await self._target_groups():
            try:
                await self._send_group(g["platform_id"], g["group_id"], text)
                sent += 1
            except Exception as e:
                logger.error(f"[早安晚安] 群 {g.get('group_id')} 推送失败：{e}")
        return sent

    async def push_private(self, kind: str) -> int:
        today = self._clean_memos(self.memos)
        self.memos = today
        sent = 0
        for qq, item in today.items():
            info = self.users.get(qq)
            if not info or not info.get("umo"):
                continue
            name = info.get("name") or item.get("name") or qq
            lines = [f"- {name}：{item.get('content', '')}"]
            text = await self._generate(self._prompt(kind, lines, name), info.get("umo"))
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
        cfg = self.config
        mor_t = str(cfg.get("auto_morning_time", "07:30") or "07:30")
        nig_t = str(cfg.get("auto_night_time", "22:30") or "22:30")

        if self._due("group_morning", bool(cfg.get("auto_morning_enable", True)), mor_t):
            n = await self.push_group("morning")
            self.state["group_morning_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 群早安已推送 {n} 个群")

        if self._due("group_night", bool(cfg.get("auto_night_enable", True)), nig_t):
            n = await self.push_group("night")
            self.state["group_night_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 群晚安已推送 {n} 个群")

        if self._due("private_morning", bool(cfg.get("private_auto_morning_enable", False)), mor_t):
            n = await self.push_private("morning")
            self.state["private_morning_date"] = _today()
            _write("state.json", self.state)
            logger.info(f"[早安晚安] 私聊早安已推送 {n} 人")

        if self._due("private_night", bool(cfg.get("private_auto_night_enable", False)), nig_t):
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

    # ---------------- 独立页面接口 ----------------

    async def api_memos(self):
        today = self._clean_memos(self.memos)
        self.memos = today
        return json_response({
            "date": _today(),
            "memos": [{"qq": k, **v} for k, v in today.items()],
            "group_morning_sent": self.state.get("group_morning_date") == _today(),
            "group_night_sent": self.state.get("group_night_date") == _today(),
            "private_morning_sent": self.state.get("private_morning_date") == _today(),
            "private_night_sent": self.state.get("private_night_date") == _today(),
            "group_count": len(self.groups),
        })

    async def api_memo_add(self):
        body = await request.json(default={})
        qq = str(body.get("qq", "")).strip()
        content = str(body.get("content", "")).strip()
        name = str(body.get("name", "")).strip() or qq
        if not qq or not content:
            return json_response({"ok": False, "msg": "QQ号和内容都要填"})
        self.memos[qq] = {"date": _today(), "name": name, "content": content}
        self._save_memos()
        return json_response({"ok": True})

    async def api_memo_del(self):
        body = await request.json(default={})
        qq = str(body.get("qq", "")).strip()
        if qq in self.memos:
            self.memos.pop(qq, None)
            self._save_memos()
        return json_response({"ok": True})

    async def api_trigger(self):
        kind = str(request.query.get("kind", "morning") or "morning")
        scope = str(request.query.get("scope", "group") or "group")
        if kind not in ("morning", "night"):
            return json_response({"ok": False, "msg": "kind 只能是 morning 或 night"})
        n = await (self.push_group(kind) if scope == "group" else self.push_private(kind))
        return json_response({"ok": True, "sent": n})

    async def terminate(self):
        if self._task:
            self._task.cancel()
            self._task = None
