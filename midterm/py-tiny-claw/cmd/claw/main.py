# cmd/claw/main.py
# 对应 Go 版: cmd/claw/main.go
# 第 9 章：TinyClaw 入口 —— 一套引擎，两种用法（终端 / 飞书）。
#   RUN_MODE = "terminal"  终端对话模式：每输入一句跑一次 Agent，输入 exit 退出
#   RUN_MODE = "feishu"    飞书机器人模式：通过长连接接收飞书消息，过程用 FeishuReporter 发回飞书
# 运行方式（在 py-tiny-claw 目录下）：python -m cmd.claw.main
import logging
import os
import sys
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)


def load_dotenv(path: Path):
    """把项目根目录的 .env 读进环境变量（不覆盖已存在的值）。
    优先用 python-dotenv，没装就退化成一个十几行的简易解析，保证零依赖也能跑。"""
    try:
        from dotenv import load_dotenv as _load
        _load(dotenv_path=path, override=False)
        return
    except ImportError:
        pass
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv(PROJECT_ROOT / ".env")

from internal.engine.loop import AgentEngine
from internal.context.session import WORKING_MEMORY_LIMIT
from internal.observability.tracker import CostTracker, Pricing
from internal.engine.terminal_reporter import new_terminal_reporter
from internal.provider.openai import new_deepseek_provider
from internal.tools.bash import BashTool
from internal.tools.edit_file import EditFileTool
from internal.tools.read_file import ReadFileTool
from internal.tools.registry import new_registry
from internal.tools.permissions import workspace_policy
from internal.tools.write_file import WriteFileTool

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(message)s",
                    datefmt="%Y/%m/%d %H:%M:%S")
# 第三方库的调试日志（尤其 httpx 的每条 HTTP 请求）会刷屏，调高到 WARNING
for _noisy in ("httpx", "httpcore", "openai", "urllib3", "Lark"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger(__name__)

# 运行模式：启动前改这里，或者用环境变量 CLAW_RUN_MODE 覆盖。
#   "terminal" —— 终端对话（默认，答辩/报告用这个）
#   "feishu"   —— 飞书机器人（需要 FEISHU_APP_ID / FEISHU_APP_SECRET）
RUN_MODE = os.getenv("CLAW_RUN_MODE", "terminal")

# 模型名：本课程使用 DeepSeek-V4.1-Flash；想换更强的可用 deepseek-v4-pro
MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")

# 慢思考（两阶段 ReAct 的 Phase 1）：默认打开，兼容课程“先规划再行动”的要求
ENABLE_THINKING = os.getenv("CLAW_THINKING", "1") not in ("0", "false", "False")


def build_engine() -> AgentEngine:
    """装配引擎：Provider + Registry（4 个工具）+ 工作目录 + 慢思考开关。"""
    work_dir = PROJECT_ROOT / "workspace"
    work_dir.mkdir(exist_ok=True)

    input_rate = os.getenv('CLAW_INPUT_CNY_PER_MILLION', '').strip()
    output_rate = os.getenv('CLAW_OUTPUT_CNY_PER_MILLION', '').strip()
    if bool(input_rate) != bool(output_rate):
        raise ValueError('请同时设置输入和输出 Token 单价，或将两项留空')
    pricing = Pricing(Decimal(input_rate), Decimal(output_rate)) if input_rate else None
    llm_provider = CostTracker(new_deepseek_provider(MODEL), pricing)
    registry = new_registry()
    registry.use(workspace_policy(work_dir))
    registry.register(ReadFileTool(str(work_dir)))
    registry.register(WriteFileTool(str(work_dir)))
    registry.register(EditFileTool(str(work_dir)))
    registry.register(BashTool(str(work_dir)))
    log.info("[Main] 已装配 4 个工具，工作区: %s", work_dir)

    return AgentEngine(llm_provider, registry, str(work_dir), ENABLE_THINKING,
                       memory_limit=int(os.getenv('CLAW_MEMORY_LIMIT', WORKING_MEMORY_LIMIT)))


def run_terminal(eng: AgentEngine):
    """终端模式：循环读入用户的问题，每输入一句运行一次引擎，输入 exit 退出。"""
    reporter = new_terminal_reporter()       # 创建终端汇报员

    print("\n💻 终端模式已启动，输入你的问题（输入 exit 退出）")
    while True:
        try:
            prompt = input("\n👤 你: ").strip()  # 在终端里输入问题
        except (EOFError, KeyboardInterrupt):
            print("\n👋 再见！")
            break

        # 空输入直接跳过，避免把空字符串发给模型
        if prompt == "":
            continue
        if prompt.lower() in ("exit", "quit"):
            break
        if prompt.lower() in ("help", "/help"):
            print("直接描述你要智能体做的事即可，例如：")
            print("  读取 logs 下的三份学生日志，汇总报错原因写进 summary.md")
            print("  在 config.yaml 里把 timeout 从 5 改成 15，然后用 cat 确认")
            print("退出请输入 exit")
            continue

        # 单个任务失败不影响整个终端会话：报错后继续等下一句
        try:
            eng.run(prompt, reporter, session_id='terminal')
        except Exception as e:
            print(f"\n❌ 本次任务运行失败（已捕获，会话继续）: {e}\n")

    print("👋 已退出终端模式。")


def run_feishu(eng: AgentEngine):
    """飞书模式：通过长连接接收飞书消息，过程用 FeishuReporter 发回飞书。"""
    # 延迟导入：终端模式下没装 lark-oapi 也能跑
    import lark_oapi as lark

    from internal.feishu.bot import FeishuBot

    bot = FeishuBot(eng)
    ws_client = lark.ws.Client(
        bot.app_id,
        bot.app_secret,
        event_handler=bot.get_event_dispatcher(),
        log_level=lark.LogLevel.INFO,
    )

    log.info("🚀 py-tiny-claw 飞书机器人已启动，正在通过长连接接收事件...")
    try:
        ws_client.start()  # 阻塞运行，断线会自动重连
    except Exception as e:
        sys.exit(f"飞书长连接启动失败: {e}")


def main():
    if not os.getenv("DEEPSEEK_API_KEY"):
        sys.exit("请先配置 DEEPSEEK_API_KEY 环境变量（或写进项目根目录的 .env 文件）")

    log.info("[Main] 运行模式: %s，模型: %s，慢思考: %s",
             RUN_MODE, MODEL, ENABLE_THINKING)
    eng = build_engine()

    if RUN_MODE == "feishu":
        run_feishu(eng)
    else:
        run_terminal(eng)


if __name__ == "__main__":
    main()
