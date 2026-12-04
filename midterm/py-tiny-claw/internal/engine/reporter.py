# internal/engine/reporter.py
# 对应 Go 版: internal/engine/reporter.go
# 第 9 章：汇报员（Reporter）——“岗位说明书”。
# 引擎只管干活，在 4 个关键时刻调用这里的 4 个方法；
# 汇报内容发到哪里（终端 / 飞书 / 钉钉），由具体的实现类决定。
from abc import ABC, abstractmethod

from internal.schema.message import ToolCall


class Reporter(ABC):
    """引擎的汇报接口：只规定“什么时候汇报什么”，不规定“怎么汇报”。"""

    @abstractmethod
    def on_thinking(self):
        """引擎进入慢思考阶段时调用（只调用一次，无论思考几轮）。"""
        ...

    @abstractmethod
    def on_tool_call(self, tool_name: str, args: str):
        """工具即将执行时调用。
        tool_name: 工具名，如 "read_file"、"bash"
        args:      模型给出的参数，原始 JSON 字符串，如 '{"path": "a.txt"}'"""
        ...

    @abstractmethod
    def on_tool_result(self, tool_name: str, result: str, is_error: bool):
        """工具执行完毕后调用。
        result:   工具输出（引擎已截断到 200 字左右，避免刷屏）
        is_error: 工具是否执行失败（如文件不存在、命令报错）"""
        ...

    @abstractmethod
    def on_message(self, content: str):
        """模型输出了一段要给用户看的文字（中间说明或最终回答）时调用。"""
        ...

    def request_approval(self, call: ToolCall, reason: str) -> tuple[bool, str]:
        return False, "当前汇报通道不支持审批"

