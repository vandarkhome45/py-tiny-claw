# internal/engine/loop.py
# 对应 Go 版: internal/engine/loop.go
# 第 9 章：主循环通过 Reporter 接口对外汇报运行状态（不再直接 print 到终端）。
# 两阶段 ReAct：Phase 1 剥夺工具做“慢思考/规划”，Phase 2 恢复工具做“思考 → 行动 → 观察”。
# 并发策略：同一轮里只读工具 Fork-Join 并发，涉写（write_file / edit_file / bash）一律串行。
import logging
from concurrent.futures import ThreadPoolExecutor

from internal.context.session import Session, SessionManager, WORKING_MEMORY_LIMIT
from internal.engine.reporter import Reporter
from internal.provider.interface import LLMProvider
from internal.schema.message import (
    Message, ROLE_ASSISTANT, ROLE_SYSTEM, ROLE_USER, ToolCall,
)
from internal.tools.registry import Registry

log = logging.getLogger(__name__)

# 只读工具白名单：只有名单里的工具允许并发执行。
# write_file / edit_file / bash 都可能修改文件，一律按"写"处理。
READ_ONLY_TOOLS = {"read_file"}

# 单个任务的轮数上限：防止模型在“读不到 / 改不对”时无限循环烧 token。
MAX_TURNS = 25

# 系统提示词：除了角色设定，还明确要求“互相独立的读取要在同一轮发出”，
# 这样模型才会一次给出多个 tool_calls，引擎的 Fork-Join 才有活可干。
SYSTEM_PROMPT = (
    "You are py-tiny-claw, an expert coding assistant running in a terminal. "
    "Tools are subject to workspace permissions and human approval. "
    "Always use tools to inspect real files instead of guessing. "
    "When several file reads are independent, emit ALL of them in the SAME "
    "assistant turn so they can run in parallel. "
    "Never batch a write with a read in the same turn: write first, then read. "
    "When the task is done, answer in Chinese with a short summary of what "
    "you read, what you wrote and where."
)

# 慢思考阶段的临时指令：只在 Phase 1 拼进请求，不留在上下文里。
# 它把“谋”和“动”明确分开：这一轮只许规划，不许（也调不了）工具。
PLANNING_PROMPT = (
    "【慢思考阶段】现在不给你任何工具，也不允许伪造工具调用。"
    "请只输出行动计划，分三小节："
    "1. 任务理解（用户到底要什么结果）；"
    "2. 需要读哪些文件、写哪些文件（用真实路径）；"
    "3. 执行顺序（哪些读取彼此独立、可以放在同一轮并行；哪些写操作必须排队）。"
    "不要假装已经读过任何文件,不要输出工具调用格式。"
)

# 行动阶段的临时指令：只在 Phase 2 的请求里拼进去，不留在上下文。
# 没有它，模型很容易把上一轮的“计划”当成“已完成的工作汇报”，直接回一句
# “已读取、已写入”，一个工具都没调 —— 也就是常说的“假装干活”。
ACTION_PROMPT = (
    "【行动阶段】普通聊天和回忆会话内容直接回答，不需要调用工具。"
    "凡是涉及文件内容、目录结构、命令结果的事实，必须先调用工具拿到真实输出；"
    "在没有任何工具返回结果之前，禁止声称“已读取”“已写入”“已完成”。"
    "任务全部完成后，再用中文给出简短总结。"
)

