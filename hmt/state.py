from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .models import Slot

_SCHEMA = """
CREATE TABLE IF NOT EXISTS slots (
    key           TEXT PRIMARY KEY,
    scope         TEXT NOT NULL,
    hospital      TEXT NOT NULL,
    department    TEXT NOT NULL,
    slot_date     TEXT NOT NULL,
    period        TEXT,
    doctor        TEXT,
    slot_id       TEXT,
    remaining     INTEGER NOT NULL DEFAULT 0,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    last_notified TEXT
);
CREATE INDEX IF NOT EXISTS idx_slots_scope ON slots(scope);
"""


class StateStore:
    """记录见过的号源，用来判断“新号”和“余号变多”。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(slots)")}
        if "slot_id" not in cols:
            self.conn.execute("ALTER TABLE slots ADD COLUMN slot_id TEXT")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def sync(
        self, scope: str, slots: List[Slot], now: Optional[datetime] = None
    ) -> Tuple[List[Slot], List[Slot]]:
        """写入本轮结果。

        返回 (新增号源, 余号变多的号源)。本轮不再出现的号源会被删掉，
        这样“约满后又放号”能重新触发提醒。
        """
        now_s = (now or datetime.now()).isoformat(timespec="seconds")
        rows: Dict[str, sqlite3.Row] = {
            r["key"]: r
            for r in self.conn.execute("SELECT * FROM slots WHERE scope = ?", (scope,))
        }

        new: List[Slot] = []
        increased: List[Slot] = []
        for slot in slots:
            row = rows.get(slot.key)
            if row is None:
                new.append(slot)
            elif slot.remaining > int(row["remaining"]):
                increased.append(slot)

        keys = [s.key for s in slots]
        if keys:
            placeholders = ",".join("?" for _ in keys)
            self.conn.execute(
                f"DELETE FROM slots WHERE scope = ? AND key NOT IN ({placeholders})",
                [scope, *keys],
            )
        else:
            self.conn.execute("DELETE FROM slots WHERE scope = ?", (scope,))

        for slot in slots:
            self.conn.execute(
                """
                INSERT INTO slots
                  (key, scope, hospital, department, slot_date, period, doctor,
                   slot_id, remaining, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                  remaining = excluded.remaining,
                  last_seen = excluded.last_seen,
                  period = excluded.period,
                  doctor = excluded.doctor,
                  slot_id = excluded.slot_id
                """,
                (
                    slot.key,
                    scope,
                    slot.hospital,
                    slot.department,
                    slot.date,
                    slot.period,
                    slot.doctor,
                    slot.slot_id,
                    slot.remaining,
                    now_s,
                    now_s,
                ),
            )
        self.conn.commit()
        return new, increased

    def can_notify(
        self, key: str, now: Optional[datetime] = None, repeat_minutes: int = 30
    ) -> bool:
        row = self.conn.execute(
            "SELECT last_notified FROM slots WHERE key = ?", (key,)
        ).fetchone()
        if row is None or not row["last_notified"]:
            return True
        try:
            last = datetime.fromisoformat(row["last_notified"])
        except ValueError:
            return True
        now = now or datetime.now()
        return (now - last).total_seconds() >= max(0, repeat_minutes) * 60

    def pending(self, scope: str) -> List[Slot]:
        """本轮之前已记录、但通知没发出去的号源，下次接着发。"""
        rows = self.conn.execute(
            "SELECT * FROM slots WHERE scope = ? AND last_notified IS NULL",
            (scope,),
        ).fetchall()
        return [
            Slot(
                hospital=r["hospital"],
                department=r["department"],
                date=r["slot_date"],
                period=r["period"] or "",
                doctor=r["doctor"] or "",
                slot_id=r["slot_id"] or "",
                remaining=int(r["remaining"]),
            )
            for r in rows
        ]

    def mark_notified(
        self, keys: List[str], now: Optional[datetime] = None
    ) -> None:
        now_s = (now or datetime.now()).isoformat(timespec="seconds")
        self.conn.executemany(
            "UPDATE slots SET last_notified = ? WHERE key = ?",
            [(now_s, k) for k in keys],
        )
        self.conn.commit()

    def summary(self) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT scope, COUNT(*) AS n, MAX(last_seen) AS last_seen
                FROM slots
                GROUP BY scope
                ORDER BY scope
                """
            )
        )

    def total(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM slots").fetchone()
        return int(row["n"])
