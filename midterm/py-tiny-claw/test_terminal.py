# test_terminal.py
# 终端模式实验的离线验证脚本：不调用大模型、不消耗 token。
# 运行：python test_terminal.py
#
# 覆盖 2 件事：
#   1. TerminalReporter 的 4 个方法输出是否符合约定（换行转义、150 字截断、空内容不打印）；
#   2. run_terminal 的对话循环：空输入跳过、exit 退出、引擎报错不中断。
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from internal.engine.terminal_reporter import TerminalReporter  # noqa: E402
import cmd.claw.main as clawmain                                # noqa: E402

_ok = 0
_bad = 0


def check(name, cond, extra=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print(f"[通过] {name}")
    else:
        _bad += 1
        print(f"[失败] {name}  {extra}")


def capture(fn, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


# ---------------------------------------------------------------- 1. TerminalReporter
def test_terminal_reporter():
    rep = TerminalReporter()

    out = capture(rep.on_thinking)
    check("on_thinking 打印思考提示", "[🤔 思考中]" in out, repr(out))

    out = capture(rep.on_tool_call, "read_file", '{"path": "README.md"}')
    check("on_tool_call 打印工具名", "[🛠️ 调用工具] read_file" in out, repr(out))
    check("on_tool_call 打印参数", '参数: {"path": "README.md"}' in out, repr(out))

    # 换行符要转义成 \n，保证参数只占一行
    out = capture(rep.on_tool_call, "write_file", '{"content": "第一行\n第二行"}')
    body = [ln for ln in out.splitlines() if "参数:" in ln]
    check("参数里的换行被转义成 \\n",
          len(body) == 1 and "\\n" in body[0], repr(out))

    # 超过 150 字要截断
    out = capture(rep.on_tool_call, "write_file", "a" * 300)
    check("超长参数被截断到 150 字",
          "(已截断)" in out and "a" * 151 not in out, out[-40:])

    out = capture(rep.on_tool_result, "read_file", "内容", False)
    check("成功时只打印“执行成功”", "[✅ 执行成功] read_file" in out and "内容" not in out, repr(out))

    out = capture(rep.on_tool_result, "bash", "command not found", True)
    check("失败时打印错误内容",
          "[❌ 执行失败] bash" in out and "command not found" in out, repr(out))

    out = capture(rep.on_message, "")
    check("on_message 空内容不打印", out == "", repr(out))

    out = capture(rep.on_message, "README 讲的是项目结构。")
    check("on_message 打印回复", "🤖 Agent 回复:" in out and "项目结构" in out, repr(out))


# ---------------------------------------------------------------- 2. run_terminal
class FakeEngine:
    def __init__(self, raise_on=None):
        self.calls = []
        self.raise_on = raise_on

    def run(self, prompt, reporter, *, session_id):
        self.calls.append((prompt, reporter, session_id))
        if self.raise_on and prompt == self.raise_on:
            raise RuntimeError("Action 阶段生成失败: 模拟网络错误")


def run_with_inputs(engine, inputs):
    """把 input() 换成一串预设输入，返回 (stdout, 是否正常退出)。"""
    seq = iter(inputs)

    def fake_input(_prompt=""):
        value = next(seq)
        if value is EOFError:
            raise EOFError
        print(_prompt + value)      # 模拟终端回显
        return value

    original = clawmain.input if hasattr(clawmain, "input") else None
    import builtins
    orig_input = builtins.input
    builtins.input = fake_input
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            clawmain.run_terminal(engine)
        return buf.getvalue(), True
    finally:
        builtins.input = orig_input


def test_run_terminal():
    engine = FakeEngine()
    out, finished = run_with_inputs(engine, ["", "   ", "读取 README.md", "exit"])

    check("打印启动提示", "终端模式已启动" in out, out[:80])
    check("空输入被跳过，只跑了一次引擎", len(engine.calls) == 1, f"实际 {len(engine.calls)} 次")
    check("引擎拿到了用户的问题",
          engine.calls and engine.calls[0][0] == "读取 README.md",
          str(engine.calls[:1]))
    check("引擎拿到的是 TerminalReporter",
          engine.calls and isinstance(engine.calls[0][1], TerminalReporter))
    check("输入 exit 后退出循环", "已退出终端模式" in out, out[-60:])

    # quit 也应当退出
    engine2 = FakeEngine()
    out2, _ = run_with_inputs(engine2, ["quit"])
    check("输入 quit 也能退出", len(engine2.calls) == 0 and "已退出终端模式" in out2)

    # 引擎抛异常时，程序不能退出，要继续等下一句
    engine3 = FakeEngine(raise_on="坏任务")
    out3, _ = run_with_inputs(engine3, ["坏任务", "好任务", "exit"])
    check("引擎报错被兜底，不中断会话", "本次任务运行失败" in out3, out3[-120:])
    check("报错后仍能继续处理下一句", len(engine3.calls) == 2, f"实际 {len(engine3.calls)} 次")
    check("两轮使用同一终端会话", [c[2] for c in engine3.calls] == ['terminal', 'terminal'])

    # Ctrl-D（EOFError）应当安全退出
    engine4 = FakeEngine()
    out4, _ = run_with_inputs(engine4, [EOFError])
    check("Ctrl-D 安全退出", "再见" in out4 or "已退出" in out4, out4[-60:])


if __name__ == "__main__":
    print("=" * 62)
    print("终端模式实验 · 离线验证（不调用大模型、不消耗 token）")
    print("=" * 62)
    test_terminal_reporter()
    print("-" * 62)
    test_run_terminal()
    print("=" * 62)
    print(f"通过 {_ok} 项，失败 {_bad} 项")
    sys.exit(0 if _bad == 0 else 1)
