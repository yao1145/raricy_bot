"""聊天流式出站：稳定前缀计算与生成任务分块工具（chat-bot.md §7.8）。

最终发出的字节仍只由 ``prepare_outbound`` 决定。这里只负责把模型增量文本中
**已经不会再被后续输入改写**的前缀提前算出来，保证流式预览与最终消息同源。
"""

from __future__ import annotations

import math

from .outbound import prepare_outbound
from .redact import Redactor
from .stickers import StickerTable

GENERATION_MAX_CHUNK_UNITS: int = 1024
GENERATION_MAX_TOTAL_UNITS: int = 5000

_FENCE_CHARS: str = "`~"
_LINE_ENDS: tuple[str, ...] = (
    "\n",
    "\r",
    "\v",
    "\f",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    "\u2028",
    "\u2029",
)


def utf16_units(text: str) -> int:
    """按站点（JavaScript）口径统计 UTF-16 代码单元数。"""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def split_utf16_units(text: str, max_units: int) -> list[str]:
    """按 UTF-16 单元预算切分文本，不拆代理对（Python 码点在切分处保持完整）。"""
    if max_units < 2:
        raise ValueError("max_units 必须至少为 2，才能容纳任何码点")
    chunks: list[str] = []
    current: list[str] = []
    units = 0
    for char in text:
        width = 2 if ord(char) > 0xFFFF else 1
        if units + width > max_units and current:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(char)
        units += width
    if current:
        chunks.append("".join(current))
    return chunks


def split_for_stream(
    text: str,
    *,
    max_units: int = GENERATION_MAX_CHUNK_UNITS,
    target_chunks: int = 10,
) -> list[str]:
    """为“生成完成后分块展示”切分文本：块数不超过目标，单块不超站方上限。

    短回复按约 20 单元一块切，让前端分步显示仍可见；长回复最多约 `target_chunks`
    块，避免把总耗时拉长到与回复长度成正比。
    """
    units = utf16_units(text)
    if units == 0:
        return []
    target_units = max(20, math.ceil(units / max(1, target_chunks)))
    target_units = min(max_units, target_units)
    return split_utf16_units(text, target_units)


def _fence_run(stripped: str) -> tuple[str, int] | None:
    if not stripped or stripped[0] not in _FENCE_CHARS:
        return None
    char = stripped[0]
    length = 0
    while length < len(stripped) and stripped[length] == char:
        length += 1
    if length < 3:
        return None
    return char, length


def _backtick_run(line: str, index: int) -> int:
    end = index
    while end < len(line) and line[end] == "`":
        end += 1
    return end - index


