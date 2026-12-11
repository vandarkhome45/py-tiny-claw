"""不连模型和飞书；真实 bash 测试只写临时目录中的演示文件。"""
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from internal.engine.loop import AgentEngine
from internal.engine.terminal_reporter import TerminalReporter
from internal.feishu.approval import ApprovalManager
from internal.schema.message import Message, ToolCall
from internal.tools.bash import BashTool
from internal.tools.permissions import workspace_policy
from internal.tools.registry import new_registry


def bash(command):
    return ToolCall('call-1', 'bash', json.dumps({'command': command}))


class PolicyTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.check = workspace_policy(self.root)
        self.reg = new_registry(self.check)
        self.reg.register(BashTool(tmp.name))

    def test_normal_command_needs_no_confirmation(self):
        approve = Mock()
        self.assertEqual(self.reg.execute(bash('echo hello'), approve).output, 'hello\n')
        approve.assert_not_called()

    def test_unlisted_shell_requires_approval(self):
        approve = Mock(return_value=(False, '拒绝'))
        for cmd in ('date', 'pwd && pwd', 'echo hello > note.txt'):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.reg.execute(bash(cmd), approve).blocked)
        self.assertEqual(approve.call_count, 3)
        self.assertFalse((self.root / 'note.txt').exists())
        self.assertTrue(self.check(bash('ls -la'), None)[0])

    def test_csv_delete_has_specific_reason_and_preserves_data_on_denial(self):
        sample = self.root / 'grades demo.CSV'
        sample.write_text('grade\n90\n')
        call = bash('rm -- "grades demo.CSV"')
        deny = Mock(return_value=(False, '拒绝'))
        self.assertTrue(self.reg.execute(call, deny).blocked)
        deny.assert_called_once_with(call, '删除 CSV 数据文件')
        self.assertEqual(sample.read_text(), 'grade\n90\n')
        self.assertFalse(self.reg.execute(call, lambda *_: (True, '')).is_error)
        self.assertFalse(sample.exists())

    def test_use_appends_checks_and_denial_stops_later_checks(self):
        seen = []
        def check(name, allowed):
            def middleware(call, approve):
                seen.append(name)
                return allowed, name
            return middleware
        reg = new_registry(check('first', True))
        reg.use(check('second', False))
        reg.use(check('third', True))
        tool = Mock()
        tool.name.return_value = 'bash'
        reg.register(tool)
        result = reg.execute(bash('pwd'))
        self.assertTrue(result.blocked)
        self.assertIn('second', result.output)
        self.assertEqual(seen, ['first', 'second'])
        tool.execute.assert_not_called()

    def test_course_rules_fail_closed_without_channel(self):
        for cmd in ('rm -rf sample', 'rm -fr sample', 'rm --recursive sample',
                    'sudo example', 'DROP TABLE sample', 'echo hello >> sample.py'):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.check(bash(cmd), None)[0])

    def test_terminal_denial_then_approval(self):
        call = bash('echo hello > sample.py')
        confirm = TerminalReporter().request_approval
        with redirect_stdout(StringIO()), patch('builtins.input', side_effect=['拒绝', EOFError(), '同意']):
            for _ in range(2):
                self.assertTrue(self.reg.execute(call, confirm).blocked)
                self.assertFalse((self.root / 'sample.py').exists())
            self.assertFalse(self.reg.execute(call, confirm).is_error)
        self.assertEqual((self.root / 'sample.py').read_text(), 'hello\n')

    def test_file_policy_and_invalid_input(self):
        for tool in ('edit_file', 'write_file'):
            self.assertFalse(self.check(ToolCall('1', tool, '{"path":"sample.py"}'), None)[0])
            self.assertTrue(self.check(ToolCall('1', tool, '{"path":"summary.md"}'), None)[0])
        approve = Mock(return_value=(True, ''))
        for call in (ToolCall('1', 'read_file', '{"path":"../outside"}'),
                     ToolCall('2', 'bash', 'not-json'), ToolCall('3', 'bash', '[]')):
            self.assertFalse(self.check(call, approve)[0])
        approve.assert_not_called()

    def test_middleware_failure_stops_chain(self):
        later = Mock()
        reg = new_registry(Mock(side_effect=RuntimeError()), later)
        tool = Mock()
        tool.name.return_value = 'bash'
        reg.register(tool)
        with self.assertLogs('internal.tools.registry', level='ERROR'):
            self.assertTrue(reg.execute(bash('pwd')).blocked)
        later.assert_not_called()
        tool.execute.assert_not_called()

    def test_denial_skips_batch_and_disables_further_tools(self):
        first, second = bash('echo first > sample.py'), bash('echo later > later.txt')
        second.id = 'call-2'
        provider = Mock()
        provider.generate.side_effect = [Message(role='assistant', tool_calls=[first, second]),
                                         Message(role='assistant', tool_calls=[second])]
        AgentEngine(provider, self.reg, str(self.root), False).run('测试拒绝')
        messages, tools = provider.generate.call_args.args
        self.assertIsNone(tools)
        self.assertIn('拦截', next(m.content for m in messages if m.tool_call_id == first.id))
        self.assertIn('未执行', next(m.content for m in messages if m.tool_call_id == second.id))
        self.assertEqual(list(self.root.iterdir()), [])


