"""投稿队列与定时发文的桥接（INTERFACES §64、D-173）。

只负责从候选池按权重抽稿、读取已落盘的 `.md` 并预校验、按投递结果回写投稿状态；
真正的占额预留、单次 POST、只读对账与 `blog_posts` 状态迁移仍由 `BlogPublisher` 与
`Store` 的既有状态机承担（D-107、D-108、D-109 不放宽）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Callable
from typing import Any

from ..blog_records import (
    REASON_FILE_INVALID,
    BlogRun,
    BlogScope,
    PreparedDraft,
    utc8_day,
)
from ..logging_setup import get_logger, log_event
from ..submission_records import (
    SUBMISSION_CONTENT_MAX_UNITS,
    SUB_REASON_DAILY_LIMIT,
    TITLE_MAX_UNITS,
    SubmissionRow,
    weighted_pick,
)
from ..blog.codec import DraftError, parse_draft, prepare_draft, utf16_length
from ..blog.drafts import MAX_DRAFT_FILE_BYTES

_logger = get_logger("submissions.queue")

_SAFE_ROW_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# 单次调度最多尝试抽取的坏稿上限（每次抽取都会把对应行移出候选池，循环本身严格收敛）。
MAX_DRAW_TRIES: int = 50

__all__ = ["SubmissionQueue", "weighted_pick"]


class SubmissionQueue:
    """供 `BlogService` 在 `prefer_submissions` 任务上调用；不持有任何外部资源。"""

    def __init__(
        self,
        *,
        files_dir: str,
        store: Any,
        scope: BlogScope,
        clock: Callable[[], float],
        random: Callable[[], float],
    ) -> None:
        self._files_dir = files_dir
        self._store = store
        self._scope = scope
        self._clock = clock
        self._random = random

    async def recover(self, now: float) -> None:
        """启动恢复遗留 `selected` 行（在 `recover_blog_state` 前后均可，映射幂等）。"""
        count = await self._store.recover_submission_state(
            self_user_id=self._scope.self_user_id, now=now
        )
        if count:
            log_event(
                _logger,
                logging.INFO,
                "submission.recovered",
                count=count,
            )

    async def prepare_submission(
        self, run: BlogRun, task: Any, day: str, redactor: Any
    ) -> tuple[PreparedDraft, SubmissionRow] | None:
        """先重试到期的 `retry_wait` 投稿，再从 `queued` 候选池按权重抽稿；无稿返回 None。"""
        retry_row = await self._store.get_due_retry_submission(
            self_user_id=self._scope.self_user_id,
            task_name=task.name,
            day=day,
        )
        if retry_row is not None:
            prepared, _reason = self._load_prepared(retry_row, redactor)
            if prepared is not None:
                return prepared, retry_row
            await self._store.mark_submission_failed(
                retry_row.id, REASON_FILE_INVALID, self._clock()
            )
            log_event(
                _logger,
                logging.WARNING,
                "submission.retry_file_invalid",
                task_name=task.name,
                reason=REASON_FILE_INVALID,
            )

        for _ in range(MAX_DRAW_TRIES):
            row = await self._store.draw_submission(
                now=self._clock(), uniform=self._random
            )
            if row is None:
                return None
            prepared, reason = self._load_prepared(row, redactor)
            if prepared is not None:
                log_event(
                    _logger,
                    logging.INFO,
                    "submission.drawn",
                    task_name=task.name,
                    status=row.status,
                    run_id=run.id,
                    day=utc8_day(self._clock()),
                )
                return prepared, row
            await self._store.mark_submission_failed(
                row.id, reason or REASON_FILE_INVALID, self._clock()
            )
            log_event(
                _logger,
                logging.WARNING,
                "submission.file_invalid",
                task_name=task.name,
                reason=REASON_FILE_INVALID,
            )
        return None

    async def record_outcome(
        self, submission_id: str, outcome: Any, now: float
    ) -> None:
        """按 `PublishOutcome` 回写投稿状态（`blog_posts` 为准；POST 前失败安全回池）。

        写库异常直接向上抛：POST 前失败的安全回池无法靠对账自愈，必须遵循「写库失败停发」。
        """
        await self._store.record_submission_outcome(
            submission_id,
            self_user_id=self._scope.self_user_id,
            post_id=outcome.post_id,
            run_status=outcome.status,
            reason=outcome.reason or "",
            now=now,
        )

    async def record_skip_failure(self, submission_id: str, reason: str, now: float) -> None:
        """预校验通过但后续未能进入投递时的兜底标记。"""
        await self._store.mark_submission_failed(submission_id, reason, now)

    def _load_prepared(
        self, row: SubmissionRow, redactor: Any
    ) -> tuple[PreparedDraft | None, str | None]:
        if not _SAFE_ROW_ID_RE.match(row.id):
            return None, REASON_FILE_INVALID
        path = os.path.join(self._files_dir, f"{row.id}.md")
        try:
            with open(path, "rb") as handle:
                raw = handle.read(MAX_DRAFT_FILE_BYTES + 1)
        except OSError:
            return None, REASON_FILE_INVALID
        if len(raw) > MAX_DRAFT_FILE_BYTES:
            return None, REASON_FILE_INVALID
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, REASON_FILE_INVALID
        try:
            draft = parse_draft(text)
            prepared = prepare_draft(draft, redactor=redactor)
        except DraftError as exc:
            return None, exc.reason
        if (
            utf16_length(prepared.title) > TITLE_MAX_UNITS
            or utf16_length(prepared.content) > SUBMISSION_CONTENT_MAX_UNITS
        ):
            return None, REASON_FILE_INVALID
        return prepared, None
