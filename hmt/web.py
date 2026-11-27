from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
import webbrowser
from collections import deque
from dataclasses import asdict
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional
from urllib.parse import parse_qs, urlsplit

import yaml

from .adapters import AdapterError
from .adapters.generic import GenericAdapter
from .adapters.fudan import FudanErkeAdapter
from .adapters.xinhua import XinhuaAdapter
from .capture import build_profile, find_date_param, find_dept_param, guess_extract, parse_curl
from .config import Config, Target, load_config, resolve_dates
from .models import Slot
from .notify import Notifier, NotifyError
from .poller import collect, in_active_hours, next_delay, run_once, seconds_until_active
from .util import parse_date

log = logging.getLogger("hmt")

_CHANNELS = ("stdout", "serverchan", "pushplus", "wecom", "macos")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat(timespec="seconds") if value else None


def _slot_dict(slot: Slot) -> Dict[str, Any]:
    return {
        "hospital": slot.hospital,
        "department": slot.department,
        "date": slot.date,
        "period": slot.period,
        "doctor": slot.doctor,
        "remaining": slot.remaining,
        "fee": slot.fee,
    }


class _BufferHandler(logging.Handler):
    def __init__(self, events: Deque[dict], guard: threading.Lock):
        super().__init__()
        self.events = events
        # 注意：不能叫 self.lock，logging.Handler 自己用这个名字做可重入锁
        self.guard = guard
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:
            message = str(record.msg)
        item = {
            "time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
            "level": record.levelname,
            "msg": message,
        }
        with self.guard:
            self.events.append(item)


class Monitor:
    """后台监听线程，供界面控制。"""

    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.events: Deque[dict] = deque(maxlen=300)
        self.slots: Dict[str, List[Slot]] = {}
        self.last_run: Optional[datetime] = None
        self.next_run: Optional[datetime] = None
        self.last_error = ""
        self._handler = _BufferHandler(self.events, self._lock)
        log.addHandler(self._handler)

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive() and not self._stop.is_set())

    def start(self) -> None:
        if self.running:
            return
        cfg = load_config(str(self.config_path))
        if not any(t.enabled for t in cfg.targets):
            raise ValueError("没有启用的监听目标，先在界面里勾选一个。")
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="hmt-monitor")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=4)
        self._thread = None
        self.next_run = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                cfg = load_config(str(self.config_path))
                now = datetime.now()
                if not in_active_hours(cfg.poll.active_hours, now):
                    wait = min(60, max(10, seconds_until_active(cfg.poll.active_hours, now)))
                    self.next_run = now + timedelta(seconds=wait)
                    if self._stop.wait(wait):
                        break
                    continue

                run_once(cfg, verbose=True, on_scope=self._on_scope)
                self.last_run = datetime.now()
                self.last_error = ""
                delay = next_delay(cfg, datetime.now())
                self.next_run = datetime.now() + timedelta(seconds=delay)
                if self._stop.wait(delay):
                    break
            except Exception as exc:  # noqa: BLE001 单轮失败不能让监听退出
                self.last_error = str(exc)
                log.exception("监听循环出错")
                if self._stop.wait(30):
                    break

    def _on_scope(self, scope: str, slots: List[Slot]) -> None:
        with self._lock:
            self.slots[scope] = list(slots)

    def replace_slots(self, slots: List[Slot]) -> None:
        grouped: Dict[str, List[Slot]] = {}
        for slot in slots:
            key = f"{slot.hospital}|{slot.department}|{slot.date}"
            grouped.setdefault(key, []).append(slot)
        with self._lock:
            self.slots = grouped

    def all_slots(self) -> List[Slot]:
        with self._lock:
            values = [s for group in self.slots.values() for s in group]
        return sorted(values, key=lambda s: (s.date, s.hospital, s.period))

    def status(self) -> Dict[str, Any]:
        with self._lock:
            events = list(self.events)
        return {
            "running": self.running,
            "last_run": _iso(self.last_run),
            "next_run": _iso(self.next_run),
            "last_error": self.last_error,
            "events": events[-80:],
            "slots": [_slot_dict(s) for s in self.all_slots()],
        }


