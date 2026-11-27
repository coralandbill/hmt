import json
import logging
import tempfile
import threading
from collections import deque
import unittest
from datetime import date, datetime
from pathlib import Path

from hmt.capture import autotemplate, find_dept_param, guess_extract, parse_curl
from hmt.config import Config, PollConfig, Target, load_config, resolve_dates
from hmt.poller import filter_slots, in_active_hours, is_burst, next_delay
from hmt.models import Slot
from hmt.state import StateStore
from hmt.util import looks_expert, parse_date, render, resolve_path, to_int


class TestUtil(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(parse_date("2026-12-01"), "2026-12-01")
        self.assertEqual(parse_date("2026/12/1"), "2026-12-01")
        self.assertEqual(parse_date("20261201"), "2026-12-01")
        self.assertEqual(parse_date("2026年12月1日"), "2026-12-01")
        self.assertIsNone(parse_date("上午"))
        self.assertIsNone(parse_date(""))

    def test_resolve_path(self):
        data = {"data": {"list": [{"name": "a"}, {"name": "b"}]}}
        self.assertEqual(resolve_path(data, "data.list[1].name"), "b")
        self.assertIsNone(resolve_path(data, "data.nope"))
        self.assertEqual(resolve_path(data, "@"), data)

    def test_to_int(self):
        self.assertEqual(to_int("余 3"), 3)
        self.assertEqual(to_int("有"), 1)
        self.assertEqual(to_int("约满"), 0)
        self.assertIsNone(to_int("未知"))


class TestCapture(unittest.TestCase):
    def test_parse_get_curl(self):
        text = (
            "curl 'https://example.com/api/schedule?date=2026-12-01&deptCode=123' "
            "-H 'Cookie: SESSION=abc; token=xyz' "
            "-H 'User-Agent: MicroMessenger'"
        )
        cap = parse_curl(text)
        self.assertEqual(cap.method, "GET")
        self.assertIn("deptCode=123", cap.url)
        self.assertEqual(cap.cookies, "SESSION=abc; token=xyz")
        self.assertNotIn("Cookie", cap.headers)
        self.assertEqual(cap.headers["User-Agent"], "MicroMessenger")

    def test_parse_post_json_curl(self):
        text = (
            "curl 'https://example.com/api/schedule' -X POST "
            "-H 'Content-Type: application/json' "
            "--data-raw '{\"scheduleDate\":\"2026-12-01\",\"deptCode\":\"D1\"}'"
        )
        cap = parse_curl(text)
        self.assertEqual(cap.method, "POST")
        url, body, kind = autotemplate(cap.url, cap.body, cap.content_type)
        self.assertEqual(kind, "json")
        self.assertEqual(body["scheduleDate"], "{{date}}")
        self.assertEqual(body["deptCode"], "{{dept_id}}")

    def test_autotemplate_query(self):
        url, body, kind = autotemplate(
            "https://example.com/api?date=2026-12-01&deptId=9&x=1", None
        )
        self.assertIn("date={{date}}", url)
        self.assertIn("deptId={{dept_id}}", url)
        self.assertIn("x=1", url)
        self.assertIsNone(body)

    def test_date_formats(self):
        self.assertEqual(render("{{date:compact}}", {"date": "2026-12-01"}), "20261201")
        self.assertEqual(render("{{date:slash}}", {"date": "2026-12-01"}), "2026/12/01")
        self.assertEqual(render("{{date:cn}}", {"date": "2026-12-01"}), "2026年12月1日")

    def test_autotemplate_date_formats(self):
        url, _, _ = autotemplate("https://x/api?date=2026/12/01&deptName=儿科", None)
        self.assertIn("date={{date:slash}}", url)
        self.assertIn("deptName={{dept_name}}", url)

    def test_find_dept_param(self):
        cap = parse_curl(
            "curl 'https://x/api?deptCode=D9&date=2026-12-01'"
        )
        self.assertEqual(find_dept_param(cap), "D9")

    def test_guess_extract(self):
        data = {
            "code": 0,
            "data": {
                "list": [
                    {
                        "scheduleDate": "2026-12-01",
                        "periodName": "上午",
                        "remainCount": 3,
                        "doctorName": "张医生",
                        "fee": "25",
                    }
                ]
            },
        }
        guessed = guess_extract(data)
        self.assertEqual(guessed["items"], "data.list")
        self.assertEqual(guessed["fields"]["remaining"], "remainCount")
        self.assertEqual(guessed["fields"]["doctor"], "doctorName")


class TestWebBuffer(unittest.TestCase):
    def test_buffer_handler_does_not_deadlock(self):
        from hmt.web import _BufferHandler

        events = deque()
        handler = _BufferHandler(events, threading.Lock())
        logger = logging.getLogger("hmt-test-buffer")
        logger.handlers[:] = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.info("hello")
        self.assertEqual(events[-1]["msg"], "hello")


class TestXinhuaAdapter(unittest.TestCase):
    def test_parse_detail_slots(self):
        from hmt.adapters.xinhua import XinhuaAdapter

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "profiles").mkdir()
            (base / "profiles" / "xinhua.yaml").write_text(
                'cookies: "JSESSIONID=x"\n'
                "headers: {}\n"
                'hospital_id: "34"\n'
                'section_code: "12004000"\n',
                encoding="utf-8",
            )
            (base / "config.yaml").write_text(
                """
targets:
  - hospital: 上海新华医院
    hospital_code: xinhua
    adapter: xinhua
    profile: xinhua
    department: 儿呼吸内科
    dept_id: "12004000"
    dates: ["2026-11-28"]
""",
                encoding="utf-8",
            )
            cfg = load_config(str(base / "config.yaml"))
            adapter = XinhuaAdapter(cfg, cfg.targets[0])
            adapter._doctor_list = lambda _date: [{"id": 1, "name": "特需专家"}]
            adapter._get = lambda params, referer="": {
                "cliniclist": {
                    "杨浦院区": {
                        "特需门诊B-儿童哮喘": [
                            {
                                "date": "2026-11-28",
                                "time": "上午",
                                "type": "特需门诊B-儿童哮喘",
                                "status": 0,
                                "accuratenum": 0,
                            },
                            {
                                "date": "2026-11-28",
                                "time": "下午",
                                "type": "特需门诊B-儿童哮喘",
                                "status": 2,
                                "accuratenum": 3,
                                "regfee": "136元",
                                "ctid": 99,
                            },
                        ]
                    }
                }
            }
            adapter.set_campus("奉贤院区")
            self.assertEqual(adapter.hospital_id, "310")
            adapter.set_campus("杨浦院区")
            self.assertEqual(adapter.hospital_id, "34")

            slots = adapter.fetch_slots("2026-11-28")
            self.assertEqual(len(slots), 1)
            self.assertEqual(slots[0].period, "下午 特需门诊B-儿童哮喘")
            self.assertEqual(slots[0].remaining, 3)
            self.assertEqual(slots[0].doctor, "特需专家")


