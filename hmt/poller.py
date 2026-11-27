from __future__ import annotations

import logging
import random
import re
import time
from datetime import date, datetime
from typing import Callable, List, Optional

from .adapters import AdapterError, get_adapter
from .config import Config, Target, now_minutes, parse_hhmm, resolve_dates
from .models import Slot
from .notify import Notifier, NotifyError
from .state import StateStore

log = logging.getLogger("hmt")


def _fee_number(text: str):
    match = re.search(r"\d+(?:\.\d+)?", str(text).replace(",", ""))
    return float(match.group()) if match else None


def filter_slots(target: Target, slots: List[Slot]) -> List[Slot]:
    """按医生、挂号费区间过滤。价格为 0 表示不限。"""
    wanted_doctor = (target.doctor or "").strip()
    low = target.price_min or 0
    high = target.price_max or 0
    if target.include_expert and not wanted_doctor and not low and not high:
        return slots

    out: List[Slot] = []
    for slot in slots:
        if not target.include_expert and slot.is_expert:
            continue
        if wanted_doctor:
            name = (slot.doctor or "").strip()
            if not name or (wanted_doctor not in name and name not in wanted_doctor):
                continue
        if low or high:
            fee = _fee_number(slot.fee)
            if fee is None:
                continue
            if low and fee < low:
                continue
            if high and fee > high:
                continue
        out.append(slot)
    return out


def _scope(target: Target, target_date: str) -> str:
    return f"{target.hospital}|{target.department}|{target_date}"


def _match(target: Target, key: Optional[str]) -> bool:
    if not key:
        return True
    return key in (
        target.hospital,
        target.hospital_code,
        target.department,
        target.profile,
    )


def run_once(
    cfg: Config,
    target_filter: Optional[str] = None,
    dates: Optional[List[str]] = None,
    dry_run: bool = False,
    store: Optional[StateStore] = None,
    verbose: bool = False,
    on_scope: Optional[Callable[[str, List[Slot]], None]] = None,
) -> List[Slot]:
    """跑一轮：查询 → 比对 → 推送。返回本轮应当推送的号源。"""
    own_store = store is None
    store = store or StateStore(cfg.state_path)
    notifier = Notifier(cfg.notify)
    due_all: List[Slot] = []
    seen_keys = set()

    try:
        for target in cfg.targets:
            if not target.enabled or not _match(target, target_filter):
                continue
            try:
                adapter = get_adapter(cfg, target)
            except AdapterError as exc:
                log.error("%s：%s", target.display, exc)
                continue

            target_dates = dates or resolve_dates(target)
            for day in target_dates:
                try:
                    slots = filter_slots(target, adapter.fetch_slots(day))
                except AdapterError as exc:
                    log.error("%s %s 查询失败：%s", target.display, day, exc)
                    continue

                log.info("%s %s：%d 条可约", target.display, day, len(slots))
                if verbose:
                    for slot in slots:
                        log.info("    %s", slot.line())

                scope = _scope(target, day)
                if on_scope is not None:
                    on_scope(scope, slots)
                new, increased = store.sync(scope, slots)

                due = list(new)
                for slot in increased:
                    if store.can_notify(
                        slot.key, repeat_minutes=cfg.notify.repeat_minutes
                    ):
                        due.append(slot)

                # 上次推送失败的行，这一轮再试
                for slot in store.pending(scope):
                    if slot.key not in {s.key for s in due}:
                        due.append(slot)

                for slot in due:
                    if slot.key not in seen_keys:
                        due_all.append(slot)
                        seen_keys.add(slot.key)

        if due_all:
            if dry_run:
                log.info("dry-run：本应推送 %d 条（未发送）", len(due_all))
            else:
                try:
                    notifier.send(due_all)
                    store.mark_notified([s.key for s in due_all])
                except NotifyError as exc:
                    log.error("通知发送失败（下轮重试）：%s", exc)
        return due_all
    finally:
        if own_store:
            store.close()


def collect(
    cfg: Config,
    target_filter: Optional[str] = None,
    dates: Optional[List[str]] = None,
    verbose: bool = True,
) -> List[Slot]:
    """只查询并返回当前可约号源，不写状态、不推送。"""
    out: List[Slot] = []
    for target in cfg.targets:
        if not target.enabled or not _match(target, target_filter):
            continue
        try:
            adapter = get_adapter(cfg, target)
        except AdapterError as exc:
            log.error("%s：%s", target.display, exc)
            continue
        for day in dates or resolve_dates(target):
            try:
                slots = filter_slots(target, adapter.fetch_slots(day))
            except AdapterError as exc:
                log.error("%s %s 查询失败：%s", target.display, day, exc)
                continue
            if verbose:
                for slot in slots:
                    log.info("%s", slot.line())
            out.extend(slots)
    return out


def in_active_hours(hours: List[str], now: Optional[datetime] = None) -> bool:
    if not hours or len(hours) < 2:
        return True
    start = parse_hhmm(hours[0])
    end = parse_hhmm(hours[1])
    if start is None or end is None:
        return True
    m = now_minutes(now)
    if start <= end:
        return start <= m <= end
    return m >= start or m <= end


def seconds_until_active(hours: List[str], now: Optional[datetime] = None) -> int:
    if not hours:
        return 60
    start = parse_hhmm(hours[0])
    if start is None:
        return 60
    m = now_minutes(now)
    if start > m:
        return (start - m) * 60
    return (24 * 60 - m + start) * 60


def is_burst(cfg: Config, now: Optional[datetime] = None) -> bool:
    window = max(0, cfg.poll.burst_window_minutes)
    m = now_minutes(now)
    for text in cfg.poll.burst_times:
        burst = parse_hhmm(text)
        if burst is None:
            continue
        diff = abs(m - burst)
        diff = min(diff, 24 * 60 - diff)
        if diff <= window:
            return True
    return False


def next_delay(cfg: Config, now: Optional[datetime] = None) -> float:
    base = (
        cfg.poll.burst_interval_seconds
        if is_burst(cfg, now)
        else cfg.poll.interval_seconds
    )
    jitter = random.uniform(0, max(0, cfg.poll.jitter_seconds))
    return max(5.0, base + jitter)


def run_forever(
    cfg: Config,
    target_filter: Optional[str] = None,
    dates: Optional[List[str]] = None,
) -> None:
    store = StateStore(cfg.state_path)
    log.info(
        "开始监听 %d 个目标｜间隔 %ds（放号窗口 %ds）｜通知渠道 %s",
        len(cfg.targets),
        cfg.poll.interval_seconds,
        cfg.poll.burst_interval_seconds,
        cfg.notify.channel,
    )
    try:
        while True:
            now = datetime.now()
            if not in_active_hours(cfg.poll.active_hours, now):
                wait = min(600, max(60, seconds_until_active(cfg.poll.active_hours, now)))
                log.info(
                    "不在监听时段 %s-%s，%d 分钟后再检查",
                    cfg.poll.active_hours[0],
                    cfg.poll.active_hours[1],
                    wait // 60,
                )
                time.sleep(wait)
                continue

            try:
                run_once(
                    cfg,
                    target_filter=target_filter,
                    dates=dates,
                    store=store,
                    verbose=True,
                )
            except Exception:  # noqa: BLE001 单轮失败不能让进程退出
                log.exception("本轮轮询出错")

            delay = next_delay(cfg, datetime.now())
            log.debug("下一轮 %.0f 秒后（%s）", delay, date.today())
            time.sleep(delay)
    except KeyboardInterrupt:
        log.info("收到 Ctrl-C，停止监听。")
    finally:
        store.close()