def _save_config(cfg: Config) -> None:
    base = Path(cfg.config_path).resolve().parent

    def rel(path) -> str:
        try:
            return str(Path(path).resolve().relative_to(base))
        except ValueError:
            return str(path)

    data = {
        "poll": asdict(cfg.poll),
        "notify": asdict(cfg.notify),
        "state_path": rel(cfg.state_path),
        "log_path": rel(cfg.log_path),
        "profile_dir": rel(cfg.profile_dir),
        "targets": [
            {
                "hospital": t.hospital,
                "enabled": t.enabled,
                "hospital_code": t.hospital_code,
                "adapter": t.adapter,
                "profile": t.profile,
                "department": t.department,
                "campus": t.campus,
                "dept_id": t.dept_id,
                "dates": list(t.dates),
                "date_start": t.date_start,
                "date_end": t.date_end,
                "doctor": t.doctor,
                "booking_mode": t.booking_mode,
                "include_expert": t.include_expert,
                "price_min": t.price_min,
                "price_max": t.price_max,
                "window_days": t.window_days,
            }
            for t in cfg.targets
        ],
    }
    path = Path(cfg.config_path)
    backup = path.with_suffix(".yaml.bak")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    tmp = path.with_suffix(".yaml.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, width=100)
    os.replace(tmp, path)


class App:
    def __init__(self, config_path: Path):
        self.config_path = Path(config_path).resolve()
        self.token = secrets.token_urlsafe(24)
        self.monitor = Monitor(self.config_path)
        self.server: Optional[ThreadingHTTPServer] = None
        self.html = (
            Path(__file__).resolve().parent / "webui" / "index.html"
        ).read_text(encoding="utf-8")

    # ---------- 数据 ----------

    def config_payload(self) -> Dict[str, Any]:
        cfg = load_config(str(self.config_path))
        return {
            "targets": [
                {
                    "hospital": t.hospital,
                    "hospital_code": t.hospital_code,
                    "enabled": t.enabled,
                    "department": t.department,
                    "campus": t.campus,
                    "dept_id": t.dept_id,
                    "dates": list(t.dates),
                    "date_start": t.date_start or (t.dates[0] if t.dates else ""),
                    "date_end": t.date_end or (t.dates[-1] if t.dates else ""),
                    "doctor": t.doctor,
                    "booking_mode": t.booking_mode,
                    "include_expert": t.include_expert,
                    "price_min": t.price_min,
                    "price_max": t.price_max,
                    "window_days": t.window_days,
                    "adapter": t.adapter,
                    "profile": t.profile,
                    "has_profile": cfg.profile_path(t).exists(),
                }
                for t in cfg.targets
            ],
            "notify": asdict(cfg.notify),
            "hospitals": {
                "xinhua": {
                    "h5": "https://xinhua.51tingyi.com/home/index",
                    "hint": "新华医院 H5 入口。电脑浏览器会跳微信授权，需要在微信里打开。",
                },
                "fudan_erke": {
                    "h5": "https://h5.wdjky.com/",
                    "hint": "复旦儿科 H5（健康云/小布医生）。同样需要在微信里打开。",
                },
            },
            "running": self.monitor.running,
        }

    def update_config(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cfg = load_config(str(self.config_path))
        by_code = {t.hospital_code: t for t in cfg.targets}

        for item in payload.get("targets") or []:
            target = by_code.get(str(item.get("hospital_code", "")))
            if target is None:
                continue
            if "enabled" in item:
                target.enabled = bool(item["enabled"])
            if "department" in item:
                dept = str(item.get("department") or "").strip()
                if dept:
                    target.department = dept
            if "campus" in item:
                target.campus = str(item.get("campus") or "").strip()
            if "doctor" in item:
                target.doctor = str(item.get("doctor") or "").strip()
            if "booking_mode" in item:
                mode = str(item.get("booking_mode") or "appointment").strip()
                if mode not in ("appointment", "register"):
                    raise ValueError("未知挂号类型")
                target.booking_mode = mode
            if "include_expert" in item:
                target.include_expert = bool(item.get("include_expert"))
            if "price_min" in item:
                target.price_min = float(item.get("price_min") or 0)
            if "price_max" in item:
                target.price_max = float(item.get("price_max") or 0)
            if "dept_id" in item:
                target.dept_id = str(item.get("dept_id") or "").strip()
            if "date_start" in item or "date_end" in item:
                raw_start = str(item.get("date_start") or "").strip()
                raw_end = str(item.get("date_end") or "").strip()
                start = parse_date(raw_start)
                end = parse_date(raw_end)
                if not raw_start and not raw_end:
                    target.date_start = ""
                    target.date_end = ""
                    target.dates = []
                    target.window_days = max(1, target.window_days or 7)
                else:
                    if not start or not end:
                        raise ValueError("开始日期和结束日期都要填")
                    if start > end:
                        raise ValueError("开始日期不能晚于结束日期")
                    if (date.fromisoformat(end) - date.fromisoformat(start)).days > 31:
                        raise ValueError("日期范围最多 31 天")
                    target.date_start = start
                    target.date_end = end
                    target.dates = []
                    target.window_days = 0
            elif "date" in item:
                raw = str(item.get("date") or "").strip()
                if raw:
                    parsed = parse_date(raw)
                    if not parsed:
                        raise ValueError(f"日期格式不对：{raw}")
                    target.dates = [parsed]
                    target.date_start = parsed
                    target.date_end = parsed
                else:
                    target.dates = []
                    target.date_start = ""
                    target.date_end = ""
                    target.window_days = max(1, target.window_days or 7)

        for target in cfg.targets:
            if target.price_min < 0 or target.price_max < 0:
                raise ValueError("价格不能是负数")
            if target.price_min and target.price_max and target.price_min > target.price_max:
                raise ValueError("最低价不能高于最高价")
            if target.enabled and target.adapter == "xinhua":
                if not target.dept_id:
                    raise ValueError("请选择科室（新华需要科室代码）")
                if not target.date_start or not target.date_end:
                    raise ValueError("请选择开始日期和结束日期")

        notify = payload.get("notify") or {}
        channel = str(notify.get("channel") or cfg.notify.channel)
        if channel not in _CHANNELS:
            raise ValueError(f"未知通知渠道：{channel}")
        cfg.notify.channel = channel
        for key in ("serverchan_sendkey", "pushplus_token", "wecom_webhook"):
            if key in notify:
                setattr(cfg.notify, key, str(notify.get(key) or ""))

        was_running = self.monitor.running
        if was_running:
            self.monitor.stop()
        _save_config(cfg)
        if was_running:
            self.monitor.start()
        return self.config_payload()

    def doctors(self, campus: str = "", dept_id: str = "") -> List[Dict[str, Any]]:
        cfg = load_config(str(self.config_path))
        target = next((t for t in cfg.targets if t.adapter == "xinhua"), None)
        if target is None:
            raise ValueError("没有配置新华的 target")
        adapter = XinhuaAdapter(cfg, target)
        if campus:
            adapter.set_campus(campus)
        if dept_id:
            adapter.section_code = dept_id
        return adapter.fetch_doctors()

    def department_groups(self, campus: str = "") -> List[Dict[str, Any]]:
        cfg = load_config(str(self.config_path))
        target = next((t for t in cfg.targets if t.adapter == "xinhua"), None)
        if target is None:
            raise ValueError("没有配置新华的 target")
        adapter = XinhuaAdapter(cfg, target)
        if campus:
            adapter.set_campus(campus)
        return adapter.fetch_department_groups()

    # ---------- 动作 ----------

    def start_monitor(self) -> None:
        self.monitor.start()

    def stop_monitor(self) -> None:
        self.monitor.stop()

    def check_once(self) -> List[Slot]:
        cfg = load_config(str(self.config_path))
        if not any(t.enabled for t in cfg.targets):
            raise ValueError("没有启用的监听目标。")
        slots = collect(cfg, verbose=False)
        self.monitor.replace_slots(slots)
        return slots

    def import_curl(self, hospital: str, curl_text: str) -> Dict[str, Any]:
        cfg = load_config(str(self.config_path))
        target = next(
            (
                t
                for t in cfg.targets
                if hospital in (t.hospital_code, t.hospital, t.profile)
            ),
            None,
        )
        if target is None:
            raise ValueError(f"配置里没有 {hospital}")

        captured = parse_curl(curl_text)

        if target.adapter == "fudan_erke":
            profile_path = cfg.profile_path(target)
            profile = {}
            if profile_path.exists():
                with profile_path.open("r", encoding="utf-8") as f:
                    profile = yaml.safe_load(f) or {}
            lower = {str(k).lower(): str(v) for k, v in captured.headers.items()}
            if lower.get("token"):
                profile["token"] = lower["token"]
            if lower.get("channelcode"):
                profile["channel_code"] = lower["channelcode"]
            if lower.get("appid"):
                profile["appid"] = lower["appid"]
            if lower.get("lightappcode"):
                profile["light_app_code"] = lower["lightappcode"]
            if captured.cookies:
                profile["cookies"] = captured.cookies
            try:
                body = json.loads(captured.body or "{}")
            except ValueError:
                body = {}
            if isinstance(body, dict) and body.get("accountId"):
                profile["account_id"] = str(body["accountId"])
            with profile_path.open("w", encoding="utf-8") as f:
                yaml.safe_dump(profile, f, allow_unicode=True, sort_keys=False, width=120)
            _save_config(cfg)
            adapter = FudanErkeAdapter(cfg, target)
            day = (resolve_dates(target) or [date.today().isoformat()])[0]
            slots = adapter.fetch_slots(day)
            self.monitor.replace_slots(slots)
            return {
                "ok": True,
                "slots": [_slot_dict(s) for s in slots],
                "mapping": {},
                "message": "复旦儿登录态已更新，接口已用新 token 验证。",
                "date": day,
            }

        if target.adapter == "xinhua":
            profile_path = cfg.profile_path(target)
            profile = {}
            if profile_path.exists():
                with profile_path.open("r", encoding="utf-8") as f:
                    profile = yaml.safe_load(f) or {}
            if captured.cookies:
                profile["cookies"] = captured.cookies
            if captured.headers:
                profile["headers"] = captured.headers
            dept_value = find_dept_param(captured)
            if dept_value:
                profile["section_code"] = dept_value
                target.dept_id = dept_value
            profile.setdefault("name", name if "name" in dir() else "xinhua")
            with profile_path.open("w", encoding="utf-8") as f:
                yaml.safe_dump(profile, f, allow_unicode=True, sort_keys=False, width=120)
            _save_config(cfg)
            adapter = XinhuaAdapter(cfg, target)
            day = (resolve_dates(target) or [date.today().isoformat()])[0]
            slots = adapter.fetch_slots(day)
            self.monitor.replace_slots(slots)
            return {
                "ok": True,
                "slots": [_slot_dict(s) for s in slots],
                "mapping": {},
                "message": "新华登录态已更新，接口已用新 Cookie 验证。",
                "date": day,
            }

        dept_value = find_dept_param(captured)
        if dept_value:
            # 抓包里实际用的科室参数，直接沿用，避免换科室后 ID 对不上
            target.dept_id = dept_value
        if not target.dates:
            captured_date = parse_date(find_date_param(captured))
            if captured_date:
                target.dates = [captured_date]

        name = target.profile or target.hospital_code or "profile"
        target.profile = name
        profile_path = cfg.profile_path(target)
        profile_path.parent.mkdir(parents=True, exist_ok=True)

        profile = build_profile(captured, name=name, hospital=target.hospital)
        with profile_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(profile, f, allow_unicode=True, sort_keys=False, width=120)

        day = (resolve_dates(target) or [date.today().isoformat()])[0]
        adapter = GenericAdapter(cfg, target)
        data = adapter.raw_fetch(day)
        guessed = guess_extract(data)
        profile["extract"] = guessed
        with profile_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(profile, f, allow_unicode=True, sort_keys=False, width=120)

        target.adapter = "generic"
        _save_config(cfg)

        fresh = GenericAdapter(cfg, target)
        slots = fresh.fetch_slots(day)
        self.monitor.replace_slots(slots)
        return {
            "ok": True,
            "slots": [_slot_dict(s) for s in slots],
            "mapping": guessed,
            "date": day,
        }

    def test_notify(self) -> None:
        cfg = load_config(str(self.config_path))
        Notifier(cfg.notify).send_raw(
            "号源监听 · 通知测试",
            "### 通知已打通\n\n收到这条，说明微信推送配置没问题。",
        )

    def quit(self) -> None:
        self.monitor.stop()
        if self.server is not None:
            threading.Timer(0.2, self.server.shutdown).start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app: App = None  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    # ---------- 响应 ----------

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _authorized(self) -> bool:
        return self.headers.get("X-HMT-Token") == self.app.token

    def _error(self, exc: Exception, code: int = 400) -> None:
        self._json({"error": str(exc)}, code)

    # ---------- GET ----------

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            html = self.app.html.replace("__TOKEN__", self.app.token)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if not path.startswith("/api/"):
            self._json({"error": "not found"}, 404)
            return
        if not self._authorized():
            self._json({"error": "unauthorized"}, 401)
            return
        try:
            if path == "/api/config":
                self._json(self.app.config_payload())
            elif path == "/api/status":
                self._json(self.app.monitor.status())
            elif path == "/api/depts":
                query = parse_qs(urlsplit(self.path).query)
                campus = (query.get("campus") or [""])[0]
                self._json({"groups": self.app.department_groups(campus)})
            elif path == "/api/doctors":
                query = parse_qs(urlsplit(self.path).query)
                campus = (query.get("campus") or [""])[0]
                dept_id = (query.get("dept_id") or [""])[0]
                self._json({"doctors": self.app.doctors(campus, dept_id)})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._error(exc, 500)

    # ---------- POST ----------

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            self._json({"error": "not found"}, 404)
            return
        if not self._authorized():
            self._json({"error": "unauthorized"}, 401)
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "请求体不是合法 JSON"}, 400)
            return
        if not isinstance(payload, dict):
            self._json({"error": "请求体必须是对象"}, 400)
            return

        try:
            if path == "/api/config":
                self._json(self.app.update_config(payload))
            elif path == "/api/monitor/start":
                self.app.start_monitor()
                self._json({"ok": True, "status": self.app.monitor.status()})
            elif path == "/api/monitor/stop":
                self.app.stop_monitor()
                self._json({"ok": True, "status": self.app.monitor.status()})
            elif path == "/api/check":
                slots = self.app.check_once()
                self._json({"ok": True, "slots": [_slot_dict(s) for s in slots]})
            elif path == "/api/import":
                hospital = str(payload.get("hospital") or "")
                curl_text = str(payload.get("curl") or "")
                if not curl_text.strip():
                    raise ValueError("先把抓到的 cURL 粘贴进来。")
                self._json(self.app.import_curl(hospital, curl_text))
            elif path == "/api/notify/test":
                self.app.test_notify()
                self._json({"ok": True})
            elif path == "/api/quit":
                self.app.quit()
                self._json({"ok": True})
            else:
                self._json({"error": "not found"}, 404)
        except (ValueError, AdapterError, NotifyError) as exc:
            self._error(exc, 400)
        except Exception as exc:  # noqa: BLE001
            log.exception("界面请求失败")
            self._error(exc, 500)


