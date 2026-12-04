"""按会话和请求编号等待审批；网络 I/O 和等待均不占用字典锁。"""
from collections.abc import Callable
from dataclasses import dataclass, field
import secrets
import threading
from time import monotonic

from internal.schema.message import ToolCall
from internal.tools.registry import Decision


@dataclass
class Pending:
    chat: str
    expires: float
    ready: threading.Event = field(default_factory=threading.Event)
    allowed: bool | None = None
    message_id: str | None = None


class ApprovalManager:
    def __init__(self, reviewers: set[str], timeout: float = 300):
        self.reviewers = frozenset(reviewers)
        self.timeout = timeout
        self.pending: dict[str, Pending] = {}
        self.lock = threading.Lock()

    def request(self, chat: str, call: ToolCall, reason: str,
                send: Callable[[str], str | None]) -> Decision:
        if not self.reviewers:
            return False, "未配置飞书审批人"
        token = secrets.token_hex(8)
        entry = Pending(chat, monotonic() + self.timeout)
        with self.lock:
            self.pending[token] = entry
        try:
            message_id = send(f"高危操作审批：{reason}\n工具：{call.name}\n完整参数：{call.arguments}"
                              f"\n请在 {self.timeout:g} 秒内发送：同意 {token} 或 拒绝 {token}。"
                              "也可引用本条审批消息回复“同意”或“拒绝”。")
            if not message_id:
                return False, "审批消息未送达，已拒绝"
            with self.lock:
                entry.message_id = message_id
            entry.ready.wait(max(0, entry.expires - monotonic()))
            with self.lock:
                if entry.allowed is None:
                    return False, "审批超时，已自动拒绝"
                return (True, "") if entry.allowed else (False, "飞书审批人拒绝了该操作")
        finally:
            with self.lock:
                self.pending.pop(token, None)

    def resolve(self, chat: str, user: str, token: str, parent: str, allow: bool) -> bool:
        with self.lock:
            if user not in self.reviewers:
                return False
            entry = self.pending.get(token) if token else next(
                (p for p in self.pending.values() if parent and p.message_id == parent), None)
            if not entry or entry.chat != chat or entry.allowed is not None or monotonic() >= entry.expires:
                return False
            entry.allowed = allow
            entry.ready.set()
            return True
