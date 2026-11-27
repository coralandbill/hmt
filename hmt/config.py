from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from .util import parse_date


class ConfigError(Exception):
    pass


@dataclass
class PollConfig:
    interval_seconds: int = 120
    jitter_seconds: int = 20
    burst_interval_seconds: int = 15
    burst_window_minutes: int = 10
    burst_times: List[str] = field(default_factory=lambda: ["18:30", "20:00"])
    active_hours: List[str] = field(default_factory=lambda: ["07:00", "23:30"])
    timeout_seconds: int = 15


@dataclass
class NotifyConfig:
    channel: str = "stdout"  # stdout | serverchan | pushplus | wecom | macos
    repeat_minutes: int = 30
    serverchan_sendkey: str = ""
    pushplus_token: str = ""
    wecom_webhook: str = ""


@dataclass
class Target:
    hospital: str
    department: str
    enabled: bool = True
    campus: str = ""
    hospital_code: str = ""
    dept_id: str = ""
    adapter: str = "generic"
    profile: str = ""
    dates: List[str] = field(default_factory=list)
    date_start: str = ""
    date_end: str = ""
    doctor: str = ""
    booking_mode: str = "appointment"
    include_expert: bool = True
    price_min: float = 0.0
    price_max: float = 0.0
    window_days: int = 0

    @property
    def display(self) -> str:
        return f"{self.hospital}/{self.department}"


@dataclass
class Config:
    poll: PollConfig = field(default_factory=PollConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    targets: List[Target] = field(default_factory=list)
    state_path: Path = Path("state.db")
    log_path: Path = Path("hmt.log")
    profile_dir: Path = Path("profiles")
    config_path: Path = Path("config.yaml")

    def profile_path(self, target: Target) -> Path:
        name = target.profile or target.hospital_code or target.hospital
        return self.profile_dir / f"{name}.yaml"


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        return re.sub(
            r"\$\{(\w+)\}",
            lambda m: os.environ.get(m.group(1), ""),
            value,
        )
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "0", "no", "off", "")


def _as_path(value: Any, base: Path) -> Path:
    p = Path(str(value)).expanduser()
    return p if p.is_absolute() else (base / p)


def load_config(path: str = "config.yaml") -> Config:
    cfg_path = Path(path).expanduser().resolve()
    if not cfg_path.exists():
        raise ConfigError(
            f"找不到配置文件 {cfg_path}，先运行 `hmt init` 生成一份。"
        )
    with cfg_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    raw = _expand_env(raw)
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是字典。")

    base = cfg_path.parent

    poll_raw = raw.get("poll") or {}
    poll = PollConfig(
        interval_seconds=int(poll_raw.get("interval_seconds", 120)),
        jitter_seconds=int(poll_raw.get("jitter_seconds", 20)),
        burst_interval_seconds=int(poll_raw.get("burst_interval_seconds", 15)),
        burst_window_minutes=int(poll_raw.get("burst_window_minutes", 10)),
        burst_times=[str(x) for x in poll_raw.get("burst_times", ["18:30", "20:00"])],
        active_hours=[str(x) for x in poll_raw.get("active_hours", ["07:00", "23:30"])],
        timeout_seconds=int(poll_raw.get("timeout_seconds", 15)),
    )

    notify_raw = raw.get("notify") or {}
    notify = NotifyConfig(
        channel=str(notify_raw.get("channel", "stdout")),
        repeat_minutes=int(notify_raw.get("repeat_minutes", 30)),
        serverchan_sendkey=str(notify_raw.get("serverchan_sendkey", "")),
        pushplus_token=str(notify_raw.get("pushplus_token", "")),
        wecom_webhook=str(notify_raw.get("wecom_webhook", "")),
    )

    targets: List[Target] = []
    for item in raw.get("targets") or []:
        if not isinstance(item, dict):
            continue
        hospital = str(item.get("hospital", "")).strip()
        department = str(item.get("department", "")).strip()
        if not hospital or not department:
            raise ConfigError("每个 target 都必须填 hospital 和 department。")
        dates = []
        for d in item.get("dates") or []:
            parsed = parse_date(d)
            dates.append(parsed or str(d))
        price_min = float(item.get("price_min", 0) or 0)
        price_max = float(item.get("price_max", 0) or 0)
        if price_min < 0 or price_max < 0:
            raise ConfigError("价格不能是负数。")
        if price_min and price_max and price_min > price_max:
            raise ConfigError("最低价不能高于最高价。")
        targets.append(
            Target(
                hospital=hospital,
                department=department,
                enabled=_as_bool(item.get("enabled"), True),
                campus=str(item.get("campus", "")).strip(),
                hospital_code=str(item.get("hospital_code", "")).strip(),
                dept_id=str(item.get("dept_id", "")).strip(),
                adapter=str(item.get("adapter", "generic")).strip() or "generic",
                profile=str(item.get("profile", "")).strip(),
                dates=dates,
                date_start=parse_date(item.get("date_start")) or "",
                date_end=parse_date(item.get("date_end")) or "",
                doctor=str(item.get("doctor", "")).strip(),
                booking_mode=str(item.get("booking_mode", "appointment")).strip() or "appointment",
                include_expert=_as_bool(item.get("include_expert"), True),
                price_min=float(item.get("price_min", 0) or 0),
                price_max=float(item.get("price_max", 0) or 0),
                window_days=int(item.get("window_days", 0) or 0),
            )
        )
    if not targets:
        raise ConfigError("targets 为空，至少配置一个医院/科室。")

    return Config(
        poll=poll,
        notify=notify,
        targets=targets,
        state_path=_as_path(raw.get("state_path", "./state.db"), base),
        log_path=_as_path(raw.get("log_path", "./hmt.log"), base),
        profile_dir=_as_path(raw.get("profile_dir", "./profiles"), base),
        config_path=cfg_path,
    )


def resolve_dates(target: Target, today: Optional[date] = None) -> List[str]:
    """算出要监听的日期列表。"""
    today = today or date.today()

    if target.date_start or target.date_end:
        start = parse_date(target.date_start)
        end = parse_date(target.date_end)
        if start and end:
            first = date.fromisoformat(start)
            last = date.fromisoformat(end)
            if first > last:
                first, last = last, first
            count = min((last - first).days, 31)
            return [
                (first + timedelta(days=i)).isoformat() for i in range(count + 1)
            ]
        if start:
            return [start]

    if target.dates:
        return sorted(set(target.dates))

    days = target.window_days or 1
    return [(today + timedelta(days=i)).isoformat() for i in range(days)]


def parse_hhmm(text: str) -> Optional[int]:
    """'18:30' -> 18*60+30；也接受 '1830'。"""
    text = str(text).strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not m:
        m = re.fullmatch(r"(\d{2})(\d{2})", text)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    return h * 60 + mi


def now_minutes(dt: Optional[datetime] = None) -> int:
    dt = dt or datetime.now()
    return dt.hour * 60 + dt.minute
