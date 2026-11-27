from __future__ import annotations

import logging
import subprocess
from datetime import datetime
from typing import List, Tuple

import requests

from .config import NotifyConfig
from .models import Slot

log = logging.getLogger("hmt")


class NotifyError(Exception):
    pass


def compose(slots: List[Slot]) -> Tuple[str, str]:
    first = slots[0]
    title = f"有号：{first.hospital} {first.department}"
    if len(slots) > 1:
        title += f" 等 {len(slots)} 条"

    lines = ["### 发现可预约号源", ""]
    for s in slots:
        part = f"- **{s.hospital}**｜{s.department}｜{s.date}｜{s.period or '时段未知'}"
        if s.doctor:
            part += f"｜{s.doctor}"
        part += f"｜余 {s.remaining}"
        if s.fee:
            part += f"｜{s.fee}"
        lines.append(part)
    lines.append("")
    lines.append(f"> {datetime.now():%Y-%m-%d %H:%M:%S} 查询｜只提醒，不代挂")
    return title, "\n".join(lines)


class Notifier:
    def __init__(self, cfg: NotifyConfig):
        self.cfg = cfg

    def send(self, slots: List[Slot]) -> bool:
        if not slots:
            return False
        title, body = compose(slots)
        return self.send_raw(title, body)

    def send_raw(self, title: str, body: str) -> bool:
        channel = (self.cfg.channel or "stdout").strip().lower()
        if channel == "stdout":
            print("\n" + title)
            print(body + "\n")
            return True
        if channel == "serverchan":
            return self._serverchan(title, body)
        if channel == "pushplus":
            return self._pushplus(title, body)
        if channel == "wecom":
            return self._wecom(title, body)
        if channel == "macos":
            return self._macos(title, body)
        raise NotifyError(
            f"未知通知渠道 {channel!r}，可选：stdout / serverchan / pushplus / wecom / macos。"
        )

    # ---------- 各渠道 ----------

    def _serverchan(self, title: str, body: str) -> bool:
        key = self.cfg.serverchan_sendkey.strip()
        if not key:
            raise NotifyError(
                "notify.serverchan_sendkey 为空。去 https://sct.ftqq.com 扫码登录，"
                "复制 SendKey 填进 config.yaml。"
            )
        url = f"https://sctapi.ftqq.com/{key}.send"
        try:
            resp = requests.post(
                url, data={"title": title[:32], "desp": body}, timeout=10
            )
            data = resp.json()
        except Exception as exc:
            raise NotifyError(f"ServerChan 请求失败：{exc}") from exc
        if data.get("code") != 0:
            raise NotifyError(f"ServerChan 返回异常：{data}")
        return True

    def _pushplus(self, title: str, body: str) -> bool:
        token = self.cfg.pushplus_token.strip()
        if not token:
            raise NotifyError(
                "notify.pushplus_token 为空。去 https://www.pushplus.plus 微信扫码，"
                "复制 token 填进 config.yaml。"
            )
        try:
            resp = requests.post(
                "https://www.pushplus.plus/send",
                json={
                    "token": token,
                    "title": title,
                    "content": body,
                    "template": "markdown",
                },
                timeout=10,
            )
            data = resp.json()
        except Exception as exc:
            raise NotifyError(f"PushPlus 请求失败：{exc}") from exc
        if data.get("code") != 200:
            raise NotifyError(f"PushPlus 返回异常：{data}")
        return True

    def _wecom(self, title: str, body: str) -> bool:
        webhook = self.cfg.wecom_webhook.strip()
        if not webhook:
            raise NotifyError(
                "notify.wecom_webhook 为空。在企业微信群里添加机器人，"
                "复制 Webhook 地址填进 config.yaml。"
            )
        content = f"**{title}**\n{body}"[:4000]
        try:
            resp = requests.post(
                webhook,
                json={"msgtype": "markdown", "markdown": {"content": content}},
                timeout=10,
            )
            data = resp.json()
        except Exception as exc:
            raise NotifyError(f"企业微信请求失败：{exc}") from exc
        if data.get("errcode") != 0:
            raise NotifyError(f"企业微信返回异常：{data}")
        return True

    def _macos(self, title: str, body: str) -> bool:
        plain = body.replace("**", "").replace("### ", "")
        if len(plain) > 200:
            plain = plain[:197] + "..."
        script = (
            f'display notification "{_osa(plain)}" '
            f'with title "{_osa(title)}" sound name "Glass"'
        )
        try:
            subprocess.run(
                ["osascript", "-e", script],
                check=True,
                capture_output=True,
                timeout=10,
            )
        except Exception as exc:
            raise NotifyError(f"macOS 通知失败：{exc}") from exc
        return True


def _osa(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')
