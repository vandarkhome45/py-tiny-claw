import unittest
from unittest.mock import Mock

from internal.context.session import Session
from internal.engine.loop import AgentEngine
from internal.schema.message import Message, ToolCall
from internal.tools.registry import new_registry


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.provider = Mock()
        self.provider.generate.return_value = Message('assistant', '收到')
        self.engine = AgentEngine(self.provider, new_registry(), '.', False)

    def ask(self, chat, prompt):
        self.engine.run(prompt, session_id=chat)
        messages = self.provider.generate.call_args.args[0]
        self.assertEqual([m.role for m in messages].count('system'), 1)
        return [m.content for m in messages[1:]]

    def test_recall_is_scoped_to_chat(self):
        self.ask('A', '我叫小明')
        self.assertEqual(self.ask('B', '我叫什么？'), ['我叫什么？'])
        self.assertEqual(self.ask('A', '我叫什么？'), ['我叫小明', '收到', '我叫什么？'])
        self.assertEqual(self.provider.generate.call_count, 3)

    def test_six_message_window_does_not_delete_history(self):
        self.engine = AgentEngine(self.provider, new_registry(), '.', False, memory_limit=6)
        for text in ('我叫小明', '1+1', '2+2', '3+3'):
            self.ask('terminal', text)
        window = self.ask('terminal', '我叫什么？')
        self.assertEqual(window, ['收到', '2+2', '收到', '3+3', '收到', '我叫什么？'])
        full = self.engine.sessions.get_or_create('terminal').get_working_memory(100)
        self.assertEqual((len(full), full[0].content), (10, '我叫小明'))

    def test_restart_has_no_history(self):
        self.ask('terminal', '我叫小明')
        self.engine = AgentEngine(self.provider, new_registry(), '.', False)
        self.assertEqual(self.ask('terminal', '我叫什么？'), ['我叫什么？'])

    def test_window_skips_all_orphan_results_not_the_rest(self):
        s = Session()
        calls = [ToolCall('a'), ToolCall('b')]
        s.append(Message('assistant', tool_calls=calls), Message('user', '1', tool_call_id='a'),
                 Message('user', '2', tool_call_id='b'), Message('assistant', '汇总'))
        self.assertEqual([m.content for m in s.get_working_memory(3)], ['汇总'])
        self.assertEqual(len(s.get_working_memory(4)), 4)

    def test_tool_request_and_result_recalled_in_order(self):
        call = ToolCall('c1', 'unknown', '{}')  # 注册中心返回错误，不执行外部工具
        self.provider.generate.side_effect = [Message('assistant', tool_calls=[call]),
                                              Message('assistant', '无此工具'), Message('assistant', '收到')]
        self.ask('A', '检查工具')
        self.ask('A', '刚才怎么了？')
        messages = self.provider.generate.call_args.args[0]
        self.assertEqual(messages[2].tool_calls, [call])
        self.assertEqual(messages[3].tool_call_id, 'c1')
        self.assertEqual(messages[4].content, '无此工具')

    def test_oversize_batch_does_not_execute_or_leave_unanswered_calls(self):
        reg = Mock()
        self.engine = AgentEngine(self.provider, reg, '.', False, memory_limit=2)
        self.provider.generate.side_effect = [Message('assistant', tool_calls=[ToolCall('a'), ToolCall('b')]),
                                              Message('assistant', '收到')]
        self.ask('A', '检查')
        reg.execute.assert_not_called()
        self.assertIn('未执行', self.ask('A', '继续')[0])

    def test_planning_and_action_both_obey_limit(self):
        self.engine = AgentEngine(self.provider, new_registry(), '.', True, memory_limit=2)
        self.ask('A', '第一句')
        self.ask('A', '第二句')
        calls = self.provider.generate.call_args_list
        self.assertEqual(len(calls), 4)
        for args, _ in calls:
            self.assertLessEqual(len(args[0]), 3)
            self.assertEqual(args[0][0].role, 'system')
