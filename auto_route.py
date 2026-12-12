"""Deterministic routing for both live traffic and historical replay."""

import re
from functools import lru_cache


_SIGNALS = {
    "core": ("校园网核心", 3, "校园网 宽带 认证 拨号 PPPoE 套餐 设备数 stu-xdwlan"),
    "equipment": ("网络设备", 2, "路由器 网线 网口 交换机 光猫 网卡"),
    "technical": ("网络技术", 2, "IPv6 IPv4 DNS DHCP WAN WiFi Wi-Fi WLAN 有线 无线 网关 流量"),
    "failure": ("故障", 3, "连不上 登不上 登录失败 没网 断网 掉线 打不开 网络错误 上不了网 无法连接 不能上网 频繁断开"),
    "help": ("明确求助", 3, "怎么办 怎么解决 怎么搞 求助 请问 有人知道 救一下 谁遇到过 什么原因"),
    "question": ("普通疑问", 1, "怎么 为什么 能不能 是不是 如何 吗 ？ ?"),
    "error": ("错误码", 3, "651 678 628 691"),
}


def _number(section, key, label, default, minimum=0, maximum=200):
    return dict(section=section, key=key, label=label, default=default, min=minimum, max=maximum)


def _words(key, label, default):
    return dict(section="路由词表（空格或逗号分隔）", key=key, label=label, default=default, type="textarea")


FIELDS = [
    dict(section="轻量筛选", key="filter_enabled", label="启用轻量筛选", default=True),
    _number("轻量筛选", "candidate_score", "候选分数", 3, 1),
    _number("轻量筛选", "priority_score", "高优先级分数", 5, 1),
    *[_number("轻量筛选", f"weight_{k}", label + "分值", weight)
      for k, (label, weight, _) in _SIGNALS.items()],
    _number("轻量筛选", "weight_image", "图片分值", 1),
    _number("轻量筛选", "weight_recent", "同一用户连续补充分值", 2),
    *[_words(f"words_{k}", label, words) for k, (label, _, words) in _SIGNALS.items()],
    _words("words_feedback", "排障反馈（整句）", "是 对 不是 没有 可以 不行 还是不行 试过了 没用 还是没用 有线 无线 电脑 手机 Windows 路由器 直连 网线直连"),
    _words("words_recovery", "确认恢复（整句，忽略句末致谢）", "好了 可以了 解决了 已解决 恢复了 正常了 能上网了 可以上网了 好了可以上网了"),
    _words("words_switch", "切换话题", "对了 另外 顺便 换个问题 还有个问题 另一个问题"),
    _number("问题关联", "weak_match", "送判断模型的关联分", 40, 1, 500),
    _number("问题关联", "strong_match", "直接回答的关联分", 80, 1, 500),
    _number("问题关联", "match_margin", "同分或分差不超过此值时交给判断模型", 10),
    _number("问题关联", "match_bot_quote", "引用机器人消息", 100),
    _number("问题关联", "match_quote", "引用其他消息", 90),
    _number("问题关联", "match_owner", "原提问者", 35),
    _number("问题关联", "match_waiting", "等待提问者反馈", 30),
    _number("问题关联", "match_fresh", "最近活动在第一档内", 15),
    _number("问题关联", "match_recent", "最近活动在第二档内", 10),
    _number("问题关联", "match_keyword", "问题关键词", 20),
    _number("问题关联", "match_feedback", "排障反馈", 15),
    _number("问题关联", "match_participant", "其他参与者", 10),
    _number("问题活跃度", "fast_activity", "允许直接回答的活跃分", 70, 1, 100),
    _number("问题活跃度", "min_activity", "普通匹配最低活跃分", 15, 0, 100),
    _number("问题活跃度", "fresh_minutes", "第一档时限（分钟）", 1, 1, 1440),
    _number("问题活跃度", "recent_minutes", "第二档时限（分钟）", 5, 1, 1440),
    _number("问题活跃度", "warm_minutes", "第三档时限（分钟）", 15, 1, 1440),
    _number("问题活跃度", "activity_fresh", "第一档分值", 35),
    _number("问题活跃度", "activity_recent", "第二档分值", 25),
    _number("问题活跃度", "activity_warm", "第三档分值", 15),
    _number("问题活跃度", "activity_old", "第三档后、过期前分值", 5),
    _number("问题活跃度", "interaction_minutes", "交互统计窗口（分钟）", 5, 1, 1440),
    _number("问题活跃度", "busy_count", "频繁交互消息数", 4, 1),
    _number("问题活跃度", "interaction_count", "一般交互消息数", 2, 1),
    _number("问题活跃度", "activity_busy", "频繁交互分值", 20),
    _number("问题活跃度", "activity_interaction", "一般交互分值", 10),
    _number("问题活跃度", "activity_bot", "机器人处理分值", 15),
    _number("问题活跃度", "activity_waiting", "等待反馈分值", 20),
    _number("问题活跃度", "owner_minutes", "提问者反馈窗口（分钟）", 3, 1, 1440),
    _number("问题活跃度", "activity_owner", "近期提问者反馈分值", 10),
]


