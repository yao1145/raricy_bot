"""站点 HTTP 客户端：登录、探活、读消息、发消息与 SSE 长连接。

两个硬约束（chat-bot.md §3.1、§6.5）：

- 会话 Cookie 用**显式请求头**管理，不依赖 httpx 的 cookie jar；
- **绝不**设置 `Origin` / `Referer`（伪造会被 CSRF 校验判为跨源而 403），
  也**不**自行设置 `Accept-Encoding`。

所有响应体都按统一信封解析，成功判据只看 `code == 200`（§4、§7.2）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import urllib.parse
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx

from ..logging_setup import get_logger, log_event, register_secret
from ..redact import Redactor, SecretRegistry
from .blog_models import (
    BLOG_VISIBILITY_VALUES,
    DEFAULT_BLOG_VISIBILITY,
    OUTCOME_PUBLISHED,
    OUTCOME_RATE_LIMITED,
    OUTCOME_REJECTED,
    OUTCOME_UNCONFIRMED,
    BlogPublishResult,
    BlogSearchItem,
    BlogSearchPage,
    PersonaBlogDetail,
    PersonaBlogItem,
    PersonaBlogPage,
)
from .comment_models import (
    BlogContext,
    CommentNode,
    CommentNotification,
    CommentTreeTooLarge,
    NotificationPage,
    count_comment_nodes,
    normalize_uuid,
    strip_comment_content,
)
from .generation_models import (
    GenerationCancelResult,
    GenerationChunkAck,
    GenerationCompleteResult,
    GenerationCreateResult,
    GenerationStatusResult,
)
from .models import (
    LOBBY,
    Author,
    ChatMessage,
    ChatUserSummary,
    Clipboard,
    ImageQuota,
    SiteAudio,
    SiteImage,
    Vote,
    _parse_author,
)

# 会话 Cookie 名（chat-bot.md §3）。
SESSION_COOKIE_NAME: str = "raricy_session"

# SSE 长连接的**读**超时单独放宽（连接/写入/池仍用普通 timeout）。
# 服务端只在建连时发一帧注释，之后安静时段可能几十分钟没有字节（chat-bot.md §6.1）；
# 沿用 20 秒读超时会把「没人说话」当成断线，形成纯粹由静默驱动的空转重连。
# 5 分钟只用于发现半开连接（对端已死），不会因为无人发言而重连。
STREAM_READ_TIMEOUT_SECONDS: float = 300.0

_LOGIN_PATH: str = "/api/auth/login"
_ME_PATH: str = "/api/auth/me"
_STREAM_PATH: str = "/api/chat/stream"
_CHANNELS_PREFIX: str = "/api/chat/channels"
_COMMENTS_PREFIX: str = "/api/blogs"
# 发文、文章列表/详情都挂在 `/api/blogs` 下，评论是它的子路径。
# 与 `_COMMENTS_PREFIX` 同值是这个接口形状的事实，另起名字是为了让发文与对账
# 不再借评论的常量名（`blog_write` 依据站方博客契约，D-106、D-157）。
_BLOGS_PATH: str = "/api/blogs"
_SPIDER_COMMENTS_PATH: str = "/api/spider/comments"
_NOTIFICATIONS_PATH: str = "/api/notifications"
_CHAT_USERS_PATH: str = "/api/chat/users"
_CLIPBOARD_PREFIX: str = "/api/clipboard"
_VOTES_PREFIX: str = "/api/votes"
_IMAGES_PREFIX: str = "/api/images"
_AUDIO_PREFIX: str = "/api/audio"
_GENERATIONS_PREFIX: str = "/api/chat/generations"
# 生成任务 id 与服务端稳定标识（状态/错误码）的形态上限；只用于拼路径与过滤回显。
_GENERATION_ID_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_GENERATION_TOKEN_RE: re.Pattern[str] = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_MAX_COMMENT_RESPONSE_BYTES: int = 8 * 1024 * 1024
_MAX_COMMENT_TREE_NODES: int = 10000

# 内容引用 ID 的长度即类型（内容引用语法 §三）：8 位剪贴板、9 位投票、10 位图床图片。
CLIPBOARD_ID_LEN: int = 8
VOTE_ID_LEN: int = 9
IMAGE_ID_LEN: int = 10

# 用户搜索的固定分页（INTERFACES §44、chat-bot.md §9.1）：调用方不得传分页参数。
_USER_SEARCH_LIMIT: int = 30
_USER_SEARCH_OFFSET: int = 0

# 响应形状上游未文档化（§44）：信封下这几个键里的数组都当作用户列表，其余一律认不出。
_USER_LIST_KEYS: tuple[str, ...] = ("users", "data", "items", "results")

# 站点用户名合同（chat-bot.md §2.1）：3–20 字符，仅 ASCII 字母、数字、`_`、`-`，
# 首尾不得是 `-` 或 `_`。查询词先过这条闸：形态不可能匹配到人的取值不发请求。
_USERNAME_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{1,18}[A-Za-z0-9]")


def _is_searchable_username(value: object) -> bool:
    """查询词是否是站点用户名合同允许的形状（只认字符串，其余为否）。"""
    return isinstance(value, str) and _USERNAME_RE.fullmatch(value) is not None


# 作者搜索的每页上限（blog-bot.md §9：站方把 `per_page` clamp 到 1..50）。
_PERSONA_BLOG_PER_PAGE_MAX: int = 50


def _validate_positive_page(page: object, per_page: object) -> None:
    """校验画像采集的分页参数；越界在**发请求前**拒绝。

    站方会把 `per_page` 夹进 1..50，但代码不依赖上游的宽容：写错的一页大小意味着
    「扫描上限」与「实际扫描量」对不上，而那正是采样完整度的判据。
    """
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError("page 必须是不小于 1 的整数")
    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= _PERSONA_BLOG_PER_PAGE_MAX
    ):
        raise ValueError("per_page 必须是 1..50 的整数")


def _user_items(payload: object) -> list[Any] | None:
    """从搜索响应里取用户数组；认不出的容器返回 None，由调用方降级为空结果。

    只认两种容器（R22）：顶层数组，或 `code == 200` 的信封下 `users` / `data` /
    `items` / `results` 里的数组。**刻意不猜**更深的结构：猜错会把别的东西当成用户
    列表，而这个结果唯一的下游用途是身份精确校验。
    """
    if isinstance(payload, list):
        return payload
    if isinstance(payload, Mapping):
        code = payload.get("code")
        if isinstance(code, int) and not isinstance(code, bool) and code == 200:
            for key in _USER_LIST_KEYS:
                value = payload.get(key)
                if isinstance(value, list):
                    return value
    return None


def _messages_path(channel_id: str) -> str:
    """频道消息接口路径。"""
    return f"{_CHANNELS_PREFIX}/{channel_id}/messages"


def _generation_path(generation_id: str, suffix: str = "") -> str:
    """生成任务接口路径；id 会拼进 URL，只接受安全字符。"""
    if not isinstance(generation_id, str) or not _GENERATION_ID_RE.fullmatch(generation_id):
        raise ValueError("generation_id 形态不合法")
    return f"{_GENERATIONS_PREFIX}/{generation_id}{suffix}"


def _strict_int(value: object) -> int | None:
    """只接受真正的整数（含负数），bool 与浮点数一律视为非法。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _generation_token(value: object) -> str | None:
    """过滤服务端回显的状态/错误标识；不在稳定 token 形态内的一律丢弃。"""
    if isinstance(value, str) and _GENERATION_TOKEN_RE.fullmatch(value):
        return value
    return None


def _content_id(value: str, length: int, *, kind: str) -> str:
    """校验内容引用 ID：长度固定、只含 ASCII 字母与数字（区分大小写）。

    形态不对就抛 ValueError、**不发请求**——与 `normalize_uuid` 对脏 id 的处理同款。
    这道校验同时是 URL 安全的那道门：ID 会被拼进路径，收紧到「只可能是字母数字」
    就注入不进任何东西。
    """
    if (
        not isinstance(value, str)
        or len(value) != length
        or not value.isascii()
        or not value.isalnum()
    ):
        raise ValueError(f"{kind} id 形态不合法")
    return value


def image_raw_path(image_id: str) -> str:
    """图床直链的相对路径（内容引用语法 §三）。

    站点前端也是直接拼这条路径、不做额外请求，所以图片引用**不消耗**任何接口调用。
    """
    normalized = _content_id(image_id, IMAGE_ID_LEN, kind="image")
    return f"{_IMAGES_PREFIX}/{normalized}/raw"


