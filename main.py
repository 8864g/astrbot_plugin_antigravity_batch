import asyncio
import re
import time

from aiohttp import web
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

from .bridge import create_bridge
from .configuration import bounded, read_groups
from .onebot import QQAdapter
from .service import ReportService
from .storage import JobStore


PLUGIN = "astrbot_plugin_antigravity_batch"
KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")


class AntigravityBatch(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.groups = read_groups(config)
        self.service = None
        self.runner = None
        self.store = None
        self.task = None

    async def initialize(self):
        if not self.config.get("enabled", False):
            return
        worker_key = self.config.get("worker_key", "")
        admin_key = self.config.get("admin_key", "")
        if not KEY.fullmatch(worker_key) or not KEY.fullmatch(admin_key) or worker_key == admin_key:
            raise ValueError("请为工作器和管理页分别设置独立的随机密钥（32 到 128 字符）。")
        if not str(self.config.get("question_prefix", "提问：")).strip():
            raise ValueError("提问前缀不能为空。")
        port = bounded(self.config.get("bridge_port", 8768), 1025, 65535, "后台连接端口")
        timeout = bounded(self.config.get("timeout_seconds", 600), 30, 3600, "最长制作时间")
        keep_days = bounded(self.config.get("keep_days", 30), 0, 3650, "报告保留天数")
        path = StarTools.get_data_dir(PLUGIN)
        path.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(path / "jobs.sqlite3")
        self.service = ReportService(
            self.store, QQAdapter(self.context), self.groups, path,
            timeout, keep_days, logger,
        )
        self.runner = web.AppRunner(create_bridge(self.service, worker_key, admin_key), access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner, "127.0.0.1", port).start()
        except Exception:
            await self.terminate()
            raise
        self.task = asyncio.create_task(self.service.run(), name=PLUGIN)

    async def terminate(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.runner:
            await self.runner.cleanup()
            self.runner = None
        if self.store:
            self.store.close()
            self.store = None
        self.service = None

    def settings_for(self, event: AstrMessageEvent):
        group = str(event.get_group_id() or "")
        settings = self.groups.get(int(group)) if group.isdecimal() else None
        return settings if settings and settings.platform == event.get_platform_id() else None

    async def submit_question(self, event: AstrMessageEvent, text: str):
        settings = self.settings_for(event)
        if not settings or not self.store:
            return None
        text = text.strip()
        if not text:
            return "请在提问指令后写出问题。"
        if len(text) > settings.max_chars:
            return f"这条问题超过 {settings.max_chars} 字，缩短后再提交。"
        ident = str(event.message_obj.message_id or "")
        if not ident:
            return "这条消息缺少编号，暂未收录。"
        now = int(time.time())
        if not self.store.question(settings.group_id, ident, text, now):
            return None
        if not self.store.paused() and self.store.batch(settings, now):
            return "问题已收录，本批已排队制作。"
        return f"问题已收录，当前有 {self.store.pending(settings.group_id)} 条待处理。"

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def collect(self, event: AstrMessageEvent):
        prefix = self.config.get("question_prefix", "提问：")
        if not prefix or not event.message_str.startswith(prefix) or not self.settings_for(event):
            return
        if not self.store:
            return
        answer = await self.submit_question(event, event.message_str[len(prefix):])
        event.stop_event()
        if answer:
            yield event.plain_result(answer)

    @filter.command("agsubmit")
    async def submit(self, event: AstrMessageEvent):
        """将本条文本加入反重力报告，例如 /agsubmit 为什么需要备份？"""
        parts = event.message_str.split(maxsplit=1)
        result = await self.submit_question(event, parts[1] if len(parts) > 1 else "")
        if result:
            yield event.plain_result(result)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("agbatch")
    async def manage(self, event: AstrMessageEvent):
        """管理本群报告。支持 status、run、pause、resume 和 history。"""
        settings = self.settings_for(event)
        if not self.service or not settings:
            yield event.plain_result("本群尚未启用批量问答。")
            return
        args = event.message_str.split()[1:]
        action = args[0].lower() if args else "status"
        if action == "run":
            ident = self.store.batch(settings, int(time.time()), force=True)
            reply = f"批次 {ident} 已入队。" if ident else "当前没有待处理问题。"
        elif action in ("pause", "resume"):
            self.store.set_pause(action == "pause")
            reply = "报告调度已暂停。" if action == "pause" else "报告调度已恢复。"
        elif action == "history" and len(args) == 3:
            try:
                ident, inserted = await self.service.enqueue_history(settings.group_id, args[1], args[2])
                reply = ("指定区间没有可整理的群消息。" if ident is None
                         else f"群聊整理批次 {ident}{' 已入队。' if inserted else ' 已存在。'}")
            except ValueError:
                reply = "请填写已结束的北京时间区间，例如 YYYY-MM-DDTHH:MM YYYY-MM-DDTHH:MM。"
            except RuntimeError as exc:
                reply = str(exc)
            except Exception as exc:
                logger.warning("读取 QQ 历史失败 (%s)", type(exc).__name__)
                reply = "暂时无法读取 QQ 群历史，请检查机器人的 OneBot 连接。"
        elif action == "status":
            entries = self.store.recent(settings.group_id)
            latest = entries[0]["state"] if entries else "暂无"
            reply = f"待处理 {self.store.pending(settings.group_id)} 条。最近批次 {latest}。"
            if self.store.paused():
                reply += " 调度已暂停。"
        else:
            reply = "/agbatch status | run | pause | resume | history 开始ISO时间 结束ISO时间"
        yield event.plain_result(reply)
