from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .util import parse_date, resolve_path

_DATE_KEYS = {
    "date",
    "scheduledate",
    "schedule_date",
    "visitdate",
    "visit_date",
    "appointmentdate",
    "appointment_date",
    "reservedate",
    "reserve_date",
    "regdate",
    "reg_date",
    "day",
    "days",
}
_DEPT_KEYS = {
    "deptcode",
    "dept_code",
    "deptid",
    "dept_id",
    "departmentid",
    "department_id",
    "departmentcode",
    "department_code",
    "dept",
    "deptname",
    "dept_name",
    "department",
    "departmentname",
}

_DROP_HEADERS = {
    "host",
    "content-length",
    "connection",
    "accept-encoding",
    "cookie",
    ":authority",
    ":method",
    ":path",
    ":scheme",
}


@dataclass
class CapturedRequest:
    method: str = "GET"
    url: str = ""
    headers: Dict[str, str] = field(default_factory=dict)
    cookies: str = ""
    body: Optional[str] = None
    content_type: str = ""


def _split_header(text: str) -> Tuple[str, str]:
    if ":" not in text:
        return text.strip(), ""
    name, value = text.split(":", 1)
    return name.strip(), value.strip()


def _clean_headers(headers: Dict[str, str]) -> Tuple[Dict[str, str], str]:
    cleaned: Dict[str, str] = {}
    cookies = ""
    for name, value in headers.items():
        if name.lower() in _DROP_HEADERS:
            if name.lower() == "cookie":
                cookies = value
            continue
        cleaned[name] = value
    return cleaned, cookies


def parse_curl(text: str) -> CapturedRequest:
    """解析 Chrome / Charles / Proxyman 复制出来的 cURL。"""
    text = re.sub(r"\\\r?\n", " ", text)
    text = re.sub(r"\^\r?\n", " ", text)
    text = text.strip()
    if not text:
        raise ValueError("cURL 文本是空的。")

    tokens = shlex.split(text)
    if tokens and tokens[0].lower() == "curl":
        tokens = tokens[1:]

    method = ""
    url = ""
    headers: Dict[str, str] = {}
    cookies = ""
    body_parts: List[str] = []

    value_flags = {
        "-X": "method",
        "--request": "method",
        "-H": "header",
        "--header": "header",
        "-b": "cookie",
        "--cookie": "cookie",
        "-d": "data",
        "--data": "data",
        "--data-raw": "data",
        "--data-binary": "data",
        "--data-urlencode": "data",
        "--url": "url",
        "-A": "user-agent",
        "--user-agent": "user-agent",
        "-e": "referer",
        "--referer": "referer",
    }

    i = 0
    while i < len(tokens):
        token = tokens[i]
        flag = value_flags.get(token)
        if flag:
            if i + 1 >= len(tokens):
                break
            value = tokens[i + 1]
            if flag == "method":
                method = value
            elif flag == "header":
                name, val = _split_header(value)
                if name:
                    headers[name] = val
            elif flag == "cookie":
                cookies = value
            elif flag == "data":
                body_parts.append(value)
            elif flag == "url":
                url = value
            elif flag == "user-agent":
                headers["User-Agent"] = value
            elif flag == "referer":
                headers["Referer"] = value
            i += 2
            continue
        if token.startswith("-"):
            i += 1
            continue
        if not url:
            url = token
        i += 1

    if not url:
        raise ValueError("没有从 cURL 里找到 URL。")
    if not method:
        method = "POST" if body_parts else "GET"

    body = "&".join(body_parts) if body_parts else None
    cleaned, header_cookie = _clean_headers(headers)
    content_type = ""
    for name, value in cleaned.items():
        if name.lower() == "content-type":
            content_type = value
    return CapturedRequest(
        method=method.upper(),
        url=url,
        headers=cleaned,
        cookies=cookies or header_cookie,
        body=body,
        content_type=content_type,
    )


