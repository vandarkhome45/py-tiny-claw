# internal/schema/message.py
# 对应 Go 版: internal/schema/message.go
# 定义引擎内部流转的统一消息格式（与具体模型厂商解耦）。
from dataclasses import dataclass, field

# Go 版中的 type Role string + 常量定义。
# Python 里直接用字符串常量表达角色。
ROLE_SYSTEM = "system"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"


@dataclass
class ToolCall:
    """模型发起的一次工具调用请求。arguments 保持为原始 JSON 字符串（对应 Go 的 json.RawMessage），由各工具自行解析。"""
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int


@dataclass
class Message:
    """一条上下文消息。tool_calls 仅在 assistant 消息中出现；tool_call_id 仅在承载工具执行结果的 user 消息中出现。"""
    role: str = ""
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""
    # 思考型模型（DeepSeek V4）会在 assistant 消息上额外返回 reasoning_content，
    # 下一轮请求必须把它原样带回去，否则接口会报 400。
    reasoning_content: str = ""
    usage: Usage | None = None


@dataclass
class ToolResult:
    """一次工具执行的结果。"""
    tool_call_id: str = ""
    output: str = ""
    is_error: bool = False
    blocked: bool = False


@dataclass
class ToolDefinition:
    """暴露给模型的工具定义（名称 + 描述 + JSON Schema 入参约束）。"""
    name: str = ""
    description: str = ""
    input_schema: dict | None = None
