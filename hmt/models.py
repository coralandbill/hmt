from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class Slot:
    """一条可预约的号源。"""

    hospital: str
    department: str
    date: str
    period: str = ""
    doctor: str = ""
    remaining: int = 1
    fee: str = ""
    slot_id: str = ""
    is_expert: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        base = "|".join(
            [
                self.hospital,
                self.department,
                self.date,
                self.period,
                self.doctor,
            ]
        )
        return f"{base}|{self.slot_id}" if self.slot_id else base

    def line(self) -> str:
        bits = [self.hospital, self.department, self.date, self.period or "时段未知"]
        if self.doctor:
            bits.append(self.doctor)
        if self.is_expert:
            bits.append("专家")
        bits.append(f"余 {self.remaining}")
        if self.fee:
            bits.append(self.fee)
        return "  ".join(bits)


@dataclass
class Department:
    id: str
    name: str


@dataclass
class FetchResult:
    """适配器一次查询的原始结果，便于 probe / 调试。"""

    slots: list
    raw: Optional[Any] = None
