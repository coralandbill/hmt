from __future__ import annotations

from ..config import Config, Target
from .base import Adapter, AdapterError, NotConfigured
from .fudan import FudanErkeAdapter
from .generic import GenericAdapter
from .mock import MockAdapter
from .xinhua import XinhuaAdapter

__all__ = [
    "Adapter",
    "AdapterError",
    "NotConfigured",
    "GenericAdapter",
    "MockAdapter",
    "XinhuaAdapter",
    "FudanErkeAdapter",
    "get_adapter",
]


def get_adapter(cfg: Config, target: Target) -> Adapter:
    name = (target.adapter or "generic").lower()
    if name == "mock":
        return MockAdapter(cfg, target)
    if name in ("generic", "auto"):
        return GenericAdapter(cfg, target)
    if name == "xinhua":
        return XinhuaAdapter(cfg, target)
    if name == "fudan_erke":
        return FudanErkeAdapter(cfg, target)
    raise NotConfigured(
        f"未知 adapter：{name}。目前支持 mock / generic / xinhua。"
    )
