# tests/test_engine.py
# 离线测试：不需要 API Key，用假 Provider 验证「两阶段 ReAct + 只读并发 / 涉写串行」。
# 运行：python -m unittest discover -s tests -v
import sys
import threading
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from internal.engine.loop import AgentEngine, READ_ONLY_TOOLS  # noqa: E402
from internal.engine.reporter import Reporter  # noqa: E402
from internal.provider.interface import LLMProvider  # noqa: E402
from internal.schema.message import (  # noqa: E402
    Message, ROLE_ASSISTANT, ToolCall, ToolDefinition,
)
from internal.tools.registry import BaseTool, new_registry  # noqa: E402


class SlowTool(BaseTool):
    """睡眠一小段时间，用来观察工具是并发还是串行执行。"""

    def __init__(self, tool_name: str, delay: float = 0.15):
        self.tool_name = tool_name
        self.delay = delay
        self.calls = []

    def name(self) -> str:
        return self.tool_name

    def definition(self) -> ToolDefinition:
        return ToolDefinition(name=self.tool_name, description="test tool",
                              input_schema={"type": "object", "properties": {}})

    def execute(self, args: str) -> str:
        self.calls.append((self.tool_name, time.monotonic()))
        time.sleep(self.delay)
        return f"{self.tool_name} done"


class ScriptedProvider(LLMProvider):
    """按剧本依次返回消息：第一轮发若干工具调用，第二轮直接给答案。"""

    def __init__(self, batch: list[ToolCall]):
        self.batch = batch
        self.calls = 0
        self.plan_requests = 0

    def generate(self, messages, available_tools):
        self.calls += 1
        if available_tools is None:                     # Phase 1：慢思考
            self.plan_requests += 1
            return Message(role=ROLE_ASSISTANT, content="计划：先读再写。")
        if self.calls == 2:                             # Phase 2 第一轮：发工具
            return Message(role=ROLE_ASSISTANT, content="", tool_calls=self.batch)
        return Message(role=ROLE_ASSISTANT, content="全部完成。")


class RecordingReporter(Reporter):
    def __init__(self):
        self.events = []

    def on_thinking(self):
        self.events.append(("thinking",))

    def on_tool_call(self, tool_name, args):
        self.events.append(("call", tool_name))

    def on_tool_result(self, tool_name, result, is_error):
        self.events.append(("result", tool_name, is_error))

    def on_message(self, content):
        self.events.append(("message", content))


def build_engine(batch, tools, thinking=True):
    registry = new_registry()
    for t in tools:
        registry.register(t)
    engine = AgentEngine(ScriptedProvider(batch), registry, str(PROJECT_ROOT), thinking)
    return engine


class EngineTest(unittest.TestCase):
    def test_three_reads_run_in_parallel(self):
        tools = [SlowTool("read_file")]
        batch = [ToolCall(id=f"c{i}", name="read_file", arguments=f'{{"path": "f{i}.txt"}}')
                 for i in range(3)]
        engine = build_engine(batch, tools)

        start = time.monotonic()
        engine.run("读三个文件", RecordingReporter())
        elapsed = time.monotonic() - start

        # 每个 0.15s：串行至少 0.45s，并发约 0.15s
        self.assertLess(elapsed, 0.40, f"三个只读工具应当并发执行，实际耗时 {elapsed:.3f}s")
        self.assertEqual(len(tools[0].calls), 3)

    def test_mixed_batch_falls_back_to_serial(self):
        read = SlowTool("read_file")
        write = SlowTool("write_file")
        batch = [ToolCall(id="c1", name="read_file", arguments='{"path": "a"}'),
                 ToolCall(id="c2", name="write_file", arguments='{"path": "b"}')]
        engine = build_engine(batch, [read, write])

        start = time.monotonic()
        engine.run("读一个再写一个", RecordingReporter())
        elapsed = time.monotonic() - start

        # 串行约 0.30s；若错并发会接近 0.15s
        self.assertGreaterEqual(elapsed, 0.28, f"含写操作应串行，实际耗时 {elapsed:.3f}s")

    def test_read_only_whitelist(self):
        self.assertEqual(READ_ONLY_TOOLS, {"read_file"})

    def test_reporter_gets_four_kinds_of_events(self):
        tools = [SlowTool("read_file", delay=0.01)]
        batch = [ToolCall(id="c1", name="read_file", arguments='{"path": "a"}')]
        engine = build_engine(batch, tools)
        rep = RecordingReporter()
        engine.run("读一个文件", rep)
        kinds = [e[0] for e in rep.events]
        self.assertIn("thinking", kinds)
        self.assertIn("call", kinds)
        self.assertIn("result", kinds)
        self.assertIn("message", kinds)

    def test_thinking_runs_once_per_task(self):
        tools = [SlowTool("read_file", delay=0.01)]
        batch = [ToolCall(id="c1", name="read_file", arguments='{"path": "a"}')]
        engine = build_engine(batch, tools)
        engine.run("读一个文件", RecordingReporter())
        self.assertEqual(engine.provider.plan_requests, 1, "慢思考只应在第一轮做一次")

    def test_registry_error_is_returned_to_model(self):
        class BoomTool(SlowTool):
            def execute(self, args: str) -> str:
                raise RuntimeError("模拟工具崩溃")

        tools = [BoomTool("read_file", delay=0.01)]
        batch = [ToolCall(id="c1", name="read_file", arguments="{}")]
        engine = build_engine(batch, tools)
        rep = RecordingReporter()
        engine.run("读一个文件", rep)          # 不应抛出异常
        results = [e for e in rep.events if e[0] == "result"]
        self.assertTrue(results and results[0][2] is True, "工具异常应变成 is_error 的观察结果")


if __name__ == "__main__":
    unittest.main()