from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import List, Optional

import yaml

from . import __version__
from .adapters import AdapterError, get_adapter
from .adapters.generic import GenericAdapter
from .capture import build_profile, find_dept_param, guess_extract, parse_curl, parse_har
from .config import Config, ConfigError, Target, load_config, resolve_dates
from .models import Slot
from .notify import Notifier, NotifyError
from .poller import collect, run_forever, run_once
from .state import StateStore
from .util import parse_date

log = logging.getLogger("hmt")


# ---------- 基础设施 ----------


def setup_logging(cfg: Config, verbose: bool = False) -> None:
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    log.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-5s %(message)s", datefmt="%H:%M:%S"
    )
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(formatter)
    log.addHandler(console)

    try:
        cfg.log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            cfg.log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-5s %(message)s")
        )
        log.addHandler(file_handler)
    except OSError:
        pass


def find_target(cfg: Config, key: Optional[str]) -> Optional[Target]:
    if not key:
        return None
    for target in cfg.targets:
        if key in (
            target.hospital,
            target.hospital_code,
            target.department,
            target.profile,
        ):
            return target
    available = "、".join(
        f"{t.hospital_code or t.hospital}({t.hospital}/{t.department})"
        for t in cfg.targets
    )
    raise SystemExit(f"配置里没有 {key!r}。可选：{available}")


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", text).strip("-").lower()
    return slug or "profile"


def _write_yaml(path: Path, data: dict, force: bool) -> None:
    if path.exists() and not force:
        raise SystemExit(f"{path} 已存在。确认要覆盖就加 --force。")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, width=120)


def _print_slots(slots: List[Slot]) -> None:
    if not slots:
        print("没有查到可约号源。")
        return
    print(f"\n共 {len(slots)} 条可约号源：\n")
    for slot in slots:
        print("  " + slot.line())
    print()


# ---------- 子命令 ----------


def cmd_init(args: argparse.Namespace) -> int:
    template = Path(__file__).resolve().parent / "templates" / "config.example.yaml"
    dest = Path(args.config).expanduser()
    if dest.exists() and not args.force:
        print(f"{dest} 已存在，不覆盖（要重来加 --force）。")
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    (dest.parent / "profiles").mkdir(exist_ok=True)
    print(f"已生成 {dest}")
    print("\n下一步：")
    print("  1. hmt check              # 用内置假数据跑通整条链路")
    print("  2. hmt test-notify        # 测试微信推送")
    print("  3. 按 docs/capture.md 抓一次包，然后 hmt import-curl")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg)
    slots = collect(cfg, target_filter=args.target, dates=args.date, verbose=False)
    _print_slots(slots)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg, verbose=args.verbose)
    if args.once:
        due = run_once(
            cfg,
            target_filter=args.target,
            dates=args.date,
            dry_run=args.dry_run,
            verbose=True,
        )
        print(f"\n本轮新增/应提醒 {len(due)} 条。")
        return 0
    run_forever(cfg, target_filter=args.target, dates=args.date)
    return 0


def cmd_depts(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg)
    target = find_target(cfg, args.hospital)
    if target is None:
        raise SystemExit("请用 --hospital 指定一个目标。")
    if target.adapter == "xinhua":
        adapter = get_adapter(cfg, target)
    elif cfg.profile_path(target).exists():
        adapter = GenericAdapter(cfg, target)
    else:
        adapter = get_adapter(cfg, target)
    departments = adapter.fetch_departments()
    if not departments:
        print("没有拿到科室列表。")
        return 0
    print(f"\n{target.hospital} 可选科室：\n")
    for dept in departments:
        print(f"  {dept.id}\t{dept.name}")
    print("\n把 dept_id 填进 config.yaml 对应 target。")
    return 0