def _inline_code_spans(line: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    index = 0
    length = len(line)
    while index < length:
        if line[index] != "`":
            index += 1
            continue
        run = _backtick_run(line, index)
        cursor = index + run
        closing = -1
        while cursor < length:
            if line[cursor] != "`":
                cursor += 1
                continue
            other = _backtick_run(line, cursor)
            if other == run:
                closing = cursor + other
                break
            cursor += other
        if closing == -1:
            index += run
            continue
        spans.append((index, closing))
        index = closing
    return spans


def _first_unpaired_backtick(line: str) -> int | None:
    index = 0
    length = len(line)
    while index < length:
        if line[index] != "`":
            index += 1
            continue
        run = _backtick_run(line, index)
        cursor = index + run
        closing = -1
        while cursor < length:
            if line[cursor] != "`":
                cursor += 1
                continue
            other = _backtick_run(line, cursor)
            if other == run:
                closing = cursor + other
                break
            cursor += other
        if closing == -1:
            return index
        index = closing
    return None


def _unmatched_bracket(line: str, code_spans: list[tuple[int, int]]) -> int | None:
    def in_code(position: int) -> bool:
        return any(start <= position < end for start, end in code_spans)

    last_open: int | None = None
    for position, char in enumerate(line):
        if in_code(position):
            continue
        if char in "[［":
            last_open = position
        elif char in "]］":
            last_open = None
    return last_open


def _partial_secret_suffix_length(text: str, secrets: tuple[str, ...]) -> int:
    """最长后缀长度：它是某个密钥的真前缀；后面补字符可能改写这段为 [redacted]。"""
    longest = 0
    for secret in secrets:
        limit = min(len(text), len(secret) - 1)
        for length in range(limit, longest, -1):
            if text.endswith(secret[:length]):
                longest = length
                break
    return longest


def _fence_state_at_partial(lines: list[str]) -> tuple[str | None, int, str]:
    """返回 (开放围栏字符, 长度, 不完整的末行)；按 stickers._code_spans 的规则。"""
    fence_char: str | None = None
    fence_len = 0
    for line in lines:
        if not line.endswith(_LINE_ENDS):
            return fence_char, fence_len, line
        indent = len(line) - len(line.lstrip(" \t"))
        stripped = line[indent:]
        opener = _fence_run(stripped)
        if fence_char is not None:
            if (
                opener is not None
                and opener[0] == fence_char
                and opener[1] >= fence_len
                and not stripped[opener[1] :].strip()
            ):
                fence_char = None
        elif opener is not None:
            fence_char, fence_len = opener
    return fence_char, fence_len, ""


def _unstable_partial_offset(partial_line: str, fence_open: bool) -> int:
    """不完整末行里最早可能被后续输入改写的偏移；没有则返回 len(partial_line)。"""
    if not partial_line:
        return 0
    if fence_open:
        return len(partial_line)
    indent = len(partial_line) - len(partial_line.lstrip(" \t"))
    stripped = partial_line[indent:]
    opener = _fence_run(stripped)
    if opener is not None:
        # 已经确定是围栏开启行，行内其余字节都是代码原文，不再被归一。
        return len(partial_line)
    candidates = [len(partial_line)]
    if stripped and all(char in _FENCE_CHARS for char in stripped.strip()):
        # 还只有 1-2 个围栏字符：后续字符可能把它变成新的围栏开启行。
        if len(stripped.strip()) < 3:
            candidates.append(indent)
    unpaired = _first_unpaired_backtick(partial_line)
    if unpaired is not None:
        candidates.append(unpaired)
    spans = _inline_code_spans(partial_line)
    bracket = _unmatched_bracket(partial_line, spans)
    if bracket is not None:
        candidates.append(bracket)
    return min(candidates)


def _stable_cut(text: str, secrets: tuple[str, ...]) -> int:
    """返回 text 的最长稳定前缀长度：前缀经出站收口后一定是最终结果的前缀。"""
    cut = len(text)
    hold = _partial_secret_suffix_length(text, secrets)
    if hold:
        cut = min(cut, len(text) - hold)
    prefix = text[:cut]
    fence_char, fence_len, partial = _fence_state_at_partial(prefix.splitlines(keepends=True))
    if not partial:
        return cut
    unstable = _unstable_partial_offset(partial, fence_char is not None)
    return cut - (len(partial) - unstable)


class StreamingOutbound:
    """把模型增量文本转换为可安全提前发送的稳定前缀。

    ``emit_limit`` 是提前发送的字符上限：它必须不大于最终截断时最小可能切点，
    这样即使最终消息被截断，已发送的前缀也不会需要回退。
    """

    def __init__(
        self,
        *,
        redactor: Redactor,
        table: StickerTable | None,
        emit_limit: int,
    ) -> None:
        self._redactor = redactor
        self._table = table
        self._emit_limit = max(0, emit_limit)
        self._accumulated = ""
        self._emitted = ""

    @property
    def emitted(self) -> str:
        return self._emitted

    def reset(self) -> None:
        self._accumulated = ""
        self._emitted = ""

    def feed(self, delta: str) -> str:
        """追加一段模型增量，返回本次新确定、可立即外发的文本。"""
        if not delta:
            return ""
        self._accumulated += delta
        if len(self._emitted) >= self._emit_limit:
            return ""
        processed = self._accumulated.lstrip().rstrip()
        if not processed:
            return ""
        cut = _stable_cut(processed, self._redactor.secrets)
        if cut <= 0:
            return ""
        candidate, _report = prepare_outbound(
            processed[:cut],
            redactor=self._redactor,
            table=self._table,
            max_chars=None,
        )
        if not candidate.startswith(self._emitted):
            return ""
        # 不在提前发送的末尾留下空白：最终文本的 rstrip/截断可能去掉它，
        # 等后续非空白字符到达后它作为内部空白再一起送出。
        available = candidate[: self._emit_limit].rstrip()
        if not available.startswith(self._emitted):
            return ""
        new_text = available[len(self._emitted) :]
        if new_text:
            self._emitted += new_text
        return new_text