class AgentEngine:
    def __init__(self, provider: LLMProvider, registry: Registry,
                 work_dir: str, enable_thinking: bool, memory_limit: int = WORKING_MEMORY_LIMIT):
        self.provider = provider
        self.registry = registry
        self.work_dir = work_dir
        self.enable_thinking = enable_thinking
        if memory_limit < 2:
            raise ValueError('CLAW_MEMORY_LIMIT 至少为 2')
        self.memory_limit = memory_limit
        self.sessions = SessionManager()

    def run(self, user_prompt: str, reporter: Reporter | None = None, *, session_id: str | None = None) -> None:
        log.info("[Engine] 引擎启动，锁定工作区: %s", self.work_dir)
        log.info("[Engine] 慢思考模式 (Thinking Phase): %s",
                 self.enable_thinking)

        session = Session() if session_id is None else self.sessions.get_or_create(session_id)
        session.append(Message(role=ROLE_USER, content=user_prompt))

        def context(instruction: str) -> list[Message]:
            return [Message(role=ROLE_SYSTEM, content=SYSTEM_PROMPT + '\n' + instruction),
                    *session.get_working_memory(self.memory_limit)]

        turn_count = 0
        thinking_notified = False
        blocked = False

        while True:
            turn_count += 1
            if turn_count > MAX_TURNS:
                log.warning("[Engine] 已达到最大轮数 %d，强制结束本次任务。",
                            MAX_TURNS)
                break
            log.info("\n========== [Turn %d] 开始 ==========",
                     turn_count)

            available_tools = None if blocked else self.registry.get_available_tools()

            # ============ Phase 1: 慢思考 Thinking ============
            # 只在第一轮规划一次：计划拿到后就留在上下文里，后续轮次照计划执行，
            # 不必每轮都重新规划（省 token，也避免计划反复横跳）。
            if self.enable_thinking and turn_count == 1:
                # 只在第一轮通知一次，避免每轮都刷一条“思考中”
                if reporter is not None and not thinking_notified:
                    reporter.on_thinking()
                    thinking_notified = True
                log.info("[Engine][Phase 1] 剥夺工具访问权，"
                         "强制进入慢思考与规划阶段...")
                try:
                    # 只在本次请求里追加规划指令；这条指令本身不进上下文
                    planning_messages = context(PLANNING_PROMPT)
                    # 传入 None 剥夺工具
                    think_resp = self.provider.generate(
                        planning_messages, None)
                except Exception as e:
                    raise RuntimeError(
                        f"Thinking 阶段生成失败: {e}") from e
                if think_resp.content != "":
                    log.info("🧠 [内部思考 Trace]: %s", think_resp.content)
                    # 计划作为 assistant 消息留在上下文里，Phase 2 接着它往下做
                    session.append(Message(role=ROLE_ASSISTANT, content=think_resp.content))

            # ============ Phase 2: ReaSon 思考 + 行动 ============
            log.info("[Engine][Phase 2] 恢复工具挂载，"
                     "等待模型采取行动...")
            try:
                # 行动指令只拼在本次请求里，不污染长期上下文
                action_messages = context("工具已被拦截。只总结实际结果和原因，不再调用工具。"
                                          if blocked else ACTION_PROMPT)
                action_resp = self.provider.generate(
                    action_messages, available_tools)
            except Exception as e:
                raise RuntimeError(f"Action 阶段生成失败: {e}") from e

            if blocked:  # 即使模型仍然发出调用，本次任务也不再执行工具。
                if action_resp.content:
                    session.append(Message(role=ROLE_ASSISTANT, content=action_resp.content))
                if reporter and action_resp.content:
                    reporter.on_message(action_resp.content)
                break

            # ============ Phase 3: Action 执行判断 ============
            tool_calls = action_resp.tool_calls

            # 模型给出的文字（中间说明或最终回答）交给汇报员
            if action_resp.content != "" and reporter is not None:
                reporter.on_message(action_resp.content)

            if len(tool_calls) == 0:
                session.append(action_resp)
                log.info("[Engine] 模型未请求调用工具，任务宣告完成。")
                break

            if len(tool_calls) + 1 > self.memory_limit:
                notice = '此批工具调用及结果超出记忆窗口，未执行。请分批请求。'
                session.append(Message(role=ROLE_ASSISTANT, content=notice))
                if reporter:
                    reporter.on_message(notice)
                break

            log.info("[Engine] 模型请求调用 %d 个工具...",
                     len(tool_calls))

            # ① 判断本批次能否并发：多于 1 个，且全部是只读工具
            can_parallel = len(tool_calls) > 1 and all(
                call.name in READ_ONLY_TOOLS for call in tool_calls
            )

            # ② 预分配结果列表：第 idx 个工具的结果放进第 idx 格
            #    每个线程只写自己的格子，不需要加锁，顺序也不会乱
            observation_msgs: list[Message | None] = (
                [None] * len(tool_calls)
            )

            def run_tool(idx: int, call: ToolCall):
                # 先告诉汇报员（用户视角），再打引擎日志（调试视角）
                if reporter is not None:
                    reporter.on_tool_call(call.name, call.arguments)
                log.info("  -> [Worker-%d] 🛠️ 开始执行: %s",
                         idx, call.name)

                # 执行底层工具
                result = self.registry.execute(call, reporter.request_approval if reporter else None)

                if result.is_error:
                    log.info("  -> [Worker-%d] ❌ 工具执行报错: %s",
                             idx, result.output)
                else:
                    log.info("  -> [Worker-%d] ✅ 工具执行成功"
                             " (返回 %d 字节)",
                             idx, len(result.output))

                if reporter is not None:
                    display_output = result.output
                    if len(display_output) > 200:
                        display_output = display_output[:200] + "... (已截断)"
                    reporter.on_tool_result(
                        call.name, display_output, result.is_error)

                # 写入自己专属的格子
                observation_msgs[idx] = Message(
                    role=ROLE_USER,
                    content=result.output,
                    tool_call_id=call.id,
                )
                return result.blocked

            # ③ 只读批次 -> Fork-Join 并发；涉写批次 -> 按顺序串行
            if can_parallel:
                log.info("[Engine] ⚡ 本批次全部为只读工具，"
                         "启动并发执行 (Fork)...")
                with ThreadPoolExecutor(
                        max_workers=len(tool_calls)) as executor:
                    # Fork：把每个工具调用分派给一个线程
                    futures = [
                        executor.submit(run_tool, i, call)
                        for i, call in enumerate(tool_calls)
                    ]
                    # Join：逐个等待，并让线程内的异常向上传播
                    for f in futures:
                        if f.result():
                            blocked = True
                log.info("[Engine] 所有并发工具执行完毕 (Join)，"
                         "开始聚合观察结果...")
            else:
                log.info("[Engine] 🔒 本批次包含写操作或只有 1 个"
                         "工具，按顺序串行执行...")
                for i, call in enumerate(tool_calls):
                    if blocked:
                        observation_msgs[i] = Message(role=ROLE_USER, tool_call_id=call.id,
                                                      content="未执行：本批次此前的操作被安全策略拦截。")
                    else:
                        blocked = run_tool(i, call)

            # ④ 按模型给出的原始顺序，把结果追加回上下文
            session.append(action_resp, *observation_msgs)

        log.info("[Engine] 本次任务结束，共 %d 轮。", turn_count)
