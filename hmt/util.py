from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

_DATE_RE = re.compile(r"(\d{4})\s*[-/.年]?\s*(\d{1,2})\s*[-/.月]?\s*(\d{1,2})")

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)(?::([\w-]+))?\}\}")


def parse_date(value: Any) -> Optional[str]:
    """把常见的日期写法统一成 YYYY-MM-DD，认不出来返回 None。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # 10 位秒 / 13 位毫秒时间戳；8 位数字按 yyyymmdd 处理
        text = str(int(value))
        if len(text) == 8 and text.startswith(("19", "20")):
            value = text
        else:
            ts = float(value)
            if ts > 1e12:
                ts /= 1000.0
            try:
                return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
            except (OverflowError, OSError, ValueError):
                return None
    text = str(value).strip()
    if not text:
        return None
    m = _DATE_RE.search(text)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def resolve_path(obj: Any, path: str) -> Any:
    """按点号路径取值，支持 data.list[0].name 这种写法。

    空字符串或 "@" 表示对象本身。取不到返回 None。
    """
    if path is None:
        return None
    path = str(path).strip()
    if path in ("", "@"):
        return obj
    cur = obj
    for token in path.split("."):
        if not token:
            continue
        name, _, index = token.partition("[")
        if name:
            if isinstance(cur, dict):
                cur = cur.get(name)
            elif isinstance(cur, list):
                try:
                    cur = cur[int(name)]
                except (ValueError, IndexError):
                    return None
            else:
                return None
        if index:
            try:
                i = int(index.rstrip("]"))
            except ValueError:
                return None
            if isinstance(cur, list) and -len(cur) <= i < len(cur):
                cur = cur[i]
            else:
                return None
    return cur


def to_int(value: Any) -> Optional[int]:
    """把 3 / "3" / "3人" / "有" / "约满" 之类转成整数。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text in ("有", "可约", "充足", "yes", "Y", "y", "是"):
        return 1
    if text in ("无", "约满", "不可约", "no", "N", "n", "否", "停诊"):
        return 0
    m = re.search(r"-?\d+", text.replace(",", ""))
    return int(m.group()) if m else None


def format_date(value: str, fmt: str) -> str:
    """把 ISO 日期转成接口要求的格式。认不出来就原样返回。"""
    if not fmt:
        return value
    try:
        d = datetime.strptime(str(value), "%Y-%m-%d").date()
    except ValueError:
        return value
    if fmt in ("slash", "ymd_slash"):
        return d.strftime("%Y/%m/%d")
    if fmt in ("compact", "ymd"):
        return d.strftime("%Y%m%d")
    if fmt in ("cn", "chinese"):
        return f"{d.year}年{d.month}月{d.day}日"
    if fmt in ("ms", "timestamp"):
        return str(int(datetime(d.year, d.month, d.day).timestamp() * 1000))
    if fmt in ("s", "seconds"):
        return str(int(datetime(d.year, d.month, d.day).timestamp()))
    return value


def render(template: str, mapping: dict, url: bool = False) -> str:
    """替换 {{date}} / {{dept_id}} 这类占位符。

    日期支持格式后缀：{{date:slash}} -> 2026/12/01，{{date:compact}} -> 20261201，
    {{date:cn}} -> 2026年12月1日，{{date:ms}} -> 毫秒时间戳。
    url=True 时对值做百分号编码。
    """
    if not isinstance(template, str):
        return template

    def repl(m: re.Match) -> str:
        key = m.group(1)
        fmt = m.group(2) or ""
        value = mapping.get(key, "")
        value = "" if value is None else str(value)
        if fmt:
            value = format_date(value, fmt)
        if url:
            from urllib.parse import quote

            return quote(value, safe="")
        return value

    return _PLACEHOLDER_RE.sub(repl, template)


def render_obj(obj: Any, mapping: dict) -> Any:
    if isinstance(obj, dict):
        return {k: render_obj(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render_obj(v, mapping) for v in obj]
    if isinstance(obj, str):
        return render(obj, mapping)
    return obj


def combine_period(period: Any, start: Any, end: Any) -> str:
    start_s = str(start).strip() if start not in (None, "") else ""
    end_s = str(end).strip() if end not in (None, "") else ""
    if start_s and end_s:
        return f"{start_s}-{end_s}"
    if start_s:
        return start_s
    return str(period).strip() if period not in (None, "") else ""


_EXPERT_HINTS = ("专家", "特需", "主任", "副主任", "高级")
_NON_EXPERT_HINTS = ("普通", "专科")


def looks_expert(text: Any) -> bool:
    """从门诊类型/时段名判断是不是专家类号源。"""
    value = str(text or "")
    if any(h in value for h in _NON_EXPERT_HINTS):
        return False
    return any(h in value for h in _EXPERT_HINTS)


def mask(secret: str, keep: int = 4) -> str:
    if not secret:
        return ""
    if len(secret) <= keep * 2:
        return "*" * len(secret)
    return secret[:keep] + "*" * (len(secret) - keep * 2) + secret[-keep:]
