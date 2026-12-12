import importlib
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


_PACKAGE = '_amikuda_engine_tests'
_package = types.ModuleType(_PACKAGE)
_package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[_PACKAGE] = _package
Group = importlib.import_module(f'{_PACKAGE}.auto_engine').Group
config = importlib.import_module(f'{_PACKAGE}.auto_config')
AutoStore = importlib.import_module(f'{_PACKAGE}.auto_store').AutoStore
Store = importlib.import_module(f'{_PACKAGE}.storage').Store
KEY = 'qq:1001'


def msg(i, text, at, **kw):
    return dict(dict(id=str(i), text=text, at=at, sender='甲', reply_to=None, mention=False,
                     image=False, bot=False, platform='aiocqhttp', self_id='5678', umo='qq:GroupMessage:1001'), **kw)


def result(**data):
    return SimpleNamespace(completion_text=json.dumps(data))


def plan(**updates):
    return result(issues=[dict(dict(issue_id='', message_ids=['1'], target_message_id='1',
                                   summary='认证异常', keywords=['认证'], action='ASK',
                                   status='NEED_INFO', handler='NONE'), **updates)])


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = int(time.time())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'reports.sqlite3'
        Store(path).open({KEY: KEY}, self.now - 100, 30)
        self.store = AutoStore(path)
        self.store.open()
        self.cfg = dict(config.DEFAULTS, mode='live', groups=[KEY], judge_model='m', answer_model='m',
                        persona=False, rag=False)
        self.send = AsyncMock(return_value={'message_id': 456})
        self.context = SimpleNamespace(llm_generate=AsyncMock(), get_platform_inst=lambda _: SimpleNamespace(
            get_client=lambda: SimpleNamespace(send_group_msg=self.send)))
        self.worker = Group(self.context, self.store, KEY, self.cfg, [])

    async def process(self, m):
        await self.worker.feed(m)
        if self.worker.pending:
            await self.worker.flush(self.worker.schedule()[1])

    async def test_quote_after_reload_uses_original_without_judge_then_closes(self):
        self.context.llm_generate.side_effect = [plan(), result(action='REPLY', reply='电脑还是手机？'),
                                                 result(action='REPLY', reply='电脑检查连接')]
        await self.process(msg(1, '校园网认证页面报错，已重启', self.now))
        self.worker = Group(self.context, self.store, KEY, self.cfg, self.store.load(KEY))
        await self.process(msg(2, '电脑', self.now, reply_to='456'))
        last = json.loads(self.context.llm_generate.call_args.kwargs['prompt'])
        self.assertEqual([m['text'] for m in last['original']], ['校园网认证页面报错，已重启', '电脑还是手机？'])
        self.assertEqual(last['new'][0]['text'], '电脑')
        await self.process(msg(3, '解决了，谢谢', self.now))
        self.assertEqual(self.store.load(KEY)[0]['status'], 'RESOLVED')
        self.assertEqual(self.context.llm_generate.await_count, 3)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(self.send.call_args.kwargs['message'][0]['data']['id'], '2')

    async def test_replay_no_future_context_or_live_state(self):
        worker = Group(self.context, self.store, KEY, self.cfg, [], replay=True)
        self.context.llm_generate.side_effect = [plan(), result(action='REPLY', reply='电脑还是手机？'),
                                                 result(action='SILENT')]
        await worker.replay([msg(1, '校园网认证失败', self.now - 60), msg(2, '电脑', self.now - 20)], {'processed': 0})
        self.assertNotIn('电脑', self.context.llm_generate.call_args_list[0].kwargs['prompt'])
        self.assertEqual(self.store.load(KEY), [])
        self.send.assert_not_awaited()
        self.assertEqual([e['result'] for e in self.store.logs({}, {KEY: KEY})['logs']], ['ignored', 'observed'])
        self.assertIn('明确关联反馈', self.store.logs({}, {KEY: KEY})['logs'][0]['reason'])

    async def test_stale_generation_and_invalid_targets_do_not_send(self):
        async def generate(**kwargs):
            if 'issues' in json.loads(kwargs['prompt']):
                return plan()
            await self.worker.feed(msg(2, '好了', self.now))
            return result(action='REPLY', reply='过时建议')
        self.context.llm_generate.side_effect = generate
        await self.process(msg(1, '认证失败怎么办', self.now))
        self.assertEqual(self.store.logs({}, {KEY: KEY})['logs'][0]['result'], 'cancelled')
        self.context.llm_generate.side_effect = [plan(target_message_id='missing')]
        await self.worker.flush(self.worker.schedule()[1])
        self.assertEqual(self.store.logs({}, {KEY: KEY})['logs'][0]['result'], 'failed')
        self.send.assert_not_awaited()

    async def test_chatter_and_zero_quota(self):
        self.cfg['normal_limit'] = 0
        await self.process(msg(1, '吃饭啦', self.now))
        await self.process(msg(2, '校园网连不上', self.now))
        self.context.llm_generate.assert_not_awaited()
        self.assertEqual([e['result'] for e in self.store.logs({}, {KEY: KEY})['logs']], ['limited', 'filtered'])

    def test_config_invalid_or_unauthorized_rejected_and_reset_safe(self):
        for changes in ({'normal_wait': 40}, {'groups': ['qq:1002']}, {'rate': True}, {'strong_match': 1}):
            with self.assertRaises(ValueError):
                config.validate(dict(self.cfg, **changes), {KEY: KEY}, {'m': 'model'})
        self.store.save(self.cfg)
        self.store.save(config.validate(config.DEFAULTS, {}, {}))
        restored = self.store.open()
        self.assertEqual((restored['mode'], restored['groups']), ('off', []))
