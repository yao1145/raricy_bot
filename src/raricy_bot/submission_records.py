"""Logos 用户投稿的共享记录、状态常量与限额常量（INTERFACES §64）。

本模块只含纯数据类型与常量，不 import config、Store、SiteClient、`submissions/` 或 `blog/`：
`store.py`（两版共享，且在 Light 闭包内）与 `submissions/`（仅完整版）都引用它。
正文只保存在磁盘 `.md` 文件里（D-172），SQLite 只保存元数据、脱敏标题、指纹与状态。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from .blog_records import HASH_VERSION

SUBMISSION_CATEGORIES: tuple[str, ...] = ("治愈", "搞笑", "扎心", "励志", "哲思")

ORIGIN_ORIGINAL = "original"
ORIGIN_REPOST = "repost"
ORIGIN_KINDS: frozenset[str] = frozenset({ORIGIN_ORIGINAL, ORIGIN_REPOST})

VISIBILITY_INTERNAL = "internal"
VISIBILITY_LINK = "link"
VISIBILITY_PUBLIC = "public"
SUBMISSION_VISIBILITIES: frozenset[str] = frozenset(
    {VISIBILITY_INTERNAL, VISIBILITY_LINK, VISIBILITY_PUBLIC}
)

# 投稿行状态（submissions.status）。只有 queued 属于候选池（参与 n 与权重计算）。
SUB_QUEUED = "queued"
SUB_SELECTED = "selected"
SUB_PUBLISHED = "published"
SUB_UNCONFIRMED = "unconfirmed"
SUB_RETRY_WAIT = "retry_wait"
SUB_REJECTED = "rejected"
SUB_ABANDONED = "abandoned"
SUB_FAILED = "failed"

SUBMISSION_STATUSES: frozenset[str] = frozenset(
    {
        SUB_QUEUED,
        SUB_SELECTED,
        SUB_PUBLISHED,
        SUB_UNCONFIRMED,
        SUB_RETRY_WAIT,
        SUB_REJECTED,
        SUB_ABANDONED,
        SUB_FAILED,
    }
)

# 同指纹拒绝重复投稿时视为「仍占用」的状态：失败/被拒/放弃之外的都算。
SUB_DUPLICATE_BLOCKING_STATUSES: frozenset[str] = frozenset(
    {SUB_QUEUED, SUB_SELECTED, SUB_PUBLISHED, SUB_UNCONFIRMED, SUB_RETRY_WAIT}
)

# 投稿入库拒绝的稳定原因 token（写日志 reason 字段与 Store 返回值用，不回显正文）。
SUB_REASON_CREATED = "created"
SUB_REASON_DAILY_LIMIT = "daily_limit"
SUB_REASON_DUPLICATE_CONTENT = "duplicate_content"

# 用户侧硬限额（需求给定，代码常量锁死，不由 YAML 放宽）。
TITLE_MAX_UNITS = 30
SUBMISSION_CONTENT_MAX_UNITS = 200_000
DAILY_SUBMISSION_LIMIT = 5
MAX_IMAGES_PER_DOC = 5
MAX_AUDIOS_PER_DOC = 3
MEDIA_MAX_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
DEFAULT_MAX_UPLOAD_BYTES = 60 * 1024 * 1024

ALLOWED_UPLOAD_SUFFIXES: tuple[str, ...] = (".md", ".docx", ".doc", ".txt")

# 会话与 OAuth state 的 Cookie 名与有效期上限（秒）。
SESSION_COOKIE_NAME = "logos_session"
OAUTH_STATE_COOKIE_NAME = "logos_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600


@dataclass(frozen=True)
class DrawCandidate:
    """一次抽稿候选：仅携带抽权重与定位所需的最小字段。"""

    id: str
    author_sub: str
    created_at: float


@dataclass(frozen=True)
class SubmissionRow:
    """`submissions` 一行的快照；正文不在数据库里，因此这里也没有正文字段。"""

    id: str
    author_sub: str
    author_name: str = field(repr=False)
    anonymous: bool
    origin_kind: str
    category: str
    visibility: str
    title: str = field(repr=False)
    file_name: str
    content_hash: str
    hash_version: int
    day: str
    status: str
    site_blog_id: str | None
    reason: str | None
    created_at: float
    updated_at: float
    drawn_at: float | None


def weighted_pick(
    candidates: Sequence[DrawCandidate],
    uniform: Callable[[], float],
) -> str:
    """按作者权重 `log(n+2)` 抽作者，再在该作者候选稿里均匀抽一篇（纯函数，D-173）。

    `uniform` 返回 `[0, 1)` 的均匀随机数（越界值在内部夹取保护）。`candidates` 为空时
    抛 `ValueError`；调用方（Store 事务）保证非空。同输入与同随机序列结果完全确定。
    """
    if not candidates:
        raise ValueError("candidates 不能为空")

    groups: dict[str, list[DrawCandidate]] = {}
    for item in candidates:
        groups.setdefault(item.author_sub, []).append(item)
    for group in groups.values():
        group.sort(key=lambda c: (c.created_at, c.id))

    authors = sorted(groups)
    weights = [math.log(len(groups[author]) + 2) for author in authors]
    total = sum(weights)

    u1 = min(max(float(uniform()), 0.0), 1.0 - 1e-12)
    target = u1 * total
    acc = 0.0
    chosen_author = authors[-1]
    for author, weight in zip(authors, weights):
        acc += weight
        if target < acc:
            chosen_author = author
            break

    group = groups[chosen_author]
    u2 = min(max(float(uniform()), 0.0), 1.0 - 1e-12)
    index = min(int(u2 * len(group)), len(group) - 1)
    return group[index].id


@dataclass(frozen=True)
class SubmissionCreateResult:
    """投稿入库事务结果；`allowed=False` 时 `reason` 说明拒绝类别。"""

    allowed: bool
    reason: str
    row: SubmissionRow | None = None


@dataclass(frozen=True)
class SubmissionSession:
    """本站自签会话在数据库里的记录（只存 token 的 SHA-256）。"""

    token_hash: str
    user_sub: str
    username: str = field(repr=False)
    avatar_url: str | None
    created_at: float
    expires_at: float


__all__ = [
    "ALLOWED_UPLOAD_SUFFIXES",
    "DAILY_SUBMISSION_LIMIT",
    "DEFAULT_MAX_UPLOAD_BYTES",
    "HASH_VERSION",
    "MAX_AUDIOS_PER_DOC",
    "MAX_IMAGES_PER_DOC",
    "MAX_IMAGE_PIXELS",
    "MEDIA_MAX_BYTES",
    "OAUTH_STATE_COOKIE_NAME",
    "OAUTH_STATE_TTL_SECONDS",
    "ORIGIN_KINDS",
    "ORIGIN_ORIGINAL",
    "ORIGIN_REPOST",
    "SESSION_COOKIE_NAME",
    "SUBMISSION_CATEGORIES",
    "SUBMISSION_CONTENT_MAX_UNITS",
    "SUBMISSION_STATUSES",
    "SUBMISSION_VISIBILITIES",
    "SUB_ABANDONED",
    "SUB_DUPLICATE_BLOCKING_STATUSES",
    "SUB_FAILED",
    "SUB_PUBLISHED",
    "SUB_QUEUED",
    "SUB_REASON_CREATED",
    "SUB_REASON_DAILY_LIMIT",
    "SUB_REASON_DUPLICATE_CONTENT",
    "SUB_REJECTED",
    "SUB_RETRY_WAIT",
    "SUB_SELECTED",
    "SUB_UNCONFIRMED",
    "TITLE_MAX_UNITS",
    "VISIBILITY_INTERNAL",
    "VISIBILITY_LINK",
    "VISIBILITY_PUBLIC",
    "DrawCandidate",
    "SubmissionCreateResult",
    "SubmissionRow",
    "SubmissionSession",
    "weighted_pick",
]
