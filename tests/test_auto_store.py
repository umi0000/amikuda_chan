"""Automatic reply state, privacy, and cross-worker budget regressions."""

import importlib
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

_PACKAGE = "_amikuda_auto_store_tests"
_package = types.ModuleType(_PACKAGE)
_package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[_PACKAGE] = _package
_module = importlib.import_module(f"{_PACKAGE}.auto_store")
AutoStore = _module.AutoStore
Store = importlib.import_module(f"{_PACKAGE}.storage").Store
FIELDS = importlib.import_module(f"{_PACKAGE}.auto_config").FIELDS

_DAY = 86400
_GROUP = "qq:1001"
_OTHER = "qq:1002"


class AutoStoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "reports.sqlite3"
        self.groups = {_GROUP: "一群", _OTHER: "二群"}
        # Beijing midnight on 2026-11-19.
        self.base = int(datetime(2026, 11, 18, 16, tzinfo=UTC).timestamp())
        self.archive = Store(self.path)
        self.archive.open(self.groups, self.base - 1, 30)
        self.store = AutoStore(self.path)
        self.store.open()

    def entry(self, **overrides):
        return {"at": self.base, "group": _GROUP, "mode": "observe", "action": "ANSWER",
                "result": "observed", "reason": "认证失败", **overrides}

    def test_issue_listing_includes_scope_activity_and_related_messages(self):
        issue = {
            "id": "issue-1", "at": self.base, "owner": "甲", "status": "NEED_INFO",
            "handler": "BOT", "waiting": True, "waiting_for": "设备型号",
            "participants": ["甲", "乙"], "keywords": ["认证"], "facts": ["认证失败"],
            "attempts": ["重启客户端"], "last_sent": self.base + 2,
            "summary": "认证失败", "messages": [
                {"id": "m1", "at": self.base, "sender": "甲", "text": "认证失败",
                 "reply_to": None, "mention": False, "image": False, "bot": False},
                {"id": "m2", "at": self.base + 2, "sender": "BOT", "text": "请提供设备型号",
                 "reply_to": "m1", "mention": False, "image": False, "bot": True},
            ],
        }
        self.store.put(_GROUP, issue)
        cfg = {field["key"]: field["default"] for field in FIELDS}
        listed = self.store.issues({_GROUP: "一群"}, cfg, self.base + 5)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["group_label"], "一群")
        self.assertEqual(listed[0]["message_count"], 2)
        self.assertEqual(listed[0]["messages"][0]["sender"], "甲")
        self.assertGreater(listed[0]["activity"], 0)

    def test_settings_can_precede_collection_without_creating_replay_history(self):
        path = self.path.parent / "other" / "reports.sqlite3"
        fresh = AutoStore(path)
        self.assertEqual(fresh.open(), {})
        fresh.save({"mode": "off"})
        self.assertEqual(fresh.replay_rows(_GROUP, 0, self.base, self.base), [])
        Store(path).open(self.groups, self.base, 30)
        self.assertEqual(fresh.open(), {"mode": "off"})

    def test_reload_interrupts_only_pending_work_and_preserves_independent_feedback(self):
        cfg = {"mode": "observe", "groups": [_GROUP], "rag": False, "judge_prompt": "判断"}
        self.store.save(cfg)
        pending = self.store.log(self.entry(result="processing"))
        finished = self.store.log(self.entry(result="processing"))
        self.assertFalse(self.store.feedback(finished, "越权", {_OTHER: "二群"}))
        self.assertTrue(self.store.feedback(finished, "判断正确", self.groups))
        self.store.update(finished, self.entry(answer={"text": "请检查账号"}))
        reopened = AutoStore(self.path)
        self.assertEqual(reopened.open(), cfg)
        self.store.update(pending, self.entry(result="sent"))
        done, stopped = reopened.logs({}, self.groups)["logs"]
        self.assertEqual(done, self.entry(id=finished, feedback="判断正确", answer={"text": "请检查账号"}))
        self.assertEqual((stopped["id"], stopped["result"]), (pending, "interrupted"))
        self.assertTrue(reopened.feedback(finished, "", self.groups))
        self.assertEqual(reopened.logs({"result": "observed"}, self.groups)["logs"][0]["feedback"], "")

    def test_live_logs_starts_from_latest_persisted_records(self):
        ids = [self.store.log(self.entry(at=self.base + index)) for index in range(205)]
        result = self.store.live_logs(0, self.groups)
        self.assertEqual([item["id"] for item in result["logs"]], ids[-200:])
        self.assertEqual(result["next"], ids[-1])

    def test_scope_and_beijing_filters_apply_before_pagination_with_tied_timestamps(self):
        ids = [self.store.log(self.entry()) for _ in range(20)]
        ids.append(self.store.log(self.entry(at=self.base + _DAY - 1)))
        self.store.log(self.entry(at=self.base - 1))
        self.store.log(self.entry(at=self.base + _DAY))
        self.store.log(self.entry(group=_OTHER))
        self.store.log(self.entry(mode="replay"))
        self.store.log(self.entry(action="ASK"))
        self.store.log(self.entry(result="cancelled"))
        filters = {"mode": "observe", "action": "ANSWER", "result": "observed",
                   "start": "2026-11-19", "end": "2026-11-19"}
        allowed = {_GROUP: "一群"}
        first = self.store.logs(filters, allowed)
        second = self.store.logs({**filters, "page": 2, "group": _GROUP}, self.groups)
        self.assertEqual([row["id"] for row in first["logs"]], ids[:0:-1])
        self.assertTrue(first["more"])
        self.assertEqual([row["id"] for row in second["logs"]], ids[:1])
        self.assertFalse(second["more"])
        self.assertEqual(self.store.logs({"group": _OTHER}, allowed), {"logs": [], "more": False})
        self.assertEqual(self.store.logs({}, {}), {"logs": [], "more": False})
        for invalid in ({"page": False}, {"page": 0}, {"start": "2026-02-29"},
                        {"start": "2026-11-20", "end": "2026-11-19"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.logs(invalid, self.groups)

    def test_atomic_quota_and_send_claim_survive_reload_and_beijing_rollover(self):
        now = self.base - 1
        with ThreadPoolExecutor(max_workers=6) as workers:
            results = workers.map(lambda _: self.store.reserve(_GROUP, "judge", 3, 5, now), range(12))
            self.assertEqual(sum(results), 3)
            results = workers.map(lambda _: self.store.claim(_GROUP, "m", now), range(12))
            self.assertEqual(sum(results), 1)
        self.assertTrue(self.store.claim(_OTHER, "m", now))
        self.assertTrue(self.store.reserve(_GROUP, "answer", 1, 5, now))
        self.store.reset_issues()
        reopened = AutoStore(self.path)
        reopened.open()
        self.assertFalse(reopened.reserve(_GROUP, "judge", 3, 5, now))
        self.assertTrue(reopened.reserve(_OTHER, "judge", 3, 5, now))
        self.assertFalse(reopened.reserve(_OTHER, "answer", 3, 5, now))
        self.assertTrue(reopened.reserve(_GROUP, "judge", 1, 1, self.base))
        reopened.prune(self.base, 1, 1)
        self.assertFalse(reopened.reserve(_OTHER, "answer", 3, 1, self.base))
        self.assertFalse(reopened.claim(_GROUP, "m", self.base))
        reopened.prune(self.base + _DAY, 1, 1)
        self.assertTrue(reopened.claim(_GROUP, "m", self.base + _DAY))

    def test_cleanup_is_atomic_and_removes_later_snapshots_and_stale_writes_for_one_group(self):
        now = self.base + _DAY
        self.archive.record(_GROUP, "m", self.base, "owner", "原文", None)
        issue = {"id": "i", "at": now, "messages": [{"at": self.base, "id": "m", "text": "原文"}]}
        entry = self.entry(at=now, mode="replay", snapshot={"issue": issue})
        for group in self.groups:
            self.store.put(group, issue)
            self.store.log({**entry, "group": group})
        pending = self.store.log(self.entry(at=now, result="processing"))
        with self.assertRaises(ValueError):
            self.archive.cleanup(_GROUP, self.base, now, now, 0)
        self.assertEqual(self.store.load(_GROUP), [issue])
        self.assertEqual(len(self.store.logs({}, self.groups)["logs"]), 3)
        self.archive.cleanup(_GROUP, self.base, now, now, 1)
        self.store.put(_GROUP, issue)
        self.store.log(entry)
        self.assertEqual(self.store.load(_GROUP), [])
        self.assertEqual(self.store.load(_OTHER), [issue])
        self.assertEqual([row["group"] for row in self.store.logs({}, self.groups)["logs"]], [_OTHER])
        fresh = self.store.log(self.entry(at=now, reason="新消息"))
        self.store.update(pending, self.entry(at=now, result="sent"))
        self.assertFalse(self.store.feedback(pending, "过期", self.groups))
        self.assertEqual(self.store.logs({"group": _GROUP}, self.groups)["logs"], [
            self.entry(at=now, id=fresh, feedback="", reason="新消息"),
        ])
        self.store.reset_issues()
        self.assertEqual(self.store.load(_OTHER), [])

    def test_expiration_observes_snapshot_age_even_after_summary_replaces_original_message(self):
        now = self.base + 2 * _DAY
        self.store.put(_GROUP, {"id": "i", "at": self.base, "messages": [{"at": self.base}]})
        self.store.put(_GROUP, {"id": "i", "at": now, "messages": [], "summary": "旧消息摘要"})
        self.store.log(self.entry(at=now, messages=[{"at": self.base}]))
        self.store.log(self.entry(at=now - _DAY))
        self.store.log(self.entry(at=now - _DAY - 1))
        self.store.prune(now, 1, 30)
        self.assertEqual([r["at"] for r in self.store.logs({}, self.groups)["logs"]], [now, now - _DAY])
        self.archive.open(self.groups, now, 1)
        self.assertEqual(self.store.load(_GROUP), [])
        self.assertEqual([r["at"] for r in self.store.logs({}, self.groups)["logs"]], [now - _DAY])

    def test_replay_enforces_effective_retention_exclusive_end_and_group_order(self):
        self.archive.open(self.groups, self.base, 1)
        now = self.base + _DAY
        for mid, offset in (("b", 0), ("a", 0), ("expired", -1), ("c", 1), ("future", _DAY)):
            self.archive.record(_GROUP, mid, self.base + offset, "用户", mid, "a" if mid == "c" else None)
        self.archive.record(_OTHER, "foreign", self.base, "用户", "其他群", None)
        rows = self.store.replay_rows(_GROUP, 0, now + 1, now)
        self.assertEqual([r["id"] for r in rows], ["a", "b", "c"])
        self.assertEqual(rows[-1], {"id": "c", "at": self.base + 1, "sender": "用户",
                                    "text": "c", "reply_to": "a"})
        self.assertEqual(self.store.replay_rows(_GROUP, self.base, self.base + 1, now), rows[:2])


if __name__ == "__main__":
    unittest.main()