class TestFudanAdapter(unittest.TestCase):
    def test_parse_schedule_slots(self):
        from hmt.adapters.fudan import FudanErkeAdapter

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "profiles").mkdir()
            (base / "profiles" / "fudan_erke.yaml").write_text(
                'token: "t"\n'
                'account_id: "a"\n'
                'user_id: "u"\n'
                'hospital_id: "h"\n'
                'branch_code: "1000"\n',
                encoding="utf-8",
            )
            (base / "config.yaml").write_text(
                """
targets:
  - hospital: 复旦大学附属儿科医院
    hospital_code: fudan_erke
    adapter: fudan_erke
    profile: fudan_erke
    department: 呼吸综合科
    dept_id: "1110504"
    dates: ["2026-12-11"]
""",
                encoding="utf-8",
            )
            cfg = load_config(str(base / "config.yaml"))
            adapter = FudanErkeAdapter(cfg, cfg.targets[0])
            adapter.fetch_doctors = lambda: [
                {"resourceCode": "1", "resourceName": "张医生"}
            ]
            adapter._post = lambda endpoint, plain: [
                {
                    "branchList": [
                        {
                            "branchName": "复旦大学附属儿科医院",
                            "detailList": [
                                {
                                    "scheduleDate": "2026-12-11",
                                    "startTime": "08:00",
                                    "endTime": "08:15",
                                    "amount": "600.00",
                                    "status": 0,
                                    "remainNum": "2",
                                    "scheduleTypeName": "特需A",
                                    "scheduleId": "s1",
                                }
                            ],
                        }
                    ]
                }
            ]
            slots = adapter.fetch_slots("2026-12-11")
            self.assertEqual(len(slots), 1)
            self.assertEqual(slots[0].period, "08:00-08:15 特需A")
            self.assertTrue(slots[0].is_expert)
            self.assertEqual(slots[0].remaining, 2)
            self.assertEqual(slots[0].fee, "600.00元")
            self.assertEqual(slots[0].doctor, "张医生")


