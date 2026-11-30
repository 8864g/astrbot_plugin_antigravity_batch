from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


BEIJING = timezone(timedelta(hours=8))
DEFAULT_PROMPT = (
    "回答本批次的全部问题，或按主题梳理提供的群聊记录，设计并制作一份简体中文 Word 报告。"
    "首页列出标题、日期、批次编号和条目数。逐题回答并保留原题；群聊纪要区分原话、结论和待确认事项。"
)
MAX_PROMPT = 12000
MAX_GROUP_INPUT = 40000


@dataclass(frozen=True)
class GroupSettings:
    group_id: int
    platform: str
    period: int
    max_items: int
    max_chars: int
    prompt: str


def read_groups(config: dict[str, Any]) -> dict[int, GroupSettings]:
    groups = {}
    for source in config.get("groups", []):
        group_id = str(source.get("group_id", "")).strip()
        if not group_id:
            continue
        if not group_id.isascii() or not group_id.isdecimal() or not 10000 <= int(group_id) < 2**63:
            raise ValueError("QQ群号必须为有效的数字。")
        code = int(group_id)
        if code in groups:
            raise ValueError("同一个群不能配置两次。")
        prompt = source.get("report_prompt") or DEFAULT_PROMPT
        if not isinstance(prompt, str) or len(prompt) > MAX_PROMPT:
            raise ValueError("报告制作提示词过长。")
        platform = str(source.get("platform_id", "")).strip()
        if not platform:
            raise ValueError("请配置群对应的 AstrBot 平台实例 ID。")
        groups[code] = GroupSettings(
            code, platform,
            60 * bounded(source.get("period_minutes", 30), 1, 1440, "收集周期"),
            bounded(source.get("max_items", 20), 1, 100, "每批条数"),
            bounded(source.get("max_chars", 16000), 200, MAX_GROUP_INPUT, "每批字数"),
            prompt,
        )
    return groups


def bounded(value: Any, low: int, high: int, label: str) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是整数。") from None
    if not low <= result <= high:
        raise ValueError(f"{label}必须在 {low} 到 {high} 之间。")
    return result


def parse_window(start: str, end: str) -> tuple[int, int]:
    def stamp(value: str) -> int:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=BEIJING)
        return int(parsed.timestamp())

    start_seconds, end_seconds = stamp(start), stamp(end)
    if not 0 < end_seconds - start_seconds <= 24 * 3600:
        raise ValueError("结束时间应晚于开始时间，区间最多 24 小时。")
    if end_seconds > int(datetime.now(BEIJING).timestamp()):
        raise ValueError("结束时间还有待到达。")
    return start_seconds, end_seconds
