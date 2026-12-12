"""A single group worker owns issue transitions. Replay uses the same clocked queue."""

import asyncio
import time
from collections import deque
from uuid import uuid4

from .auto_model import Limited, Models, raw, summary
from .auto_route import activity, route


async def _send(context, group, target, text):
    platform_id, room = group.split(':', 1)
    if target['platform'] == 'aiocqhttp':
        # AstrBot's generic send API does not return the platform message ID.
        client = context.get_platform_inst(platform_id).get_client()
        result = await client.send_group_msg(
            self_id=target['self_id'], group_id=int(room), message=[{'type': 'reply', 'data': {'id': target['id']}},
                                         {'type': 'text', 'data': {'text': text}}],
        )
        return str(result['message_id'])
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Plain, Reply
    chain = MessageChain(chain=[Reply(id=target['id']), Plain(text=text)])
    if not await context.send_message(target['umo'], chain):
        raise RuntimeError('平台未接受发送')
    return 'local-' + uuid4().hex


def _update(issue, patch):
    for key in ('facts', 'attempts', 'keywords'):
        items = patch.get(key, [])
        if not isinstance(items, list) or not all(isinstance(v, str) for v in items):
            raise ValueError('问题字段格式无效')
        issue[key] = list(dict.fromkeys(issue.get(key, []) + [v[:150] for v in items if v]))[-12:]
    if 'summary' in patch:
        if not isinstance(patch['summary'], str):
            raise ValueError('摘要格式无效')
        issue['summary'] = patch['summary'][:300]


def _merge(issue, messages):
    known = {m['id'] for m in issue['messages']}
    issue['messages'].extend(m for m in messages if m['id'] not in known)
    issue['at'] = max(issue['at'], messages[-1]['at'])
    issue['participants'] = list(dict.fromkeys(m['sender'] for m in issue['messages'] if not m['bot']))


def _resolved(issue, messages, evidence):
    return any(m['id'] == evidence and m['sender'] == issue['owner'] and m['text'].strip()
               and m['text'].strip(' ，。!！') not in ('好的', '谢谢', '收到', '好的谢谢', '好') for m in messages)


