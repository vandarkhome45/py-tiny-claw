# internal/tools/registry.py
# 对应 Go 版: internal/tools/registry.go
# 第 5 章：Registry 从接口升级为真实实现，负责工具的注册、查找与统一执行。
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable

from internal.schema.message import ToolCall, ToolDefinition, ToolResult

log = logging.getLogger(__name__)

Decision = tuple[bool, str]
Approval = Callable[[ToolCall, str], Decision]
Middleware = Callable[[ToolCall, Approval | None], Decision]


class BaseTool(ABC):
    """所有工具必须实现的基础接口（对应 Go 的 BaseTool interface）"""

    @abstractmethod
    def name(self) -> str:
        ...

    @abstractmethod
    def definition(self) -> ToolDefinition:
        ...

    @abstractmethod
    def execute(self, args: str) -> str:
        """args 为原始 JSON 字符串，由工具自行解析；执行失败时抛出异常（对应 Go 的返回 error）"""
        ...


class Registry(ABC):
    """工具注册中心接口"""

    @abstractmethod
    def use(self, middleware: Middleware) -> None:
        """在启动时追加检查；每次执行按注册顺序逐项通过。"""
        ...

    @abstractmethod
    def register(self, tool: BaseTool):
        ...

    @abstractmethod
    def get_available_tools(self) -> list[ToolDefinition]:
        ...

    @abstractmethod
    def execute(self, call: ToolCall, approve: Approval | None = None) -> ToolResult:
        ...


class RegistryImpl(Registry):
    """Registry 的默认实现：内部用一个 dict 存储 名称 -> 工具实例 的映射"""

    def __init__(self, *middleware: Middleware):
        self.tools: dict[str, BaseTool] = {}
        self.middleware = middleware

    def use(self, middleware: Middleware) -> None:
        self.middleware += (middleware,)

    def register(self, tool: BaseTool):
        name = tool.name()
        if name in self.tools:
            log.info("[Warning] 工具 '%s' 已经被注册，将被覆盖。", name)
        self.tools[name] = tool
        log.info("[Registry] 成功挂载工具: %s", name)

    def get_available_tools(self) -> list[ToolDefinition]:
        return [tool.definition() for tool in self.tools.values()]

    def execute(self, call: ToolCall, approve: Approval | None = None) -> ToolResult:
        tool = self.tools.get(call.name)
        if tool is None:
            err_msg = f"Error: 系统中不存在名为 '{call.name}' 的工具。"
            return ToolResult(
                tool_call_id=call.id,
                output=err_msg,
                is_error=True,
            )

        for check in self.middleware:
            try:
                allowed, reason = check(call, approve)
            except Exception:
                log.exception("[Registry] 安全检查失败: %s", call.name)
                allowed, reason = False, "安全检查或审批通道异常"
            if allowed is not True:
                return ToolResult(call.id, f"执行被系统拦截：{reason}", is_error=True, blocked=True)

        # 统一的异常兜底：工具内部抛出的任何异常都转换为 is_error 的观察结果，
        # 反馈给模型让它自行纠错，而不是让整个引擎崩溃。
        try:
            output = tool.execute(call.arguments)
        except Exception as e:
            return ToolResult(
                tool_call_id=call.id,
                output=f"Error executing {call.name}: {e}",
                is_error=True,
            )

        return ToolResult(
            tool_call_id=call.id,
            output=output,
            is_error=False,
        )


def new_registry(*middleware: Middleware) -> Registry:
    """对应 Go 版的 NewRegistry 构造函数"""
    return RegistryImpl(*middleware)
