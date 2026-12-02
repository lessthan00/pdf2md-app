"""纯文本小工具：页码范围解析、体积/耗时格式化。

这里刻意不依赖任何第三方库，GUI 打包进 exe 的体积才是最小的。
"""

from __future__ import annotations

import re

MAX_PAGES = 20000  # 防御性上限，避免手误输入 "1-99999999" 把内存吃满

_SPEC_TOKEN = re.compile(r"^\s*(\d+)\s*(?:[-~–—]\s*(\d+)\s*)?$")


def parse_page_spec(spec: str) -> list[tuple[int, int]]:
    """把 "1-5,8" 解析成 1 基闭区间的列表 [(1, 5), (8, 8)]。

    空串表示"全部页"，返回空列表。非法输入抛 ValueError，消息直接给人看。
    """
    text = (spec or "").strip()
    if not text:
        return []

    ranges: list[tuple[int, int]] = []
    for token in re.split(r"[,，;；\s]+", text):
        if not token:
            continue
        match = _SPEC_TOKEN.match(token)
        if not match:
            raise ValueError(f"看不懂 “{token}”，只支持 1-5、8 这种写法")
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else start
        if start < 1 or end < 1:
            raise ValueError("页码从 1 开始")
        if start > end:
            raise ValueError(f"“{token}” 的起始页比结束页大")
        if end - start + 1 > MAX_PAGES or end > MAX_PAGES:
            raise ValueError(f"页码太大（上限 {MAX_PAGES}）")
        ranges.append((start, end))

    ranges.sort()
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def pages_to_marker(ranges: list[tuple[int, int]]) -> list[int]:
    """转成 marker 的 page_range：0 基、扁平、升序去重。空列表 = 全部页。"""
    pages: list[int] = []
    for start, end in ranges:
        pages.extend(range(start - 1, end))
    return sorted(set(pages))


def pages_text(ranges: list[tuple[int, int]]) -> str:
    """把区间列表还原成 "1-5,8" 这种紧凑写法（用于日志）。"""
    parts = []
    for start, end in ranges:
        parts.append(str(start) if start == end else f"{start}-{end}")
    return ",".join(parts)


def human_size(num: float | int | None) -> str:
    if not num:
        return "0 B"
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def human_duration(seconds: float | int | None) -> str:
    total = int(round(float(seconds or 0)))
    if total <= 0:
        return "-"
    if total < 60:
        return f"{total} 秒"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {secs:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


def shorten(text: str, limit: int = 60) -> str:
    """日志/状态栏用的截断，留一个省略号。"""
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"
