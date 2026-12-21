"""站点生成任务（chat-bot.md §7.8）的响应模型。

只描述已确认的成功响应形状；状态与错误标识是站方对外契约里的稳定字符串，
解析时保持原样，不把未知取值猜成某个已知状态。
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import ChatMessage


@dataclass(frozen=True)
class GenerationCreateResult:
    """创建生成任务的结果；`next_seq` 是新任务的下一个待提交序号。"""

    generation_id: str
    next_seq: int
    idle_timeout_ms: int
    max_duration_ms: int


@dataclass(frozen=True)
class GenerationChunkAck:
    """一次分块被接受（或同内容重放）后的确认。"""

    accepted_seq: int
    next_seq: int
    revision: int


@dataclass(frozen=True)
class GenerationCompleteResult:
    """完成接口的成功响应；`chat_message` 只在本次真正发布时出现。"""

    status: str
    message_id: int | None
    error: str | None = None
    retryable: bool | None = None
    chat_message: ChatMessage | None = None


@dataclass(frozen=True)
class GenerationCancelResult:
    """取消接口的终态结果。"""

    status: str
    error: str | None = None


@dataclass(frozen=True)
class GenerationStatusResult:
    """查询接口返回的任务状态快照。"""

    status: str
    next_seq: int
    revision: int
    message_id: int | None = None
    error: str | None = None