def _setup_logging(config_path: Path) -> None:
    logger = logging.getLogger("hmt")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False
    try:
        from logging.handlers import RotatingFileHandler

        handler = RotatingFileHandler(
            Path(config_path).parent / "hmt.log",
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-5s %(message)s", "%H:%M:%S")
        )
        logger.addHandler(handler)
    except OSError:
        pass


def _open_ui(url: str) -> None:
    """优先用 Chrome 的 app 模式打开，看起来像一个独立程序。"""
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if chrome.exists():
        try:
            subprocess.Popen(
                [str(chrome), f"--app={url}", "--window-size=1120,900"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except OSError:
            pass
    webbrowser.open(url)


def _read_lock(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (TypeError, ValueError, ProcessLookupError, PermissionError, OSError):
        return False


def _cleanup_lock(path: Path) -> None:
    data = _read_lock(path)
    if data and data.get("pid") == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass


def serve(
    config_path: str = "config.yaml",
    port: int = 8765,
    open_browser: bool = False,
    host: str = "127.0.0.1",
) -> int:
    config_path = Path(config_path).expanduser().resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"找不到配置文件：{config_path}")

    lock_path = config_path.parent / ".hmt-gui.json"
    existing = _read_lock(lock_path)
    if existing and _alive(existing.get("pid")):
        _open_ui(str(existing.get("url") or f"http://{host}:{port}/"))
        return 0

    _setup_logging(config_path)
    app = App(config_path)
    handler = type("HMTRequestHandler", (Handler,), {"app": app})
    httpd: Optional[ThreadingHTTPServer] = None
    for candidate in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer((host, candidate), handler)
            break
        except OSError:
            continue
    if httpd is None:
        raise RuntimeError("没有可用端口，界面启动失败。")

    app.server = httpd
    url = f"http://{host}:{httpd.server_port}/"
    lock_path.write_text(
        json.dumps({"pid": os.getpid(), "port": httpd.server_port, "url": url}),
        encoding="utf-8",
    )
    atexit.register(_cleanup_lock, lock_path)

    if open_browser:
        threading.Timer(0.6, lambda: _open_ui(url)).start()
    print(f"号源监听界面：{url}")
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        _cleanup_lock(lock_path)
    return 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="号源监听图形界面")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    raise SystemExit(
        serve(args.config, port=args.port, open_browser=args.open)
    )
