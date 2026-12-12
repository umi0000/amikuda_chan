import unittest

from auto_route import FIELDS, activity, route


NOW = 100000
CFG = {field["key"]: field["default"] for field in FIELDS}
CFG.update(active_minutes=30, merge_seconds=30)


def message(text, sender="甲", age=0, **changes):
    return {"id": "new", "sender": sender, "text": text, "at": NOW - age,
            "reply_to": None, "mention": False, "image": False, "bot": False, **changes}


def issue(**changes):
    return {"id": "A", "owner": "甲", "participants": ["甲", "乙"], "status": "NEED_INFO",
            "at": NOW - 10, "handler": "BOT", "waiting": True, "keywords": ["IPv6"],
            "messages": [message("没有IPv6", age=20, id="ask"),
                         message("电脑还是手机？", "bot", 10, bot=True, id="reply")], **changes}


class CandidateTests(unittest.TestCase):
    def test_category_deduplication_and_code_boundaries(self):
        for text, score, path in [("校园网认证拨号", 3, "judge"), ("为啥没有ipv6", 2, "filter"),
                                  ("为什么没有ipv6", 3, "judge"), ("学号126511", 0, "filter"),
                                  ("错误651", 3, "judge"), ("网线连不上", 5, "judge")]:
            with self.subTest(text=text):
                result = route(message(text), [], [], CFG)
                self.assertEqual((result["score"], result["path"]), (score, path))

    def test_only_related_fragments_from_same_sender_in_window_merge(self):
        for sender, age, path in [("甲", 30, "judge"), ("乙", 1, "filter"), ("甲", 31, "filter")]:
            prior = [message("IPv6", sender, age)]
            self.assertEqual(route(message("怎么配"), prior, [], CFG)["path"], path)
            self.assertEqual(route(message("哈哈哈"), prior, [], CFG)["path"], "filter")
        picture = message("", image=True)
        self.assertEqual(route(picture, [], [], CFG)["path"], "filter")
        self.assertEqual(route(message("怎么弄"), [picture], [], CFG)["path"], "judge")

    def test_direct_address_without_text_and_filter_toggle(self):
        result = route(message("", mention=True), [], [], CFG)
        self.assertEqual((result["path"], result["priority"]), ("judge", "mention"))
        cfg = dict(CFG, filter_enabled=False)
        self.assertEqual(route(message("哈哈"), [], [], cfg)["path"], "judge")
        self.assertEqual(route(message("", image=True), [], [], cfg)["path"], "filter")
        self.assertEqual(route(message("校园网", bot=True), [], [], cfg)["path"], "filter")

    def test_custom_words_weights_and_thresholds(self):
        cfg = dict(CFG, words_core="自助平台，信息门户", weight_core=6, candidate_score=4, priority_score=6)
        self.assertEqual(route(message("校园网"), [], [], cfg)["path"], "filter")
        result = route(message("信息门户"), [], [], cfg)
        self.assertEqual((result["path"], result["priority"]), ("judge", "normal"))


class AssociationTests(unittest.TestCase):
    def test_activity_uses_only_issue_events_in_their_windows(self):
        current = issue()
        self.assertEqual(activity(current, NOW, CFG), 90)
        self.assertEqual(activity(current, NOW + 180, CFG), 70)
        self.assertEqual(activity(current, NOW + 300, CFG), 50)
        self.assertEqual(activity(current, NOW + 1800, CFG), 0)
        current["messages"].extend([message("无线"), message("宿舍")])
        self.assertEqual(activity(current, NOW, CFG), 100)

    def test_feedback_bypasses_filter_but_not_human_handoff(self):
        for handler, sender, path in [("BOT", "甲", "fast"), ("HUMAN", "甲", "judge"),
                                      ("SHARED", "甲", "judge"), ("BOT", "乙", "judge"),
                                      ("BOT", "丙", "filter")]:
            with self.subTest(handler=handler, sender=sender):
                result = route(message("电脑", sender), [], [issue(handler=handler)], CFG)
                self.assertEqual(result["path"], path)
        self.assertEqual(route(message("哈哈哈"), [], [issue()], CFG)["path"], "filter")
        self.assertEqual(route(message("对了，学校邮箱怎么登录？"), [], [issue()], CFG)["path"], "judge")

    def test_only_unambiguous_owner_confirmation_closes(self):
        for text, sender, path in [("好了，可以上网了，谢谢！", "甲", "resolved"),
                                   ("好像好了但没完全好", "甲", "judge"), ("好了？", "甲", "judge"),
                                   ("好了", "乙", "judge"), ("可以", "甲", "fast")]:
            with self.subTest(text=text, sender=sender):
                self.assertEqual(route(message(text, sender), [], [issue()], CFG)["path"], path)

    def test_quote_disambiguates_and_expired_quote_requires_judgment(self):
        other = issue(id="B", messages=[message("有线吗", "bot", 5, id="other", bot=True)])
        both = [issue(), other]
        self.assertEqual(route(message("没有"), [], both, CFG)["path"], "judge")
        quoted = message("没有", reply_to="other")
        result = route(quoted, [], both, CFG)
        self.assertEqual((result["path"], result["issue"]), ("fast", "B"))
        other["status"] = "EXPIRED"
        result = route(quoted, [], both, CFG)
        self.assertEqual((result["path"], result["issue"]), ("judge", "B"))

    def test_only_bot_quote_can_bypass_low_activity(self):
        old = issue(at=NOW - 800, waiting=False, messages=[
            message("没网", age=810, id="ask"), message("现在呢", "bot", 800, id="reply", bot=True)])
        for ref, path in [("ask", "judge"), ("reply", "fast")]:
            self.assertEqual(route(message("没有", reply_to=ref), [], [old], CFG)["path"], path)
