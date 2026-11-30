import asyncio
import time
from pathlib import Path
from typing import Any

from .configuration import GroupSettings, parse_window
from .onebot import QQAdapter
from .storage import JobStore


class ReportService:
    def __init__(self, store: JobStore, qq: QQAdapter, groups: dict[int, GroupSettings],
                 directory: Path, timeout: int, keep_days: int, log: Any):
        self.store, self.qq, self.groups = store, qq, groups
        self.directory, self.timeout, self.keep_days, self.log = directory, timeout, keep_days, log
        self.archive = directory / "reports"
        self.archive.mkdir(exist_ok=True)
        self._pruned_at = 0
        self.worker_seen = 0

    async def enqueue_history(self, group: int, start: str, end: str) -> tuple[str | None, bool]:
        settings = self.groups[group]
        lo, hi = parse_window(start, end)
        known = self.store.existing(f"history:{group}:{lo}:{hi}")
        if known:
            return known, False
        rows = await self.qq.history(settings.platform, group, lo, hi)
        if not rows:
            return None, False
        known = self.store.existing(f"history:{group}:{lo}:{hi}")
        if known:
            return known, False
        return self.store.history(settings, rows, lo, hi, int(time.time())), True

    async def tick(self) -> None:
        now = int(time.time())
        self.store.expire(now, self.timeout)
        if self.keep_days and now - self._pruned_at >= 3600:
            for ident in self.store.prune(now - 86400 * self.keep_days):
                for extension in (".docx", ".zip", ".txt"):
                    (self.archive / f"{ident}{extension}").unlink(missing_ok=True)
            self._pruned_at = now
        if self.store.paused():
            return
        for settings in self.groups.values():
            self.store.batch(settings, now)
        row = self.store.next_state("ready")
        if row:
            group = self.groups.get(row["group_id"])
            if not group or group.platform != row["platform"]:
                self.store.mark(row["id"], "ready", "failed", "该群或平台已从配置中移除，报告仍可下载。")
            else:
                await self.deliver(row)

    async def deliver(self, row: Any) -> None:
        ident, name = row["id"], row["filename"]
        path = self.archive / name
        if not path.is_file():
            self.store.mark(ident, "ready", "failed", "归档文件缺失。")
            return
        if not self.store.mark(ident, "ready", "sending"):
            return
        try:
            await self.qq.send_report(row["platform"], row["group_id"], path, self.delivery_name(row))
        except asyncio.CancelledError:
            self.store.mark(ident, "sending", "uncertain", "发送时服务中断，请先核对群文件。")
            raise
        except Exception as exc:
            self.store.mark(ident, "sending", "uncertain", "QQ 发送未能确认，请先核对群文件。")
            self.log.warning("报告 %s 交付未确认 (%s)", ident, type(exc).__name__)
        else:
            self.store.mark(ident, "sending", "sent")

    @staticmethod
    def delivery_name(row: Any) -> str:
        label = "群聊纪要" if row["kind"] == "history" else "批量问答"
        return f"{label}-{row['id']}{Path(row['filename']).suffix}"

    async def confirm_delivery(self, row: Any) -> bool:
        if row["state"] == "sent":
            return True
        if row["state"] != "uncertain" or not row["filename"]:
            return False
        found = await self.qq.report_exists(row["platform"], row["group_id"], self.delivery_name(row))
        if found:
            self.store.mark(row["id"], "uncertain", "sent")
        return found

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:
                self.log.error("批量问答调度失败 (%s)", type(exc).__name__)
            await asyncio.sleep(3)
