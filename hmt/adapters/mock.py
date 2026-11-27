from __future__ import annotations

import hashlib
from typing import List

from ..models import Department, Slot
from .base import Adapter

_DEPTS = ["小儿内科", "小儿外科", "小儿呼吸科", "小儿消化科", "皮肤科", "眼科"]


class MockAdapter(Adapter):
    """假数据，用来先把整条链路跑通。"""

    name = "mock"

    def fetch_slots(self, target_date: str) -> List[Slot]:
        seed = int(
            hashlib.md5(
                f"{self.target.hospital}{self.target.department}{target_date}".encode()
            ).hexdigest()[:6],
            16,
        )
        slots = [
            Slot(
                hospital=self.target.hospital,
                department=self.target.department,
                date=target_date,
                period="上午 08:00-08:30",
                doctor="张医生",
                remaining=2 + seed % 3,
                fee="25 元",
                slot_id="mock-am-1",
                is_expert=True,
            )
        ]
        if seed % 2 == 0:
            slots.append(
                Slot(
                    hospital=self.target.hospital,
                    department=self.target.department,
                    date=target_date,
                    period="下午 13:30-14:00",
                    doctor="李医生",
                    remaining=1,
                    fee="50 元",
                    slot_id="mock-pm-1",
                    is_expert=False,
                )
            )
        return slots

    def fetch_departments(self) -> List[Department]:
        return [Department(id=f"mock-{i}", name=n) for i, n in enumerate(_DEPTS)]

    def raw_fetch(self, target_date: str):
        return {
            "code": 0,
            "data": {
                "list": [
                    {
                        "scheduleDate": target_date,
                        "period": s.period,
                        "doctorName": s.doctor,
                        "remainCount": s.remaining,
                    }
                    for s in self.fetch_slots(target_date)
                ]
            },
        }