class Group:
    def __init__(self, context, store, group, cfg, issues, *, replay=False):
        self.context, self.store, self.group, self.cfg = context, store, group, cfg
        self.mode = 'replay' if replay else cfg['mode']
        self.models = Models(context, store, group, cfg)
        self.issues = {}
        self.by_message = {}
        self.by_owner = {}
        self.inflight = []
        for issue in issues:
            self._index(issue)
        self.recent = deque(maxlen=max(100, cfg['background_count']))
        self.pending = []
        self.wake = asyncio.Event()
        self.last_judge = self.idle = 0
        self.sends = deque(sorted(i['last_sent'] for i in issues if i['last_sent']))
        self.now = 0

    def clock(self):
        return self.now if self.mode == 'replay' else int(time.time())

    def _entry(self, **data):
        return dict(group=self.group, mode=self.mode, at=int(time.time()), **data)

    def _index(self, issue):
        self.issues[issue['id']] = issue
        self.by_owner.setdefault(issue['owner'], set()).add(issue['id'])
        for msg in issue['messages']:
            self.by_message[msg['id']] = issue['id']

    def expire(self, cutoff):
        while self.recent and self.recent[0]['at'] < cutoff:
            self.recent.popleft()
        for key, issue in list(self.issues.items()):
            if issue['messages'][0]['at'] < cutoff:
                del self.issues[key]
                self.by_owner[issue['owner']].discard(key)
                for msg in issue['messages']:
                    self.by_message.pop(msg['id'], None)

    async def feed(self, m):
        if m['id'] in self.by_message or any(p['id'] == m['id'] for p in self.recent):
            return
        linked = self.by_message.get(m['reply_to'])
        if linked:
            candidates = [self.issues[linked]]
        else:
            owned = self.by_owner.get(m['sender'], ())
            candidates = [i for i in self.issues.values() if i['id'] in owned or
                          m['at'] - i['at'] <= self.cfg['active_minutes'] * 60]
        r = route(m, self.recent, candidates, self.cfg)
        self.recent.append(m)
        if r['path'] == 'filter':
            # A fragment such as “重启也试过” belongs with the pending request.
            prev = next((x for x in reversed(self.pending) if x[0]['sender'] == m['sender']), None)
            if prev and 0 <= m['at'] - prev[0]['at'] <= self.cfg['merge_seconds']:
                r = dict(prev[1], reason='连续补充')
            elif any(x['sender'] == m['sender'] or m['reply_to'] == x['id'] for x in self.inflight):
                r.update(path='judge', priority='feedback', reason='生成期间收到相关消息')
            else:
                await asyncio.to_thread(self.store.log, self._entry(action='FILTER', result='filtered',
                                        reason=r['reason'], messages=[m], routing=[r]))
                return
        self.pending.append((m, r, self.clock()))
        self.wake.set()

    def schedule(self):
        cfg = self.cfg
        order = ('mention', 'feedback', 'normal', 'discussion')
        first = min(self.pending, key=lambda item: order.index(item[1]['priority']))
        priority = first[1]['priority']
        batch = self.pending[:cfg['batch_size']]
        if first not in batch:
            batch = [first]
        due = min(batch[-1][2] + cfg[priority + '_wait'], batch[0][2] + cfg[priority + '_max'])
        if len(batch) >= cfg['batch_size']:
            due = min(due, batch[-1][2])
        if priority in ('normal', 'discussion'):
            gap = cfg['interval']
            if cfg['backoff'] and self.idle and priority == 'discussion':
                gap = max(gap, cfg[f'backoff_{min(3, self.idle)}'])
            due = max(due, self.last_judge + gap)
        return due, batch

    async def run(self):
        while True:
            self.wake.clear()
            if not self.pending:
                await self.wake.wait()
                continue
            due, batch = self.schedule()
            if due > self.clock():
                try:
                    await asyncio.wait_for(self.wake.wait(), due - self.clock())
                except TimeoutError:
                    pass
                continue
            await self.flush(batch)

    async def replay(self, messages, status):
        for m in messages:
            while self.pending:
                due, batch = self.schedule()
                if due > m['at']:
                    break
                self.now = due
                await self.flush(batch)
            self.now = m['at']
            await self.feed(m)
            status['processed'] += 1
        while self.pending:
            self.now, batch = self.schedule()
            await self.flush(batch)

    async def flush(self, batch):
        for item in batch:
            self.pending.remove(item)
        messages = [x[0] for x in batch]
        routes = [x[1] for x in batch]
        log = self._entry(action='WAIT', result='processing', reason='处理中', messages=messages, routing=routes)
        self.inflight = messages
        ident = await asyncio.to_thread(self.store.log, log)
        try:
            distinct = {r['issue'] for r in routes}
            issue = self.issues.get(routes[0]['issue'])
            if len(distinct) == 1 and issue and all(r['path'] in ('resolved', 'fast') for r in routes):
                log['reason'] = routes[0]['reason']
                if routes[-1]['path'] == 'resolved' and messages[-1]['sender'] == issue['owner']:
                    _merge(issue, messages)
                    issue.update(status='RESOLVED', waiting=False, waiting_for='')
                    await self.persist(issue)
                    log.update(result='ignored', action='IGNORE', reason='提问者确认恢复', issue=summary(issue))
                    return
                if all(r['path'] == 'fast' for r in routes) and issue['handler'] == 'BOT' and issue['status'] != 'RESOLVED':
                    if await self.answer(issue, messages, messages[-1], 'FOLLOW', log):
                        return
            await self.judge(messages, routes, log)
        except Limited as exc:
            log.update(result='limited', reason=str(exc))
        except asyncio.CancelledError:
            log.update(result='interrupted', reason='配置变更、清理或停止')
            raise
        except Exception as exc:  # Provider/adapter exceptions must not kill the group worker or leak credentials.
            log.update(action='ERROR', result='failed', reason=f'模型、结构校验或发送失败：{type(exc).__name__}')
        finally:
            self.inflight = []
            await asyncio.to_thread(self.store.update, ident, log)

    async def persist(self, issue):
        self._index(issue)
        if self.mode != 'replay':
            await asyncio.to_thread(self.store.put, self.group, issue)

    async def judge(self, messages, routes, log):
        cfg = self.cfg
        now = self.clock()
        linked = {r['issue'] for r in routes if r['issue']}
        quotes = {m['reply_to'] for m in messages if m['reply_to']}
        ids = {m['id']: m for m in messages}
        candidates = sorted((i for i in self.issues.values() if i['id'] in linked or activity(i, now, cfg)),
                            key=lambda i: (i['id'] in linked, i['at']), reverse=True)[:cfg['issue_count']]
        lookup = {i['id']: i for i in candidates}
        original = {m['id']: raw(m) for i in candidates for m in i['messages'] if m['id'] in quotes}
        history = []
        for m in self.recent:
            if m['id'] in ids or m['at'] > messages[-1]['at']:
                continue
            if m['id'] in quotes:
                original[m['id']] = raw(m)
            elif now - m['at'] <= cfg['background_minutes'] * 60:
                history.append(m)
        payload = dict(new=list(map(raw, messages)), issues=list(map(summary, candidates)), quoted=list(original.values()))
        urgent = any(r['priority'] in ('mention', 'feedback') for r in routes)
        self.last_judge = now
        decision = await self.models.call('judge', payload, log, history=history[-cfg['background_count']:] if cfg['background_count'] else (), priority=urgent)
        plans = decision['issues']
        if not isinstance(plans, list):
            raise ValueError('问题列表无效')
        self.idle = 0 if plans or urgent else self.idle + 1
        log.update(action='IGNORE', result='ignored', reason=str(decision.get('reason') or '无须介入'))
        seen = set()
        prepared = []
        for plan in plans:
            keys = set(plan['message_ids'])
            target = ids[plan['target_message_id']]
            action = plan['action']
            if (not keys <= ids.keys() or keys & seen or target['id'] not in keys or action not in ('ASK', 'ANSWER', 'WAIT')
                    or plan['handler'] not in ('HUMAN', 'BOT', 'NONE', 'SHARED')
                    or plan['status'] not in ('OPEN', 'NEED_INFO', 'WAIT_FEEDBACK', 'RESOLVED')):
                raise ValueError('判断证据无效')
            seen.update(keys)
            related = [m for m in messages if m['id'] in keys]
            if plan.get('issue_id'):
                old = lookup.pop(plan['issue_id'])
                issue = dict(old, messages=list(old['messages']))
            else:
                issue = dict(id=uuid4().hex[:12], owner=target['sender'], messages=[], at=target['at'],
                             waiting=False, waiting_for='', last_sent=0, summary=target['text'][:200])
            if not issue['messages']:
                # Keep the actual initial question when the new trigger is just an @ or fragment.
                fragments = [m for m in history if m['sender'] == target['sender']
                             and 0 <= target['at'] - m['at'] <= cfg['merge_seconds']
                             and m['id'] not in self.by_message]
                if fragments:
                    _merge(issue, fragments)
            _update(issue, plan)
            _merge(issue, related)
            issue.update(status=plan['status'], handler=plan['handler'])
            if issue['status'] == 'RESOLVED':
                if not _resolved(issue, related, plan.get('resolution_id')):
                    issue['status'] = 'OPEN'
                action = 'WAIT'
            if issue['handler'] in ('HUMAN', 'SHARED') and not target['mention']:
                action = 'WAIT'
            if issue['handler'] != 'BOT' or issue['status'] == 'RESOLVED':
                issue.update(waiting=False, waiting_for='')
            prepared.append((issue, related, target, action, str(plan.get('reason', ''))))
        for index, (issue, related, target, action, reason) in enumerate(prepared):
            detail = log if not index else {}
            if index:
                log.setdefault('additional', []).append(detail)
            detail.update(action=action, result='waiting', reason=reason, issue=summary(issue))
            await self.persist(issue)
            if action != 'WAIT':
                await self.answer(issue, related, target, action, detail)

    def blocked(self, issue, messages, target):
        now, cfg = self.clock(), self.cfg
        if now - target['at'] > cfg['max_age']:
            return '已超过回复时限'
        if any(m['sender'] in (target['sender'], issue['owner']) or r['issue'] == issue['id']
               or m['reply_to'] in {p['id'] for p in messages}
               or any(w.casefold() in m['text'].casefold() for w in issue['keywords'])
               for m, r, _ in self.pending):
            return '有相关新消息，取消旧回复'
        requested = target['mention'] or target['reply_to'] or (issue['waiting'] and target['sender'] == issue['owner'])
        if issue['last_sent'] and now - issue['last_sent'] < cfg['cooldown'] and not requested:
            return '同问题冷却中'
        while self.sends and self.sends[0] <= now - 60:
            self.sends.popleft()
        if len(self.sends) >= cfg['rate']:
            return '群发送限频'
        peers = [i for i in self.issues.values() if now - i['at'] <= cfg['incident_minutes'] * 60
                 and set(i['keywords']).intersection(issue['keywords'])]
        if (not target['mention'] and len({i['owner'] for i in peers}) >= cfg['incident_users']
                and any(i['last_sent'] and now - i['last_sent'] <= cfg['incident_minutes'] * 60 for i in peers)):
            return '疑似共同故障，已有回应'
        return ''

    async def answer(self, issue, messages, target, action, log):
        log.update(action='ASK' if action == 'ASK' else 'ANSWER', before=summary(issue))
        blocked = self.blocked(issue, messages, target)
        if blocked:
            log.update(result='cancelled', reason=blocked)
            return True
        previous = issue['messages']
        required = {previous[0]['id'], *(m['reply_to'] for m in messages)}
        last_bot = next((m for m in reversed(previous) if m['bot']), None)
        if last_bot:
            required.add(last_bot['id'])
        new_ids = {m['id'] for m in messages}
        payload = dict(task=action, issue=summary(issue), target=target['id'], new=list(map(raw, messages)),
                       original=[raw(m) for m in previous if m['id'] in required - new_ids])
        history = [m for m in previous[-self.cfg['history_count']:] if m['id'] not in required | new_ids]
        response = await self.models.call('answer', payload, log, target=target, history=history)
        result = response['action']
        if result == 'REJUDGE':
            log.update(result='cancelled', reason='回答模型请求重新判断')
            return action != 'FOLLOW'
        if result not in ('SILENT', 'REPLY', 'RESOLVED'):
            raise ValueError('回答动作无效')
        issue = dict(issue, messages=list(previous))
        _merge(issue, messages)
        patch = response.get('issue_update', {})
        _update(issue, patch)
        log['reason'] = str(response.get('reason') or log['reason'])
        if result != 'REPLY':
            if result == 'RESOLVED' and _resolved(issue, messages, response.get('resolution_id')):
                issue.update(status='RESOLVED', waiting=False, waiting_for='')
            log.update(result='ignored', action='IGNORE')
        else:
            text = response['reply'].strip()
            if not text:
                raise ValueError('回答为空')
            log['reply'] = text
            blocked = self.blocked(issue, messages, target)
            now = self.clock()
            if not blocked and self.mode == 'live':
                claimed = await asyncio.to_thread(self.store.claim, self.group, target['id'], now)
                blocked = self.blocked(issue, messages, target) if claimed else '本轮已处理'
            if blocked:
                log.update(result='cancelled', reason=blocked)
            else:
                if self.mode == 'live':
                    async with asyncio.timeout(self.cfg['timeout']):
                        mid = await _send(self.context, self.group, target, text)
                else:
                    mid = 'preview-' + uuid4().hex
                self.sends.append(now)
                bot = dict(target, id=mid, at=now, bot=True, sender='BOT', mention=False, image=False,
                           text=text, reply_to=target['id'])
                self.recent.append(bot)
                _merge(issue, [bot])
                ask = action == 'ASK' or patch.get('status') == 'NEED_INFO'
                issue.update(handler='BOT', last_sent=now, waiting=True, waiting_for=str(patch.get('waiting_for', ''))[:200],
                             status='NEED_INFO' if ask else 'WAIT_FEEDBACK')
                log.update(result='sent' if self.mode == 'live' else 'observed', action='ASK' if ask else 'ANSWER',
                           reply_id=mid, target_id=target['id'])
        log['issue'] = summary(issue)
        await self.persist(issue)
        return True