class FeishuApprovalTest(unittest.TestCase):
    def test_waiting_job_holds_workspace_but_reply_bypasses_it(self):
        from internal.feishu.bot import FeishuBot, FeishuReporter

        engine = Mock()
        with patch.dict('os.environ', {'FEISHU_APP_ID': 'offline', 'FEISHU_APP_SECRET': 'offline',
                                      'FEISHU_APPROVER_OPEN_IDS': 'reviewer'}):
            bot = FeishuBot(engine)
        bot.approvals.timeout = 5
        notices = Queue()
        history = []
        contended = Event()
        # 观测第二个任务确实尝试取锁，不用 sleep 推测线程是否已经开始。
        lock = bot.run_lock
        class ObservedLock:
            def __enter__(self):
                if not lock.acquire(blocking=False):
                    contended.set()
                    lock.acquire()
            def __exit__(self, *exc):
                lock.release()
        bot.run_lock = ObservedLock()

        def run(prompt, reporter, *, session_id):
            self.assertEqual(session_id, reporter.chat_id)
            history.append((prompt, reporter.chat_id))
            if prompt == 'first':
                allowed, _ = reporter.request_approval(bash('date'), '测试')
                history.append(('approved', allowed))
        engine.run.side_effect = run
        def send(reporter, text):
            notices.put(text)
            return 'approval-message'
        with patch('internal.feishu.bot.lark.EventDispatcherHandler.builder') as builder:
            bot.get_event_dispatcher()
            receive = builder.return_value.register_p2_im_message_receive_v1.call_args.args[0]
        with patch.object(FeishuReporter, 'send_msg', send), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(bot.handle_agent_run, 'A', 'first')
            token = notices.get(timeout=2).split('秒内发送：同意 ')[1].split()[0]
            second = pool.submit(bot.handle_agent_run, 'B', 'second')
            self.assertTrue(contended.wait(2))
            self.assertEqual(history, [('first', 'A')])
            receive(SimpleNamespace(event=SimpleNamespace(
                sender=SimpleNamespace(sender_type='user', sender_id=SimpleNamespace(open_id='reviewer')),
                message=SimpleNamespace(message_type='text', chat_id='A', parent_id=None,
                                        content=json.dumps({'text': f'同意 {token}'})))))
            first.result(2)
            second.result(2)
        self.assertEqual(history, [('first', 'A'), ('approved', True), ('second', 'B')])

    def test_concurrent_requests_and_reply_isolation(self):
        manager = ApprovalManager({'reviewer'}, timeout=5)
        def submit(pool, chat, msg_id):
            sent = Queue()
            def send(text):
                sent.put(text.split('秒内发送：同意 ')[1].split()[0])
                return msg_id
            fut = pool.submit(manager.request, chat, bash('echo demo > sample.py'), '测试', send)
            return fut, sent.get(timeout=2)

        with ThreadPoolExecutor(max_workers=3) as pool:
            first, a = submit(pool, 'A', 'msg1')
            second, b = submit(pool, 'A', 'msg2')
            third, c = submit(pool, 'B', 'msg3')
            self.assertFalse(manager.resolve('B', 'reviewer', a, '', True))
            self.assertFalse(manager.resolve('A', 'stranger', a, '', True))
            self.assertFalse(manager.resolve('A', 'reviewer', '', '', True))
            self.assertTrue(manager.resolve('A', 'reviewer', b, '', False))
            self.assertFalse(second.result(2)[0])
            self.assertTrue(manager.resolve('A', 'reviewer', '', 'msg1', True))
            self.assertTrue(first.result(2)[0])
            self.assertFalse(manager.resolve('A', 'reviewer', a, '', True))
            self.assertTrue(manager.resolve('B', 'reviewer', c, '', False))
            self.assertFalse(third.result(2)[0])
        self.assertFalse(manager.pending)

    def test_timeout_and_late_reply(self):
        manager = ApprovalManager({'user'}, timeout=0.01)
        send = Mock(return_value='msg')
        allowed, reason = manager.request('chat', bash('pwd'), '演示', send)
        self.assertFalse(allowed)
        self.assertIn('超时', reason)
        self.assertFalse(manager.resolve('chat', 'user', '', 'msg', True))
        self.assertFalse(manager.pending)

    def test_no_reviewers_or_failed_delivery(self):
        send = Mock(return_value=None)
        manager = ApprovalManager(set())
        self.assertFalse(manager.request('chat', bash('pwd'), '演示', send)[0])
        send.assert_not_called()
        manager = ApprovalManager({'user'})
        self.assertFalse(manager.request('chat', bash('pwd'), '演示', send)[0])
        self.assertFalse(manager.pending)
