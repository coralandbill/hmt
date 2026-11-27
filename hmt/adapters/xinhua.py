from __future__ import annotations

import json
from typing import Any, Dict, List

import requests
import yaml

from ..config import Config, Target
from ..jsdecrypt import DecryptError, decrypt_body
from ..models import Department, Slot
from ..util import looks_expert
from .base import Adapter, AdapterError, NotConfigured

_BASE = "https://xinhua.51tingyi.com"
CAMPUS_HOSPITAL = {"杨浦院区": "34", "奉贤院区": "310"}
DEFAULT_CAMPUS = "杨浦院区"
_DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 NetType/WIFI "
    "MicroMessenger/7.0.20.1781(0x6700143B) MacWechat/3.8.7(0x13080712) "
    "UnifiedPCMacWechat(0xf2642036) XWEB/26154 Flue"
)


class XinhuaAdapter(Adapter):
    """上海新华医院（xinhua.51tingyi.com）的专用适配器。

    这个站的 /common/api 响应是 {t, d} 加密包，d 用页面自带的 xh_crypto.js
    解密。这里通过 Node 调用同一份 JS，拿到明文 JSON。
    """

    name = "xinhua"

    def __init__(self, cfg: Config, target: Target):
        super().__init__(cfg, target)
        path = cfg.profile_path(target)
        if not path.exists():
            raise NotConfigured(
                f"找不到 {path}。先用界面「接入真实号源」导入一次抓包，"
                "或把抓到的 cURL 发我。"
            )
        with path.open("r", encoding="utf-8") as f:
            self.profile = yaml.safe_load(f) or {}

        self.cookies = str(self.profile.get("cookies") or "").strip()
        self.headers = dict(self.profile.get("headers") or {})
        self.campus = str(
            self.target.campus
            or self.profile.get("campus")
            or DEFAULT_CAMPUS
        ).strip()
        self.hospital_id = CAMPUS_HOSPITAL.get(
            self.campus, str(self.profile.get("hospital_id") or "34")
        )
        self.section_code = str(
            self.target.dept_id
            or self.profile.get("section_code")
            or ""
        ).strip()
        if not self.cookies:
            raise NotConfigured(f"{path} 里没有 cookies，无法查询。")
        if not self.section_code:
            raise NotConfigured(
                "没有科室代码（dept_id）。在 config.yaml 里填 dept_id，"
                "例如儿呼吸内科是 12004000。"
            )
        self.session = requests.Session()

    # ---------- 请求 ----------

    def _get(self, params: Dict[str, Any], referer: str = "") -> Any:
        headers = dict(self.headers)
        headers.setdefault("User-Agent", _DEFAULT_UA)
        headers.setdefault("Accept", "application/json, text/javascript, */*; q=0.01")
        headers.setdefault("X-Requested-With", "XMLHttpRequest")
        headers["Referer"] = referer or headers.get("Referer") or f"{_BASE}/doctor/listnew"
        headers["Cookie"] = self.cookies

        try:
            resp = self.session.get(
                f"{_BASE}/common/api",
                params={k: str(v) for k, v in params.items()},
                headers=headers,
                timeout=self.cfg.poll.timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AdapterError(f"请求新华接口失败：{exc}") from exc

        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location", "")
            if "open.weixin.qq.com" in location:
                raise AdapterError(
                    "新华登录态过期了。请在微信里重新打开新华 H5，"
                    "重新抓一次请求，再到界面里导入。"
                )
            raise AdapterError(f"接口跳转到 {location[:120]}")
        if resp.status_code != 200:
            raise AdapterError(f"HTTP {resp.status_code}：{resp.text[:200]}")

        raw = resp.text.strip()
        if not raw:
            raise AdapterError("接口返回空内容，可能登录态失效。")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None

        if isinstance(parsed, dict) and "d" in parsed and "t" in parsed:
            try:
                raw = decrypt_body(raw)
            except DecryptError as exc:
                raise AdapterError(f"解密失败：{exc}") from exc
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise AdapterError(f"解密后不是 JSON：{raw[:200]}") from exc

        if not isinstance(parsed, (dict, list)):
            raise AdapterError(f"接口返回格式不对：{raw[:200]}")
        if isinstance(parsed, dict) and parsed.get("code") not in (None, 200, "200"):
            raise AdapterError(
                f"接口返回 code={parsed.get('code')} msg={parsed.get('msg')}"
            )
        return parsed

    def _doctor_list(self, target_date: str) -> List[Dict[str, Any]]:
        data = self._get(
            {
                "cmd": "DoctorList",
                "hospitalid": self.hospital_id,
                "hissectioncode": self.section_code,
                "nowday": "0",
                "keyword": "",
                "clinictypeid": "0",
                "ipage": "1",
                "pagesize": "100",
                "type": "100",
                "sourcetype": "0",
                "ordertype": "",
                "selectday": target_date,
            }
        )
        doctors = data.get("list") if isinstance(data, dict) else None
        return [d for d in (doctors or []) if isinstance(d, dict) and d.get("id")]

    # ---------- 查询 ----------

    def fetch_slots(self, target_date: str) -> List[Slot]:
        doctors = self._doctor_list(target_date)
        if not doctors:
            return []

        slots: List[Slot] = []
        seen_detail: set = set()
        for doctor in doctors:
            doctor_id = str(doctor.get("id") or "")
            if not doctor_id or doctor_id in seen_detail:
                continue
            seen_detail.add(doctor_id)

            detail = self._get(
                {
                    "cmd": "DoctorDetailMerge",
                    "doctorid": doctor_id,
                    "nowday": "0",
                    "platform": "m",
                    "md5ParamNames": "doctorid",
                },
                referer=f"{_BASE}/doctor/detail?id={doctor_id}",
            )
            clinics = (detail or {}).get("cliniclist") or {}
            for district, clinic_map in clinics.items():
                if not isinstance(clinic_map, dict):
                    continue
                for clinic_type, items in clinic_map.items():
                    for item in items or []:
                        if not isinstance(item, dict):
                            continue
                        if str(item.get("date")) != target_date:
                            continue

                        status = int(item.get("status") or 0)
                        remain = int(item.get("accuratenum") or 0)
                        # status=2 是“预约”，0 是“约满”；候补不算号源
                        if status != 2 and remain <= 0:
                            continue

                        time_text = str(item.get("time") or "").strip()
                        type_text = str(item.get("type") or clinic_type or "").strip()
                        period = " ".join(x for x in (time_text, type_text) if x)
                        slots.append(
                            Slot(
                                hospital=self.target.hospital,
                                department=self.target.department,
                                date=target_date,
                                period=period,
                                doctor=str(doctor.get("name") or detail.get("name") or ""),
                                remaining=max(1, remain),
                                fee=str(item.get("regfee") or ""),
                                slot_id=str(item.get("ctid") or ""),
                                is_expert=looks_expert(period),
                                extra={
                                    "district": district,
                                    "clinic_type": type_text,
                                    "status_text": item.get("statustext", ""),
                                    "status": status,
                                },
                            )
                        )

        # 同一医生可能在不同院区有同一条排班，按 key 去重
        unique: Dict[str, Slot] = {}
        for slot in slots:
            unique.setdefault(slot.key, slot)
        return list(unique.values())

    def set_campus(self, campus: str) -> None:
        campus = str(campus or "").strip()
        if campus in CAMPUS_HOSPITAL:
            self.campus = campus
            self.hospital_id = CAMPUS_HOSPITAL[campus]

    def fetch_department_groups(self) -> List[Dict[str, Any]]:
        data = self._get(
            {
                "cmd": "HospitalSectionData",
                "hospitalid": self.hospital_id,
                "sectiontype": "100",
                "nowday": "0",
            }
        )
        if not isinstance(data, list):
            return []
        groups: List[Dict[str, Any]] = []
        for group in data:
            if not isinstance(group, dict):
                continue
            items = []
            for item in group.get("list") or []:
                if not isinstance(item, dict):
                    continue
                code = str(item.get("code") or "").strip()
                name = str(item.get("name") or "").strip()
                if code and name:
                    items.append({"id": code, "name": name})
            if items:
                groups.append(
                    {"name": str(group.get("name") or ""), "list": items}
                )
        return groups

    def fetch_departments(self) -> List[Department]:
        out: List[Department] = []
        for group in self.fetch_department_groups():
            for item in group["list"]:
                out.append(Department(id=item["id"], name=item["name"]))
        return out

    def fetch_doctors(self) -> List[Dict[str, Any]]:
        doctors = self._doctor_list("")
        out: List[Dict[str, Any]] = []
        seen = set()
        for item in doctors:
            name = str(item.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": name,
                    "title": str(item.get("technicalpost") or ""),
                    "section": str(item.get("section") or ""),
                }
            )
        return out

    def raw_fetch(self, target_date: str) -> Any:
        doctors = self._doctor_list(target_date)
        return {"selectday": target_date, "count": len(doctors), "list": doctors}
