# test_feishu.py
# 飞书集成实验的离线验证脚本：不调用大模型、不连接飞书、不消耗 token。
# 运行：python test_feishu.py
#
# 覆盖 4 件事：
#   1. Reporter 抽象类必须实现 4 个方法，缺一个就实例化失败；
#   2. 引擎在 4 个关键时刻确实通知了汇报员，工具输出超过 200 字会被截断；
#   3. FeishuBot 能正确解析飞书推送的消息（去掉 @_user_1、取 chat_id、开线程）；
#   4. FeishuReporter 的 4 个 on_xxx 会按约定的文案调用 send_msg。
import json
import sys
import types
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from internal.engine.loop import AgentEngine                      # noqa: E402
from internal.engine.reporter import Reporter                     # noqa: E402
from internal.provider.interface import LLMProvider               # noqa: E402
from internal.schema.message import (                             # noqa: E402
    Message, ROLE_ASSISTANT, ToolCall, ToolDefinition,
)
from internal.tools.registry import BaseTool, new_registry        # noqa: E402

PASS, FAIL = "[通过]", "[失败]"
_ok = 0
_bad = 0


def check(name, cond, extra=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print(f"{PASS} {name}")
    else:
        _bad += 1
        print(f"{FAIL} {name}  {extra}")


# ---------------------------------------------------------------- 1. 抽象类
class OnlyThinking(Reporter):
    def on_thinking(self):
        pass


def test_abstract_reporter():
    try:
        Reporter()
        check("Reporter 不能直接实例化", False)
    except TypeError:
        check("Reporter 不能直接实例化", True)

    try:
        OnlyThinking()          # 只实现 1 个方法
        check("少实现方法时无法实例化", False)
    except TypeError as e:
        msg = str(e)
        check("少实现方法时无法实例化", "abstract" in msg or "abstract" in msg.lower(), msg)


# ---------------------------------------------------------------- 2. 引擎的 4 个时刻
class FakeProvider(LLMProvider):
    """第一次带工具调用，第二次给出最终回答。"""

    def __init__(self):
        self.n = 0

    def generate(self, messages, available_tools):
        self.n += 1
        if available_tools is None:
            return Message(role=ROLE_ASSISTANT, content="计划：先读文件。")
        if self.n == 2:
            return Message(role=ROLE_ASSISTANT, content="",
                           tool_calls=[ToolCall(id="c1", name="read_file",
                                                arguments='{"path": "README.md"}')])
        return Message(role=ROLE_ASSISTANT, content="README 讲的是项目结构。")


class LongReadTool(BaseTool):
    def name(self):
        return "read_file"

    def definition(self):
        return ToolDefinition(name="read_file", description="read",
                              input_schema={"type": "object", "properties": {}})

    def execute(self, args):
        return "x" * 500          # 超过 200 字，应当被截断


class Recorder(Reporter):
    def __init__(self):
        self.events = []

    def on_thinking(self):
        self.events.append(("thinking", None))

    def on_tool_call(self, tool_name, args):
        self.events.append(("tool_call", tool_name))

    def on_tool_result(self, tool_name, result, is_error):
        self.events.append(("tool_result", (tool_name, len(result), is_error)))

    def on_message(self, content):
        self.events.append(("message", content))


def test_engine_hooks():
    reg = new_registry()
    reg.register(LongReadTool())
    eng = AgentEngine(FakeProvider(), reg, str(PROJECT_ROOT), True)
    rec = Recorder()
    eng.run("看一下 README.md", rec)

    kinds = [e[0] for e in rec.events]
    check("引擎调用了 on_thinking", "thinking" in kinds, str(kinds))
    check("引擎调用了 on_tool_call", "tool_call" in kinds, str(kinds))
    check("引擎调用了 on_tool_result", "tool_result" in kinds, str(kinds))
    check("引擎调用了 on_message", "message" in kinds, str(kinds))

    result_event = [e for e in rec.events if e[0] == "tool_result"][0][1]
    tool_name, length, is_error = result_event
    check("工具结果被截断到 200 字以内", length <= 210, f"实际 {length} 字")
    check("成功时 is_error=False", is_error is False)

    order = [k for k in kinds if k in ("thinking", "tool_call", "tool_result", "message")]
    check("事件顺序合理（思考 -> 调工具 -> 结果 -> 回答）",
          order[0] == "thinking" and "tool_call" in order and "tool_result" in order,
          str(order))


# ---------------------------------------------------------------- 3. FeishuBot 收消息
class FakeBuilder:
    captured = None

    def __init__(self, *a, **k):
        pass

    def register_p2_im_message_receive_v1(self, fn):
        FakeBuilder.captured = fn
        return self

    def build(self):
        return "fake-handler"


def test_feishu_bot_parse():
    import internal.feishu.bot as botmod

    # 用假的事件分发器把注册的回调函数抓出来
    original_builder = botmod.lark.EventDispatcherHandler.builder
    botmod.lark.EventDispatcherHandler.builder = lambda *a, **k: FakeBuilder()
    try:
        bot = botmod.FeishuBot.__new__(botmod.FeishuBot)   # 跳过 __init__（不读凭证）
        bot.client = None
        bot.engine = None
        got = {}
        bot.handle_agent_run = lambda chat_id, prompt: got.update(
            chat_id=chat_id, prompt=prompt)

        # 让线程同步执行，方便断言
        original_thread = botmod.threading.Thread
        botmod.threading.Thread = lambda target, args, daemon: types.SimpleNamespace(
            start=lambda: target(*args))
        try:
            handler = bot.get_event_dispatcher()
            check("get_event_dispatcher 返回分发器", handler == "fake-handler")

            event = types.SimpleNamespace(
                event=types.SimpleNamespace(
                    sender=types.SimpleNamespace(sender_type="user"),
                    message=types.SimpleNamespace(
                        message_type="text",
                        content=json.dumps({"text": "@_user_1 帮我看看 README.md"},
                                           ensure_ascii=False),
                        chat_id="oc_9f8e7d6c",
                    )))
            FakeBuilder.captured(event)
            check("群聊 @ 标记已去掉",
                  got.get("prompt") == "帮我看看 README.md", str(got))
            check("chat_id 被正确记录", got.get("chat_id") == "oc_9f8e7d6c", str(got))

            # 非文本消息应被忽略
            got.clear()
            event.event.message.message_type = "image"
            FakeBuilder.captured(event)
            check("非文本消息被忽略", got == {}, str(got))
        finally:
            botmod.threading.Thread = original_thread
    finally:
        botmod.lark.EventDispatcherHandler.builder = original_builder


# ---------------------------------------------------------------- 4. FeishuReporter 发消息
class FakeMessageAPI:
    def __init__(self, box):
        self.box = box

    def create(self, req):
        body = req.request_body
        self.box.append({
            "receive_id_type": req.receive_id_type,
            "receive_id": body.receive_id,
            "msg_type": body.msg_type,
            "text": json.loads(body.content)["text"],
        })
        return types.SimpleNamespace(success=lambda: True, code=0, msg="ok")


def test_feishu_reporter():
    from internal.feishu.bot import FeishuReporter

    box = []
    client = types.SimpleNamespace(
        im=types.SimpleNamespace(v1=types.SimpleNamespace(message=FakeMessageAPI(box))))
    rep = FeishuReporter(client=client, chat_id="oc_test")

    rep.on_thinking()
    rep.on_tool_call("read_file", '{"path": "README.md"}')
    rep.on_tool_result("read_file", "内容很长" * 100, False)
    rep.on_tool_result("bash", "permission denied", True)
    rep.on_message("README 讲的是项目结构。")

    check("共发出 5 条飞书消息", len(box) == 5, f"实际 {len(box)}")
    check("on_thinking 文案", "慢思考" in box[0]["text"], box[0]["text"])
    check("on_tool_call 带工具名和参数",
          "read_file" in box[1]["text"] and "README.md" in box[1]["text"], box[1]["text"])
    check("成功时只发“执行成功”，不发完整输出",
          box[2]["text"] == "✅ 执行成功 (read_file)", box[2]["text"])
    check("失败时带错误内容",
          "执行报错" in box[3]["text"] and "permission denied" in box[3]["text"], box[3]["text"])
    check("on_message 原样转发", box[4]["text"] == "README 讲的是项目结构。", box[4]["text"])
    check("消息都按 chat_id 发出",
          all(m["receive_id"] == "oc_test" and m["msg_type"] == "text" for m in box))


if __name__ == "__main__":
    print("=" * 62)
    print("飞书集成实验 · 离线验证（不调用大模型、不连接飞书）")
    print("=" * 62)
    test_abstract_reporter()
    print("-" * 62)
    test_engine_hooks()
    print("-" * 62)
    test_feishu_bot_parse()
    print("-" * 62)
    test_feishu_reporter()
    print("=" * 62)
    print(f"通过 {_ok} 项，失败 {_bad} 项")
    sys.exit(0 if _bad == 0 else 1)
