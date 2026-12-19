"""Runtime control shared by AstrBot events and the authenticated plugin console."""

import asyncio
import time
from contextvars import Context

from .auto_config import DEFAULTS, FIELDS, validate
from .auto_engine import Group
from .auto_store import AutoStore
from .message_management import date_boundary


class AutoService:
    def __init__(self, plugin, path):
        self.plugin = plugin
        self.store = AutoStore(path)
        self.cfg = DEFAULTS
        self.lock = asyncio.Lock()
        self.workers = {}
        self.replay_task = None
        self.status = None

    async def open(self):
        saved = await asyncio.to_thread(self.store.open)
        self.cfg = {k: saved.get(k, v) for k, v in DEFAULTS.items()}
        self.cfg['groups'] = [key for key in self.cfg['groups'] if key in self.plugin._groups]
        await self.prune(int(time.time()))

    async def prune(self, now):
        days = self.plugin._retention
        await asyncio.to_thread(self.store.prune, now, self.cfg['log_days'], days)
        cutoff = now - days * 86400
        for group, _ in self.workers.values():
            group.expire(cutoff)

    def enabled(self, group):
        return self.cfg['mode'] != 'off' and group in self.cfg['groups']

    async def receive(self, group, m):
        async with self.lock:
            if self.plugin._closing or not self.enabled(group):
                return
            if self.cfg['mode'] == 'live' and (int(time.time()) - m['at'] > self.cfg['max_age']):
                await asyncio.to_thread(self.store.log, dict(
                    at=int(time.time()), group=group, mode='live', messages=[m], action='FILTER',
                    result='filtered', reason='历史或延迟事件超出回复时限',
                ))
                return
            if group not in self.workers or self.workers[group][1].done():
                issues = await asyncio.to_thread(self.store.load, group)
                worker = Group(self.plugin.context, self.store, group, self.cfg, issues)
                self.workers[group] = worker, asyncio.create_task(worker.run(), context=Context())
            await self.workers[group][0].feed(m)

    async def stop_replay(self):
        if self.replay_task:
            self.replay_task.cancel()
            await asyncio.gather(self.replay_task, return_exceptions=True)
            self.status['running'] = False
            self.replay_task = None

    async def stop(self, group=None):
        if group is None or (self.status and self.status['group'] == group):
            await self.stop_replay()
        tasks = []
        for key in list(self.workers):
            if group is None or group == key:
                _, task = self.workers.pop(key)
                task.cancel()
                tasks.append(task)
        await asyncio.gather(*tasks, return_exceptions=True)

    async def cleanup(self, preview, now):
        async with self.lock:
            await self.stop(preview['group'])
            return await asyncio.to_thread(self.plugin._store.cleanup, preview['group'], preview['start'],
                                           preview['end'], now, preview['count'])

    async def api(self, action, data):
        if not isinstance(data, dict):
            raise ValueError('请求参数无效。')
        groups = self.plugin._groups
        if action == 'issues':
            return {
                'issues': await asyncio.to_thread(self.store.issues, groups, self.cfg, int(time.time())),
            }
        if action == 'logs':
            return await asyncio.to_thread(self.store.logs, data, groups)
        if action == 'live':
            return await asyncio.to_thread(self.store.live_logs, data.get('after', 0), groups)
        if action == 'feedback':
            feedback = data.get('feedback')
            if not isinstance(feedback, str) or len(feedback) > 100 or not await asyncio.to_thread(
                self.store.feedback, data.get('id'), feedback, groups
            ):
                raise ValueError('日志或反馈无效。')
            return {'saved': True}
        models = self.plugin._models()
        async with self.lock:
            if self.plugin._closing:
                raise ValueError('插件正在重载。')
            if action == 'save':
                cfg = validate(data, groups, models)
                await self.stop()
                if cfg['mode'] != self.cfg['mode']:
                    await asyncio.to_thread(self.store.reset_issues)
                await asyncio.to_thread(self.store.save, cfg)
                self.cfg = cfg
                await self.prune(int(time.time()))
            elif action == 'replay':
                if data.get('stop') is True:
                    await self.stop_replay()
                    return self.status or {'running': False, 'processed': 0, 'error': ''}
                validate(self.cfg, groups, models, replay=True)
                key = data.get('group')
                start = date_boundary(data.get('start'))
                end = date_boundary(data.get('end'), next_day=True)
                if not isinstance(key, str) or key not in groups or start >= end:
                    raise ValueError('请选择监控群和有效日期范围。')
                if self.replay_task and not self.replay_task.done():
                    raise ValueError('已有回放正在运行。')
                rows = await asyncio.to_thread(self.store.replay_rows, key, start, end, int(time.time()))
                if not rows:
                    raise ValueError('该时段没有可回放的插件归档。')
                self.status = dict(running=True, group=key, processed=0, total=len(rows), error='')
                self.replay_task = asyncio.create_task(self._replay(key, rows), context=Context())
                return self.status
            return dict(fields=FIELDS, settings=self.cfg, replay=self.status,
                        groups=[dict(key=k, label=v) for k, v in groups.items()],
                        models=[dict(id=k, label=v) for k, v in models.items()])

    async def _replay(self, key, rows):
        try:
            adapter, room = key.split(':', 1)
            platform = self.plugin._platform_types.get(adapter, '')
            worker = Group(self.plugin.context, self.store, key, self.cfg, [], replay=True)
            for row in rows:
                row.update(umo=f'{adapter}:GroupMessage:{room}', platform=platform,
                           mention=False, image=False, bot=False)
            await worker.replay(rows, self.status)
        except Exception as exc:
            self.status['error'] = f'回放失败：{type(exc).__name__}'
        finally:
            self.status['running'] = False