@lru_cache(maxsize=64)
def _tokens(words):
    return tuple(filter(None, re.split(r"[\s,，、;；]+", words.casefold())))


def _signals(m, cfg):
    text = m["text"].casefold()
    found = {key for key in _SIGNALS if key != "error" and
             any(word in text for word in _tokens(cfg[f"words_{key}"]))}
    if any(code in _tokens(cfg["words_error"]) for code in re.findall(r"\d+", text)):
        found.add("error")
    if m["image"]:
        found.add("image")
    return found


def _score(m, recent, cfg):
    signals = _signals(m, cfg)
    # Earlier evidence may complete a fragment, but must not turn unrelated chat
    # into a fresh candidate or keep extending its scheduling window.
    if signals and m["text"].strip() and cfg["merge_seconds"]:
        for prev in recent:
            if (prev["sender"] == m["sender"] and not prev["bot"] and
                    0 <= m["at"] - prev["at"] <= cfg["merge_seconds"]):
                prior = _signals(prev, cfg)
                if prior:
                    signals.update(prior)
                    signals.add("recent")
    return sum(cfg[f"weight_{key}"] for key in signals), signals


def activity(issue, now, cfg):
    age = now - issue["at"]
    if issue["status"] in ("RESOLVED", "EXPIRED") or age > cfg["active_minutes"] * 60:
        return 0
    score = cfg["activity_old"]
    for tier in ("fresh", "recent", "warm"):
        if age <= cfg[f"{tier}_minutes"] * 60:
            score = cfg[f"activity_{tier}"]
            break
    count = 0
    owner_recent = False
    for msg in issue["messages"]:
        elapsed = now - msg["at"]
        if 0 <= elapsed <= cfg["interaction_minutes"] * 60:
            count += 1
        if msg["sender"] == issue["owner"] and 0 <= elapsed <= cfg["owner_minutes"] * 60:
            owner_recent = True
    if count >= cfg["busy_count"]:
        score += cfg["activity_busy"]
    elif count >= cfg["interaction_count"]:
        score += cfg["activity_interaction"]
    if issue["handler"] == "BOT":
        score += cfg["activity_bot"]
    if issue["waiting"]:
        score += cfg["activity_waiting"]
    if owner_recent:
        score += cfg["activity_owner"]
    return min(score, 100)