def _parse_retry_after(response: httpx.Response) -> float | None:
    """解析 `Retry-After` 的秒数形式（整数或小数，非负且有限）。

    HTTP-date 等形式无法解析，返回 None，由调用方退回默认等待时长；
    负数与非有限值（`inf`/`nan`）同样视为不可用，避免把退避时长拉成无穷。
    """
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _mb_to_bytes(value: object) -> int | None:
    """把上游的 MB 展示值回算为字节；非数字、负数或非有限值返回 None。

    上游已经两次小数舍入（图床契约 §5），回算只可能近似；精确空间口径用
    `list_images` 的 `file_size` 求和（图床契约 §4）。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    mb = float(value)
    if not math.isfinite(mb) or mb < 0:
        return None
    return int(round(mb * 1024 * 1024))


def _effective_port(parsed: urllib.parse.SplitResult) -> int | None:
    """解析有效端口；非法端口（`:abc`、越界值）返回 None，从而判为不同源。"""
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None:
        return port
    if parsed.scheme == "https":
        return 443
    if parsed.scheme == "http":
        return 80
    return None


class SiteError(Exception):
    """站点接口错误；`status` 为站点 code，0 表示网络层错误（结果不确定）。

    生成接口（§7.8）在失败信封里额外携带稳定的机器标识；这里保留可解析的安全
    子集，供调用方按 `error_code` 分支，绝不按中文 `message` 匹配。
    """

    def __init__(
        self,
        status: int,
        message: str,
        retry_after: float | None = None,
        *,
        error_code: str | None = None,
        next_seq: int | None = None,
        generation_status: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after
        self.error_code = error_code
        self.next_seq = next_seq
        self.generation_status = generation_status
        self.retryable = retryable


class ImageFetchError(Exception):
    """图片取回失败。

    `reason` 是稳定短标识，供调用方判定降级路径与写日志用：
    - `host_not_allowed`：目标与站点不同源（**未发出任何请求**）
    - `too_large`：字节数超过调用方给定的上限
    - `http`：站点返回非 200（`status` 为 HTTP 状态码；空响应体也算）
    - `network`：传输层错误或超时
    """

    def __init__(self, reason: str, status: int = 0) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


class SiteClient:
    """站点接口客户端；所有请求共用同一份显式 Cookie 与超时。"""

    def __init__(
        self,
        base_url: str,
        redactor: Redactor,
        *,
        registry: SecretRegistry | None = None,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        username: str = "",
        password: str = "",
        max_response_bytes: int = _MAX_COMMENT_RESPONSE_BYTES,
        max_tree_nodes: int = _MAX_COMMENT_TREE_NODES,
    ) -> None:
        # username/password 是对 INTERFACES §7 构造签名的**追加**关键字参数：
        # 锁定签名里没有携带凭据的位置，而 login() 需要用它发登录请求。
        # `registry` 同属追加参数：装配方注入共享登记中心后，出站 Redactor 订阅
        # 同一份凭据表，Cookie 只需登记一次（计划 §3.1）。
        self._base_url = base_url.rstrip("/")
        self._redactor = redactor
        self._registry = registry
        if self._registry is not None:
            self._registry.attach(redactor)
        self._timeout = timeout
        self._transport = transport
        self._username = username
        self._password = password
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int):
            raise ValueError("max_response_bytes 必须是整数")
        if not 1 <= max_response_bytes <= _MAX_COMMENT_RESPONSE_BYTES:
            raise ValueError("max_response_bytes 超出 8 MiB 硬上限")
        if isinstance(max_tree_nodes, bool) or not isinstance(max_tree_nodes, int):
            raise ValueError("max_tree_nodes 必须是整数")
        if not 1 <= max_tree_nodes <= _MAX_COMMENT_TREE_NODES:
            raise ValueError("max_tree_nodes 超出 10000 节点硬上限")
        self._max_response_bytes = max_response_bytes
        self._max_tree_nodes = max_tree_nodes
        # 只有密码算机密（INTERFACES §3）；用户名**不得**注册，否则日志与出站文本里
        # 机器人自己的名字会被抹成 [redacted]。登记密码是为了让服务端回显时也不进异常文案。
        self._register(password)
        self._client: httpx.AsyncClient | None = None
        self._user: Author | None = None
        self._session_cookie: str | None = None
        self._login_lock = asyncio.Lock()
        self._logger = get_logger("site")

    async def start(self) -> None:
        """创建底层 httpx 客户端；重复调用不会重复创建。"""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
                follow_redirects=False,
            )

    async def aclose(self) -> None:
        """关闭底层客户端；未启动或重复调用都安全。"""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    @property
    def self_user(self) -> Author | None:
        """登录后的自身用户（未登录为 None）。"""
        return self._user

    @property
    def logged_in(self) -> bool:
        """是否已登录。"""
        return self._user is not None

    @property
    def session_cookie(self) -> str | None:
        """当前会话 Cookie 值；仅供测试与装配核对，不得写日志。"""
        return self._session_cookie

    async def login(self) -> Author:
        """登录；并发调用共享同一次登录请求（单飞）。"""
        async with self._login_lock:
            if self._user is not None:
                return self._user
            return await self._authenticate()

    async def ensure_session(self) -> Author:
        """探活会话；401 时重新登录一次后重试，仍失败则抛 SiteError。"""
        try:
            return await self._fetch_me()
        except SiteError as exc:
            if exc.status != 401:
                raise
        await self._relogin()
        return await self._fetch_me()

    async def fetch_messages(
        self,
        channel_id: str,
        *,
        limit: int = 50,
        before: int | None = None,
        after: int | None = None,
    ) -> list[ChatMessage]:
        """读频道历史消息，返回按 id 升序（服务端已保证，这里再排一次）。"""
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = limit
        if before is not None:
            params["before"] = before
        if after is not None:
            params["after"] = after

        payload = await self._call("GET", _messages_path(channel_id), params=params)
        raw_messages = payload.get("messages")
        if not isinstance(raw_messages, list):
            raw_messages = []

        messages: list[ChatMessage] = []
        skipped = 0
        for item in raw_messages:
            if not isinstance(item, Mapping):
                skipped += 1
                continue
            try:
                messages.append(ChatMessage.from_dict(item))
            except ValueError:
                skipped += 1
        if skipped:
            log_event(
                self._logger, logging.WARNING, "site.bad_message", channel_id=channel_id, count=skipped
            )
        messages.sort(key=lambda message: message.id)
        return messages

    async def post_message(
        self,
        channel_id: str,
        content: str,
        *,
        reply_to: int | None = None,
        image_id: str | None = None,
        before_retry: Callable[[], None] | None = None,
    ) -> ChatMessage | None:
        """发消息；成功判据只看 `code == 200`，消息体不可用时返回 None。

        §7.2 的例外：本接口成功时的 `message` 是消息对象而非字符串，
        退化成字符串（或缺失）时返回 None，调用方必须容忍。

        `image_id` 非空时把图床图片作为**附件**发出（图床契约 §6.3）；文本调用
        不传该参数，请求体与旧行为逐字一致。

        `before_retry` 供调用方在 401 重登前后复核截止时间或会话代次；抛出的异常
        原样传回调用方，避免认证等待后绕过发送限制。
        """
        path = _messages_path(channel_id)
        body: dict[str, Any] = {"content": content}
        if reply_to is not None:
            body["reply_to"] = reply_to
        if image_id is not None:
            body["image_id"] = image_id

        response, payload = await self._request_envelope("POST", path, json_body=body)
        if payload["code"] == 401:
            # 会话失效：重新登录一次并重试一次。
            if before_retry is not None:
                before_retry()
            await self._relogin()
            if before_retry is not None:
                before_retry()
            response, payload = await self._request_envelope("POST", path, json_body=body)
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)

        return self._parse_sent_message(payload, channel_id)

    # --- 生成任务接口（chat-bot.md §7.8）-------------------------------------

    async def create_generation(
        self,
        channel_id: str,
        *,
        client_request_id: str,
        reply_to: int | None = None,
    ) -> GenerationCreateResult:
        """创建生成任务；同一 `client_request_id` 的重放返回同一个任务。"""
        if (
            not isinstance(client_request_id, str)
            or not client_request_id
            or len(client_request_id) > 128
        ):
            raise ValueError("client_request_id 形态不合法")
        body: dict[str, Any] = {"client_request_id": client_request_id}
        if reply_to is not None:
            if isinstance(reply_to, bool) or not isinstance(reply_to, int) or reply_to <= 0:
                raise ValueError("reply_to 必须是正整数")
            body["reply_to"] = reply_to
        payload = await self._generation_request(
            "POST", f"{_CHANNELS_PREFIX}/{channel_id}/generations", json_body=body
        )
        generation_id = payload.get("generation_id")
        next_seq = _strict_int(payload.get("next_seq"))
        idle_timeout_ms = _strict_int(payload.get("idle_timeout_ms"))
        max_duration_ms = _strict_int(payload.get("max_duration_ms"))
        if (
            not isinstance(generation_id, str)
            or not _GENERATION_ID_RE.fullmatch(generation_id)
            or next_seq is None
            or next_seq < 1
            or idle_timeout_ms is None
            or idle_timeout_ms < 1
            or max_duration_ms is None
            or max_duration_ms < 1
        ):
            # 幂等键仍在，调用方可用同一 client_request_id 重试创建。
            raise self._error(0, "generation create response malformed")
        return GenerationCreateResult(generation_id, next_seq, idle_timeout_ms, max_duration_ms)

    async def append_generation_chunk(
        self, generation_id: str, *, seq: int, delta: str
    ) -> GenerationChunkAck:
        """提交一个生成片段；同内容重放同一 seq 是幂等的。"""
        if isinstance(seq, bool) or not isinstance(seq, int) or seq <= 0:
            raise ValueError("seq 必须是正整数")
        if not isinstance(delta, str) or not delta:
            raise ValueError("delta 必须是非空字符串")
        path = _generation_path(generation_id, "/chunks")
        payload = await self._generation_request(
            "POST", path, json_body={"seq": seq, "delta": delta}
        )
        accepted_seq = _strict_int(payload.get("accepted_seq"))
        next_seq = _strict_int(payload.get("next_seq"))
        revision = _strict_int(payload.get("revision"))
        if (
            accepted_seq is None
            or accepted_seq < 1
            or next_seq is None
            or next_seq < 2
            or revision is None
            or revision < 1
        ):
            raise self._error(0, "generation chunk response malformed")
        return GenerationChunkAck(accepted_seq, next_seq, revision)

    async def complete_generation(
        self, generation_id: str, *, last_seq: int
    ) -> GenerationCompleteResult:
        """完成生成并发布正式消息；可证明未发布的失败抛携带 `error_code` 的 SiteError。"""
        if isinstance(last_seq, bool) or not isinstance(last_seq, int) or last_seq < 0:
            raise ValueError("last_seq 必须是非负整数")
        path = _generation_path(generation_id, "/complete")
        response, payload = await self._request_envelope(
            "POST", path, json_body={"last_seq": last_seq}
        )
        if payload["code"] == 401:
            await self._relogin()
            response, payload = await self._request_envelope(
                "POST", path, json_body={"last_seq": last_seq}
            )
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)
        status = _generation_token(payload.get("status"))
        message_id = _strict_int(payload.get("message_id"))
        if status != "completed" or message_id is None or message_id <= 0:
            raise self._error(0, "generation complete response malformed")
        raw_message = payload.get("chat_message")
        chat_message: ChatMessage | None = None
        if isinstance(raw_message, Mapping):
            try:
                chat_message = ChatMessage.from_dict(raw_message)
            except ValueError:
                chat_message = None
        return GenerationCompleteResult(
            status=status,
            message_id=message_id,
            error=_generation_token(payload.get("error")),
            chat_message=chat_message,
        )

    async def cancel_generation(self, generation_id: str) -> GenerationCancelResult:
        """取消生成任务；已终态时原样返回已有终态（不会撤回已发布消息）。"""
        path = _generation_path(generation_id, "/cancel")
        payload = await self._generation_request("POST", path, json_body={})
        status = _generation_token(payload.get("status"))
        if status is None:
            raise self._error(0, "generation cancel response malformed")
        return GenerationCancelResult(status=status, error=_generation_token(payload.get("error")))

    async def get_generation(self, generation_id: str) -> GenerationStatusResult:
        """查询自己的生成任务状态；只读，不推进任何已读。"""
        path = _generation_path(generation_id)
        payload = await self._generation_request("GET", path)
        status = _generation_token(payload.get("status"))
        next_seq = _strict_int(payload.get("next_seq"))
        revision = _strict_int(payload.get("revision"))
        if status is None or next_seq is None or revision is None:
            raise self._error(0, "generation status response malformed")
        message_id = _strict_int(payload.get("message_id"))
        if message_id is not None and message_id <= 0:
            message_id = None
        return GenerationStatusResult(
            status=status,
            next_seq=next_seq,
            revision=revision,
            message_id=message_id,
            error=_generation_token(payload.get("error")),
        )

    async def _generation_request(
        self, method: str, path: str, *, json_body: Any = None
    ) -> Mapping[str, Any]:
        """生成接口的公共同步请求：401 重登一次后重试，其余非 200 抛带标识的 SiteError。"""
        response, payload = await self._request_envelope(method, path, json_body=json_body)
        if payload["code"] == 401:
            await self._relogin()
            response, payload = await self._request_envelope(method, path, json_body=json_body)
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)
        return payload

    async def probe_chat(self) -> None:
        """读一条大区消息，用于探测 403 禁言/权限是否恢复；异常时抛 SiteError。"""
        await self._call("GET", _messages_path(LOBBY), params={"limit": 1})

    # --- 图床接口（图床契约 §3–§7）-----------------------------------------

    async def upload_image(
        self, data: bytes, mime_type: str, filename: str, *, compress: bool = True
    ) -> SiteImage:
        """单文件 multipart 上传一张图，返回图床元信息。

        只发**一个** `file` 字段，因此 `code == 200` 时必须同时满足 `items` 恰好一项、
        `failed` 恰好为空，才算一次确定的成功；上游契约见图床契约 §3.2（`id`/`url`
        只在「恰好一张且零失败」时出现）。解析不出合法 10 位 ID 的成功响应属于
        **结果不确定**（`SiteError.status == 0`）：图片可能已经落盘，调用方应只读对账，
        绝不自动重投（计划 §6）。网络错误、5xx 与不可解析响应同样按不确定处理。

        `compress=False` 发送站方契约的 `compress=0`，用于已经本地压缩的生成结果。
        401 是确定答复（认证先于保存），所以允许重登一次后重试一次；其余 4xx 原样抛出。
        错误只带稳定码与 HTTP 状态，**不回显响应正文**。不设置 `Origin` / `Referer`。
        """
        if not isinstance(data, bytes):
            raise ValueError("上传图片字节必须是 bytes")
        files = {"file": (filename, data, mime_type)}
        fields = None if compress else {"compress": "0"}
        status, payload = await self._post_multipart(_IMAGES_PREFIX, files, data=fields)
        if self._payload_unauthorized(status, payload):
            await self._relogin()
            status, payload = await self._post_multipart(_IMAGES_PREFIX, files, data=fields)
        return self._parse_upload_result(status, payload, mime_type=mime_type, data=data)

    async def list_images(self) -> list[SiteImage]:
        """列出当前账号自己的图床图片（图床契约 §4）；需 core+ 登录。

        逐条要求合法 10 位 ID 与整数 `file_size`，任何一条不合格都让整次列表失败 ——
        调用方拿它做上传对账与空间核算，残缺列表不能冒充「没有那张图」。401 重登一次。
        """
        response, payload = await self._request_comment_envelope("GET", _IMAGES_PREFIX)
        if payload["code"] == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope("GET", _IMAGES_PREFIX)
        self._raise_for_image_envelope(response, payload)
        raw = payload.get("images")
        if not isinstance(raw, list):
            raise self._error(200, "malformed image list")
        return [self._parse_image_item(item) for item in raw]

    async def image_quota(self) -> ImageQuota:
        """读取当前账号的图床配额（图床契约 §5）；单位换算为字节，带展示舍入误差。"""
        path = f"{_IMAGES_PREFIX}/quota"
        response, payload = await self._request_comment_envelope("GET", path)
        if payload["code"] == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope("GET", path)
        self._raise_for_image_envelope(response, payload)
        quota = payload.get("quota")
        if not isinstance(quota, Mapping):
            raise self._error(200, "malformed quota")
        used = _mb_to_bytes(quota.get("used_mb"))
        limit = _mb_to_bytes(quota.get("limit_mb"))
        remaining = _mb_to_bytes(quota.get("remaining_mb"))
        if used is None or limit is None or remaining is None:
            raise self._error(200, "malformed quota")
        return ImageQuota(used_bytes=used, limit_bytes=limit, remaining_bytes=remaining)

    async def delete_image(self, image_id: str) -> None:
        """软删除自己的一张图床图片（图床契约 §7）；ID 先过白名单再拼进路径。

        `code == 200` 才算成功；已删除（400）、不存在（404）与无权（403）都抛 SiteError，
        由调用方的删除状态机把终态与重试分开处理。
        """
        normalized = _content_id(image_id, IMAGE_ID_LEN, kind="image")
        path = f"{_IMAGES_PREFIX}/{normalized}"
        response, payload = await self._request_comment_envelope("DELETE", path)
        if payload["code"] == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope("DELETE", path)
        self._raise_for_image_envelope(response, payload)

    async def upload_audio(
        self, data: bytes, mime_type: str, filename: str
    ) -> SiteAudio:
        """单文件上传一条音频到音频床（`audio-bot.md` §3，D-171）。

        契约要点：只收一个 `file` 字段、一次一个文件、无压缩参数；响应 `code == 200`
        时 `id` 在顶层且必须是 10 位字母数字，否则属于**结果不确定**（`SiteError.status == 0`），
        绝不自动重投。401 在保存前发生，允许重登一次后重发一次；429 与 4xx 是落盘前确定拒绝。
        不设置 `Origin` / `Referer`，异常文案不回显响应正文。
        """
        if not isinstance(data, bytes):
            raise ValueError("上传音频字节必须是 bytes")
        files = {"file": (filename, data, mime_type)}
        status, payload = await self._post_multipart(_AUDIO_PREFIX, files)
        if self._payload_unauthorized(status, payload):
            await self._relogin()
            status, payload = await self._post_multipart(_AUDIO_PREFIX, files)
        return self._parse_audio_upload(
            status, payload, filename=filename, mime_type=mime_type, data=data
        )

    def _parse_audio_upload(
        self,
        status: int,
        payload: Mapping[str, Any] | None,
        *,
        filename: str,
        mime_type: str,
        data: bytes,
    ) -> SiteAudio:
        """按 audio-bot.md §3 判定单文件上传结果；不确定形状一律映射 `status == 0`。"""
        if payload is None:
            if 400 <= status < 500:
                raise self._error(status, f"http={status}")
            raise self._error(0, "unconfirmed audio upload")
        code = payload["code"]
        if code == 200:
            try:
                audio_id = _content_id(payload.get("id"), IMAGE_ID_LEN, kind="audio")
            except ValueError as exc:
                raise self._error(0, "unconfirmed audio upload") from exc
            url = payload.get("url")
            if not isinstance(url, str) or not url:
                url = f"{_AUDIO_PREFIX}/{audio_id}/raw"
            return SiteAudio(
                id=audio_id,
                filename=filename,
                file_size=len(data),
                mime_type=mime_type,
                url=url,
            )
        if code >= 500:
            raise self._error(0, f"code={code}")
        raise self._error(code, f"code={code} http={status}")

    async def audio_quota(self) -> ImageQuota:
        """读取当前账号的音频床配额（`audio-bot.md` §5）；单位换算为字节。"""
        path = f"{_AUDIO_PREFIX}/quota"
        response, payload = await self._request_comment_envelope("GET", path)
        if payload["code"] == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope("GET", path)
        code = payload["code"]
        if code != 200:
            raise self._error(code, f"code={code} http={int(response.status_code)}")
        quota = payload.get("quota")
        if not isinstance(quota, Mapping):
            raise self._error(200, "malformed audio quota")
        used = _mb_to_bytes(quota.get("used_mb"))
        limit = _mb_to_bytes(quota.get("limit_mb"))
        remaining = _mb_to_bytes(quota.get("remaining_mb"))
        if used is None or limit is None or remaining is None:
            raise self._error(200, "malformed audio quota")
        return ImageQuota(used_bytes=used, limit_bytes=limit, remaining_bytes=remaining)

    async def _post_multipart(
        self, path: str, files: Mapping[str, tuple[str, bytes, str]],
        *, data: Mapping[str, str] | None = None,
    ) -> tuple[int, Mapping[str, Any] | None]:
        """发一次带 Cookie 的 multipart 请求，返回 (HTTP 状态, 信封或 None)。

        响应按有界流读取；JSON 非法、顶层不是对象或 `code` 不是整数时返回 `None`，
        由调用方按「响应形状不可用」处理，绝不把正文原样带进异常。
        """
        headers = {"Accept": "application/json"}
        headers.update(self._cookie_headers())
        try:
            async with self._require_client().stream(
                "POST", path, headers=headers, files=dict(files), data=dict(data) if data is not None else None
            ) as response:
                status = int(response.status_code)
                raw = await self._bounded_response_bytes(response)
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return status, None
        if not isinstance(payload, Mapping):
            return status, None
        code = payload.get("code")
        if isinstance(code, bool) or not isinstance(code, int):
            return status, None
        return status, payload

    @staticmethod
    def _payload_unauthorized(status: int, payload: Mapping[str, Any] | None) -> bool:
        """响应是否表示会话失效：信封 `code == 401`，或不可解析的 HTTP 401。"""
        if payload is not None:
            return payload["code"] == 401
        return status == 401

    def _parse_upload_result(
        self,
        status: int,
        payload: Mapping[str, Any] | None,
        *,
        mime_type: str,
        data: bytes,
    ) -> SiteImage:
        """按图床契约判定单文件上传结果；不确定形状一律映射为 `status == 0`。

        - 不可解析响应：4xx 视为确定拒绝，其余（2xx/5xx/3xx）视为结果不确定；
        - 信封 `code == 200`：必须恰好一项 `items`、零项 `failed`、ID 合法，否则不确定；
        - `code >= 500`：结果不确定；其余码按确定错误抛出（只带稳定码与 HTTP 状态）。
        """
        if payload is None:
            if 400 <= status < 500:
                raise self._error(status, f"http={status}")
            raise self._error(0, "unconfirmed upload")
        code = payload["code"]
        if code == 200:
            return self._parse_single_upload(payload, mime_type=mime_type, data=data)
        if code >= 500:
            raise self._error(0, f"code={code}")
        # 上传的 429 通常逐张进 `failed[]`（图床契约 §8），这里不额外解析 Retry-After。
        raise self._error(code, f"code={code} http={status}")

    def _parse_single_upload(
        self, payload: Mapping[str, Any], *, mime_type: str, data: bytes
    ) -> SiteImage:
        """从 `code == 200` 的单文件上传信封构造 `SiteImage`；形状不符时 status 0。"""
        items = payload.get("items")
        failed = payload.get("failed")
        if not isinstance(items, list) or not isinstance(failed, list):
            raise self._error(0, "unconfirmed upload")
        if len(items) != 1 or failed:
            # 多文件、部分失败或全军覆没：单文件调用方拿不到唯一 ID，结果不确定。
            raise self._error(0, "unconfirmed upload")
        item = items[0]
        if not isinstance(item, Mapping):
            raise self._error(0, "unconfirmed upload")
        try:
            image_id = _content_id(item.get("id"), IMAGE_ID_LEN, kind="image")
        except ValueError as exc:
            raise self._error(0, "unconfirmed upload") from exc
        filename = item.get("filename")
        if not isinstance(filename, str) or not filename:
            raise self._error(0, "unconfirmed upload")
        url = item.get("url")
        if not isinstance(url, str) or not url:
            url = image_raw_path(image_id)
        return SiteImage(
            id=image_id,
            filename=filename,
            file_size=len(data),
            mime_type=mime_type,
            created_at=None,
            url=url,
        )

    def _parse_image_item(self, item: object) -> SiteImage:
        """解析 `GET /api/images` 的一项；ID 或 `file_size` 不合格即整次列表失败。"""
        if not isinstance(item, Mapping):
            raise self._error(200, "malformed image item")
        try:
            image_id = _content_id(item.get("id"), IMAGE_ID_LEN, kind="image")
        except ValueError as exc:
            raise self._error(200, "malformed image item") from exc
        file_size = item.get("file_size")
        if isinstance(file_size, bool) or not isinstance(file_size, int) or file_size < 0:
            raise self._error(200, "malformed image item")
        created_at = item.get("created_at")
        return SiteImage(
            id=image_id,
            filename=item["filename"] if isinstance(item.get("filename"), str) else "",
            file_size=file_size,
            mime_type=item["mime_type"] if isinstance(item.get("mime_type"), str) else "",
            created_at=created_at if isinstance(created_at, str) else None,
            url=item["url"] if isinstance(item.get("url"), str) else "",
        )

    def _raise_for_image_envelope(
        self, response: httpx.Response, payload: Mapping[str, Any]
    ) -> None:
        """图床读/删接口的非 200 统一抛稳定码错误，不回显响应正文（计划 §6）。"""
        code = payload["code"]
        if code == 200:
            return
        retry_after = _parse_retry_after(response) if code == 429 else None
        raise self._error(code, f"code={code} http={int(response.status_code)}", retry_after)

    # --- 博客评论接口 ------------------------------------------------------

    async def fetch_recent_comments(self) -> list[CommentNode]:
        """读取全站最近评论；该 spider 接口是裸数组，需 core+ 会话 Cookie。"""
        payload = await self._request_spider_json(_SPIDER_COMMENTS_PATH)
        if not isinstance(payload, list):
            raise self._error(200, "malformed comments response")
        result: list[CommentNode] = []
        for item in payload[:100]:
            if not isinstance(item, Mapping):
                continue
            try:
                node = CommentNode.from_dict(item, max_nodes=self._max_tree_nodes)
                # recent spider 只用于发现和匹配；即便上游错误地返回正文，
                # 也不能让它进入评论机器人后续流程。
                result.append(strip_comment_content(node))
            except CommentTreeTooLarge as exc:
                raise self._error(200, "comment_tree_too_large") from exc
            except ValueError:
                continue
        return result

    async def fetch_blog_comments(self, blog_id: str) -> list[CommentNode]:
        """读取整篇文章评论树并迭代解析为顶层节点列表。"""
        normalized = normalize_uuid(blog_id)
        if normalized is None:
            raise ValueError("文章 id 不是 UUID")
        response, payload = await self._request_comment_envelope(
            "GET", f"{_COMMENTS_PREFIX}/{normalized}/comments"
        )
        if payload.get("code") != 200:
            raise self._error_from_payload(response, payload)
        raw = payload.get("comments")
        if not isinstance(raw, list):
            return []
        result: list[CommentNode] = []
        total_nodes = 0
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            try:
                remaining = self._max_tree_nodes - total_nodes
                if remaining < 1:
                    raise CommentTreeTooLarge("comment_tree_too_large")
                # 把全树剩余额度传给每个根，避免先完整构造超限的后续子树，
                # 再在聚合计数时才发现已经越过 10,000 节点。
                node = CommentNode.from_dict(item, max_nodes=remaining)
                total_nodes += count_comment_nodes((node,), remaining)
                result.append(node)
            except CommentTreeTooLarge as exc:
                raise self._error(200, "comment_tree_too_large") from exc
            except ValueError:
                continue
        return result

    async def fetch_blog_context(self, blog_id: str) -> BlogContext:
        """读取本轮文章资料；走带会话 Cookie 的正式文章详情信封接口。"""
        normalized = normalize_uuid(blog_id)
        if normalized is None:
            raise ValueError("文章 id 不是 UUID")
        response, payload = await self._request_comment_envelope(
            "GET", f"{_BLOGS_PATH}/{normalized}"
        )
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)
        blog = payload.get("blog")
        if not isinstance(blog, Mapping):
            raise self._error(200, "malformed blog response")
        title = blog.get("title")
        content = blog.get("content")
        return BlogContext(
            id=normalized,
            title=title if isinstance(title, str) else "",
            content=content if isinstance(content, str) else None,
        )

    # --- 定时发文（INTERFACES §53.5）---------------------------------------

    async def publish_blog(
        self,
        *,
        title: str,
        description: str,
        content: str,
        category_id: int | None,
        visibility: str | None = DEFAULT_BLOG_VISIBILITY,
    ) -> BlogPublishResult:
        """发布一篇文章：普通账号接口（D-106、D-157；INTERFACES §53.5）。

        **只发一次**：不做传输层自动重试，也**不模仿** `post_message` / `post_comment`
        的 401 自动重登重投 —— 站方没有幂等键，重复投递的代价高于「这次没发出去」。
        `Origin` / `Referer` 照旧两个都不设（`_cookie_headers()`）：站方 CSRF 对同时缺失
        这两头的写请求保守放行，带一个**错误**的值反而会 403。

        分类只看**解析成功的业务信封**：有界信封请求会把非法响应转成 `SiteError`，
        所以传输错误、超时、非法/超大响应、5xx 一律 `unconfirmed`，
        绝不冒充「确定没发出去」。`CancelledError` 不在这里捕获，继续向上传播。

        `visibility` 只接受 `internal`、`link`、`public`；缺省、`None` 与空串归一为
        `internal`。其他类型或档位在发送请求前拒绝。
        """
        if visibility is None or visibility == "":
            visibility = DEFAULT_BLOG_VISIBILITY
        if not isinstance(visibility, str) or visibility not in BLOG_VISIBILITY_VALUES:
            raise ValueError("visibility 必须是 internal、link 或 public")

        body = {
            "title": title,
            "description": description,
            "content": content,
            # 未分类就是 null：站方把可空当「未分类」，这里不替人猜一个默认栏目。
            "category_id": category_id,
            "visibility": visibility,
        }
        try:
            _response, payload = await self._request_comment_envelope(
                "POST", _BLOGS_PATH, json_body=body
            )
        except SiteError:
            # 传输错误、超时、非法信封、响应过大都在这里：这次发布的结果不确定。
            # 不记 `error=`：站点/网络异常的文案可能带出一段上传正文，而这里无从判断。
            return BlogPublishResult(OUTCOME_UNCONFIRMED, OUTCOME_UNCONFIRMED)
        return self._classify_publish(payload)

    async def search_blog_titles(
        self, title: str, *, page: int = 1, per_page: int = 50
    ) -> BlogSearchPage:
        """按标题搜索文章列表（只读；§53.5，对账入口见 §7.3）。

        `title` 交给 `params=` 编码，不手拼 URL；走 `_request_comment_envelope` 那一档
        **有界**读取 —— `_request_envelope` 不保证响应字节有界，换它等于丢掉这道闸门。

        坏结构**必须失败**，不能过滤坏条目后伪装成空结果：空结果在本子域里是
        「没有正向凭证」，不是「未发布」（§2.3、§7.3）。
        """
        params = {
            "search": title,
            "search_fields": "title",
            "page": page,
            "per_page": per_page,
        }
        response, payload = await self._request_comment_envelope(
            "GET", _BLOGS_PATH, params=params
        )
        code = payload["code"]
        if code != 200:
            # 刻意不复用信封里的 `message`（同 `search_chat_users`）：错误文案可能把
            # 查询词原样回显，而对账查询串不进日志、也不该出现在异常文案里（§53.13）。
            raise self._error(
                code,
                f"code={code} http={int(response.status_code)}",
                _parse_retry_after(response) if code == 429 else None,
            )
        raw_items = payload.get("blogs")
        if not isinstance(raw_items, list):
            raise self._error(200, "malformed blog list")
        return BlogSearchPage(
            items=tuple(self._parse_search_item(item) for item in raw_items),
            has_next=self._blog_list_has_next(payload),
        )

    async def search_persona_blogs(
        self, username: str, *, page: int = 1, per_page: int = 50
    ) -> PersonaBlogPage:
        """按作者名搜索文章列表（画像采集的候选入口；设计 §4.1）。

        依据站方 `blog-bot.md` §9：列表接口支持 `search_fields=author`，**没有**
        专用 `author_id` 查询参数，所以先用站点给出的当前用户名取候选，再由调用方
        对 `author_id` 逐个精确核验；这里**不做**排除，因为搜索会命中同名作者。

        刻意**不传** `sort`：站方「其余一律按发布时间」是默认档，写死 `sort=updated`
        会把旧文当新文（设计 §4.1）。

        `username` 只在 `params=` 里编码，不手拼 URL；错误文案**不**复用信封里的
        `message`（作者名会被原样回显，而作者名不进日志、也不该出现在异常文案里，
        §53.13）。401 不重登：这是一次可降级的只读采集，会话恢复由 SSE 那条路负责。

        坏结构让**整页失败**（与 `search_blog_titles` 同款）：静默丢坏条目会把
        「查询不完整」伪装成「没有更多文章」，而候选完整度正是采样的判据。
        """
        _validate_positive_page(page, per_page)
        params = {
            "search": username,
            "search_fields": "author",
            "page": page,
            "per_page": per_page,
        }
        response, payload = await self._request_comment_envelope(
            "GET", _BLOGS_PATH, params=params
        )
        code = payload["code"]
        if code != 200:
            raise self._error(
                code,
                f"code={code} http={int(response.status_code)}",
                _parse_retry_after(response) if code == 429 else None,
            )
        raw_items = payload.get("blogs")
        if not isinstance(raw_items, list):
            raise self._error(200, "malformed blog list")
        return PersonaBlogPage(
            items=tuple(self._parse_persona_item(item) for item in raw_items),
            has_next=self._blog_list_has_next(payload),
        )

    async def fetch_persona_blog(self, blog_id: str) -> PersonaBlogDetail:
        """读取一篇带作者身份的博客详情（画像采集用；设计 §4.1）。

        `id` 不是合法 UUID 时抛 `ValueError` 且**不发请求**（与 `fetch_blog_context`
        同款）。详情里的 `author_id` 必须存在且非空：核验不了身份的文章不能当成本人
        作品，缺字段按**响应形状不可用**处理（抛 `SiteError`），由调用方跳过该候选。

        正文缺失（None）不是协议错误：被删除、无权限或形状不符都会走到这里，
        返回 `content=None` 让调用方继续找后面的候选。401/403/404 一律按 `SiteError`
        抛出，不在这一层重登或重试。
        """
        normalized = normalize_uuid(blog_id)
        if normalized is None:
            raise ValueError("文章 id 不是 UUID")
        response, payload = await self._request_comment_envelope(
            "GET", f"{_BLOGS_PATH}/{normalized}"
        )
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)
        blog = payload.get("blog")
        if not isinstance(blog, Mapping):
            raise self._error(200, "malformed blog response")
        detail_id = normalize_uuid(blog.get("id"))
        author_id = blog.get("author_id")
        if (
            detail_id != normalized
            or not isinstance(author_id, str)
            or not author_id
        ):
            raise self._error(200, "malformed blog response")
        title = blog.get("title")
        content = blog.get("content")
        created_at = blog.get("created_at")
        return PersonaBlogDetail(
            blog_id=normalized,
            author_id=author_id,
            title=title if isinstance(title, str) else "",
            content=content if isinstance(content, str) else None,
            created_at=created_at if isinstance(created_at, str) else "",
        )

    def _parse_persona_item(self, item: object) -> PersonaBlogItem:
        """解析作者搜索候选的一项；缺 `id` / `author_id` 让整页失败。

        少了这两个字段就核验不了身份，跳过坏条目等于把「查不全」伪装成「没有」。
        `created_at` 只用于展示，形状不对退化成空串，不影响谁有资格成为候选。
        """
        if not isinstance(item, Mapping):
            raise self._error(200, "malformed blog item")
        blog_id = normalize_uuid(item.get("id"))
        author_id = item.get("author_id")
        if blog_id is None or not isinstance(author_id, str) or not author_id:
            raise self._error(200, "malformed blog item")
        created_at = item.get("created_at")
        return PersonaBlogItem(
            blog_id=blog_id,
            author_id=author_id,
            created_at=created_at if isinstance(created_at, str) else "",
        )

    def _classify_publish(self, payload: Mapping[str, Any]) -> BlogPublishResult:
        """按业务信封给一次发布分类（§53.5 的判定边界）。

        - `code == 200` 且 `blog_id` 是合法 UUID → `published`；缺 id 或 id 非法 →
          `unconfirmed`：文章**可能**已经建出来了，没有凭证就不能说它没发出去。
        - `message` 不是字符串 → 这不是本站认识的 `apiErr` 形状（chat-bot.md §7.2 记过
          同一个键位可以放对象），认不出就不敢说是确定拒绝。
        - 429 → `rate_limited`；其余 4xx → `rejected`：站方的发布顺序把登录、禁言、
          权限、校验、日限额全放在**建文之前**，所以 4xx 一定是「没建文就拒绝」。
        - 5xx 与其余码 → `unconfirmed`：服务端可能建了文才回错。
        """
        code = payload["code"]
        if code == 200:
            normalized = normalize_uuid(payload.get("blog_id"))
            if normalized is None:
                return BlogPublishResult(OUTCOME_UNCONFIRMED, OUTCOME_UNCONFIRMED, code=code)
            return BlogPublishResult(
                OUTCOME_PUBLISHED, OUTCOME_PUBLISHED, blog_id=normalized, code=code
            )
        message = payload.get("message")
        if not isinstance(message, str):
            return BlogPublishResult(OUTCOME_UNCONFIRMED, OUTCOME_UNCONFIRMED, code=code)
        if code == 429:
            return BlogPublishResult(OUTCOME_RATE_LIMITED, OUTCOME_RATE_LIMITED, code=code)
        if 400 <= code < 500:
            return BlogPublishResult(OUTCOME_REJECTED, OUTCOME_REJECTED, code=code)
        return BlogPublishResult(OUTCOME_UNCONFIRMED, OUTCOME_UNCONFIRMED, code=code)

    def _parse_search_item(self, item: object) -> BlogSearchItem:
        """解析列表里的一项；任何一处不完整都抛 SiteError，不跳过、不补默认值。

        对账要靠 `author_id` 与标题做精确判定，所以缺字段、类型不对、id 不是 UUID
        都必须让**整页失败**（调用方会把它当作「查询不完整」并保持 `unconfirmed`）。
        """
        if not isinstance(item, Mapping):
            raise self._error(200, "malformed blog item")
        blog_id = normalize_uuid(item.get("id"))
        title = item.get("title")
        author_id = item.get("author_id")
        if (
            blog_id is None
            or not isinstance(title, str)
            or not isinstance(author_id, str)
            or not author_id
        ):
            raise self._error(200, "malformed blog item")
        return BlogSearchItem(blog_id=blog_id, title=title, author_id=author_id)

    @staticmethod
    def _blog_list_has_next(payload: Mapping[str, Any]) -> bool:
        """列表还有没有下一页；认不出的形状一律当作「没有下一页」。

        上游把分页放在 `pagination.has_next`；顶层 `has_next` / `hasNext` 也接受，
        因为这两处在站内其他接口里出现过。都认不出时停在这一页 —— 对账方另有
        「页数上限」和「候选超限即不确认」两道保守闸门，猜错方向只会少查、不会误认。
        """
        pagination = payload.get("pagination")
        if isinstance(pagination, Mapping):
            value = pagination.get("has_next")
            if isinstance(value, bool):
                return value
        for key in ("has_next", "hasNext"):
            value = payload.get(key)
            if isinstance(value, bool):
                return value
        return False

    async def fetch_clipboard(self, clip_id: str) -> Clipboard:
        """读取一篇云剪贴板的正文（内容引用语法 §三）。

        站点要求**登录且 Core 以上**：私有剪贴板只有作者本人（与站长）取得到，
        其他人拿到 403——这在评论区是常见情形而不是故障，由调用方降级成
        `[剪贴板 <ID> 加载失败]`。

        与 `fetch_image` 同款：401 不重新登录、不重试。引用取不回只是一次降级，
        不值得为它多一次登录；真正的会话失效由 SSE 那条路负责恢复。
        """
        normalized = _content_id(clip_id, CLIPBOARD_ID_LEN, kind="clipboard")
        payload = await self._call("GET", f"{_CLIPBOARD_PREFIX}/{normalized}")
        clip = Clipboard.from_payload(payload)
        if clip is None:
            raise self._error(200, "malformed clipboard response")
        return clip

    async def fetch_vote(self, vote_id: str) -> Vote:
        """读取一个投票的标题、选项与票数（内容引用语法 §三）。

        同样要求登录且 Core 以上。投票是**只读**的：这里只取数据，
        不会替机器人投票——站点把投票做成可交互组件，机器人没有那个身份。
        """
        normalized = _content_id(vote_id, VOTE_ID_LEN, kind="vote")
        payload = await self._call("GET", f"{_VOTES_PREFIX}/{normalized}")
        vote = Vote.from_payload(payload)
        if vote is None:
            raise self._error(200, "malformed vote response")
        return vote

    async def search_chat_users(self, query: str) -> tuple[ChatUserSummary, ...]:
        """按用户名搜索可见用户（§44；`chat-bot.md` §9.1 的 `GET /api/chat/users`）。

        只读的一次查询：固定 `limit=30&offset=0`，**不创建私聊频道**——上游把这条接口
        介绍成「主动私聊的第一步」，但这里只需要它的稳定用户 ID，发私聊不在职责里。

        上游只文档化了这条路径本身，**没有文档化响应形状**，所以解析按宽容口径来（R22）：
        顶层数组，或 `code == 200` 信封下 `users` / `data` / `items` / `results` 里的数组
        都接受；单条坏条目逐个丢掉；认不出的容器一律返回空元组（fail-closed，绝不猜）。
        429、网络错误与非法响应抛 `SiteError`，由调用方统一吞掉；调用方按**可降级失败**
        处理它，不得让它影响聊天或评论。

        提交的 `q`、返回的 username 与 id **不进日志**：本方法自己不出声，底层只可能按
        既有的 `site.network_error` / `site.session_expired` 记异常的**类型名**。
        """
        if not _is_searchable_username(query):
            # 形态不可能有匹配结果，也不该把任意文本拼进查询串：不发请求。
            return ()
        await self.ensure_session()
        params = {"q": query, "limit": _USER_SEARCH_LIMIT, "offset": _USER_SEARCH_OFFSET}
        status, payload, retry_after = await self._request_authenticated_json(
            _CHAT_USERS_PATH, params=params
        )
        code = payload.get("code") if isinstance(payload, Mapping) else None
        if isinstance(code, int) and not isinstance(code, bool) and code == 401:
            # 会话失效：与 fetch_notifications 同款，只重登一次再试一次。
            await self._relogin()
            status, payload, retry_after = await self._request_authenticated_json(
                _CHAT_USERS_PATH, params=params
            )
            code = payload.get("code") if isinstance(payload, Mapping) else None
        if isinstance(code, int) and not isinstance(code, bool) and code != 200:
            # 刻意不复用信封里的 `message`：这条接口的错误文案可能把查询词原样回显，
            # 而查询词不进日志、也不该出现在异常文案里（§44、§51）。只报 code 与 HTTP 状态。
            raise self._error(
                code, f"code={code} http={status}", retry_after if code == 429 else None
            )
        raw_items = _user_items(payload)
        if raw_items is None:
            return ()
        summaries: list[ChatUserSummary] = []
        for item in raw_items:
            summary = ChatUserSummary.from_dict(item)
            if not summary.id or not summary.username:
                # 缺字段的条目做不了身份校验，逐个丢掉（§44 的「缺字段 → 可降级失败」）。
                continue
            summaries.append(summary)
        return tuple(summaries)

    async def fetch_notifications(
        self, *, page: int, unread_only: bool = True
    ) -> NotificationPage:
        """读取登录用户的通知分页，并容错解析通知条目。"""
        await self.ensure_session()
        params = {"page": page, "unread_only": str(bool(unread_only)).lower()}
        response, payload = await self._request_comment_envelope(
            "GET", _NOTIFICATIONS_PATH, params=params
        )
        if payload.get("code") == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope(
                "GET", _NOTIFICATIONS_PATH, params=params
            )
        if payload.get("code") != 200:
            raise self._error_from_payload(response, payload)
        raw = payload.get("notifications")
        notifications: list[CommentNotification] = []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                try:
                    notifications.append(CommentNotification.from_dict(item))
                except ValueError:
                    continue
        raw_page = payload.get("page", page)
        raw_pages = payload.get("pages", 1)
        return NotificationPage(
            notifications=tuple(notifications),
            page=int(raw_page) if isinstance(raw_page, int) and not isinstance(raw_page, bool) else page,
            pages=int(raw_pages) if isinstance(raw_pages, int) and not isinstance(raw_pages, bool) else 1,
            has_next=bool(payload.get("hasNext", False)),
            unread_count=(
                int(payload.get("unreadCount"))
                if isinstance(payload.get("unreadCount"), int)
                and not isinstance(payload.get("unreadCount"), bool)
                else 0
            ),
        )

    async def mark_notification_read(self, notification_id: str) -> None:
        """标记单条通知已读；错误按站内信封传播。"""
        if not isinstance(notification_id, str) or not notification_id:
            raise ValueError("通知 id 缺失")
        await self.ensure_session()
        path = f"{_NOTIFICATIONS_PATH}/{notification_id}/read"
        response, payload = await self._request_comment_envelope(
            "POST", path
        )
        if payload.get("code") == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope(
                "POST", path
            )
        if payload.get("code") != 200:
            raise self._error_from_payload(response, payload)

    async def post_comment(
        self, blog_id: str, content: str, *, parent_id: str
    ) -> CommentNode | None:
        """发布评论回复；成功判据为信封 code=200，评论对象位于 comment。"""
        normalized_blog = normalize_uuid(blog_id)
        normalized_parent = normalize_uuid(parent_id)
        if normalized_blog is None or normalized_parent is None:
            raise ValueError("文章 id 或父评论 id 不是 UUID")
        await self.ensure_session()
        body = {"content": content, "parent_id": normalized_parent}
        path = f"{_COMMENTS_PREFIX}/{normalized_blog}/comments"
        response, payload = await self._request_comment_envelope(
            "POST", path, json_body=body
        )
        if payload.get("code") == 401:
            await self._relogin()
            response, payload = await self._request_comment_envelope(
                "POST", path, json_body=body
            )
        if payload.get("code") != 200:
            raise self._error_from_payload(response, payload)
        raw = payload.get("comment")
        if not isinstance(raw, Mapping):
            return None
        try:
            return CommentNode.from_dict(raw, max_nodes=self._max_tree_nodes)
        except CommentTreeTooLarge:
            raise self._error(200, "comment_tree_too_large")
        except ValueError:
            return None

    async def _request_spider_json(self, path: str) -> object:
        """读取 spider 响应（裸 JSON），严格施加原始字节上限；一律带会话 Cookie。

        spider 系列已不是匿名读口：需 core+ 登录（`comment-bot.md` §6.2 / §6.3）。
        """
        headers = {"Accept": "application/json"}
        headers.update(self._cookie_headers())
        try:
            async with self._require_client().stream(
                "GET", path, headers=headers
            ) as response:
                status = response.status_code
                raw = await self._bounded_response_bytes(response)
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc
        if status != 200:
            raise self._error(status, f"http={status}")
        try:
            import json

            return json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise self._error(status, "malformed response") from exc

    async def _request_authenticated_json(
        self, path: str, *, params: Any = None
    ) -> tuple[int, object, float | None]:
        """带 Cookie 拉一次 JSON 并原样交回载荷（**不要求**信封），供形状未文档化的接口用。

        与 `_request_spider_json` 的差别：把 HTTP 状态与响应头里的 `Retry-After`
        一并带回来，让调用方能按**信封 code**（而不是 HTTP 状态）判成败。
        字节上限与网络错误映射都复用既有机制。
        """
        headers: dict[str, str] = {"Accept": "application/json"}
        headers.update(self._cookie_headers())
        try:
            async with self._require_client().stream(
                "GET", path, headers=headers, params=params
            ) as response:
                status = int(response.status_code)
                retry_after = _parse_retry_after(response)
                raw = await self._bounded_response_bytes(response)
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise self._error(status, "malformed response") from exc
        return status, payload, retry_after

    async def _request_comment_envelope(
        self,
        method: str,
        path: str,
        *,
        params: Any = None,
        json_body: Any = None,
    ) -> tuple[httpx.Response, Mapping[str, Any]]:
        """评论站内接口的有界信封请求；一律带会话 Cookie。

        评论侧没有匿名读口：读与写都要求 core+ 登录（`comment-bot.md` §6）。
        """
        headers = {"Accept": "application/json"}
        headers.update(self._cookie_headers())
        try:
            async with self._require_client().stream(
                method, path, headers=headers, params=params, json=json_body
            ) as response:
                raw = await self._bounded_response_bytes(response)
                status = response.status_code
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc
        try:
            import json

            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise self._error(status, "malformed envelope") from exc
        if not isinstance(payload, Mapping):
            raise self._error(status, "malformed envelope")
        code = payload.get("code")
        if isinstance(code, bool) or not isinstance(code, int):
            raise self._error(status, "malformed envelope")
        return response, payload

    async def _bounded_response_bytes(self, response: httpx.Response) -> bytes:
        """流式累计响应字节，超过上限立即抛出稳定 SiteError。"""
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > self._max_response_bytes:
                raise self._error(response.status_code, "response_too_large")
            chunks.append(chunk)
        return b"".join(chunks)

    async def fetch_image(self, url: str, *, max_bytes: int) -> bytes:
        """取回一条消息附带的图片原始字节（INTERFACES §7）。

        只允许与 `base_url` **完全同源**（scheme + host + 有效端口）的地址。站点给的是
        相对路径 `/api/images/<id>/raw`，用 `urljoin` 解析；一旦允许「照站点给的 url
        带着 Cookie 去 GET」，任何能让站点返回任意 url 的路径都会变成凭据外泄通道。
        跨源直接拒绝，**不发出任何请求**。

        字节上限在**流式累计过程中**执行：超限立即放弃，不读完整个响应。
        本方法**不写任何日志**（URL 不得进日志），失败原因由调用方以稳定字段记录。
        401 不重新登录、不重试：取图失败只是一次降级，不值得为它多一次登录。
        """
        base = urllib.parse.urlsplit(self._base_url)
        target = urllib.parse.urljoin(self._base_url + "/", url)
        parsed = urllib.parse.urlsplit(target)
        if not self._same_origin(base, parsed):
            raise ImageFetchError("host_not_allowed")

        headers: dict[str, str] = {"Accept": "image/*"}
        headers.update(self._cookie_headers())
        chunks: list[bytes] = []
        total = 0
        try:
            async with self._require_client().stream(
                "GET", target, headers=headers
            ) as response:
                if response.status_code != 200:
                    raise ImageFetchError("http", int(response.status_code))
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise ImageFetchError("too_large")
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise ImageFetchError("network") from exc

        data = b"".join(chunks)
        if not data:
            raise ImageFetchError("http", 200)
        return data

    @staticmethod
    def _same_origin(
        base: urllib.parse.SplitResult, target: urllib.parse.SplitResult
    ) -> bool:
        """两者是否同源。非 http/https 或端口非法一律判为不同源。"""
        if target.scheme not in ("http", "https"):
            return False
        if target.scheme != base.scheme or target.hostname != base.hostname:
            return False
        return _effective_port(target) == _effective_port(base)

    @asynccontextmanager
    async def open_stream(self, last_event_id: int | None = None) -> AsyncIterator[httpx.Response]:
        """打开 SSE 长连接；401 时重新登录并重试一次，其他非 200 抛 SiteError。

        成功时把响应交给调用方逐行消费，退出上下文时关闭连接。
        """
        retried = False
        while True:
            stream = self._require_client().stream(
                "GET",
                _STREAM_PATH,
                headers=self._stream_headers(last_event_id),
                timeout=self._stream_timeout(),
            )
            try:
                response = await stream.__aenter__()
            except httpx.HTTPError as exc:
                raise self._network_error(exc) from exc
            try:
                if response.status_code == 200:
                    yield response
                    return
                error = await self._stream_error(response)
            finally:
                await stream.__aexit__(None, None, None)

            if error.status == 401 and not retried:
                retried = True
                await self._relogin()
                continue
            raise error

    # --- 内部实现 ---

    async def _authenticate(self) -> Author:
        """真正发出登录请求并保存 Cookie；调用方需持有登录锁。"""
        response, payload = await self._request_envelope(
            "POST",
            _LOGIN_PATH,
            json_body={"username": self._username, "password": self._password},
        )
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)
        self._store_session_cookie(response)
        self._user = _parse_author(payload.get("user"))
        log_event(self._logger, logging.INFO, "site.login", status=payload["code"])
        return self._user

    async def _relogin(self) -> Author:
        """会话失效后的强制重登：先丢弃本地会话，避免单飞复检直接返回旧用户。"""
        log_event(self._logger, logging.INFO, "site.session_expired", status=401)
        self._user = None
        self._session_cookie = None
        return await self.login()

    async def _fetch_me(self) -> Author:
        """探活一次；非 200 抛 SiteError（401 由调用方处理）。"""
        payload = await self._call("GET", _ME_PATH)
        raw_user = payload.get("user")
        if isinstance(raw_user, Mapping):
            self._user = _parse_author(raw_user)
        if self._user is None:
            raise self._error(payload["code"], "user missing in envelope")
        return self._user

    def _store_session_cookie(self, response: httpx.Response) -> None:
        """保存 Set-Cookie 里的会话值并登记脱敏；不依赖 httpx 的 cookie jar。

        每次更新都**立即**登记：Cookie 会随登录轮换，而旧值在迟到返回的请求里
        仍可能出现，登记表因此只增不删（`SecretRegistry` 的语义）。
        """
        cookie = response.cookies.get(SESSION_COOKIE_NAME)
        if not cookie:
            return
        self._session_cookie = cookie
        self._register(cookie)
        if self._client is not None:
            # Cookie 已由显式请求头携带，清空 jar 以免两处来源互相覆盖。
            self._client.cookies.clear()

    def _register(self, value: str) -> None:
        """登记一个凭据；没有共享登记中心时退回「两处各写一遍」的兼容路径。"""
        if not value:
            return
        if self._registry is not None:
            self._registry.register(value)
            return
        self._redactor.add_secret(value)
        register_secret(value)

    def _parse_sent_message(self, payload: Mapping[str, Any], channel_id: str) -> ChatMessage | None:
        """取发消息接口的返回消息体；不是对象或解析失败都降级为 None。"""
        raw_message = payload.get("message")
        if not isinstance(raw_message, Mapping):
            log_event(self._logger, logging.WARNING, "site.post_no_body", channel_id=channel_id)
            return None
        try:
            return ChatMessage.from_dict(raw_message)
        except ValueError:
            log_event(self._logger, logging.WARNING, "site.post_bad_body", channel_id=channel_id)
            return None

    def _require_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("SiteClient 尚未 start()")
        return self._client

    def _error(self, status: int, message: str, retry_after: float | None = None) -> SiteError:
        """构造 SiteError；错误文案出站前统一脱敏。"""
        return SiteError(status, self._redactor.redact(message), retry_after)

    def _network_error(self, exc: httpx.HTTPError) -> SiteError:
        """传输层异常（含超时）统一映射为 SiteError(0, ...)。"""
        log_event(self._logger, logging.WARNING, "site.network_error", error=type(exc).__name__)
        return self._error(0, f"{type(exc).__name__}: {exc}")
    def _decode(self, response: httpx.Response) -> Mapping[str, Any]:
        """解析统一信封；JSON 非法、非对象或 code 非 int 一律 malformed。"""
        status = int(response.status_code)
        try:
            payload = response.json()
        except ValueError as exc:
            raise self._error(status, "malformed envelope") from exc
        if not isinstance(payload, Mapping):
            raise self._error(status, "malformed envelope")
        code = payload.get("code")
        if isinstance(code, bool) or not isinstance(code, int):
            raise self._error(status, "malformed envelope")
        return payload

    def _error_from_payload(self, response: httpx.Response, payload: Mapping[str, Any]) -> SiteError:
        """按信封 code 构造错误；429 时附带 Retry-After 的秒数。"""
        code = payload["code"]
        message = payload.get("message")
        if not isinstance(message, str) or not message:
            message = f"code={code} http={int(response.status_code)}"
        retry_after = _parse_retry_after(response) if code == 429 else None
        next_seq = _strict_int(payload.get("next_seq"))
        if next_seq is not None and next_seq < 0:
            next_seq = None
        raw_retryable = payload.get("retryable")
        retryable = raw_retryable if isinstance(raw_retryable, bool) else None
        return SiteError(
            code,
            self._redactor.redact(message),
            retry_after,
            error_code=_generation_token(payload.get("error")),
            next_seq=next_seq,
            generation_status=_generation_token(payload.get("status")),
            retryable=retryable,
        )

    async def _request_envelope(
        self, method: str, path: str, *, params: Any = None, json_body: Any = None
    ) -> tuple[httpx.Response, Mapping[str, Any]]:
        """发一次带 Cookie 的请求并解析信封；网络错误抛 SiteError(0, ...)。"""
        headers: dict[str, str] = {"Accept": "application/json"}
        headers.update(self._cookie_headers())
        try:
            response = await self._require_client().request(
                method, path, headers=headers, params=params, json=json_body
            )
        except httpx.HTTPError as exc:
            raise self._network_error(exc) from exc
        return response, self._decode(response)

    async def _call(
        self, method: str, path: str, *, params: Any = None, json_body: Any = None
    ) -> Mapping[str, Any]:
        """请求并在 `code != 200` 时抛 SiteError，返回信封载荷。"""
        response, payload = await self._request_envelope(
            method, path, params=params, json_body=json_body
        )
        if payload["code"] != 200:
            raise self._error_from_payload(response, payload)
        return payload

    async def _stream_error(self, response: httpx.Response) -> SiteError:
        """非 200 的 SSE 响应：尽量按信封取 message，取不到就退回 HTTP 状态码。"""
        await response.aread()
        try:
            payload = self._decode(response)
        except SiteError as exc:
            return exc
        return self._error_from_payload(response, payload)

    def _cookie_headers(self) -> dict[str, str]:
        """显式 Cookie 头；未登录时为空。"""
        if not self._session_cookie:
            return {}
        return {"Cookie": f"{SESSION_COOKIE_NAME}={self._session_cookie}"}

    def _stream_timeout(self) -> httpx.Timeout:
        """SSE 专用超时：只有读侧放宽，连接/写入/池仍沿用普通 timeout。"""
        return httpx.Timeout(
            connect=self._timeout,
            read=STREAM_READ_TIMEOUT_SECONDS,
            write=self._timeout,
            pool=self._timeout,
        )

    def _stream_headers(self, last_event_id: int | None) -> dict[str, str]:
        """SSE 请求头：Accept 必须声明事件流，断线补齐靠 Last-Event-ID。"""
        headers: dict[str, str] = {"Accept": "text/event-stream"}
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        headers.update(self._cookie_headers())
        return headers
