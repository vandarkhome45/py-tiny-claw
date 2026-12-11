"""进程内会话；入口负责串行运行同一会话的任务。"""
from internal.schema.message import Message

WORKING_MEMORY_LIMIT = 20


class Session:
    def __init__(self):
        self._history: list[Message] = []

    def append(self, *messages: Message) -> None:
        self._history.extend(messages)

    def get_working_memory(self, limit: int = WORKING_MEMORY_LIMIT) -> list[Message]:
        if limit < 1:
            raise ValueError('记忆窗口必须大于零')
        window = self._history[-limit:]
        # 并发批次可能留下不止一条没有对应调用的工具结果。
        start = next((i for i, msg in enumerate(window) if not msg.tool_call_id), len(window))
        return window[start:]


class SessionManager:
    def __init__(self):
        self._sessions: dict[str, Session] = {}

    def get_or_create(self, session_id: str) -> Session:
        if not session_id:
            raise ValueError('会话编号不能为空')
        if session_id not in self._sessions:
            self._sessions[session_id] = Session()
        return self._sessions[session_id]
