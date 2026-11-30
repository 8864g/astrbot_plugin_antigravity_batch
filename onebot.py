import asyncio
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .configuration import BEIJING, MAX_GROUP_INPUT


MEDIA = {"image": "图片", "record": "语音", "video": "视频", "file": "文件", "forward": "转发", "face": "表情"}
PAGE_SIZE = 50
MAX_PAGES = 30


def message_text(message: dict[str, Any]) -> str:
    parts = message.get("message")
    if not isinstance(parts, list):
        text = parts if isinstance(parts, str) else message.get("raw_message", "")
        return re.sub(r"\[CQ:[^\]]+\]", "[非文本消息]", str(text)).strip()
    text = []
    for segment in parts:
        kind = segment.get("type")
        if kind == "text":
            text.append(str(segment.get("data", {}).get("text", "")))
        elif kind in MEDIA:
            text.append(f"[{MEDIA[kind]}，未读取内容]")
        elif kind in ("reply", "at"):
            text.append("[引用]" if kind == "reply" else "[@]")
    return "".join(text).strip()


class QQAdapter:
    def __init__(self, context: Any):
        self.context = context

    async def call(self, platform: str, action: str, **params: Any) -> Any:
        adapter = self.context.get_platform_inst(platform)
        if adapter is None or adapter.meta().name != "aiocqhttp":
            raise RuntimeError("找不到配置的 OneBot QQ 平台实例。")
        client = adapter.get_client() if hasattr(adapter, "get_client") else adapter.bot
        return await asyncio.wait_for(client.call_action(action, **params), timeout=35)

    async def history(self, platform: str, group: int, start: int, end: int) -> list[dict[str, str]]:
        async def page(anchor: str | int | None = None, reverse: bool = True) -> list[dict]:
            options = {"group_id": group, "count": PAGE_SIZE, "reverseOrder": reverse}
            if anchor is not None:
                options["message_seq"] = str(anchor)
            result = await self.call(platform, "get_group_msg_history", **options)
            if not isinstance(result, dict) or not isinstance(result.get("messages"), list):
                raise RuntimeError("OneBot 没有返回有效的历史记录。")
            return sorted(result["messages"], key=lambda message: int(message["time"]))

        batch = await page()
        if not batch:
            return []
        selected = {}
        for _ in range(MAX_PAGES):
            for message in batch:
                stamp = int(message["time"])
                if not start <= stamp < end or int(message.get("group_id") or group) != group:
                    continue
                ident = message.get("message_id")
                if ident is None:
                    raise RuntimeError("历史记录缺少消息编号，无法可靠去重。")
                selected[str(ident)] = message
            oldest = batch[0]
            oldest_time = int(oldest["time"])
            if oldest_time < start:
                break
            anchor = oldest.get("message_id")
            if anchor is None:
                raise RuntimeError("OneBot 历史记录缺少分页锚点。")
            earlier = await page(anchor)
            if not earlier or int(earlier[0]["time"]) >= oldest_time:
                reverse = await page(anchor, False)
                if reverse and int(reverse[0]["time"]) < oldest_time:
                    earlier = reverse
                elif len(batch) < PAGE_SIZE and not any(int(row["time"]) < oldest_time for row in earlier):
                    break
                else:
                    raise RuntimeError("OneBot 无法继续向前翻页，暂未生成可能缺漏的报告。")
            batch = earlier
        else:
            raise RuntimeError("历史回溯达到分页上限，请缩短区间。")

        names, items, total = {}, [], 0
        for message in sorted(selected.values(), key=lambda row: int(row["time"])):
            text = message_text(message)
            if not text:
                continue
            total += len(text)
            if total > MAX_GROUP_INPUT:
                raise RuntimeError("这个时间段的文本超过报告容量，请缩短时间段。")
            uid = str(message.get("user_id") or message.get("sender", {}).get("user_id") or "unknown")
            speaker = names.setdefault(uid, f"群成员 {len(names) + 1}")
            stamp = datetime.fromtimestamp(int(message["time"]), BEIJING).strftime("%H:%M:%S")
            items.append({"time": stamp, "speaker": speaker, "text": text})
        return items

    async def send_report(self, platform: str, group: int, path: Path, name: str) -> None:
        result = await self.call(platform, "upload_group_file", group_id=group, file=str(path), name=name)
        if isinstance(result, dict) and (result.get("file_id") or result.get("fileId")):
            return
        if not await self.report_exists(platform, group, name):
            raise RuntimeError("QQ 未返回可核对的文件回执。")

    async def report_exists(self, platform: str, group: int, name: str) -> bool:
        listing = await self.call(platform, "get_group_root_files", group_id=group)
        return isinstance(listing, dict) and any(
            item.get("file_name") == name for item in listing.get("files", [])
        )
