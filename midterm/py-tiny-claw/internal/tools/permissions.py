"""第 10 章：在工具执行前判定 allow / ask / deny，不依赖提示词。"""
import json
from pathlib import Path
import re
import shlex

from internal.schema.message import ToolCall
from internal.tools.registry import Approval, Decision, Middleware


# 只自动放行这几种无副作用的完整命令。不解析 shell；其余命令一律先审批。
SAFE_BASH = re.compile(r"(?:pwd|ls(?: -(?:a|l|al|la))?|echo [A-Za-z0-9_ -]+)")

BASH_RULES = (
    (re.compile(r"\brm\s+(?:-[\w-]+\s+)*(?:--recursive\b|-[a-zA-Z]*[rR][a-zA-Z]*\b)"), "递归删除"),
    (re.compile(r"\bsudo\b"), "提升权限"),
    (re.compile(r"\bdrop\s+", re.I), "SQL DROP"),
    (re.compile(r">[^\n;&|]*\.py\b", re.I), "重定向写入 Python 文件"),
)


def bash_reason(command: str) -> str:
    for pattern, reason in BASH_RULES:
        if pattern.search(command):
            return reason
    if SAFE_BASH.fullmatch(command):
        return ""
    # 仅为常见的 rm 调用补充审批理由，不据此放行任何 shell 命令。
    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    if words and Path(words[0]).name == "rm" and any(w.lower().endswith(".csv") for w in words[1:]):
        return "删除 CSV 数据文件"
    return "不在免审批命令清单中"


def workspace_policy(work_dir: Path) -> Middleware:
    root = work_dir.resolve()

    def check(call: ToolCall, approve: Approval | None) -> Decision:
        if call.name not in {"bash", "read_file", "write_file", "edit_file"}:
            return False, "工具尚未配置权限策略"
        try:
            args = json.loads(call.arguments)
            field = "command" if call.name == "bash" else "path"
            value = args[field]
            if not isinstance(value, str) or not value.strip():
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return False, "工具参数无效"

        if call.name == "bash":
            reason = bash_reason(value)
        else:
            target = (root / value).resolve()
            if not target.is_relative_to(root):
                return False, "文件目标位于工作区之外"
            reason = "修改 Python 文件" if call.name != "read_file" and target.suffix.lower() == ".py" else ""
        if not reason:
            return True, ""
        if approve is None:
            return False, f"{reason}，没有可用的审批通道"
        return approve(call, reason)

    return check
