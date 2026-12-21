"""聊天回复的流式发送：站点生成任务（chat-bot.md §7.8）。

一个 ``ReplyStream`` 对应一条模型回复的发送生命周期：

1. 模型增量文本经 ``StreamingOutbound`` 得到稳定前缀，按约 200ms 合包提交分块；
2. 首个可发送片段出现时才预留配额并创建生成任务（每次最多一个活动任务）；
3. ``finish`` 用最终的 ``prepare_outbound`` 结果补齐剩余文本并 ``complete`` 发布；
4. 任何**发布前**的失败（创建/分块失败、容量满、限频等）都会取消任务、释放预留并
   回退一次性发送（返回 ``None`` 由调用方走既有路径）；
5. ``complete`` 结果不确定（网络错误、commit_unknown 等）只做只读核对，绝不自动重发。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from typing import Any

from ..logging_setup import get_logger, log_event
from ..outbound import OutboundReport, prepare_outbound
from ..stream_outbound import (
    GENERATION_MAX_CHUNK_UNITS,
    GENERATION_MAX_TOTAL_UNITS,
    StreamingOutbound,
    split_for_stream,
    split_utf16_units,
    utf16_units,
)
from ..site.client import SiteError
from .sender import SendResult, _forbidden_reason

_LOGGER = get_logger("sender")

_MAX_CHUNKS = 512
_POLL_FINALIZING_ATTEMPTS = 3


class ReplyStream:
    """一条流式回复的发送会话；由 ``MessageSender.stream_reply`` 构造。"""

    def __init__(
        self,
        *,
        sender: Any,
        channel_id: str,
        reply_to: int | None,
        kind: str,
        actor_id: str | None,
        thread_root_id: int | None,
        expires_at: float | None,
        generation_is_current: Callable[[], bool] | None,
        emit_limit: int,
    ) -> None:
        self._sender = sender
        self._channel_id = channel_id
        self._reply_to = reply_to
        self._kind = kind
        self._actor_id = actor_id
        self._thread_root_id = thread_root_id
        self._expires_at = expires_at
        self._generation_is_current = generation_is_current
        self._interval = sender._stream_chunk_interval
        self._outbound = StreamingOutbound(
            redactor=sender._redactor,
            table=sender._table,
            emit_limit=emit_limit,
        )
        self._pending_text = ""
        self._generation_id: str | None = None
        self._next_seq = 1
        self._last_seq = 0
        self._chunk_count = 0
        self._last_chunk_at: float | None = None
        self._reserved = False
        self._denied_reason: str | None = None
        self._fallback_reason: str | None = None
        self._aborted = False
        self._settled = False
        self._abort_reason: str | None = None

    @property
    def settled(self) -> bool:
        return self._settled

    # --- 模型增量入口 -------------------------------------------------------

    async def feed(self, delta: str) -> None:
        """接收模型增量文本；凑够稳定前缀且到提交时机时推送分块。"""
        if (
            not delta
            or self._settled
            or self._aborted
            or self._fallback_reason is not None
            or self._denied_reason is not None
        ):
            return
        new_text = self._outbound.feed(delta)
        if not new_text:
            return
        self._pending_text += new_text
        if self._chunk_due():
            try:
                await self._flush_pending()
            except asyncio.CancelledError:
                raise
            except Exception:
                # 流式通道的任何意外都不能拖垮本轮：发布前失败一律回退一次性发送。
                await self._fallback("internal")

    async def reset(self) -> None:
        """模型改用工具调用或重试时丢弃当前预览，回到未创建任务的初始状态。"""
        if self._settled or self._aborted:
            return
        if self._fallback_reason is not None or self._denied_reason is not None:
            return
        await self._cancel_generation_best_effort()
        await self._release_reserved()
        self._generation_id = None
        self._next_seq = 1
        self._last_seq = 0
        self._chunk_count = 0
        self._last_chunk_at = None
        self._pending_text = ""
        self._outbound.reset()

    async def abort(self) -> None:
        """放弃本轮流式发送：取消任务并释放预留；可重复调用。"""
        if self._settled:
            return
        self._aborted = True
        await self._cancel_generation_best_effort()
        await self._release_reserved()
        self._settled = True

    # --- 最终发布 -----------------------------------------------------------

    async def finish(self, send_text: str) -> SendResult | None:
        """用最终文本补齐剩余分块并发布。

        返回 ``SendResult`` 表示已有结论（送达或确定失败）；返回 ``None`` 表示在发布前
        失败、已清理现场，调用方应回退到一次性发送路径。
        """
        if self._settled:
            return None
        try:
            if self._aborted:
                self._settled = True
                return SendResult(False, None, self._abort_reason or "failed")
            if self._fallback_reason is not None:
                await self._cancel_generation_best_effort()
                await self._release_reserved()
                self._settled = True
                return None

            content, report = prepare_outbound(
                send_text,
                redactor=self._sender._redactor,
                table=self._sender._table,
                max_chars=self._sender._cfg.max_output_chars,
            )
            self._log_sticker(report)
            if not content.strip():
                await self._cancel_generation_best_effort()
                await self._release_reserved()
                self._settled = True
                return SendResult(False, None, "failed")
            if self._denied_reason is not None:
                result = SendResult(False, None, self._denied_reason)
                self._settled = True
                self._sender._log(result, self._channel_id, self._kind)
                return result
            if not content.startswith(self._outbound.emitted):
                # 稳定前缀与最终结果不一致（理论上不可达）：预览作废，回退一次性发送。
                await self._fallback("prefix_mismatch")
                self._settled = True
                return None
            if utf16_units(content) > GENERATION_MAX_TOTAL_UNITS:
                await self._fallback("too_large")
                self._settled = True
                return None

            remaining = content[len(self._outbound.emitted) :]
            if self._generation_id is None:
                if not await self._ensure_generation():
                    return self._finish_without_generation()
                pieces = split_for_stream(remaining)
            else:
                combined = self._pending_text + remaining
                pieces = split_utf16_units(combined, GENERATION_MAX_CHUNK_UNITS) if combined else []
            if self._chunk_count + len(pieces) > _MAX_CHUNKS:
                await self._fallback("too_large")
                self._settled = True
                return None

            for piece in pieces:
                if not await self._send_piece(piece):
                    return self._finish_without_generation()

            self._pending_text = ""
            outcome = await self._complete(content)
            self._settled = True
            return outcome
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self._settled:
                await self.abort()
            raise

    def _finish_without_generation(self) -> SendResult | None:
        """创建/分块阶段终止后的统一出口：回退、配额拒绝或中断。"""
        self._settled = True
        if self._fallback_reason is not None:
            return None
        if self._denied_reason is not None:
            result = SendResult(False, None, self._denied_reason)
            self._sender._log(result, self._channel_id, self._kind)
            return result
        return SendResult(False, None, self._abort_reason or "failed")

    # --- 分块 ---------------------------------------------------------------

    def _chunk_due(self) -> bool:
        if self._last_chunk_at is None:
            return True
        return self._sender._mono() - self._last_chunk_at >= self._interval

    async def _pace(self) -> None:
        if self._last_chunk_at is None:
            return
        elapsed = self._sender._mono() - self._last_chunk_at
        remaining = self._interval - elapsed
        if remaining > 0:
            await self._sender._sleep(remaining)

    async def _flush_pending(self) -> None:
        if not self._pending_text or self._settled or self._aborted:
            return
        if self._fallback_reason is not None or self._denied_reason is not None:
            self._pending_text = ""
            return
        abort_reason = self._sender._abort_reason(
            self._expires_at, self._generation_is_current
        )
        if abort_reason is not None:
            self._abort_reason = abort_reason
            await self.abort()
            return
        if not await self._ensure_generation():
            return
        pieces = split_utf16_units(self._pending_text, GENERATION_MAX_CHUNK_UNITS)
        for piece in pieces:
            if self._chunk_count >= _MAX_CHUNKS:
                await self._fallback("too_large")
                return
            if not await self._send_piece(piece):
                return
            self._pending_text = self._pending_text[len(piece) :]

    async def _send_piece(self, piece: str) -> bool:
        await self._pace()
        return await self._post_chunk(piece)

    async def _post_chunk(self, piece: str) -> bool:
        assert self._generation_id is not None
        if not piece or utf16_units(piece) > GENERATION_MAX_CHUNK_UNITS:
            await self._fallback("chunk_invalid")
            return False
        seq = self._next_seq
        ack = None
        last_error: SiteError | None = None
        for attempt in range(2):
            try:
                ack = await self._sender._client.append_generation_chunk(
                    self._generation_id, seq=seq, delta=piece
                )
                last_error = None
                break
            except SiteError as exc:
                last_error = exc
                # 网络/超时/响应形状不确定：同 seq 同内容重放是幂等的，可再试一次。
                if exc.status == 0 and attempt == 0:
                    continue
                break
        if ack is None:
            await self._fallback(self._failure_token(last_error), error=last_error)
            return False
        if ack.accepted_seq != seq or ack.next_seq != seq + 1:
            await self._fallback("chunk_conflict")
            return False
        self._next_seq = ack.next_seq
        self._last_seq = ack.accepted_seq
        self._chunk_count += 1
        self._last_chunk_at = self._sender._mono()
        return True

    # --- 创建任务与配额 -----------------------------------------------------

    async def _ensure_generation(self) -> bool:
        if self._generation_id is not None:
            return True
        if (
            self._fallback_reason is not None
            or self._denied_reason is not None
            or self._aborted
        ):
            return False
        abort_reason = self._sender._abort_reason(
            self._expires_at, self._generation_is_current
        )
        if abort_reason is not None:
            self._abort_reason = abort_reason
            await self.abort()
            return False
        reservation = await self._sender._quota.reserve(
            self._channel_id, self._kind, actor_id=self._actor_id
        )
        if not reservation.allowed:
            self._denied_reason = self._sender._deny_reason(reservation.decision)
            return False
        self._reserved = True
        request_id = str(uuid.uuid4())
        created = None
        last_error: SiteError | None = None
        for attempt in range(2):
            try:
                created = await self._sender._client.create_generation(
                    self._channel_id,
                    client_request_id=request_id,
                    reply_to=self._reply_to,
                )
                last_error = None
                break
            except SiteError as exc:
                last_error = exc
                # 同一 client_request_id 重试创建是幂等的（含终态回执重放）。
                if exc.status == 0 and attempt == 0:
                    continue
                break
        if created is None:
            await self._fallback(self._failure_token(last_error), error=last_error)
            return False
        self._generation_id = created.generation_id
        self._next_seq = created.next_seq
        return True

    # --- 完成与结算 ---------------------------------------------------------

    async def _complete(self, content: str) -> SendResult:
        assert self._generation_id is not None
        last_seq = self._last_seq
        result = None
        error: SiteError | None = None
        for attempt in range(2):
            try:
                result = await self._sender._client.complete_generation(
                    self._generation_id, last_seq=last_seq
                )
                error = None
                break
            except SiteError as exc:
                error = exc
                # complete 幂等（同 last_seq 重放原结果）；网络/形状不确定才重试一次。
                if exc.status == 0 and attempt == 0:
                    continue
                break

        if result is not None and result.message_id is not None:
            await self._settle_success(result.message_id)
            outcome = SendResult(True, result.message_id, "delivered")
            self._sender._log(outcome, self._channel_id, self._kind)
            return outcome

        if error is not None and self._proven_not_published(error):
            return await self._settle_failure(error)

        # 结果不确定（commit_unknown、404/410、409、网络错误等）：只读核对，不重发。
        return await self._reconcile_unknown(content, error)

    @staticmethod
    def _proven_not_published(error: SiteError) -> bool:
        """complete 的响应当中哪些能证明没有发布正式消息。

        只有服务端给出明确失败终态或确定性拒绝时才能证明未写入；网络层错误、
        无法解析的成功形状、commit_unknown 与没有稳定错误码的 5xx 都按不确定处理。
        """
        if error.generation_status == "failed":
            return True
        if error.status in {401, 403}:
            return True
        return error.error_code in {
            "empty",
            "too_long",
            "reply_invalid",
            "send_forbidden",
            "send_rate_limited",
            "invalid_request",
            "forbidden",
            "unauthorized",
        }

    async def _settle_failure(self, error: SiteError) -> SendResult:
        reason = self._failure_reason(error)
        if error.status == 429:
            self._sender._note_site_error(error)
        await self._cancel_generation_best_effort()
        await self._release_reserved()
        outcome = SendResult(False, None, reason)
        self._sender._log(outcome, self._channel_id, self._kind)
        return outcome

    def _failure_reason(self, error: SiteError) -> str:
        code = error.error_code
        if code == "send_rate_limited":
            return "quota"
        if code == "reply_invalid":
            return "reply_target_gone"
        if code == "send_forbidden" or code == "forbidden" or error.status == 403:
            return _forbidden_reason(error.message)
        if code == "unauthorized" or error.status == 401:
            return "failed"
        return "failed"

    async def _reconcile_unknown(
        self, content: str, error: SiteError | None
    ) -> SendResult:
        """complete 结果不确定：查任务状态与频道消息，绝不重新发布。"""
        generation_id = self._generation_id
        status = None
        if generation_id is not None:
            for attempt in range(_POLL_FINALIZING_ATTEMPTS):
                try:
                    status = await self._sender._client.get_generation(generation_id)
                except SiteError:
                    status = None
                    break
                if status.status != "finalizing":
                    break
                if attempt + 1 < _POLL_FINALIZING_ATTEMPTS:
                    await self._sender._sleep(self._interval)

        if status is not None and status.status == "completed" and status.message_id is not None:
            await self._settle_success(status.message_id)
            outcome = SendResult(True, status.message_id, "delivered")
            self._sender._log(outcome, self._channel_id, self._kind)
            return outcome

        if status is not None and status.status in {"failed", "cancelled", "expired"}:
            return await self._settle_failure(error or SiteError(0, status.status))

        if status is not None and status.status == "active":
            try:
                cancelled = await self._sender._client.cancel_generation(generation_id)
            except SiteError:
                cancelled = None
            if cancelled is not None and cancelled.status == "cancelled":
                # 取消已确认终态：任务不可能再发布，安全回退一次性发送。
                await self._release_reserved()
                return None

        # 只读核对频道消息（不重发）：先看本地发送记录，再按 reply_to 拉一页。
        if self._reply_to is not None:
            existing = await self._sender._store.find_sent_for_reply(
                self._channel_id, self._reply_to
            )
            if existing is not None:
                await self._release_reserved()
                outcome = SendResult(True, existing, "deduped")
                self._sender._log(outcome, self._channel_id, self._kind)
                return outcome
            try:
                messages = await self._sender._client.fetch_messages(
                    self._channel_id, limit=100, after=self._reply_to
                )
            except SiteError:
                messages = []
            self_user = self._sender._client.self_user
            self_id = self_user.id if self_user is not None else None
            for message in messages:
                if not self_id or message.author.id != self_id:
                    continue
                if message.reply is None or message.reply.id != self._reply_to:
                    continue
                if message.content != content:
                    continue
                await self._settle_success(message.id)
                outcome = SendResult(True, message.id, "deduped")
                self._sender._log(outcome, self._channel_id, self._kind)
                return outcome

        await self._cancel_generation_best_effort()
        await self._release_reserved()
        outcome = SendResult(False, None, "failed")
        self._sender._log(outcome, self._channel_id, self._kind)
        return outcome

    async def _settle_success(self, message_id: int) -> None:
        self._reserved = False
        await self._sender._run_settlement(
            self._sender._commit_delivery_id(
                message_id,
                self._channel_id,
                self._reply_to,
                self._kind,
                self._actor_id,
                self._thread_root_id,
            )
        )

    async def _release_reserved(self) -> None:
        if not self._reserved:
            return
        self._reserved = False
        await self._sender._run_settlement(
            self._sender._release_reservation(
                self._channel_id, self._kind, self._actor_id
            )
        )

    async def _cancel_generation_best_effort(self) -> None:
        generation_id, self._generation_id = self._generation_id, None
        if generation_id is None:
            return
        try:
            await self._sender._client.cancel_generation(generation_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _fallback(self, reason: str, *, error: SiteError | None = None) -> None:
        """发布前失败：清理并标记回退一次性发送；重复调用保持首个原因。"""
        if self._fallback_reason is None:
            self._fallback_reason = reason
            fields: dict[str, Any] = {
                "channel_id": self._channel_id,
                "kind": self._kind,
                "reason": reason,
            }
            if error is not None:
                fields["status"] = error.status
            log_event(
                _LOGGER,
                logging.WARNING,
                "sender.stream_fallback",
                **fields,
            )
        await self._cancel_generation_best_effort()
        await self._release_reserved()

    @staticmethod
    def _failure_token(error: SiteError | None) -> str:
        if error is None:
            return "unknown"
        if error.status == 0:
            return "network"
        if error.error_code:
            return error.error_code
        return f"http_{error.status}"

    def _log_sticker(self, report: OutboundReport) -> None:
        if report.sticker is None:
            return
        log_event(
            self._sender._logger,
            logging.INFO,
            "sticker.render",
            channel_id=self._channel_id,
            kind=self._kind,
            candidates=report.sticker.candidates,
            kept=report.sticker.kept,
            fixed=report.sticker.fixed,
            dropped=report.sticker.dropped,
            dropped_for_secret=report.dropped_for_secret,
        )
