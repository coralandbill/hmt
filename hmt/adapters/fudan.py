from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
import yaml

from ..config import Config, Target
from ..fudancrypto import decrypt_many, encrypt, generate_rsa
from ..jsdecrypt import DecryptError
from ..models import Department, Slot
from ..util import looks_expert
from .base import Adapter, AdapterError, NotConfigured

BASE = "https://h5.wdjky.com/gw/"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 NetType/WIFI "
    "MicroMessenger/7.0.20.1781(0x6700143B) MacWechat/3.8.7(0x13080712) "
    "UnifiedPCMacWechat(0xf2642036) XWEB/26154 Flue"
)


class FudanErkeAdapter(Adapter):
    """复旦大学附属儿科医院（健康云 / 小布医生）。"""

    name = "fudan_erke"

    def __init__(self, cfg: Config, target: Target):
        super().__init__(cfg, target)
        path = cfg.profile_path(target)
        if not path.exists():
            raise NotConfigured(f"找不到 {path}，先抓一次复旦儿的请求。")
        with path.open("r", encoding="utf-8") as f:
            self.profile = yaml.safe_load(f) or {}

        self.token = str(self.profile.get("token") or "").strip()
        self.account_id = str(self.profile.get("account_id") or "").strip()
        self.user_id = str(self.profile.get("user_id") or "").strip()
        self.channel_code = str(self.profile.get("channel_code") or "210601")
        self.appid = str(self.profile.get("appid") or "")
        self.light_app_code = str(self.profile.get("light_app_code") or "")
        self.hospital_id = str(self.profile.get("hospital_id") or "")
        self.branch_code = str(self.profile.get("branch_code") or "1000")
        self.user_family_id = str(self.profile.get("user_family_id") or "")
        self.medical_card_id = str(self.profile.get("medical_card_id") or "")
        self.cookies = str(self.profile.get("cookies") or "").strip()
        self.mode = str(
            self.target.booking_mode or self.profile.get("mode") or "appointment"
        ).strip()
        if not (self.token and self.account_id and self.user_id and self.hospital_id):
            raise NotConfigured(f"{path} 缺少 token/account_id/user_id/hospital_id。")

        self._rsa: Optional[dict] = None
        self._keys_cache: Optional[Tuple[float, dict]] = None
        self._doctors_cache: Optional[Tuple[float, List[Dict[str, Any]]]] = None
        self._schedule_cache: Dict[str, Tuple[float, Any]] = {}
        self._last_request = 0.0
        self._session = requests.Session()

    # ---------- 请求 ----------

    def _keys(self) -> dict:
        now = time.time()
        if self._keys_cache and now - self._keys_cache[0] < 60:
            return self._keys_cache[1]
        resp = self._session.post(
            BASE + "palm-hospital-get-public-key",
            json={"channelCode": self.channel_code, "hospitalId": self.hospital_id},
            headers={"User-Agent": UA, "Content-Type": "application/json"},
            timeout=self.cfg.poll.timeout_seconds,
        )
        data = resp.json().get("data") or {}
        if not data.get("sm2PublicSecret") or not data.get("secretKey"):
            raise AdapterError("拿不到复旦儿的加密公钥，接口可能变了。")
        self._keys_cache = (now, data)
        return data

    def _rsa_key(self) -> dict:
        if self._rsa is None:
            try:
                self._rsa = generate_rsa()
            except DecryptError as exc:
                raise AdapterError(str(exc)) from exc
        return self._rsa

    def _post(self, endpoint: str, plain: Dict[str, Any]) -> Any:
        keys = self._keys()
        rsa = self._rsa_key()
        data = dict(plain)
        data.update(
            {
                "publicKey": rsa["publicKey"],
                "secretKey": keys["secretKey"],
                "accountId": self.account_id,
                "userId": self.user_id,
                "channelCode": self.channel_code,
                "hospitalId": self.hospital_id,
            }
        )
        ts = str(int(time.time() * 1000))
        nonce = __import__("uuid").uuid4().hex
        try:
            sign_payload = (
                f"{ts}_{nonce}_"
                + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            )
            sign = encrypt(sign_payload, keys["sm2PublicSecret"][-130:])
            body = encrypt(
                json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                keys["sm2PublicSecret"][-130:],
            )
        except DecryptError as exc:
            raise AdapterError(f"加密失败：{exc}") from exc

        headers = {
            "token": self.token,
            "channelCode": self.channel_code,
            "appid": self.appid,
            "lightAppCode": self.light_app_code,
            "timestamp": ts,
            "palmTimestamp": ts,
            "nonceStr": nonce,
            "palmSign": sign,
            "palmKey": keys["secretKey"],
            "Content-Type": "application/json",
            "User-Agent": UA,
            "Origin": "https://h5.wdjky.com",
            "Referer": "https://h5.wdjky.com/healthcloud-smart-service-vue3/",
        }
        if self.cookies:
            headers["Cookie"] = self.cookies

        payload = None
        for attempt in range(2):
            wait = 0.7 - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.time()
            try:
                resp = self._session.post(
                    BASE + endpoint,
                    json={"accountId": self.account_id, "data": body},
                    headers=headers,
                    timeout=self.cfg.poll.timeout_seconds,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                raise AdapterError(f"请求复旦儿接口失败：{exc}") from exc

            if resp.status_code in (301, 302, 401):
                raise AdapterError("复旦儿登录态过期了，重新抓一次请求更新 token。")
            if resp.status_code == 403:
                raise AdapterError("复旦儿返回 403，可能被限流，建议指定医生或降低频率。")
            if resp.status_code != 200:
                raise AdapterError(f"HTTP {resp.status_code}：{resp.text[:200]}")
            try:
                payload = resp.json()
            except ValueError as exc:
                raise AdapterError(f"返回不是 JSON：{resp.text[:200]}") from exc

            if payload.get("code") in (0, 200, "0", "200"):
                return payload.get("data")

            msg = str(payload.get("msg") or "")
            if "频繁" in msg and attempt == 0:
                time.sleep(30)
                continue
            raise AdapterError(
                f"接口返回 code={payload.get('code')} msg={msg}"
            )
        raise AdapterError("复旦儿接口连续失败。")

    # ---------- 解析 ----------

    def _decrypt_detail(self, detail: Dict[str, Any]) -> Dict[str, Any]:
        fields = []
        for key in ("scheduleId", "remainNum"):
            value = detail.get(key)
            if isinstance(value, str) and len(value) > 100:
                fields.append((key, value))
        if not fields:
            return detail
        rsa = self._rsa_key()
        try:
            plain = decrypt_many([v for _, v in fields], rsa["privateKey"])
        except DecryptError:
            return detail
        out = dict(detail)
        for (key, _), value in zip(fields, plain):
            out[key] = value
        return out

    def _slots_from_details(self, data: Any, target_date: str) -> List[Slot]:
        slots: List[Slot] = []
        if not isinstance(data, list):
            return slots

        # 先把所有需要 RSA 解密的字段收集起来，一次 Node 调用批量解密；
        # 逐个号源调用 Node 会慢到不可用。
        pending = []
        for group in data:
            if not isinstance(group, dict):
                continue
            branches = group.get("branchList") or [group]
            for branch in branches:
                if not isinstance(branch, dict):
                    continue
                for raw in branch.get("detailList") or []:
                    if not isinstance(raw, dict):
                        continue
                    for key in ("scheduleId", "remainNum", "scheduleDate"):
                        value = raw.get(key)
                        if isinstance(value, str) and len(value) > 100:
                            pending.append((raw, key, value))

        plain_map = {}
        if pending:
            rsa = self._rsa_key()
            try:
                plain = decrypt_many(
                    [value for _, _, value in pending], rsa["privateKey"]
                )
                for (raw, key, _), value in zip(pending, plain):
                    plain_map[(id(raw), key)] = value
            except DecryptError:
                plain_map = {}

        for group in data:
            if not isinstance(group, dict):
                continue
            branches = group.get("branchList") or [group]
            for branch in branches:
                if not isinstance(branch, dict):
                    continue
                for raw in branch.get("detailList") or []:
                    if not isinstance(raw, dict):
                        continue
                    detail = dict(raw)
                    for key in ("scheduleId", "remainNum", "scheduleDate"):
                        decrypted = plain_map.get((id(raw), key))
                        if decrypted is not None:
                            detail[key] = decrypted
                    if str(detail.get("scheduleDate")) != target_date:
                        continue
                    status = int(detail.get("status") or 0)
                    try:
                        remain = int(str(detail.get("remainNum") or "0").strip())
                    except ValueError:
                        remain = 0
                    if status != 0 and remain <= 0:
                        continue

                    start = str(detail.get("startTime") or "").strip()
                    end = str(detail.get("endTime") or "").strip()
                    name = str(detail.get("scheduleTypeName") or "").strip()
                    period = f"{start}-{end}" if start and end else start
                    if name:
                        period = f"{period} {name}".strip()
                    amount = str(detail.get("amount") or "").strip()
                    slots.append(
                        Slot(
                            hospital=self.target.hospital,
                            department=self.target.department,
                            date=target_date,
                            period=period,
                            doctor=str(self.target.doctor or "").strip(),
                            remaining=max(1, remain) if status == 0 else remain,
                            fee=f"{amount}元" if amount else "",
                            slot_id=str(detail.get("scheduleId") or ""),
                            is_expert=looks_expert(name),
                            extra={
                                "status": status,
                                "branch": branch.get("branchName", ""),
                                "address": detail.get("address", ""),
                            },
                        )
                    )
        unique: Dict[str, Slot] = {}
        for slot in slots:
            unique.setdefault(slot.key, slot)
        return list(unique.values())

    # ---------- 查询 ----------

    def fetch_departments(self) -> List[Department]:
        endpoint = (
            "palm-hospital-register-dept-list"
            if self.mode == "register"
            else "palm-hospital-appointment-dept-list"
        )
        data = self._post(
            endpoint,
            {"hospitalId": self.hospital_id, "branchCode": self.branch_code},
        )
        out: List[Department] = []
        seen = set()
        for group in data or []:
            if not isinstance(group, dict):
                continue
            for item in group.get("secondDeptList") or []:
                code = str(item.get("secondDeptCode") or "").strip()
                name = str(item.get("secondDeptName") or "").strip()
                if code and name and code not in seen:
                    seen.add(code)
                    out.append(Department(id=code, name=name))
        return out

    def fetch_doctors(self) -> List[Dict[str, Any]]:
        if self._doctors_cache and time.time() - self._doctors_cache[0] < 60:
            return self._doctors_cache[1]
        endpoint = (
            "palm-hospital-register-resource-list"
            if self.mode == "register"
            else "palm-hospital-appointment-resource-list"
        )
        plain = {
            "branchCode": self.branch_code,
            "scheduleType": "99",
            "secondDeptCode": self.target.dept_id,
            "planDays": "28",
            "scheduleDate": "",
            "teamCode": "",
        }
        data = self._post(endpoint, plain)
        docs = [d for d in (data or []) if isinstance(d, dict) and d.get("resourceCode")]
        wanted = (self.target.doctor or "").strip()
        if wanted:
            docs = [
                d
                for d in docs
                if wanted in str(d.get("resourceName") or "")
                or str(d.get("resourceName") or "") in wanted
            ]
        self._doctors_cache = (time.time(), docs)
        return docs

    def fetch_slots(self, target_date: str) -> List[Slot]:
        doctors = self.fetch_doctors()
        if not doctors:
            return []
        slots: List[Slot] = []
        for doc in doctors[:60]:
            code = str(doc.get("resourceCode") or "")
            if not code:
                continue
            if self.mode == "register":
                endpoint = "palm-hospital-register-resource-scheduling-list-days"
                plain = {
                    "branchCode": self.branch_code,
                    "secondDeptCode": self.target.dept_id,
                    "resourceType": 1,
                    "resourceCode": code,
                    "scheduleTypeCodeList": doc.get("scheduleTypeCodeList") or [],
                    "userFamilyId": self.user_family_id,
                    "medicalCardId": self.medical_card_id,
                }
            else:
                endpoint = (
                    "palm-hospital-appointment-resource-scheduling-list-by-picker-days"
                )
                plain = {
                    "branchCode": self.branch_code,
                    "secondDeptCode": self.target.dept_id,
                    "resourceType": 1,
                    "resourceCode": code,
                    "outpatientTypeCode": "1",
                    "userFamilyId": self.user_family_id,
                    "medicalCardId": self.medical_card_id,
                }
            cached = self._schedule_cache.get(code)
            if cached and time.time() - cached[0] < 60:
                data = cached[1]
            else:
                data = self._post(endpoint, plain)
                self._schedule_cache[code] = (time.time(), data)
            for slot in self._slots_from_details(data, target_date):
                slot.doctor = str(doc.get("resourceName") or slot.doctor)
                slots.append(slot)
        return slots

    def raw_fetch(self, target_date: str) -> Any:
        return {"doctors": self.fetch_doctors()}
