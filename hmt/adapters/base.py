from __future__ import annotations

from typing import List

from ..config import Config, Target
from ..models import Department, Slot


class AdapterError(Exception):
    """接口调用或解析失败。"""


class NotConfigured(AdapterError):
    """还没抓包 / 还没填 profile。"""


class Adapter:
    name = "base"

    def __init__(self, cfg: Config, target: Target):
        self.cfg = cfg
        self.target = target

    def fetch_slots(self, target_date: str) -> List[Slot]:
        raise NotImplementedError

    def fetch_departments(self) -> List[Department]:
        raise NotConfigured(f"{self.name} 还没有实现科室列表。")

    def raw_fetch(self, target_date: str):
        raise NotConfigured(f"{self.name} 不支持原始响应查看。")
