import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from internal.observability.tracker import CostTracker, Pricing
from internal.provider.openai import OpenAIProvider
from internal.schema.message import Message, Usage


class TrackerTests(unittest.TestCase):
    def test_adapter_extracts_usage_without_adding_it_to_request(self):
        client = Mock()
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='ok', tool_calls=[]))],
                                   usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4))
        client.chat.completions.create.return_value = response
        adapter = OpenAIProvider(client, 'offline')
        reply = adapter.generate([Message('user', 'test')], None)
        self.assertEqual(reply.usage, Usage(12, 4))
        response.usage = None
        self.assertIsNone(adapter.generate([reply], None).usage)
        self.assertEqual(client.chat.completions.create.call_args.kwargs['messages'],
                         [{'role': 'assistant', 'content': 'ok'}])

    def test_estimate_totals_and_missing_usage(self):
        provider = Mock()
        reply = Message('assistant', 'ok', usage=Usage(100, 25))
        provider.generate.side_effect = [reply, Message('assistant', 'no usage'), reply]
        tracker = CostTracker(provider, Pricing(Decimal('2'), Decimal('8')))
        with self.assertLogs('internal.observability.tracker') as logs:
            self.assertIs(tracker.generate([], []), reply)
            tracker.generate([], None)
            tracker.generate([], [])
        self.assertEqual((tracker.input_tokens, tracker.output_tokens, tracker.missing_usage), (200, 50, 1))
        self.assertEqual(tracker.cost_cny, Decimal('0.0008'))
        self.assertIn('未返回用量', '\n'.join(logs.output))

    def test_no_price_is_not_zero_and_provider_errors_propagate(self):
        provider = Mock()
        provider.generate.side_effect = [Message('assistant', usage=Usage(0, 0)), RuntimeError('offline')]
        tracker = CostTracker(provider)
        with self.assertLogs('internal.observability.tracker') as logs:
            tracker.generate([], None)
            with self.assertRaisesRegex(RuntimeError, 'offline'):
                tracker.generate([], None)
        self.assertIsNone(tracker.cost_cny)
        self.assertEqual(tracker.missing_usage, 0)
        self.assertIn('未配置单价', '\n'.join(logs.output))