class TestState(unittest.TestCase):
    def test_sync_and_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            slot = Slot("医院", "科室", "2026-12-01", "上午", "张", 2, slot_id="s1")
            new, increased = store.sync("scope", [slot])
            self.assertEqual(len(new), 1)
            self.assertEqual(len(increased), 0)
            self.assertEqual(store.total(), 1)

            new, increased = store.sync("scope", [slot])
            self.assertEqual(new, [])
            self.assertEqual(increased, [])

            more = Slot("医院", "科室", "2026-12-01", "上午", "张", 5, slot_id="s1")
            new, increased = store.sync("scope", [more])
            self.assertEqual(len(increased), 1)
            self.assertEqual(increased[0].remaining, 5)

            pending = store.pending("scope")
            self.assertEqual(len(pending), 1)
            store.mark_notified([slot.key])
            self.assertEqual(store.pending("scope"), [])

            store.sync("scope", [])
            self.assertEqual(store.total(), 0)
            store.close()


class TestPoller(unittest.TestCase):
    def test_active_hours(self):
        self.assertTrue(
            in_active_hours(["07:00", "23:30"], datetime(2026, 11, 25, 8, 0))
        )
        self.assertFalse(
            in_active_hours(["07:00", "23:30"], datetime(2026, 11, 25, 3, 0))
        )
        self.assertTrue(
            in_active_hours(["22:00", "06:00"], datetime(2026, 11, 25, 23, 0))
        )
        self.assertTrue(
            in_active_hours(["22:00", "06:00"], datetime(2026, 11, 25, 5, 0))
        )

    def test_burst_window(self):
        cfg = Config(
            poll=PollConfig(burst_times=["18:30"], burst_window_minutes=10)
        )
        self.assertTrue(is_burst(cfg, datetime(2026, 11, 25, 18, 25)))
        self.assertTrue(is_burst(cfg, datetime(2026, 11, 25, 18, 35)))
        self.assertFalse(is_burst(cfg, datetime(2026, 11, 25, 18, 50)))

    def test_looks_expert(self):
        self.assertTrue(looks_expert("上午 特需门诊B-儿童哮喘"))
        self.assertTrue(looks_expert("主任门诊-儿童呼吸与哮喘"))
        self.assertFalse(looks_expert("专科门诊-儿童呼吸与哮喘"))
        self.assertFalse(looks_expert("普通门诊"))

    def test_expert_filter(self):
        target = Target(hospital="H", department="D", include_expert=False)
        slots = [
            Slot("H", "D", "2026-12-01", "上午 特需A", "张", 1, is_expert=True),
            Slot("H", "D", "2026-12-01", "上午 专科", "张", 1, is_expert=False),
        ]
        result = filter_slots(target, slots)
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0].is_expert)

    def test_filter_slots(self):
        target = Target(
            hospital="H", department="D", doctor="张", price_min=50, price_max=100
        )
        slots = [
            Slot("H", "D", "2026-12-01", "上午", "张医生", 1, "80元"),
            Slot("H", "D", "2026-12-01", "上午", "李医生", 1, "80元"),
            Slot("H", "D", "2026-12-01", "上午", "张医生", 1, "136元"),
        ]
        result = filter_slots(target, slots)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].doctor, "张医生")
        self.assertEqual(result[0].fee, "80元")

    def test_next_delay(self):
        cfg = Config(
            poll=PollConfig(interval_seconds=120, jitter_seconds=0)
        )
        self.assertEqual(next_delay(cfg, datetime(2026, 11, 25, 12, 0)), 120)
        cfg.poll.burst_times = ["12:00"]
        self.assertEqual(next_delay(cfg, datetime(2026, 11, 25, 12, 0)), 15)


class TestConfig(unittest.TestCase):
    def test_enabled_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.yaml"
            cfg_file.write_text(
                """
targets:
  - hospital: A
    department: 儿科
    enabled: true
  - hospital: B
    department: 儿科
    enabled: false
""",
                encoding="utf-8",
            )
            cfg = load_config(str(cfg_file))
            self.assertTrue(cfg.targets[0].enabled)
            self.assertFalse(cfg.targets[1].enabled)
            self.assertEqual(cfg.targets[0].adapter, "generic")


class TestDates(unittest.TestCase):
    def test_explicit_dates(self):
        target = Target(hospital="H", department="D", dates=["2026-12-02"])
        self.assertEqual(resolve_dates(target, date(2026, 11, 25)), ["2026-12-02"])

    def test_range(self):
        target = Target(
            hospital="H",
            department="D",
            date_start="2026-12-01",
            date_end="2026-12-03",
        )
        self.assertEqual(
            resolve_dates(target, date(2026, 11, 25)),
            ["2026-12-01", "2026-12-02", "2026-12-03"],
        )

    def test_window(self):
        target = Target(hospital="H", department="D", window_days=3)
        self.assertEqual(
            resolve_dates(target, date(2026, 11, 25)),
            ["2026-11-25", "2026-11-26", "2026-11-27"],
        )


if __name__ == "__main__":
    unittest.main()
