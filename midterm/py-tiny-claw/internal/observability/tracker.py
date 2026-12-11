"""按实际返回的用量累计；不把未知单价或缺失数据当成免费。"""
import logging
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic

from internal.provider.interface import LLMProvider
from internal.schema.message import Message, ToolDefinition

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Pricing:
    input_cny: Decimal
    output_cny: Decimal

    def __post_init__(self):
        if any(not v.is_finite() or v < 0 for v in (self.input_cny, self.output_cny)):
            raise ValueError('Token 单价必须为有限的非负数')


class CostTracker(LLMProvider):
    def __init__(self, provider: LLMProvider, pricing: Pricing | None = None):
        self.provider = provider
        self.pricing = pricing
        self.input_tokens = self.output_tokens = self.missing_usage = 0
        self.cost_cny = Decimal(0) if pricing is not None else None

    def generate(self, messages: list[Message], available_tools: list[ToolDefinition] | None) -> Message:
        start = monotonic()
        try:
            reply = self.provider.generate(messages, available_tools)
        except Exception:
            log.warning('[Tracker] 调用失败，耗时 %.3fs；用量未知', monotonic() - start)
            raise
        elapsed = monotonic() - start
        usage = reply.usage
        if usage is None:
            self.missing_usage += 1
            log.info('[Tracker] %.3fs；未返回用量，未计入累计（缺失 %d 次）', elapsed, self.missing_usage)
            return reply
        self.input_tokens += usage.prompt_tokens
        self.output_tokens += usage.completion_tokens
        cost_text = '未配置单价'
        if self.pricing is not None:
            cost = (usage.prompt_tokens * self.pricing.input_cny +
                    usage.completion_tokens * self.pricing.output_cny) / 1_000_000
            self.cost_cny += cost
            cost_text = f'本次 ¥{cost:.6f}，已知用量累计 ¥{self.cost_cny:.6f}'
        log.info('[Tracker] %.3fs；本次输入/输出 %d/%d，已知累计 %d/%d Token；%s', elapsed,
                 usage.prompt_tokens, usage.completion_tokens, self.input_tokens, self.output_tokens, cost_text)
        return reply
