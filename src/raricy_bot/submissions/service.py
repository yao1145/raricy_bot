"""投稿编排：字段校验 -> 文档解析 -> 媒体转存改写 -> 预校验 -> 原子落盘与入池（§64）。"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass

import yaml

from .. import texts
from ..blog.codec import (
    DESCRIPTION_MAX_UNITS,
    DraftError,
    content_hash as draft_content_hash,
    has_lone_surrogate,
    parse_draft,
    prepare_draft,
    truncate_utf16,
    utf16_length,
)
from ..blog_records import BlogScope, Draft, PreparedDraft, utc8_day
from ..logging_setup import get_logger, log_event
from ..submission_records import (
    DAILY_SUBMISSION_LIMIT,
    ORIGIN_KINDS,
    ORIGIN_ORIGINAL,
    SUBMISSION_CATEGORIES,
    SUBMISSION_CONTENT_MAX_UNITS,
    SUBMISSION_VISIBILITIES,
    SUB_REASON_DAILY_LIMIT,
    TITLE_MAX_UNITS,
    SubmissionRow,
)
from .media import MediaReject, MediaUploader, rewrite_media
from .parse import DocRunner, ParseError, parse_pasted_text, parse_uploaded_file

_logger = get_logger("submissions.service")


class SubmissionReject(Exception):
    """对投稿用户可直接展示的拒绝；文案只来自 `texts.py`。"""

    def __init__(self, http_status: int, message: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.message = message


@dataclass(frozen=True)
class SessionIdentity:
    """已通过本站会话 Cookie 验证的用户身份（仅服务端内部使用）。"""

    user_sub: str
    username: str
    avatar_url: str | None = None


@dataclass(frozen=True)
class SubmissionFields:
    """表单输入；`input_mode` 为 `paste` 或 `file`，二者互斥。"""

    title: str
    input_mode: str
    anonymous: bool
    origin_kind: str
    category: str
    visibility: str
    content: str = ""
    filename: str | None = None
    file_bytes: bytes | None = None


def status_label(status: str) -> str:
    return texts.SUBMISSION_STATUS_LABELS.get(
        status, texts.SUBMISSION_STATUS_LABEL_DEFAULT
    )


def status_hint(status: str) -> str:
    return texts.SUBMISSION_STATUS_HINTS.get(status, "")


def _atomic_write_private(path: str, payload: bytes) -> None:
    """同目录临时文件写入后原子替换，文件权限 0600（不留下可读的半截文件）。"""
    directory = os.path.dirname(path)
    tmp_path = os.path.join(directory, f".tmp-{uuid.uuid4().hex}.md")
    fd: int | None = None
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(payload)
        os.replace(tmp_path, path)
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _remove_quietly(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def serialize_draft_file(prepared: PreparedDraft) -> bytes:
    """按 `codec._split_front_matter` 的切分口径序列化，保证读回正文逐字一致。"""
    front = yaml.safe_dump(
        {"title": prepared.title, "description": prepared.description},
        allow_unicode=True,
        sort_keys=False,
    )
    text = "---\n" + front + "---\n" + prepared.content
    return text.encode("utf-8")


class SubmissionService:
    """无后台循环；由 Web 请求调用，所有状态写库均经 Store 串行事务。"""

    def __init__(
        self,
        *,
        config: Any,
        store: Any,
        scope: BlogScope,
        client: Any,
        redactor: Any,
        clock: Callable[[], float],
        doc_runner: DocRunner | None = None,
        upload_lock: asyncio.Lock | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._scope = scope
        self._redactor = redactor
        self._clock = clock
        self._doc_runner = doc_runner
        self._uploader = MediaUploader(
            client=client, store=store, clock=clock, lock=upload_lock
        )

    async def submit(
        self, *, session: SessionIdentity, fields: SubmissionFields
    ) -> SubmissionRow:
        if fields.category not in SUBMISSION_CATEGORIES:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_BAD_CATEGORY)
        if fields.origin_kind not in ORIGIN_KINDS:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_BAD_ORIGIN)
        if fields.visibility not in SUBMISSION_VISIBILITIES:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_BAD_VISIBILITY)
        if not isinstance(fields.anonymous, bool):
            raise SubmissionReject(400, texts.SUBMISSION_ERR_INPUT_MODE)

        title = fields.title.strip() if isinstance(fields.title, str) else ""
        if not title:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_TITLE_EMPTY)
        if has_lone_surrogate(title) or utf16_length(title) > TITLE_MAX_UNITS:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_TITLE_LEN)

        now = float(self._clock())
        day = utc8_day(now)
        used_today = await self._store.count_submissions_for_day(session.user_sub, day)
        if used_today >= DAILY_SUBMISSION_LIMIT:
            raise SubmissionReject(429, texts.SUBMISSION_ERR_DAILY_LIMIT)

        parts = await self._parse_parts(fields)

        origin_label = "自创" if fields.origin_kind == ORIGIN_ORIGINAL else "转载"
        header = f"> 类别：{fields.category}\n> 类型：{origin_label}\n\n"
        max_body_units = SUBMISSION_CONTENT_MAX_UNITS - utf16_length(header)

        try:
            rewritten = await rewrite_media(
                parts, uploader=self._uploader, max_body_units=max_body_units
            )
        except MediaReject as exc:
            log_event(
                _logger,
                logging.INFO,
                "submission.rejected",
                status="media_rejected",
                http_status=exc.http_status,
            )
            raise SubmissionReject(exc.http_status, exc.message) from None

        full_content = header + rewritten
        if has_lone_surrogate(full_content):
            raise SubmissionReject(400, texts.SUBMISSION_ERR_DRAFT_INVALID)
        if utf16_length(full_content) > SUBMISSION_CONTENT_MAX_UNITS:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_CONTENT_LEN)

        description = "匿名" if fields.anonymous else session.username
        description = truncate_utf16(description, DESCRIPTION_MAX_UNITS)
        try:
            prepared = prepare_draft(
                Draft(title=title, description=description, content=full_content),
                redactor=self._redactor,
            )
        except DraftError:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_DRAFT_INVALID) from None
        if utf16_length(prepared.content) > SUBMISSION_CONTENT_MAX_UNITS:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_CONTENT_LEN)

        os.makedirs(self._config.files_dir, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(self._config.files_dir, 0o700)
            except OSError:
                pass

        row_id = uuid.uuid4().hex
        file_name = f"{row_id}.md"
        file_path = os.path.join(self._config.files_dir, file_name)
        payload = serialize_draft_file(prepared)
        # 入库指纹必须与发布时 `parse_draft` 读回再 `prepare_draft` 的结果逐字一致。
        parsed_back = parse_draft(payload.decode("utf-8"))
        content_hash = draft_content_hash(parsed_back.title, parsed_back.content)

        await asyncio.to_thread(_atomic_write_private, file_path, payload)
        try:
            result = await self._store.create_submission(
                self_user_id=self._scope.self_user_id,
                row_id=row_id,
                author_sub=session.user_sub,
                author_name=session.username,
                anonymous=fields.anonymous,
                origin_kind=fields.origin_kind,
                category=fields.category,
                visibility=fields.visibility,
                title=prepared.title,
                file_name=file_name,
                content_hash=content_hash,
                day=day,
                now=now,
            )
        except BaseException:
            await asyncio.to_thread(_remove_quietly, file_path)
            raise

        if not result.allowed or result.row is None:
            await asyncio.to_thread(_remove_quietly, file_path)
            if result.reason == SUB_REASON_DAILY_LIMIT:
                raise SubmissionReject(429, texts.SUBMISSION_ERR_DAILY_LIMIT)
            raise SubmissionReject(409, texts.SUBMISSION_ERR_DUPLICATE)

        log_event(
            _logger,
            logging.INFO,
            "submission.created",
            status="queued",
            day=day,
            chars=utf16_length(prepared.title),
        )
        return result.row

    async def _parse_parts(self, fields: SubmissionFields) -> list:
        try:
            if fields.input_mode == "paste":
                if fields.file_bytes or (fields.filename and fields.filename.strip()):
                    raise SubmissionReject(400, texts.SUBMISSION_ERR_MODE_CONFLICT)
                return parse_pasted_text(fields.content or "")

            if fields.input_mode == "file":
                if fields.content and fields.content.strip():
                    raise SubmissionReject(400, texts.SUBMISSION_ERR_MODE_CONFLICT)
                if not fields.file_bytes:
                    raise SubmissionReject(400, texts.SUBMISSION_ERR_FILE_REQUIRED)
                return await parse_uploaded_file(
                    fields.filename or "",
                    fields.file_bytes,
                    tmp_dir=self._config.tmp_dir,
                    doc_runner=self._doc_runner,
                )
        except ParseError as exc:
            raise SubmissionReject(exc.http_status, exc.message) from None
        raise SubmissionReject(400, texts.SUBMISSION_ERR_INPUT_MODE)