def _matches(m, issues, text, feedback, cfg):
    for issue in issues:
        owner = m["sender"] == issue["owner"]
        age = m["at"] - issue["at"]
        quote = None
        if m["reply_to"]:
            quote = next((msg for msg in issue["messages"] if msg["id"] == m["reply_to"]), None)
            if not quote:
                continue  # Never redirect a quote to another issue by sender alone.
        keyword = any(word and word.casefold() in text for word in issue["keywords"])
        active = activity(issue, m["at"], cfg)
        if not quote:
            if not active or active < cfg["min_activity"]:
                continue
            if not (owner or keyword or m["sender"] in issue["participants"]):
                continue
        points = 0
        if quote:
            points += cfg["match_bot_quote" if quote["bot"] else "match_quote"]
        if owner:
            points += cfg["match_owner"]
            if issue["waiting"]:
                points += cfg["match_waiting"]
        elif m["sender"] in issue["participants"]:
            points += cfg["match_participant"]
        if age <= cfg["fresh_minutes"] * 60:
            points += cfg["match_fresh"]
        elif age <= cfg["recent_minutes"] * 60:
            points += cfg["match_recent"]
        if keyword:
            points += cfg["match_keyword"]
        if feedback:
            points += cfg["match_feedback"]
        if quote or points >= cfg["weak_match"]:
            yield points, issue, active, keyword, bool(quote and quote["bot"])


def route(m, recent, issues, cfg):
    text = m["text"].strip().casefold()
    result = dict(priority="mention" if m["mention"] else "discussion", issue="",
                  score=0, activity=0, match=0)

    def decision(path, reason):
        return dict(result, path=path, reason=reason)

    if m["bot"]:
        return decision("filter", "机器人自身消息")
    phrase = re.sub(r"[\s，,。.!！]+", "", text)
    endings = _tokens(cfg["words_recovery"])
    recovery = re.sub(r"(?:谢谢(?:你|啦|了)?|多谢|感谢)$", "", phrase) in endings
    uncertain = not recovery and any(word in phrase for word in endings)
    feedback = recovery or uncertain or phrase in _tokens(cfg["words_feedback"])
    matches = sorted(_matches(m, issues, text, feedback, cfg), key=lambda item: item[0], reverse=True)
    score, signals = _score(m, recent, cfg)
    result["score"] = score
    if matches:
        points, issue, active, keyword, bot_quote = matches[0]
        result.update(match=points, activity=active)
        if bot_quote:
            result["priority"] = "mention"
        elif not m["mention"]:
            result["priority"] = "feedback"
        switch = any(word in text for word in _tokens(cfg["words_switch"]))
        if m["reply_to"] or feedback or keyword or signals or switch or m["mention"]:
            if len(matches) > 1 and points - matches[1][0] <= cfg["match_margin"]:
                return decision("judge", "多个问题关联分接近")
            result["issue"] = issue["id"]
            if not active:
                return decision("judge", "引用已关闭或过期的问题")
            if uncertain:
                return decision("judge", "恢复表述不明确")
            if switch or (not feedback and not keyword and signals & {"question", "help"}):
                return decision("judge", "可能切换话题")
            if m["sender"] != issue["owner"] or issue["handler"] != "BOT":
                return decision("judge", "非原提问者或非机器人独立处理")
            if points < cfg["strong_match"] or (active < cfg["fast_activity"] and not bot_quote):
                return decision("judge", "问题关联或活跃度不足以直接回答")
            if recovery:
                return decision("resolved", "原提问者明确确认恢复")
            if feedback or keyword or bot_quote or m["image"]:
                return decision("fast", "机器人处理中的明确关联反馈")
            return decision("judge", "需确认是否为问题补充")
    if m["mention"]:
        return decision("judge", "明确提及机器人")
    if m["reply_to"] and any(p["id"] == m["reply_to"] and p["bot"] for p in recent):
        result["priority"] = "mention"
        return decision("judge", "引用近期机器人消息")
    if not text:
        return decision("filter", "暂存图片等待文字" if m["image"] else "无有效文本")
    if score >= cfg["priority_score"] or signals & {"help", "failure", "error"}:
        result["priority"] = "normal"
    if not cfg["filter_enabled"]:
        return decision("judge", "轻量筛选已关闭")
    if score >= cfg["candidate_score"]:
        return decision("judge", "命中求助候选信号")
    return decision("filter", "分数不足，暂存等待补充" if score else "无相关信号")