def parse_har(path: str, match: str) -> CapturedRequest:
    """从 HAR 里挑出 URL 包含 match 的最后一条请求。"""
    with open(path, "r", encoding="utf-8") as f:
        har = json.load(f)
    entries = (har.get("log") or {}).get("entries") or []
    hits = [
        e for e in entries if match in ((e.get("request") or {}).get("url") or "")
    ]
    if not hits:
        raise ValueError(f"HAR 里没有 URL 包含 {match!r} 的请求。")
    entry = hits[-1]
    req = entry.get("request") or {}
    headers = {
        h.get("name", ""): h.get("value", "")
        for h in req.get("headers") or []
        if h.get("name") and not h["name"].startswith(":")
    }
    cleaned, cookies = _clean_headers(headers)
    content_type = ""
    for name, value in cleaned.items():
        if name.lower() == "content-type":
            content_type = value
    post = req.get("postData") or {}
    return CapturedRequest(
        method=str(req.get("method", "GET")).upper(),
        url=str(req.get("url", "")),
        headers=cleaned,
        cookies=cookies,
        body=post.get("text"),
        content_type=content_type or str(post.get("mimeType", "")),
    )


def _template_value(key: str, value: str) -> str:
    kl = key.lower()
    if kl in _DATE_KEYS:
        iso = parse_date(value)
        if iso:
            text = str(value)
            if re.fullmatch(r"\d{8}", text):
                return "{{date:compact}}"
            if "年" in text:
                return "{{date:cn}}"
            if "/" in text:
                return "{{date:slash}}"
            if re.fullmatch(r"\d{13}", text):
                return "{{date:ms}}"
            return "{{date}}"
    if kl in _DEPT_KEYS:
        return "{{dept_name}}" if "name" in kl else "{{dept_id}}"
    return value


def _template_pairs(pairs: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    return [(k, _template_value(k, v)) for k, v in pairs]


def _template_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _template_json_value(k, v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_template_json(v) for v in obj]
    return obj


def _template_json_value(key: str, value: Any) -> Any:
    if isinstance(value, str):
        return _template_value(key, value)
    if isinstance(value, (dict, list)):
        return _template_json(value)
    return value


def autotemplate(
    url: str, body: Optional[str], content_type: str = ""
) -> Tuple[str, Optional[Any], str]:
    """把日期、科室参数替换成占位符，返回 (url, body, body_kind)。"""
    parts = urlsplit(url)
    if parts.query:
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        new_query = urlencode(_template_pairs(pairs), safe="{{}}:")
        url = urlunsplit(
            (parts.scheme, parts.netloc, parts.path, new_query, parts.fragment)
        )

    if body is None:
        return url, None, "none"

    looks_json = "json" in content_type.lower() or body.lstrip().startswith(
        ("{", "[")
    )
    if looks_json:
        try:
            data = json.loads(body)
        except ValueError:
            return url, body, "raw"
        return url, _template_json(data), "json"

    if "=" in body:
        pairs = parse_qsl(body, keep_blank_values=True)
        if pairs:
            return url, dict(_template_pairs(pairs)), "form"

    return url, body, "raw"


def _iter_params(cap: CapturedRequest):
    for key, value in parse_qsl(urlsplit(cap.url).query, keep_blank_values=True):
        yield key, value
    if not cap.body:
        return
    try:
        data = json.loads(cap.body)
    except ValueError:
        if "=" in cap.body:
            for key, value in parse_qsl(cap.body, keep_blank_values=True):
                yield key, value
        return
    yield from _walk_json(data)


def _walk_json(obj: Any):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, (str, int, float)):
                yield str(key), str(value)
            elif isinstance(value, (dict, list)):
                yield from _walk_json(value)
    elif isinstance(obj, list):
        for value in obj[:5]:
            yield from _walk_json(value)


def find_param(cap: CapturedRequest, keys) -> str:
    for key, value in _iter_params(cap):
        if key.lower() in keys and value:
            return value
    return ""


def find_dept_param(cap: CapturedRequest) -> str:
    return find_param(cap, _DEPT_KEYS)


