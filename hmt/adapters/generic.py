from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import requests
import yaml

from ..config import Config, Target
from ..models import Department, Slot
from ..util import combine_period, looks_expert, parse_date, render, render_obj, resolve_path, to_int
from .base import Adapter, AdapterError, NotConfigured

_WECHAT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "MicroMessenger/8.0.49(0x18003128) NetType/WIFI Language/zh_CN"
)

_LOGIN_HINTS = ("登录", "过期", "失效", "未授权", "重新授权", "token")


class GenericAdapter(Adapter):
    """配置化适配器：请求和取值路径都写在 profiles/<name>.yaml 里。

    抓包后运行 `hmt import-curl` 生成 profile，再按需微调 extract。
    """

    name = "generic"

    def __init__(self, cfg: Config, target: Target):
        super().__init__(cfg, target)
        path = cfg.profile_path(target)
        if not path.exists():
            raise NotConfigured(
                f"找不到 {path}。先抓包，然后运行：\n"
                f"  hmt import-curl --hospital {target.hospital_code or target.hospital} --file req.txt"
            )
        with path.open("r", encoding="utf-8") as f:
            self.profile = yaml.safe_load(f) or {}
        self.request = self.profile.get("request") or {}
        self.extract = self.profile.get("extract") or {}
        if not self.request.get("url"):
            raise NotConfigured(
                f"{path} 里的 request.url 是空的，说明还没把抓包结果填进去。"
            )
        self.session = requests.Session()

    # ---------- 请求 ----------

    def _mapping(self, target_date: str) -> Dict[str, str]:
        return {
            "date": target_date,
            "dept_id": self.target.dept_id,
            "dept_name": self.target.department,
            "hospital": self.target.hospital,
            "hospital_id": self.target.hospital_code,
        }

    def _send(self, spec: Dict[str, Any], mapping: Dict[str, str]) -> Any:
        url = render(str(spec.get("url", "")), mapping, url=True)
        method = str(spec.get("method", "GET")).upper()
        headers = {
            str(k): render(str(v), mapping)
            for k, v in (spec.get("headers") or {}).items()
        }
        headers.setdefault("User-Agent", _WECHAT_UA)
        cookies = spec.get("cookies")
        if cookies:
            headers["Cookie"] = render(str(cookies), mapping)

        json_body = None
        if spec.get("json") is not None:
            json_body = render_obj(spec["json"], mapping)

        data_body = spec.get("data")
        if isinstance(data_body, dict):
            data_body = render_obj(data_body, mapping)
        elif isinstance(data_body, str):
            data_body = render(data_body, mapping)

        kwargs: Dict[str, Any] = {
            "method": method,
            "url": url,
            "headers": headers,
            "timeout": self.cfg.poll.timeout_seconds,
            "allow_redirects": True,
        }
        if json_body is not None:
            kwargs["json"] = json_body
        elif data_body is not None:
            kwargs["data"] = data_body

        try:
            resp = self.session.request(**kwargs)
        except requests.RequestException as exc:
            raise AdapterError(f"请求失败：{exc}") from exc

        if resp.status_code in (401, 403):
            raise AdapterError(
                f"HTTP {resp.status_code}，登录态大概率失效了，需要重新抓包。"
            )
        if not resp.ok:
            raise AdapterError(
                f"HTTP {resp.status_code}：{resp.text[:300]}"
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise AdapterError(
                "响应不是 JSON，可能登录态失效或被风控拦截。"
                f"响应开头：{resp.text[:300]!r}"
            ) from exc

        if isinstance(data, dict):
            msg = " ".join(
                str(data.get(k, "")) for k in ("msg", "message", "errMsg", "errorMsg")
            )
            if msg and any(h in msg for h in _LOGIN_HINTS):
                raise AdapterError(f"接口提示：{msg}（需要重新抓包登录态）")
        return data

    # ---------- 解析 ----------

    def _field(self, item: Dict[str, Any], name: str) -> Any:
        path = (self.extract.get("fields") or {}).get(name)
        return resolve_path(item, path) if path else None

    def fetch_slots(self, target_date: str) -> List[Slot]:
        data = self._send(self.request, self._mapping(target_date))
        items_path = str(self.extract.get("items", "") or "").strip()
        items = resolve_path(data, items_path) if items_path else data
        if items is None:
            raise AdapterError(
                f"按 extract.items={items_path!r} 找不到号源列表。"
                f"返回片段：{json.dumps(data, ensure_ascii=False)[:400]}"
            )
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            raise AdapterError(
                f"extract.items 指向的 {type(items).__name__} 不是列表。"
            )

        slots: List[Slot] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            remaining = to_int(self._field(item, "remaining"))
            if remaining is None:
                remaining = 1
            if remaining <= 0:
                continue

            slot_date = parse_date(self._field(item, "date")) or target_date
            period = combine_period(
                self._field(item, "period"),
                self._field(item, "start"),
                self._field(item, "end"),
            )
            doctor = str(self._field(item, "doctor") or "").strip()
            fee = str(self._field(item, "fee") or "").strip()
            slot_id = str(self._field(item, "id") or "").strip()

            slots.append(
                Slot(
                    hospital=self.target.hospital,
                    department=self.target.department,
                    date=slot_date,
                    period=period,
                    doctor=doctor,
                    remaining=remaining,
                    fee=fee,
                    slot_id=slot_id,
                    is_expert=looks_expert(period),
                )
            )
        return slots

    def fetch_departments(self) -> List[Department]:
        block = self.profile.get("departments") or {}
        spec = block.get("request")
        if not spec:
            raise AdapterError(
                "profile 里没有 departments.request，无法自动列科室；"
                "直接在 config.yaml 里填科室名和 dept_id 即可。"
            )
        data = self._send(spec, self._mapping(""))
        items_path = str(block.get("items", "") or "").strip()
        items = resolve_path(data, items_path) if items_path else data
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            raise AdapterError("departments.items 没有指向一个列表。")

        out: List[Department] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            dept_id = resolve_path(item, block.get("id", "id"))
            name = resolve_path(item, block.get("name", "name"))
            if dept_id is None or not name:
                continue
            out.append(Department(id=str(dept_id), name=str(name)))
        return out

    def raw_fetch(self, target_date: str) -> Any:
        return self._send(self.request, self._mapping(target_date))