def cmd_import_curl(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.file in ("-", ""):
        text = sys.stdin.read()
    else:
        text = Path(args.file).expanduser().read_text(encoding="utf-8")
    captured = parse_curl(text)
    return _save_captured(cfg, captured, args)


def cmd_import_har(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    captured = parse_har(args.har, args.match)
    return _save_captured(cfg, captured, args)


def _save_captured(cfg: Config, captured, args: argparse.Namespace) -> int:
    target = None
    for item in cfg.targets:
        if args.hospital in (
            item.hospital,
            item.hospital_code,
            item.profile,
            item.department,
        ):
            target = item
            break

    if target is not None and target.adapter == "xinhua":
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
        _write_yaml(profile_path, profile, force=True)
        print(f"已更新新华登录态 {profile_path}")
        print("下一步：hmt probe --hospital xinhua")
        return 0

    name = args.name or (
        (target.profile or target.hospital_code) if target else _slug(args.hospital)
    )
    hospital = target.hospital if target else args.hospital
    profile = build_profile(captured, name=name, hospital=hospital)
    path = cfg.profile_dir / f"{name}.yaml"
    _write_yaml(path, profile, force=args.force)

    request = profile["request"]
    print(f"已保存 {path}")
    print(f"  {request['method']} {request['url']}")
    print(f"  请求头 {len(request.get('headers') or {})} 个｜Cookie：{'有' if request.get('cookies') else '没有'}")
    if request.get("json") is not None:
        print("  请求体：JSON（日期/科室参数已自动替换成 {{date}} / {{dept_id}}）")
    elif request.get("data") is not None:
        print("  请求体：表单/原始文本")
    print("\n注意：profile 里有登录态，别提交到 git。")
    print("\n下一步：")
    print(f"  hmt probe --hospital {name} --save   # 发一次真实请求，自动猜字段")
    print("  然后把 config.yaml 里该 target 的 adapter 改成 generic")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg)
    target = find_target(cfg, args.hospital)
    if target is None:
        raise SystemExit("请用 --hospital 指定一个目标。")

    # probe 的目的就是验证 profile，所以只要 profile 存在就用 generic，
    # 不必先把 config 里的 adapter 改过来。
    if target.adapter == "xinhua":
        adapter = get_adapter(cfg, target)
    elif cfg.profile_path(target).exists():
        adapter = GenericAdapter(cfg, target)
    else:
        adapter = get_adapter(cfg, target)

    day = parse_date(args.date) or (
        (resolve_dates(target) or [date.today().isoformat()])[0]
    )
    data = adapter.raw_fetch(day)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    print(text[:20000])
    if len(text) > 20000:
        print(f"\n...（省略 {len(text) - 20000} 字符）")

    if args.save or getattr(adapter, "name", "") == "generic":
        guessed = guess_extract(data)
        print("\n自动猜测的 extract：\n")
        print(yaml.safe_dump(guessed, allow_unicode=True, sort_keys=False))

    if args.save:
        if getattr(adapter, "name", "") != "generic":
            print("mock adapter 不需要保存 extract。")
            return 0
        path = cfg.profile_path(target)
        with path.open("r", encoding="utf-8") as f:
            profile = yaml.safe_load(f) or {}
        profile["extract"] = guessed
        with path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(profile, f, allow_unicode=True, sort_keys=False, width=120)
        print(f"\n已写入 {path}")
        print("立刻用新映射查一次：\n")
        fresh = get_adapter(cfg, target)
        try:
            slots = fresh.fetch_slots(day)
            _print_slots(slots)
        except AdapterError as exc:
            print(f"映射还不对：{exc}")
            return 1
    return 0


def cmd_test_notify(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    notifier = Notifier(cfg.notify)
    ok = notifier.send_raw(
        "hmt 通知测试",
        "### 通知打通了\n\n这是一条测试消息，收到就说明微信推送配置没问题。",
    )
    print("已发送。" if ok else "没有发送。")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    store = StateStore(cfg.state_path)
    try:
        rows = store.summary()
        if not rows:
            print("状态库还是空的，先跑一次 `hmt check` 或 `hmt watch --once`。")
            return 0
        print(f"\n状态库：{cfg.state_path}（共 {store.total()} 条）\n")
        for row in rows:
            print(f"  {row['scope']}  当前 {row['n']} 条  最后查询 {row['last_seen']}")
        print()
    finally:
        store.close()
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    from .web import serve

    return serve(args.config, port=args.port, open_browser=args.open)


def cmd_guide(args: argparse.Namespace) -> int:
    doc = Path(__file__).resolve().parent.parent / "docs" / "capture.md"
    print("抓包三步：")
    print("  1. 手机装 Proxyman/Charles 证书，连电脑代理；")
    print("  2. 微信里打开公众号 → 预约挂号 → 选科室 → 选日期，让号源列表刷出来；")
    print("  3. 在抓包工具里找到那次“查询排班/号源”的请求，右键 Copy as cURL。")
    print()
    print("然后：")
    print("  pbpaste | hmt import-curl --hospital xinhua")
    print("  hmt probe --hospital xinhua --save")
    print("  # 把 config.yaml 里 adapter 改成 generic，再 hmt check")
    print()
    if doc.exists():
        print(f"完整图文说明：{doc}")
    return 0


# ---------- 入口 ----------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hmt",
        description="医院公众号号源监听（只查询和提醒，不抢号）",
    )
    parser.add_argument(
        "--config",
        default=os.environ.get("HMT_CONFIG", "config.yaml"),
        help="配置文件路径，默认 config.yaml",
    )
    parser.add_argument("--version", action="version", version=f"hmt {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="生成 config.yaml")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("check", help="查一次当前号源（不推送）")
    p.add_argument("--target", help="只查某个医院/科室")
    p.add_argument("--date", action="append", help="指定日期，可重复")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("watch", help="持续监听并推送")
    p.add_argument("--once", action="store_true", help="只跑一轮")
    p.add_argument("--dry-run", action="store_true", help="只比对，不真的推送")
    p.add_argument("--target", help="只监听某个医院/科室")
    p.add_argument("--date", action="append", help="指定日期，可重复")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("depts", help="列出某医院的科室")
    p.add_argument("--hospital", required=True)
    p.set_defaults(func=cmd_depts)

    p = sub.add_parser("import-curl", help="从 cURL 导入抓包结果")
    p.add_argument("--hospital", required=True)
    p.add_argument("--file", default="-", help="cURL 文件，默认从 stdin 读")
    p.add_argument("--name", help="profile 名称，默认用 hospital_code")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_import_curl)

    p = sub.add_parser("import-har", help="从 HAR 文件导入抓包结果")
    p.add_argument("--hospital", required=True)
    p.add_argument("--har", required=True)
    p.add_argument("--match", required=True, help="URL 里包含的关键字")
    p.add_argument("--name")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_import_har)

    p = sub.add_parser("probe", help="发一次真实请求并猜字段")
    p.add_argument("--hospital", required=True)
    p.add_argument("--date", help="默认今天")
    p.add_argument("--save", action="store_true", help="把猜到的 extract 写回 profile")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("test-notify", help="发一条测试通知")
    p.set_defaults(func=cmd_test_notify)

    p = sub.add_parser("status", help="看已记录的号源")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("web", help="打开图形界面")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("guide", help="抓包指引")
    p.set_defaults(func=cmd_guide)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    except (AdapterError, NotifyError, ValueError) as exc:
        print(f"出错了：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已停止。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