def find_date_param(cap: CapturedRequest) -> str:
    return find_param(cap, _DATE_KEYS)


def build_profile(
    cap: CapturedRequest, name: str, hospital: str = ""
) -> Dict[str, Any]:
    url, body, kind = autotemplate(cap.url, cap.body, cap.content_type)
    request: Dict[str, Any] = {
        "method": cap.method,
        "url": url,
        "headers": dict(cap.headers),
    }
    if cap.cookies:
        request["cookies"] = cap.cookies
    if kind == "json":
        request["json"] = body
    elif kind in ("form", "raw"):
        request["data"] = body

    return {
        "name": name,
        "hospital": hospital or name,
        "request": request,
        "extract": {"items": "", "fields": {}},
    }


# ---------- 响应结构猜测 ----------


def _collect_lists(
    obj: Any, path: str = "", depth: int = 0, out: Optional[List] = None
) -> List[Tuple[str, List]]:
    if out is None:
        out = []
    if depth > 6:
        return out
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict):
            out.append((path or "@", obj))
        for i, value in enumerate(obj[:3]):
            _collect_lists(value, f"{path}[{i}]" if path else f"[{i}]", depth + 1, out)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            child = f"{path}.{key}" if path else key
            _collect_lists(value, child, depth + 1, out)
    return out


def _pick(keys: List[str], includes: List[str], excludes: Tuple[str, ...] = ()) -> str:
    for inc in includes:
        for key in keys:
            kl = key.lower()
            if inc in kl and not any(ex in kl for ex in excludes):
                return key
    return ""


def _pick_exact(keys: List[str], names: Tuple[str, ...]) -> str:
    for key in keys:
        if key.lower() in names:
            return key
    return ""


def guess_extract(data: Any) -> Dict[str, Any]:
    """从一份真实响应里猜 extract.items / fields。"""
    candidates = _collect_lists(data)
    if not candidates:
        return {"items": "", "fields": {}}

    def score(item: Tuple[str, List]) -> float:
        path, rows = item
        keys = set()
        for row in rows[:20]:
            keys.update(row.keys())
        lowered = [k.lower() for k in keys]
        s = 0.0
        for kw in (
            "date",
            "time",
            "remain",
            "surplus",
            "doctor",
            "schedule",
            "period",
            "fee",
            "dept",
        ):
            if any(kw in k for k in lowered):
                s += 1
        s += min(len(rows), 3) * 0.2
        if any(x in path.lower() for x in ("list", "row", "result", "schedule", "data")):
            s += 0.5
        return s

    path, rows = max(candidates, key=score)
    keys = sorted({k for row in rows[:20] for k in row.keys()})

    fields = {
        "date": _pick(
            keys, ["scheduledate", "visitdate", "appointmentdate", "reservedate", "date", "day"]
        ),
        "period": _pick(
            keys,
            ["timesegment", "period", "ampm", "halfday", "segment", "time"],
            excludes=("start", "end", "date"),
        ),
        "start": _pick(keys, ["starttime", "begintime", "fromtime", "start"]),
        "end": _pick(keys, ["endtime", "totime", "end"]),
        "doctor": _pick(
            keys,
            ["doctorname", "doctor", "expertname", "expert", "physician", "staffname"],
        ),
        "remaining": _pick(
            keys,
            [
                "remaincount",
                "remainnum",
                "remaining",
                "surplus",
                "leftnum",
                "left",
                "available",
                "stock",
                "num",
                "count",
            ],
        ),
        "fee": _pick(keys, ["fee", "price", "amount", "cost", "money"]),
        "id": _pick_exact(
            keys, ("id", "scheduleid", "schedule_id", "seq", "scheduleno", "no")
        ),
    }
    return {"items": path, "fields": {k: v for k, v in fields.items() if v}}


def sample_items(profile: Dict[str, Any], data: Any) -> List[Dict[str, Any]]:
    path = (profile.get("extract") or {}).get("items") or ""
    value = resolve_path(data, path) if path else data
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []
