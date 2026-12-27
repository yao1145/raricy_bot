"""配置加载与校验。

非敏感配置来自 YAML；密钥只从环境变量读取，绝不写入配置文件。
所有配置对象都是 frozen dataclass，加载完成后不再变化。
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import math
import os
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

from . import stickers
from . import texts
from .capabilities import (
    CAPABILITY_BY_FEATURE,
    IMPLEMENTED_FEATURES,
    SHAPE_SINGLE,
    SOURCE_MCP,
)
from .submission_records import DEFAULT_MAX_UPLOAD_BYTES

# 默认配置文件路径；可被环境变量 BOT_CONFIG_PATH 覆盖。
DEFAULT_CONFIG_PATH: str = "./config.yaml"

# 配置文件大小硬上限（1 MiB）。是代码常量而不是 YAML 项：必须在解析配置之前就能判定。
MAX_CONFIG_BYTES: int = 1024 * 1024

# 站点图床的单图硬上限（10 MiB）。来源：raricy.com src/lib/image-upload.ts 的
# MAX_IMAGE_SIZE。配得比它更大的话站点根本不会给出那么大的图，只会掩盖意图。
MAX_IMAGE_BYTES: int = 10 * 1024 * 1024

# 自动提取披露里条目 ID 的保守宽度（`UM-` 加九位十进制）。codec 的规范是六位，
# 多算三位只是把配置校验卡得更早；计数器真的涨过九位时由 `app.py` 那一侧的兜底接住。
WORST_CASE_MEMORY_ID: str = "UM-999999999"

# 密钥环境变量名。
USERNAME_ENV: str = "RARICY_USERNAME"
PASSWORD_ENV: str = "RARICY_PASSWORD"
LLM_API_KEY_ENV: str = "LLM_API_KEY"
# 图像生成的独立密钥环境变量名（默认值；可由 image_generation.api_key_env 覆盖）。
# 刻意**不回退**到 LLM_API_KEY：两套凭据属于不同供应商与账单，串用会让
# 「图像功能总开关」变成「把文本密钥顺手发出去」的开关。
IMAGE_API_KEY_ENV: str = "IMAGE_API_KEY"
# Logos 用户投稿 OAuth 应用凭据环境变量名（INTERFACES §64、D-171）。
OAUTH_CLIENT_ID_ENV: str = "LOGOS_OAUTH_CLIENT_ID"
OAUTH_CLIENT_SECRET_ENV: str = "LOGOS_OAUTH_CLIENT_SECRET"

# 独立图像服务的默认地址（设计 §3）；兼容网关地址必须由部署配置显式覆盖。
DEFAULT_IMAGE_BASE_URL: str = "https://api.openai.com/v1"

# 输出位图格式与质量的取值：上游按模型支持范围校验，这里只钉住已核对的枚举，
# 写错一个词应该在启动期失败，而不是等某次生成才以 400 收场。
IMAGE_OUTPUT_FORMATS: tuple[str, ...] = ("png", "jpeg", "webp")
IMAGE_QUALITIES: tuple[str, ...] = ("low", "medium", "high", "auto")

# `size` 形如 `1024x1024`；宽松解析会让 "1024*1024" 这类写法留到上游才报错。
_IMAGE_SIZE_RE = re.compile(r"^[1-9][0-9]{1,4}x[1-9][0-9]{1,4}$")

# 画像草稿与问卷展示的固定开销（字符数）：草稿编号、推测依据、"确认 / 修改一次 / 取消" 说明、
# 五道题的题号与提示。运行期的真实检查在 `persona/controller.py` 里按**实际文本长度**做
# （超限的那一次展示不发送、保留待办）；这里只用它做启动期交叉校验，保证一个合法配置
# 不会让草稿整条装不进一条回复。
_PERSONA_RENDER_OVERHEAD_CHARS: int = 400


# ConfigError 的机器可读分类：`KIND_MISSING` 只表示**还没填**（草稿可以接受、
# 正式配置必须拒绝），其余一律是取值/格式/跨字段问题（草稿也必须拒绝）。
KIND_MISSING: str = "missing"
KIND_INVALID: str = "invalid"


class ConfigError(Exception):
    """配置缺失、格式非法或取值越界。

    `field`（配置路径，如 `model.model`）与 `kind` 是给调用方的机器可读信息：
    Launcher 的草稿校验要能区分「这一项还没填」与「这一项填错了」，而不能去
    匹配错误文案（设计 §6.2）。
    """

    def __init__(
        self, message: str, *, field: str | None = None, kind: str = KIND_INVALID
    ) -> None:
        super().__init__(message)
        self.field = field
        self.kind = kind


@dataclass(frozen=True)
class McpBindingConfig:
    """一个 feature 允许调用的 MCP 工具。"""

    server: str
    tool: str


# 池规模的代码常量：下限保证「轮换」有意义，上限防止一个配置错误就拉起几十个子进程。
POOL_MIN_SLOTS: int = 2
POOL_MAX_SLOTS: int = 16

# 知识库容量的代码常量硬上限（INTERFACES §23.1）。它们不是 YAML 里可改的项：
# 上限的作用是让「配置写错一个零」变成启动失败，而不是把进程拖垮。
KB_MAX_FILES: int = 20000
KB_MAX_FILE_BYTES: int = 8 * 1024 * 1024
KB_MAX_TOTAL_BYTES: int = 512 * 1024 * 1024
KB_MAX_CHUNK_CHARS: int = 20000
KB_MAX_TOP_K: int = 10
KB_MAX_CONTEXT_TOKENS: int = 32000
KB_MAX_REFRESH_SECONDS: int = 86400

# 首版锁死的两处：密钥注入的目标变量名与选择策略。
POOL_CHILD_ENV: str = "EXA_API_KEY"
POOL_STRATEGY: str = "round_robin"

# 定时发文的任务档位（设计 §4.1）。`must` 到点必发起，`maybe` 按 probability 掷骰。
TIER_MUST: str = "must"
TIER_MAYBE: str = "maybe"

# 本地日预算的硬边界（设计 §9）。站方自己是 20 篇/账号，本地这个数只约束本机器人
# 记录的投递，配得再大也绕不过站方日限，只会让「发到一半被 429 拦住」更容易发生。
BLOG_MAX_POSTS_PER_DAY_MIN: int = 1
BLOG_MAX_POSTS_PER_DAY_MAX: int = 5

# 表情包合集：首版只支持站点 "14" 素材目录（设计 §4.3）。其它取值需要新的合集语义，
# 在加载期直接失败，而不是留到运行期把 token 发给一个对不上的合集。
STICKER_COLLECTION: str = "14"

# 调度点字面量：严格的 00:00 .. 23:59。`24:00`、`9:00`、`09:00:00` 都不是合法写法 ——
# 宽松解析会让「09:00」与「9:00」两个写法指向同一分钟而彼此看不出重复。
_SCHEDULE_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


@dataclass(frozen=True)
class McpAccountPoolConfig:
    """Exa 授权密钥池配置（INTERFACES §22.1）。

    **只保存环境变量名，永远不保存 Key 值**：真实值只在 Provider 构造时从宿主环境读取，
    因此 repr(配置)、异常消息和日志里都不可能带出密钥。
    """

    child_env: str = POOL_CHILD_ENV
    host_envs: tuple[str, ...] = ()
    strategy: str = POOL_STRATEGY
    rate_limit_cooldown_seconds: float = 60.0
    transient_cooldown_seconds: float = 30.0
    quota_cooldown_seconds: float = 21600.0


@dataclass(frozen=True)
class McpServerConfig:
    """MCP 服务器配置；值只包含非敏感配置，不保存解析后的密钥。"""

    name: str
    enabled: bool = True
    transport: str = "stdio"
    command: str = ""
    args: tuple[str, ...] = ()
    env_from: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    # 非空时该服务器是多 Key 池（INTERFACES §22.4）；与 env_from 互斥。
    account_pool: McpAccountPoolConfig | None = None
    # 以下三项只属于 transport="sse"（远程服务器，没有子进程）。
    # `url` 是 SSE 端点；`bearer_env` 是**宿主环境变量名**，值是 Bearer 令牌。
    url: str = ""
    bearer_env: str = ""
    # 长连接的读侧超时：站点 SSE 的既有教训是它绝不能继承普通请求超时，
    # 否则任何安静期都会把连接掐断重连。SDK 默认 300s，显式写进配置。
    stream_read_timeout_seconds: float = 300.0


@dataclass(frozen=True)
class McpFeatureConfig:
    """面向产品功能的 MCP 白名单与资源限制。"""

    name: str
    enabled: bool = True
    bindings: tuple[McpBindingConfig, ...] = ()
    result_count: int = 5
    result_item_token_limit: int = 3000
    history_item_token_limit: int = 500
    max_query_chars: int = 500
    max_tool_calls_per_turn: int = 1
    max_concurrency: int = 1
    min_interval_seconds: float = 2.0


@dataclass(frozen=True)
class McpConfig:
    """MCP 总开关、服务器和 feature 配置；默认完全关闭。"""

    enabled: bool = False
    connect_timeout_seconds: float = 10.0
    call_timeout_seconds: float = 20.0
    reconnect_base_seconds: float = 3.0
    reconnect_max_seconds: float = 60.0
    servers: dict[str, McpServerConfig] = field(default_factory=dict)
    features: dict[str, McpFeatureConfig] = field(default_factory=dict)


@dataclass(frozen=True)
class SiteConfig:
    """站点接口配置。"""

    base_url: str
    request_timeout_seconds: float = 20.0


@dataclass(frozen=True)
class ModelConfig:
    """模型服务配置。"""

    base_url: str
    model: str
    temperature: float = 0.4
    timeout_seconds: float = 45.0
    max_output_tokens: int = 600
    # 图片输入：默认关闭。配的模型未必支持视觉，开启而模型不支持时每一轮带图的消息
    # 都会以 400 失败并回一条失败提示；默认关闭让既有部署升级后行为逐字节不变。
    vision_enabled: bool = False
    # 单张图的下载期硬上限（字节）。默认 5 MiB：base64 后约 6.7 MiB，
    # 在 concurrency=3 时峰值可控。
    max_image_bytes: int = 5 * 1024 * 1024


@dataclass(frozen=True)
class BehaviorConfig:
    """行为与配额配置。"""

    context_turns: int = 10
    context_input_tokens: int = 8000
    max_input_chars: int = 8000
    # 站点创建时间为 UTC+8 墙上时间；超过此年龄的候选消息静默跳过。
    message_max_age_seconds: int = 10800
    # 引用博客正文的长度上限。默认值与 comments.article_max_chars 相同，但**是两个键**：
    # 聊天模型与评论模型未必是同一个，两边各自可调。
    quoted_blog_max_chars: int = 1000
    # 单条内容引用（`[@<ID>]`）展开出来的字符上限：剪贴板正文上限 5 万字、
    # 投票选项同理，都属于**别人写的**内容，不给上限就等于让一条十个字的消息
    # 变成几十万字的外送正文。它同时是**消息与评论正文**展开时的总预算
    # （博客正文与文章正文的总预算另有其键，见上一条与 comments.article_max_chars）。
    # 默认 2000 与站点在聊天/评论里的截断口径一致。
    content_ref_max_chars: int = 2000
    max_output_chars: int = 5000
    # 聊天回复是否走站点的生成任务接口分块流式展示（§7.8）。关闭或站点不支持时
    # 保持一次性发送；本地假模型没有流式能力时仍可按最终文本分块展示。
    streaming_enabled: bool = False
    concurrency: int = 3
    queue_size: int = 50
    minute_attempt_limit: int = 100
    daily_normal_limit: int = 7950
    daily_absolute_limit: int = 8000
    notice_cooldown_seconds: int = 300
    reconnect_base_seconds: float = 3.0
    reconnect_max_seconds: float = 60.0
    ready_probe_seconds: float = 300.0
    rate_limit_wait_seconds: float = 60.0


@dataclass(frozen=True)
class OpsConfig:
    """运维接口配置。"""

    host: str = "0.0.0.0"
    port: int = 8080


@dataclass(frozen=True)
class CommentConfig:
    """博客评论机器人配置；默认关闭以保持现有部署行为。"""

    enabled: bool = False
    recent_poll_seconds: int = 30
    notification_poll_seconds: int = 15
    notification_max_pages: int = 5
    queue_size: int = 50
    concurrency: int = 1
    context_turns: int = 10
    context_input_tokens: int = 8000
    article_max_chars: int = 1000
    # 一轮评论回复最多交给模型几张图：附件与两处正文里的 `[@10位]` 引用共用这一个
    # 名额池。0 合法，等于评论侧不取图（`model.vision_enabled` 仍可整体关掉视觉）。
    max_images_per_reply: int = 3
    max_output_chars: int = 5000
    max_response_bytes: int = 8388608
    max_tree_nodes: int = 10000
    unmatched_attempt_limit: int = 5
    minute_attempt_limit: int = 20
    daily_reply_limit: int = 7950
    daily_absolute_limit: int = 8000
    article_cooldown_seconds: int = 5
    conversation_retention_seconds: int = 2592000
    dedupe_retention_seconds: int = 7776000
    retry_base_seconds: int = 5
    retry_max_seconds: int = 300
    server_backoff_seconds: int = 3600


@dataclass(frozen=True)
class KnowledgeBaseConfig:
    """本地 Markdown 知识库配置（INTERFACES §23.1）；默认关闭。

    `auto_tool_enabled` 是「普通聊天由模型按需调用」的部署开关，与 `enabled` 分开放：
    它只多给普通聊天一个工具，不改变 `/kb`、访问门与目录的任何事实。默认关闭，因此
    既有部署升级后逐字节保持原有的显式 `/kb` 模式。
    """

    enabled: bool = False
    auto_tool_enabled: bool = False
    root_dir: str = "./knowledge"
    access_mode: str = "allowlist"
    allowed_channel_kinds: tuple[str, ...] = ("dm",)
    allowed_user_ids: tuple[str, ...] = ()
    refresh_seconds: int = 60
    max_files: int = 2000
    max_file_bytes: int = 1048576
    max_total_bytes: int = 67108864
    chunk_chars: int = 2400
    chunk_overlap_chars: int = 200
    top_k: int = 6
    max_context_tokens: int = 4000


@dataclass(frozen=True)
class MemoryConfig:
    """长期记忆（全局记忆 Beta）配置（INTERFACES §26.1）；默认关闭。

    所有字段都可由 YAML 覆盖：本节没有「代码常量」。
    """

    enabled: bool = False
    access_mode: str = "allowlist"       # "allowlist" | "all"
    allow_user_list: tuple[str, ...] = ()
    admin_user_list: tuple[str, ...] = ()
    root_dir: str = "./data/memory"
    refresh_seconds: int = 10
    queue_size: int = 20
    max_common_entries_per_scope: int = 64
    max_private_entries_per_user: int = 32
    max_candidates: int = 128
    max_entry_chars: int = 500
    max_file_bytes: int = 262144
    max_operations: int = 512
    # 记忆自己的 token 上限（§33 的分组上限，两个都是「先给记忆封顶」的意思）：
    # 共同记忆（all_user 与 lobby）**合计**一份，私有记忆各一份；超上限的条目整条跳过，
    # 不会截断，也不会改变整轮预算（behavior/comments 的 context_input_tokens）的账目。
    common_context_tokens: int = 800
    private_context_tokens: int = 800
    # 公开个人记忆（§39；公开设计 §9）：第三类记忆的三个旋钮 —— 单个 owner 的公开条目上限、
    # 一轮最多选入的 owner 数、`memory_public_personal` 分组的渲染上限。
    max_public_entries_per_user: int = 8
    max_public_subjects_per_turn: int = 4
    public_personal_context_tokens: int = 600
    writer_context_tokens: int = 2000
    writer_timeout_seconds: float = 15.0
    auto_capture_available: bool = False


@dataclass(frozen=True)
class PersonaConfig:
    """用户画像配置（设计 §12、USER_PERSONA_DESIGN §12）；默认关闭。

    画像与旧个人记忆共用同一个 `MemoryService` 与同一份 `memory.root_dir`（设计 §8），
    因此这里**没有** `root_dir`、`queue_size` 之类的存储项：目录由服务派生，命令队列沿用
    `memory.queue_size`。启用画像不会打开旧记忆的任何开关（`memory.enabled` 保持原值）。

    `auto_update_available` 是部署级开关：为假时送达后的自动更新一次都不启动，用户侧
    `/persona on` 仍可开启私有使用与公开，只是不再收集新证据。
    `max_model_calls` 是一次流程（阅读 + 5 题 + 草稿 + 一次修改）共用的模型调用上限；
    `workflow_ttl_seconds` 是待办流程的无操作过期时间；`update_messages` /
    `min_update_seconds` / `max_updates_per_day` 是送达后自动更新的三个节流旋钮。
    """

    enabled: bool = False
    auto_update_available: bool = True
    blog_pages: int = 10
    message_pages: int = 10
    writer_context_tokens: int = 12000
    writer_timeout_seconds: float = 45.0
    max_model_calls: int = 12
    max_paragraph_chars: int = 500
    workflow_ttl_seconds: int = 86400
    update_messages: int = 10
    min_update_seconds: int = 1800
    max_updates_per_day: int = 6


@dataclass(frozen=True)
class BlogTaskConfig:
    """一个定时发文任务的静态事实（设计 §4.1）。

    `prompt` 与 `drafts_dir` 恰好有一个非 None —— 两个都给或都不给在加载期就是错误。
    `drafts_dir` 已按配置文件所在目录解析成绝对路径，运行期不再依赖当前工作目录。
    栏目归任务，不归稿件：`Draft` 里没有栏目字段。
    """

    name: str
    tier: str
    schedule: tuple[str, ...]
    category_id: int | None = None
    probability: float | None = None
    prompt: str | None = None
    drafts_dir: str | None = None
    # 为 true 时该任务到点先尝试抽用户投稿；无稿时退回任务自身的 drafts_dir / prompt（D-173）。
    prefer_submissions: bool = False


@dataclass(frozen=True)
class BlogConfig:
    """定时发文配置（设计 §4）；默认关闭以保持现有部署行为。"""

    enabled: bool = False
    max_posts_per_day: int = 2
    tasks: tuple[BlogTaskConfig, ...] = ()


@dataclass(frozen=True)
class SubmissionConfig:
    """Logos 用户投稿 Web 子系统配置（INTERFACES §64）；默认关闭。

    OAuth 凭据只来自环境变量，绝不写入 YAML；`storage_dir` 已按配置文件所在目录解析。
    """

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8081
    public_origin: str = "https://logos.raricy.com"
    storage_dir: str = "./data/submissions"
    session_ttl_seconds: int = 604800
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    oauth_timeout_seconds: float = 15.0
    oauth_client_id: str = field(default="", repr=False)
    oauth_client_secret: str = field(default="", repr=False)

    @property
    def redirect_uri(self) -> str:
        """登记到 OAuth 应用的精确回调地址。"""
        return self.public_origin + "/oauth/callback"

    @property
    def files_dir(self) -> str:
        """改写后 `.md` 文件的保存目录（抽中或发布后仍保留）。"""
        return os.path.join(self.storage_dir, "files")

    @property
    def tmp_dir(self) -> str:
        """解析 `.doc` 等临时工作目录的根（必须在可写持久卷内，不能用 /tmp）。"""
        return os.path.join(self.storage_dir, "tmp")


@dataclass(frozen=True)
class StickerEntryConfig:
    """一个表情条目：规范名（写进出站 token）与别名（只做查表键）。

    别名永远不会被写进出站 token，只用来把模型可能写出的同义说法精确映射回规范名，
    因此它对字符集没有名称那样的硬要求；真正的约束在加载期校验里（设计 §4.3）。
    """

    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class StickerConfig:
    """表情包出站规范化配置（设计 §4.3）；默认关闭以保持现有部署行为。"""

    enabled: bool = False
    collection: str = STICKER_COLLECTION
    entries: tuple[StickerEntryConfig, ...] = ()


@dataclass(frozen=True)
class ImageGenerationConfig:
    """独立图像生成/编辑配置（设计 §3）；默认关闭。

    与文本模型完全独立：自己的地址、密钥、超时与并发额度。`api_key_env` 只保存
    **环境变量名**，永远不保存密钥值；真实值只在构造
    `images.provider.ImageProvider` 时从宿主环境读取，因此 repr、日志与异常文案里
    都不可能带出密钥。
    """

    enabled: bool = False
    base_url: str = DEFAULT_IMAGE_BASE_URL
    # 启用前必须填写账号实际可用的 GPT Image 模型；关闭时允许为空。
    model: str = ""
    api_key_env: str = IMAGE_API_KEY_ENV
    timeout_seconds: float = 180.0
    size: str = "1024x1024"
    quality: str = "low"
    output_format: str = "webp"
    output_compression: int = 80
    # 单张编辑参考图上限，与文本视觉配置独立；不得超过站点图床的单文件上限。
    max_reference_bytes: int = 5242880
    concurrency: int = 2
    queue_size: int = 10


@dataclass(frozen=True)
class Secrets:
    """密钥集合；repr 必须脱敏。"""

    username: str
    password: str
    llm_api_key: str
    # 图像生成独立密钥（可为空）。加在末位并带默认值：所有既有构造与相等比较
    # 保持逐字节兼容，未配置图像功能的部署不需要改动任何调用点。
    image_api_key: str = ""
    # 投稿站 OAuth 凭据：只从环境变量读入，默认空串不影响既有构造；repr 由下方自定义方法统一脱敏。
    oauth_client_id: str = field(default="", repr=False)
    oauth_client_secret: str = field(default="", repr=False)

    def __repr__(self) -> str:
        return (
            f"Secrets(username={self.username!r}, password='[redacted]', "
            f"llm_api_key='[redacted]', image_api_key='[redacted]')"
        )


@dataclass(frozen=True)
class StorageConfig:
    """存储与容量治理参数（D-20 / D-23）。"""

    db_path: str = "./data/bot.db"
    lobby_thread_retention_seconds: int = 604800
    cleanup_interval_seconds: int = 3600
    send_attempt_retention_seconds: int = 172800
    max_dm_channels: int = 10000
    sqlite_soft_limit_bytes: int = 134217728
    wal_journal_limit_bytes: int = 16777216


@dataclass(frozen=True)
class ArchiveConfig:
    """永久错误归档配置（INTERFACES §2）；默认关闭，部署验收时显式开启。

    刻意**没有** `retention_days` / `max_files` 这类自动删除项：能按时间或数量
    删除旧分片的策略，就不是「永久保留」。单条事件与安全堆栈的大小上限由代码强制。
    """

    enabled: bool = False
    # 相对配置文件所在目录解析；必须是独立目录，不得与知识库、记忆或草稿目录重叠。
    directory: str = "./logs/errors"
    # 单个分片的目标上限；到量就换片，旧分片一个都不删。
    segment_max_bytes: int = 10 * 1024 * 1024
    # WARNING 与选定 INFO 的最长批量同步间隔；ERROR/CRITICAL 每条单独同步。
    fsync_interval_seconds: float = 5.0
    # 剩余空间低于此值就告警（stderr 与宿主监控双路可见）。
    disk_warning_free_bytes: int = 2 * 1024 * 1024 * 1024


@dataclass(frozen=True)
class Config:
    """完整配置；不含 Cookie，也不含任何消息正文。"""

    site: SiteConfig
    model: ModelConfig
    behavior: BehaviorConfig
    storage: StorageConfig
    ops: OpsConfig
    log_level: str
    system_prompt: str
    system_prompt_sha256: str
    secrets: Secrets
    comments: CommentConfig = field(default_factory=CommentConfig)
    mcp: McpConfig = field(default_factory=McpConfig)
    knowledge_base: KnowledgeBaseConfig = field(default_factory=KnowledgeBaseConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    persona: PersonaConfig = field(default_factory=PersonaConfig)
    blog: BlogConfig = field(default_factory=BlogConfig)
    stickers: StickerConfig = field(default_factory=StickerConfig)
    image_generation: ImageGenerationConfig = field(default_factory=ImageGenerationConfig)
    log_archive: ArchiveConfig = field(default_factory=ArchiveConfig)
    submissions: SubmissionConfig = field(default_factory=SubmissionConfig)

    @property
    def db_path(self) -> str:
        """兼容别名，保留一个版本；新代码用 `config.storage.db_path`。"""
        return self.storage.db_path


def default_config_path(env: Mapping[str, str] | None = None) -> str:
    """返回默认配置文件路径：BOT_CONFIG_PATH 优先，否则 ./config.yaml。"""
    source = os.environ if env is None else env
    return source.get("BOT_CONFIG_PATH") or DEFAULT_CONFIG_PATH


def load_config(path: str | None = None, env: Mapping[str, str] | None = None) -> Config:
    """加载并校验配置；任何问题都以 ConfigError 抛出。

    只做两件事：按 CLI 的路径优先级解析文件路径并从环境变量取凭据。字段解析与
    校验全部交给 `parse_config()`，Launcher 走同一个入口（设计 §6.1）。
    """
    source = os.environ if env is None else env
    resolved = path if path is not None else default_config_path(source)
    raw = read_config_yaml(resolved)
    # 稿库与归档的相对路径以**配置文件所在目录**为基准：它与 `--config` 指的是同一处，
    # 也因此在容器里换了工作目录、或在别处启动进程时都不会指到另一个目录去。
    config_dir = os.path.dirname(os.path.abspath(resolved))
    return parse_config(
        raw,
        config_dir=config_dir,
        secrets=Secrets(
            username=_secret(source, USERNAME_ENV),
            password=_secret(source, PASSWORD_ENV),
            llm_api_key=_secret(source, LLM_API_KEY_ENV),
            # 图像密钥只在功能启用时才必需（由 parse_config 的 enabled 分支判定），
            # 因此这里读到什么就是什么，缺省为空串，不额外要求宿主提供。
            image_api_key=_optional_secret(source, _image_api_key_env(raw)),
            oauth_client_id=_optional_secret(source, OAUTH_CLIENT_ID_ENV),
            oauth_client_secret=_optional_secret(source, OAUTH_CLIENT_SECRET_ENV),
        ),
    )


def read_config_yaml(path: str) -> dict[str, Any]:
    """有界读取并解析配置文件；超限、非 UTF-8、顶层非映射都以 ConfigError 抛出。"""
    return _read_yaml(path)


def parse_config(
    raw: Mapping[str, Any], *, config_dir: str, secrets: Secrets
) -> Config:
    """把**非敏感映射**解析成冻结的 `Config`；凭据由调用方组合后传入。

    这是 GUI 与 CLI 共享的唯一校验入口（设计 §6.1）：字段默认值、跨字段限制与
    URL 安全策略都只有这一份。`config_dir` 是相对路径（稿库、归档目录）的基准，
    Launcher 传档案目录，CLI 传配置文件所在目录。
    """
    site_raw = _section(raw, "site")
    model_raw = _section(raw, "model")
    behavior_raw = _section(raw, "behavior")
    ops_raw = _section(raw, "ops")
    storage_raw = _section(raw, "storage")
    logging_raw = _section(raw, "logging")
    mcp = _mcp(_section(raw, "mcp"))

    site = SiteConfig(
        base_url=_base_url(site_raw, "site"),
        request_timeout_seconds=_positive_number(
            site_raw, "request_timeout_seconds", "site", 20.0
        ),
    )
    model = ModelConfig(
        base_url=_base_url(model_raw, "model"),
        model=_required_text(model_raw, "model", "model.model"),
        temperature=_temperature(model_raw),
        timeout_seconds=_positive_number(model_raw, "timeout_seconds", "model", 45.0),
        max_output_tokens=_positive_int(model_raw, "max_output_tokens", "model", 600),
        vision_enabled=_bool_flag(model_raw, "vision_enabled", "model", False),
        max_image_bytes=_max_image_bytes(model_raw),
    )
    behavior = _behavior(behavior_raw)
    storage = _storage(storage_raw)
    ops = OpsConfig(
        host=_ops_host(ops_raw),
        port=_ops_port(ops_raw),
    )
    comments = _comments(_section(raw, "comments"))
    knowledge_base = _knowledge_base(_section(raw, "knowledge_base"), behavior)
    memory = _memory(
        _section(raw, "memory"), behavior, comments, knowledge_base, storage
    )
    # 画像与记忆共用存储根目录与门禁配置（设计 §8、§12），因此解析顺序排在记忆之后。
    persona = _persona(
        _section(raw, "persona"), behavior, knowledge_base, storage, memory
    )
    # 稿库的相对路径以调用方给的基准目录解析（CLI 传配置文件所在目录、
    # Launcher 传档案目录），不随进程的工作目录漂移。
    blog = _blog(_section(raw, "blog"), config_dir)
    submissions = _submissions(
        _section(raw, "submissions"),
        config_dir,
        blog=blog,
        ops=ops,
        secrets=secrets,
        foreign_dirs={
            "storage_db": storage.db_path,
            "knowledge_base": knowledge_base.root_dir,
            "memory": memory.root_dir,
            **{
                f"blog_drafts[{task.name}]": task.drafts_dir or ""
                for task in blog.tasks
            },
        },
    )
    stickers_cfg = _stickers(_section(raw, "stickers"))
    image_generation = _image_generation(_section(raw, "image_generation"), secrets)
    # 归档目录同样以配置文件所在目录为基准，并在这里就检查它与知识库、记忆、
    # 稿库互不重叠（计划 §5.2）：写错一个路径不该等到运行期才发现。
    log_archive = _archive(
        logging_raw,
        config_dir,
        foreign_dirs={
            "knowledge_base": knowledge_base.root_dir,
            "memory": memory.root_dir,
            "storage": os.path.dirname(os.path.abspath(storage.db_path)),
            **{
                f"blog_drafts[{task.name}]": task.drafts_dir or ""
                for task in blog.tasks
            },
        },
    )
    system_prompt = _required_text(raw, "system_prompt", "system_prompt")

    return Config(
        site=site,
        model=model,
        behavior=behavior,
        storage=storage,
        ops=ops,
        log_level=_log_level(logging_raw),
        system_prompt=system_prompt,
        system_prompt_sha256=hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12],
        secrets=secrets,
        comments=comments,
        mcp=mcp,
        knowledge_base=knowledge_base,
        memory=memory,
        persona=persona,
        blog=blog,
        stickers=stickers_cfg,
        image_generation=image_generation,
        log_archive=log_archive,
        submissions=submissions,
    )


def _archive(
    container: Mapping[str, Any],
    base_dir: str,
    *,
    foreign_dirs: Mapping[str, str],
) -> ArchiveConfig:
    """解析 `logging.archive`；缺省关闭，启用时路径与其它持久目录互不重叠。

    重叠是**拒绝配置**而不是警告：归档目录按设计只增不减，一旦它就是知识库或
    记忆所在的那棵树，长期增长会直接威胁那些数据的可用空间，事后没人能分清
    哪些文件属于归档、哪些属于数据。

    但这条检查**只在启用时**执行。归档关闭时它没有任何风险，却会误伤旧配置：
    `storage.db_path: ./bot.db`（数据库就放在配置目录里）是很常见的旧写法，
    它会让默认的 `./logs/errors` 落在同一个目录下 —— 一个从不写盘的归档不该
    因此让机器人起不来（计划 §5.2「旧配置保持可加载」）。
    """
    raw = container.get("archive", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ConfigError("配置 logging.archive 必须是映射")
    enabled = _bool_flag(raw, "enabled", "logging.archive", False)
    directory = _text_with_default(raw, "directory", "logging.archive", "./logs/errors")
    # 相对路径以配置文件所在目录为基准：容器里换工作目录、或在别处启动进程时
    # 都指到同一处（与稿库同一约定）。
    resolved = directory if os.path.isabs(directory) else os.path.join(base_dir, directory)
    resolved = os.path.normpath(resolved)
    if enabled:
        _reject_overlapping_dirs(resolved, foreign_dirs)
    return ArchiveConfig(
        enabled=enabled,
        directory=resolved,
        segment_max_bytes=_positive_int(
            raw, "segment_max_bytes", "logging.archive", 10 * 1024 * 1024
        ),
        fsync_interval_seconds=_positive_number(
            raw, "fsync_interval_seconds", "logging.archive", 5.0
        ),
        disk_warning_free_bytes=_positive_int(
            raw, "disk_warning_free_bytes", "logging.archive", 2 * 1024 * 1024 * 1024
        ),
    )


def _reject_overlapping_dirs(directory: str, foreign_dirs: Mapping[str, str]) -> None:
    """归档目录不得与其它持久目录相同或互相包含。

    判定前先 `realpath`：路径里带符号链接时，`logs -> /app/data` 这样的写法会让
    「互不重叠」的字符串检查失效。归档目录本身还不存在是正常的，realpath 会就地
    解析已存在的那部分。
    """
    target = os.path.realpath(os.path.abspath(directory))
    for name, foreign in foreign_dirs.items():
        if not foreign:
            continue
        other = os.path.realpath(os.path.abspath(foreign))
        if os.path.normcase(target) == os.path.normcase(other):
            raise ConfigError(f"配置 logging.archive.directory 不得与 {name} 目录相同")
        if _path_contains(other, target) or _path_contains(target, other):
            raise ConfigError(f"配置 logging.archive.directory 不得与 {name} 目录重叠")


def _read_yaml(path: str) -> dict[str, Any]:
    """有界读取 YAML 文件并保证顶层是映射；空文件视为空映射。

    上限是**代码常量**（`MAX_CONFIG_BYTES`），不是 YAML 里可改的项 ——
    它必须在解析配置之前就能判定。因此按字节读 `MAX_CONFIG_BYTES + 1`，
    多出来的那个字节只用来判断「超限了」。
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件：{path}") from exc

    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(
            f"配置文件超过 {MAX_CONFIG_BYTES} 字节上限：{path}"
        )

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"配置文件不是 UTF-8 文本：{path}") from exc

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"配置文件不是合法的 YAML：{path}") from exc

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("配置文件顶层必须是映射")
    return data


def _section(raw: Mapping[str, Any], name: str) -> dict[str, Any]:
    """取出一个顶层小节；缺失视为空小节，类型不对则报错。"""
    value = raw.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"配置小节 {name} 必须是映射")
    return value


def _required_text(container: Mapping[str, Any], key: str, path: str) -> str:
    """取必填文本；缺失或全为空白则报错。path 是用于报错的完整配置路径。"""
    value = container.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if value is None or (isinstance(value, str) and not value.strip()):
        # 只有「没有这一项」或「空白」才算还没填；类型写错是取值问题（D-124）。
        raise ConfigError(f"缺少必填配置 {path}", field=path, kind=KIND_MISSING)
    raise ConfigError(f"配置 {path} 必须是文本", field=path)


def _log_level(container: Mapping[str, Any]) -> str:
    """日志级别：必须是 `logging` 已知的级别名（大小写不敏感）。

    它会原样交给 `logging.Handler.setLevel`，写错一个字母的后果是进程在启动阶段
    抛 `ValueError`；这里提前判掉，错误就落在字段上（D-124 的 kind=invalid）。
    """
    value = _text_with_default(container, "level", "logging", "INFO")
    if value.upper() not in logging.getLevelNamesMapping():
        raise ConfigError(
            f"配置 logging.level 不是已知的日志级别：{value}", field="logging.level"
        )
    return value


def _text_with_default(
    container: Mapping[str, Any], key: str, where: str, default: str
) -> str:
    """取可选文本；缺失用默认值，类型不对或全为空白则报错。"""
    value = container.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"配置 {where}.{key} 必须是非空字符串")
    return value


def _base_url(container: Mapping[str, Any], where: str) -> str:
    """取 base_url，去尾斜杠并校验传输安全（计划 §3.4）。

    三件事必须同时成立，缺一条就不是「地址写错了」而是**凭据会明文出海**：

    - 非回环地址只允许 https。站点侧带会话 Cookie，模型侧带 API Key，
      普通 HTTP 会把两者连同正文一起交给链路上的任何人。
    - URL 里不得带 userinfo。`https://key@host/` 形式的凭据会原样出现在异常
      文案、`httpx` 错误与重定向历史里，而我们登记脱敏的是「配置里的那个 Key」，
      不是「用户随手拼进 URL 的另一个串」。
    - URL 里不得带 query 或 fragment。它们对 base_url 毫无意义，却是一处
      可以把任意文本塞进请求目标、进而进到日志与错误信息里的通道。

    本机开发的 http 例外必须**显式**打开（`allow_plain_http: true`），默认关闭，
    且**只对回环地址生效**：公网明文不是"配置项"，它是凭据与正文在链路上裸奔，
    没有哪种"我确实知道自己在做什么"能让它变成可以接受的选项。
    """
    value = _required_text(container, "base_url", f"{where}.base_url")
    cleaned = value.rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(
            f"配置 {where}.base_url 必须是 http/https 地址",
            field=f"{where}.base_url",
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(
            f"配置 {where}.base_url 不得包含用户名或密码",
            field=f"{where}.base_url",
        )
    if parsed.query or parsed.fragment:
        raise ConfigError(
            f"配置 {where}.base_url 不得包含查询串或片段",
            field=f"{where}.base_url",
        )
    if parsed.scheme != "https":
        if not _is_loopback_host(parsed.hostname):
            # 非回环地址无条件要求 https：开关也不放行（见上面的说明）。
            raise ConfigError(
                f"配置 {where}.base_url 对非本机地址必须是 https",
                field=f"{where}.base_url",
            )
        if not _plain_http_allowed(container, where):
            raise ConfigError(
                f"配置 {where}.base_url 使用 http 需要显式设置 "
                f"{where}.allow_plain_http: true（仅回环地址可用）"
            )
    return cleaned


def _plain_http_allowed(container: Mapping[str, Any], where: str) -> bool:
    """显式打开的本机 http 例外；缺省关闭，且只对回环地址有意义。"""
    return _bool_flag(container, "allow_plain_http", f"{where}", False)


def _is_loopback_host(host: str | None) -> bool:
    """主机名是否是回环地址；解析不出来的名字一律当公网处理。"""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _number(value: Any, where: str, key: str) -> float:
    """校验并转换数值；布尔与字符串都不算数值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"配置 {where}.{key} 必须是数字")
    return float(value)


def _positive_number(
    container: Mapping[str, Any], key: str, where: str, default: float
) -> float:
    """取正浮点数配置。"""
    number = _number(container.get(key, default), where, key)
    if number <= 0:
        raise ConfigError(f"配置 {where}.{key} 必须大于 0")
    return number


def _positive_int(container: Mapping[str, Any], key: str, where: str, default: int) -> int:
    """取不小于 1 的整数配置。"""
    value = container.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"配置 {where}.{key} 必须是整数")
    if value < 1:
        raise ConfigError(f"配置 {where}.{key} 必须大于等于 1")
    return value


def _temperature(container: Mapping[str, Any]) -> float:
    """取温度配置，合法区间 [0, 2]。"""
    value = _number(container.get("temperature", 0.4), "model", "temperature")
    if not 0 <= value <= 2:
        raise ConfigError(
            "配置 model.temperature 必须在 0 到 2 之间",
            field="model.temperature",
        )
    return value


def _bool_flag(
    container: Mapping[str, Any], key: str, where: str, default: bool
) -> bool:
    """取布尔开关；缺失用默认值，非布尔（含 "true" 这类字符串）一律报错。"""
    value = container.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"配置 {where}.{key} 必须是 true 或 false")
    return value


def _max_image_bytes(container: Mapping[str, Any]) -> int:
    """单图字节上限：正整数且不超过站点图床的 10 MiB 硬上限。"""
    value = _positive_int(container, "max_image_bytes", "model", 5 * 1024 * 1024)
    if value > MAX_IMAGE_BYTES:
        raise ConfigError(f"配置 model.max_image_bytes 不得超过 {MAX_IMAGE_BYTES}")
    return value


def _behavior(container: Mapping[str, Any]) -> BehaviorConfig:
    """构造行为配置，整数字段一律要求 >= 1。"""
    context_turns = _positive_int(container, "context_turns", "behavior", 10)
    context_input_tokens = _positive_int(container, "context_input_tokens", "behavior", 8000)
    max_input_chars = _positive_int(container, "max_input_chars", "behavior", 8000)
    message_max_age_seconds = _positive_int(
        container, "message_max_age_seconds", "behavior", 10800
    )
    quoted_blog_max_chars = _positive_int(
        container, "quoted_blog_max_chars", "behavior", 1000
    )
    content_ref_max_chars = _positive_int(
        container, "content_ref_max_chars", "behavior", 2000
    )
    max_output_chars = _positive_int(container, "max_output_chars", "behavior", 5000)
    streaming_enabled = _bool_flag(container, "streaming_enabled", "behavior", False)
    concurrency = _positive_int(container, "concurrency", "behavior", 3)
    queue_size = _positive_int(container, "queue_size", "behavior", 50)
    minute_attempt_limit = _positive_int(container, "minute_attempt_limit", "behavior", 100)
    daily_normal_limit = _positive_int(container, "daily_normal_limit", "behavior", 7950)
    daily_absolute_limit = _positive_int(container, "daily_absolute_limit", "behavior", 8000)
    notice_cooldown_seconds = _positive_int(container, "notice_cooldown_seconds", "behavior", 300)

    if daily_normal_limit >= daily_absolute_limit:
        raise ConfigError("配置 behavior.daily_normal_limit 必须小于 daily_absolute_limit")

    return BehaviorConfig(
        context_turns=context_turns,
        context_input_tokens=context_input_tokens,
        max_input_chars=max_input_chars,
        message_max_age_seconds=message_max_age_seconds,
        quoted_blog_max_chars=quoted_blog_max_chars,
        content_ref_max_chars=content_ref_max_chars,
        max_output_chars=max_output_chars,
        streaming_enabled=streaming_enabled,
        concurrency=concurrency,
        queue_size=queue_size,
        minute_attempt_limit=minute_attempt_limit,
        daily_normal_limit=daily_normal_limit,
        daily_absolute_limit=daily_absolute_limit,
        notice_cooldown_seconds=notice_cooldown_seconds,
        reconnect_base_seconds=_number(
            container.get("reconnect_base_seconds", 3.0), "behavior", "reconnect_base_seconds"
        ),
        reconnect_max_seconds=_number(
            container.get("reconnect_max_seconds", 60.0), "behavior", "reconnect_max_seconds"
        ),
        ready_probe_seconds=_number(
            container.get("ready_probe_seconds", 300.0), "behavior", "ready_probe_seconds"
        ),
        rate_limit_wait_seconds=_number(
            container.get("rate_limit_wait_seconds", 60.0), "behavior", "rate_limit_wait_seconds"
        ),
    )


def _storage(container: Mapping[str, Any]) -> StorageConfig:
    """构造存储配置：整数字段一律为正整数，并校验字段间的关系。"""
    lobby_thread_retention_seconds = _positive_int(
        container, "lobby_thread_retention_seconds", "storage", 604800
    )
    cleanup_interval_seconds = _positive_int(
        container, "cleanup_interval_seconds", "storage", 3600
    )
    send_attempt_retention_seconds = _positive_int(
        container, "send_attempt_retention_seconds", "storage", 172800
    )
    max_dm_channels = _positive_int(container, "max_dm_channels", "storage", 10000)
    sqlite_soft_limit_bytes = _positive_int(
        container, "sqlite_soft_limit_bytes", "storage", 134217728
    )
    wal_journal_limit_bytes = _positive_int(
        container, "wal_journal_limit_bytes", "storage", 16777216
    )

    if cleanup_interval_seconds > lobby_thread_retention_seconds:
        raise ConfigError(
            "配置 storage.cleanup_interval_seconds 不能大于"
            " lobby_thread_retention_seconds"
        )
    if send_attempt_retention_seconds < 86400:
        # 至少要覆盖滚动 24 小时的配额窗口
        raise ConfigError("配置 storage.send_attempt_retention_seconds 不能小于 86400")
    if wal_journal_limit_bytes >= sqlite_soft_limit_bytes:
        raise ConfigError(
            "配置 storage.wal_journal_limit_bytes 必须小于 sqlite_soft_limit_bytes"
        )

    return StorageConfig(
        db_path=_text_with_default(container, "db_path", "storage", "./data/bot.db"),
        lobby_thread_retention_seconds=lobby_thread_retention_seconds,
        cleanup_interval_seconds=cleanup_interval_seconds,
        send_attempt_retention_seconds=send_attempt_retention_seconds,
        max_dm_channels=max_dm_channels,
        sqlite_soft_limit_bytes=sqlite_soft_limit_bytes,
        wal_journal_limit_bytes=wal_journal_limit_bytes,
    )


def _comments(container: Mapping[str, Any]) -> CommentConfig:
    """构造评论配置并执行设计文档中的交叉校验。"""
    enabled = container.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("配置 comments.enabled 必须是布尔值")

    def integer(key: str, default: int) -> int:
        return _positive_int(container, key, "comments", default)

    def non_negative_integer(key: str, default: int) -> int:
        """取不小于 0 的整数：0 在这里是有意义的值（评论侧不取图）。"""
        value = container.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"配置 comments.{key} 必须是整数")
        if value < 0:
            raise ConfigError(f"配置 comments.{key} 不能为负数")
        return value

    recent_poll_seconds = integer("recent_poll_seconds", 30)
    notification_poll_seconds = integer("notification_poll_seconds", 15)
    notification_max_pages = integer("notification_max_pages", 5)
    queue_size = integer("queue_size", 50)
    concurrency = integer("concurrency", 1)
    context_turns = integer("context_turns", 10)
    context_input_tokens = integer("context_input_tokens", 8000)
    article_max_chars = integer("article_max_chars", 1000)
    max_images_per_reply = non_negative_integer("max_images_per_reply", 3)
    max_output_chars = integer("max_output_chars", 5000)
    max_response_bytes = integer("max_response_bytes", 8 * 1024 * 1024)
    max_tree_nodes = integer("max_tree_nodes", 10000)
    unmatched_attempt_limit = integer("unmatched_attempt_limit", 5)
    minute_attempt_limit = integer("minute_attempt_limit", 20)
    daily_reply_limit = integer("daily_reply_limit", 7950)
    daily_absolute_limit = integer("daily_absolute_limit", 8000)
    article_cooldown_seconds = integer("article_cooldown_seconds", 5)
    conversation_retention_seconds = integer("conversation_retention_seconds", 2592000)
    dedupe_retention_seconds = integer("dedupe_retention_seconds", 7776000)
    retry_base_seconds = integer("retry_base_seconds", 5)
    retry_max_seconds = integer("retry_max_seconds", 300)
    server_backoff_seconds = integer("server_backoff_seconds", 3600)

    if concurrency != 1:
        raise ConfigError("配置 comments.concurrency 首版必须为 1")
    if not daily_reply_limit < daily_absolute_limit <= 8000:
        raise ConfigError(
            "配置 comments.daily_reply_limit 必须小于 daily_absolute_limit 且不大于 8000"
        )
    if max_output_chars > 5000:
        raise ConfigError("配置 comments.max_output_chars 不能大于 5000")
    if max_response_bytes > 8 * 1024 * 1024:
        raise ConfigError("配置 comments.max_response_bytes 不能大于 8 MiB")
    if max_tree_nodes > 10000:
        raise ConfigError("配置 comments.max_tree_nodes 不能大于 10000")
    if conversation_retention_seconds > dedupe_retention_seconds:
        raise ConfigError(
            "配置 comments.conversation_retention_seconds 不能大于 dedupe_retention_seconds"
        )
    if retry_base_seconds > retry_max_seconds:
        raise ConfigError("配置 comments.retry_base_seconds 不能大于 retry_max_seconds")

    return CommentConfig(
        enabled=enabled,
        recent_poll_seconds=recent_poll_seconds,
        notification_poll_seconds=notification_poll_seconds,
        notification_max_pages=notification_max_pages,
        queue_size=queue_size,
        concurrency=concurrency,
        context_turns=context_turns,
        context_input_tokens=context_input_tokens,
        article_max_chars=article_max_chars,
        max_images_per_reply=max_images_per_reply,
        max_output_chars=max_output_chars,
        max_response_bytes=max_response_bytes,
        max_tree_nodes=max_tree_nodes,
        unmatched_attempt_limit=unmatched_attempt_limit,
        minute_attempt_limit=minute_attempt_limit,
        daily_reply_limit=daily_reply_limit,
        daily_absolute_limit=daily_absolute_limit,
        article_cooldown_seconds=article_cooldown_seconds,
        conversation_retention_seconds=conversation_retention_seconds,
        dedupe_retention_seconds=dedupe_retention_seconds,
        retry_base_seconds=retry_base_seconds,
        retry_max_seconds=retry_max_seconds,
        server_backoff_seconds=server_backoff_seconds,
    )


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# 疑似秘密的环境变量名片段。`APP_ID` 是后补的：Wolfram 的 WOLFRAM_APP_ID 不含
# KEY/TOKEN/SECRET 字样，却能通过 `env:` 明文写进 YAML —— 而 `env:` 的值从不会注册进
# Redactor，写进去就是一个永远不会被脱敏的秘密。
_SECRET_ENV_PARTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "COOKIE", "APP_ID")

# 传输方式。stdio = 启动子进程；sse = 连接远程 HTTP+SSE 端点（MCP 2024-11-05 传输）。
TRANSPORT_STDIO = "stdio"
TRANSPORT_SSE = "sse"


def _mcp(container: Mapping[str, Any]) -> McpConfig:
    """构造 MCP 配置；不解析或保存环境变量中的密钥值。"""
    enabled = _bool_flag(container, "enabled", "mcp", False)
    connect_timeout = _positive_number(
        container, "connect_timeout_seconds", "mcp", 10.0
    )
    call_timeout = _positive_number(container, "call_timeout_seconds", "mcp", 20.0)
    reconnect_base = _positive_number(
        container, "reconnect_base_seconds", "mcp", 3.0
    )
    reconnect_max = _positive_number(container, "reconnect_max_seconds", "mcp", 60.0)
    if reconnect_base > reconnect_max:
        raise ConfigError(
            "配置 mcp.reconnect_base_seconds 不能大于 reconnect_max_seconds"
        )

    raw_servers = container.get("servers", {})
    if not isinstance(raw_servers, dict):
        raise ConfigError("配置 mcp.servers 必须是映射")
    servers: dict[str, McpServerConfig] = {}
    for raw_name, raw_value in raw_servers.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ConfigError("配置 mcp.servers 的服务器名必须是非空字符串")
        name = raw_name.strip()
        if name in servers:
            raise ConfigError(f"配置 mcp.servers 重复服务器：{name}")
        if not isinstance(raw_value, dict):
            raise ConfigError(f"配置 mcp.servers.{name} 必须是映射")
        server_enabled = _bool_flag(raw_value, "enabled", f"mcp.servers.{name}", True)
        raw_transport = raw_value.get("transport", "stdio")
        if not isinstance(raw_transport, str) or raw_transport.strip().lower() not in (
            TRANSPORT_STDIO,
            TRANSPORT_SSE,
        ):
            raise ConfigError(
                f"配置 mcp.servers.{name}.transport 只能是 {TRANSPORT_STDIO} 或 {TRANSPORT_SSE}"
            )
        transport = raw_transport.strip().lower()
        if transport == TRANSPORT_SSE:
            servers[name] = _mcp_sse_server(
                raw_value, name, server_enabled, raw_transport
            )
            continue
        command = raw_value.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ConfigError(
                f"缺少必填配置 mcp.servers.{name}.command",
                field=f"mcp.servers.{name}.command",
                kind=KIND_MISSING,
            )
        # stdio 服务器不得带 SSE 字段：两套连接方式并存时谁生效取决于实现细节，
        # 直接拒绝，避免出现「以为在连远程、其实起的是子进程」的静默行为。
        _reject_server_fields(raw_value, name, ("url", "bearer_env", "stream_read_timeout_seconds"))
        args = _mcp_args(raw_value.get("args", []), name)
        env_from = _mcp_env_map(raw_value.get("env_from", {}), name, allow_secret=True)
        env = _mcp_env_map(raw_value.get("env", {}), name, allow_secret=False)
        overlap = set(env_from) & set(env)
        if overlap:
            raise ConfigError(
                f"配置 mcp.servers.{name} 的环境变量不能同时出现在 env_from 与 env"
            )
        account_pool = _mcp_account_pool(raw_value, name, env_from)
        servers[name] = McpServerConfig(
            name=name,
            enabled=server_enabled,
            transport=TRANSPORT_STDIO,
            command=command.strip(),
            args=args,
            env_from=env_from,
            env=env,
            account_pool=account_pool,
        )

    raw_features = container.get("features", {})
    if not isinstance(raw_features, dict):
        raise ConfigError("配置 mcp.features 必须是映射")
    features: dict[str, McpFeatureConfig] = {}
    for raw_name, raw_value in raw_features.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ConfigError("配置 mcp.features 的名称必须是非空字符串")
        name = raw_name.strip()
        if name in features:
            raise ConfigError(f"配置 mcp.features 重复 feature：{name}")
        if not isinstance(raw_value, dict):
            raise ConfigError(f"配置 mcp.features.{name} 必须是映射")
        features[name] = _mcp_feature(raw_value, name, servers)

    return McpConfig(
        enabled=enabled,
        connect_timeout_seconds=connect_timeout,
        call_timeout_seconds=call_timeout,
        reconnect_base_seconds=reconnect_base,
        reconnect_max_seconds=reconnect_max,
        servers=servers,
        features=features,
    )


def _reject_server_fields(
    raw: Mapping[str, Any], name: str, forbidden: tuple[str, ...]
) -> None:
    """拒绝不属于当前传输的字段；出现即配置错误，不静默忽略。"""
    for field in forbidden:
        if field in raw:
            raise ConfigError(
                f"配置 mcp.servers.{name} 的 {field} 不适用于当前 transport"
            )


def _mcp_sse_server(
    raw: Mapping[str, Any], name: str, enabled: bool, transport: str
) -> McpServerConfig:
    """解析远程 SSE 服务器：只保存环境变量名，不读也不存它的值。

    `bearer_env` 是**宿主环境变量名**；值只在构造 Provider 时读取并登记进 Redactor，
    与 `env_from` 是同一条「密钥不进 YAML」的红线。
    """
    # 远程服务器没有子进程，因此子进程字段一律非法。
    _reject_server_fields(
        raw,
        name,
        ("command", "args", "env", "env_from", "account_pool"),
    )
    url = raw.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ConfigError(
            f"缺少必填配置 mcp.servers.{name}.url",
            field=f"mcp.servers.{name}.url",
            kind=KIND_MISSING,
        )
    url = url.strip()
    if not url.lower().startswith("https://"):
        # Bearer 令牌会随每个请求发出，明文 http 等于把它交给链路上的任何人。
        raise ConfigError(f"配置 mcp.servers.{name}.url 必须是 https 地址")
    bearer_env = raw.get("bearer_env")
    if not isinstance(bearer_env, str) or not _ENV_NAME_RE.match(bearer_env.strip()):
        raise ConfigError(f"配置 mcp.servers.{name}.bearer_env 必须是合法的环境变量名")
    stream_read_timeout = _positive_number(
        raw, "stream_read_timeout_seconds", f"mcp.servers.{name}", 300.0
    )
    return McpServerConfig(
        name=name,
        enabled=enabled,
        transport=TRANSPORT_SSE,
        url=url,
        bearer_env=bearer_env.strip(),
        stream_read_timeout_seconds=stream_read_timeout,
    )


def _mcp_account_pool(
    server_raw: Mapping[str, Any], server: str, env_from: Mapping[str, str]
) -> McpAccountPoolConfig | None:
    """解析可选的 Exa 账户池配置；只保存环境变量名，不读也不存 Key 值。"""
    where = f"mcp.servers.{server}.account_pool"
    raw = server_raw.get("account_pool")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError(f"配置 {where} 必须是映射")
    if env_from:
        # 两套凭证来源同时存在时，谁生效取决于实现细节；直接拒绝，避免出现
        # 「以为池在轮换、其实一直在用 env_from 那一个 Key」的静默行为。
        raise ConfigError(f"配置 mcp.servers.{server} 的 account_pool 与 env_from 互斥")

    child_env = raw.get("child_env", POOL_CHILD_ENV)
    if child_env != POOL_CHILD_ENV:
        raise ConfigError(f"配置 {where}.child_env 首版必须是 {POOL_CHILD_ENV}")
    strategy = raw.get("strategy", POOL_STRATEGY)
    if strategy != POOL_STRATEGY:
        raise ConfigError(f"配置 {where}.strategy 首版必须是 {POOL_STRATEGY}")

    raw_host_envs = raw.get("host_envs")
    if not isinstance(raw_host_envs, list) or any(
        not isinstance(item, str) for item in raw_host_envs
    ):
        raise ConfigError(f"配置 {where}.host_envs 必须是字符串列表")
    host_envs = tuple(item.strip() for item in raw_host_envs)
    for item in host_envs:
        if not _ENV_NAME_RE.fullmatch(item):
            raise ConfigError(f"配置 {where}.host_envs 必须使用合法的环境变量名")
    if len(host_envs) < POOL_MIN_SLOTS or len(host_envs) > POOL_MAX_SLOTS:
        raise ConfigError(
            f"配置 {where}.host_envs 的槽位数必须在 {POOL_MIN_SLOTS} 到 {POOL_MAX_SLOTS} 之间"
        )
    if len(set(host_envs)) != len(host_envs):
        raise ConfigError(f"配置 {where}.host_envs 不能出现重复的环境变量名")

    return McpAccountPoolConfig(
        child_env=child_env,
        host_envs=host_envs,
        strategy=strategy,
        rate_limit_cooldown_seconds=_positive_number(
            raw, "rate_limit_cooldown_seconds", where, 60.0
        ),
        transient_cooldown_seconds=_positive_number(
            raw, "transient_cooldown_seconds", where, 30.0
        ),
        quota_cooldown_seconds=_positive_number(
            raw, "quota_cooldown_seconds", where, 21600.0
        ),
    )


def _text_tuple(
    container: Mapping[str, Any], key: str, where: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    """取字符串列表配置；缺省用默认值，非列表或含非字符串项一律报错。"""
    value = container.get(key)
    if value is None:
        return default
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ConfigError(f"配置 {where}.{key} 必须是字符串列表")
    return tuple(item.strip() for item in value)


def _knowledge_base(
    container: Mapping[str, Any], behavior: BehaviorConfig
) -> KnowledgeBaseConfig:
    """构造知识库配置；关闭时只做类型与硬上限校验，不施加启用才成立的交叉约束。"""
    where = "knowledge_base"
    enabled = _bool_flag(container, "enabled", where, False)
    # 严格布尔：`"true"`、`1` 一律在加载期失败，避免「配置写着开、运行期按字符串判真」。
    auto_tool_enabled = _bool_flag(container, "auto_tool_enabled", where, False)
    root_dir = _text_with_default(container, "root_dir", where, "./knowledge")

    access_mode = container.get("access_mode", "allowlist")
    if access_mode not in ("allowlist", "all_chat"):
        raise ConfigError(f"配置 {where}.access_mode 首版必须是 allowlist 或 all_chat")

    kinds = _text_tuple(container, "allowed_channel_kinds", where, ("dm",))
    if not kinds:
        raise ConfigError(f"配置 {where}.allowed_channel_kinds 不能为空")
    for kind in kinds:
        if kind not in ("dm", "lobby"):
            raise ConfigError(f"配置 {where}.allowed_channel_kinds 只能是 dm 或 lobby")
    if len(set(kinds)) != len(kinds):
        raise ConfigError(f"配置 {where}.allowed_channel_kinds 不能重复")

    user_ids = _text_tuple(container, "allowed_user_ids", where, ())
    for user_id in user_ids:
        if not user_id:
            raise ConfigError(f"配置 {where}.allowed_user_ids 不能包含空字符串")

    refresh_seconds = _positive_int(container, "refresh_seconds", where, 60)
    max_files = _positive_int(container, "max_files", where, 2000)
    max_file_bytes = _positive_int(container, "max_file_bytes", where, 1048576)
    max_total_bytes = _positive_int(container, "max_total_bytes", where, 67108864)
    chunk_chars = _positive_int(container, "chunk_chars", where, 2400)
    chunk_overlap_chars = _positive_int(container, "chunk_overlap_chars", where, 200)
    top_k = _positive_int(container, "top_k", where, 6)
    max_context_tokens = _positive_int(container, "max_context_tokens", where, 4000)

    if refresh_seconds > KB_MAX_REFRESH_SECONDS:
        raise ConfigError(f"配置 {where}.refresh_seconds 不能大于 {KB_MAX_REFRESH_SECONDS}")
    if max_files > KB_MAX_FILES:
        raise ConfigError(f"配置 {where}.max_files 不能大于 {KB_MAX_FILES}")
    if max_file_bytes > KB_MAX_FILE_BYTES:
        raise ConfigError(f"配置 {where}.max_file_bytes 不能大于 {KB_MAX_FILE_BYTES}")
    if max_total_bytes > KB_MAX_TOTAL_BYTES:
        raise ConfigError(f"配置 {where}.max_total_bytes 不能大于 {KB_MAX_TOTAL_BYTES}")
    if chunk_chars > KB_MAX_CHUNK_CHARS:
        raise ConfigError(f"配置 {where}.chunk_chars 不能大于 {KB_MAX_CHUNK_CHARS}")
    if chunk_overlap_chars >= chunk_chars:
        raise ConfigError(f"配置 {where}.chunk_overlap_chars 必须小于 chunk_chars")
    if top_k > KB_MAX_TOP_K:
        raise ConfigError(f"配置 {where}.top_k 不能大于 {KB_MAX_TOP_K}")
    if max_context_tokens > KB_MAX_CONTEXT_TOKENS:
        raise ConfigError(
            f"配置 {where}.max_context_tokens 不能大于 {KB_MAX_CONTEXT_TOKENS}"
        )

    if enabled:
        # 这两条只在启用时成立：默认关闭的部署不该因为一个与它无关的默认值组合
        # （例如把 behavior.context_input_tokens 调得很小）而启动失败。
        if access_mode == "allowlist" and not user_ids:
            raise ConfigError(
                f"配置 {where}.allowed_user_ids 在 allowlist 模式下不能为空"
            )
        if max_context_tokens > behavior.context_input_tokens:
            raise ConfigError(
                f"配置 {where}.max_context_tokens 不能大于 behavior.context_input_tokens"
            )

    return KnowledgeBaseConfig(
        enabled=enabled,
        auto_tool_enabled=auto_tool_enabled,
        root_dir=root_dir,
        access_mode=access_mode,
        allowed_channel_kinds=kinds,
        allowed_user_ids=user_ids,
        refresh_seconds=refresh_seconds,
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
        chunk_chars=chunk_chars,
        chunk_overlap_chars=chunk_overlap_chars,
        top_k=top_k,
        max_context_tokens=max_context_tokens,
    )


def _path_contains(parent: str, child: str) -> bool:
    """child 是否位于 parent 目录内部；按真实路径包含判定，不做字符串前缀匹配。

    先各自取绝对路径再求公共前缀：`./knowledge2` 不是 `./knowledge` 的子目录，
    而字符串前缀法会把它误判成子目录。
    """
    parent_abs = os.path.abspath(parent)
    child_abs = os.path.abspath(child)
    try:
        common = os.path.commonpath([parent_abs, child_abs])
    except ValueError:
        # 不同盘符（Windows）等无法比较的路径：一定不构成包含关系。
        return False
    return os.path.normcase(common) == os.path.normcase(parent_abs)


def _check_memory_root_dir(root_dir: str, kb_root_dir: str, db_path: str) -> None:
    """记忆目录不得与数据库文件或知识库目录重叠（INTERFACES §26.2 第 10 条）。

    重叠会让记忆文件被 `/kb` 再次扫描并外送，或者让知识库文件被当成记忆条目。
    """
    if os.path.normcase(os.path.abspath(root_dir)) == os.path.normcase(
        os.path.abspath(db_path)
    ):
        raise ConfigError("配置 memory.root_dir 不能与 storage.db_path 相同")
    if _path_contains(kb_root_dir, root_dir):
        raise ConfigError("配置 memory.root_dir 不能位于 knowledge_base.root_dir 内")
    if _path_contains(root_dir, kb_root_dir):
        raise ConfigError("配置 memory.root_dir 不能包含 knowledge_base.root_dir")


def _memory(
    container: Mapping[str, Any],
    behavior: BehaviorConfig,
    comments: CommentConfig,
    knowledge_base: KnowledgeBaseConfig,
    storage: StorageConfig,
) -> MemoryConfig:
    """构造长期记忆配置；关闭时只做类型与单字段范围校验，交叉约束只在启用时施加。"""
    where = "memory"
    enabled = _bool_flag(container, "enabled", where, False)
    auto_capture_available = _bool_flag(container, "auto_capture_available", where, False)

    access_mode = container.get("access_mode", "allowlist")
    if access_mode not in ("allowlist", "all"):
        raise ConfigError(f"配置 {where}.access_mode 首版必须是 allowlist 或 all")

    allow_user_list = _text_tuple(container, "allow_user_list", where, ())
    admin_user_list = _text_tuple(container, "admin_user_list", where, ())
    for key, values in (
        ("allow_user_list", allow_user_list),
        ("admin_user_list", admin_user_list),
    ):
        if any(not user_id for user_id in values):
            raise ConfigError(f"配置 {where}.{key} 不能包含空字符串")
        if len(set(values)) != len(values):
            raise ConfigError(f"配置 {where}.{key} 不能重复")

    root_dir = _text_with_default(container, "root_dir", where, "./data/memory")
    refresh_seconds = _positive_int(container, "refresh_seconds", where, 10)
    queue_size = _positive_int(container, "queue_size", where, 20)
    max_common_entries_per_scope = _positive_int(
        container, "max_common_entries_per_scope", where, 64
    )
    max_private_entries_per_user = _positive_int(
        container, "max_private_entries_per_user", where, 32
    )
    max_candidates = _positive_int(container, "max_candidates", where, 128)
    max_entry_chars = _positive_int(container, "max_entry_chars", where, 500)
    max_file_bytes = _positive_int(container, "max_file_bytes", where, 262144)
    max_operations = _positive_int(container, "max_operations", where, 512)
    common_context_tokens = _positive_int(container, "common_context_tokens", where, 800)
    private_context_tokens = _positive_int(container, "private_context_tokens", where, 800)
    max_public_entries_per_user = _positive_int(
        container, "max_public_entries_per_user", where, 8
    )
    max_public_subjects_per_turn = _positive_int(
        container, "max_public_subjects_per_turn", where, 4
    )
    public_personal_context_tokens = _positive_int(
        container, "public_personal_context_tokens", where, 600
    )
    writer_context_tokens = _positive_int(container, "writer_context_tokens", where, 2000)
    writer_timeout_seconds = _positive_number(
        container, "writer_timeout_seconds", where, 15.0
    )

    if enabled:
        # 下面几条只在启用时成立：默认关闭的部署不该因为一个与它无关的默认值组合
        # （例如把 behavior.context_input_tokens 调得很小）而启动失败。
        if access_mode == "allowlist" and not set(admin_user_list) <= set(allow_user_list):
            raise ConfigError(
                f"配置 {where}.admin_user_list 必须是 allow_user_list 的子集"
            )
        if common_context_tokens + private_context_tokens > behavior.context_input_tokens:
            raise ConfigError(
                f"配置 {where}.common_context_tokens 与 private_context_tokens 之和"
                " 不能大于 behavior.context_input_tokens"
            )
        if common_context_tokens > comments.context_input_tokens:
            raise ConfigError(
                f"配置 {where}.common_context_tokens 不能大于"
                " comments.context_input_tokens"
            )
        if max_public_entries_per_user > max_private_entries_per_user:
            # 公开条目只可能是私人条目的快照：比私人上限还大的公开上限是死数（§39.2 第 2 条）。
            raise ConfigError(
                f"配置 {where}.max_public_entries_per_user 不能大于"
                " max_private_entries_per_user"
            )
        # 公开个人记忆与共同记忆并排在同一个分组预算里，两两之和都不得吃光整轮预算
        # （§39.2 第 4、5 条；第 3 条就是上面 common + private 那条，不重复判）。
        if (
            common_context_tokens + public_personal_context_tokens
            > behavior.context_input_tokens
        ):
            raise ConfigError(
                f"配置 {where}.common_context_tokens 与 public_personal_context_tokens 之和"
                " 不能大于 behavior.context_input_tokens"
            )
        if comments.enabled and (
            common_context_tokens + public_personal_context_tokens
            > comments.context_input_tokens
        ):
            raise ConfigError(
                f"配置 {where}.common_context_tokens 与 public_personal_context_tokens 之和"
                " 不能大于 comments.context_input_tokens"
            )
        if max_entry_chars > behavior.max_input_chars:
            raise ConfigError(
                f"配置 {where}.max_entry_chars 不能大于 behavior.max_input_chars"
            )
        if auto_capture_available:
            # 自动提取的披露要跟回答挤同一份输出空间（§34.4 / D-63）：装配层按
            # `limit = max_output_chars - len(披露) - len(TRUNCATION_SUFFIX)` 预留，披露本身
            # 是固定开销加上一条最长正文。上限装不下时 limit 会落到零以下，用户的回答就整条
            # 变成一句截断提示 —— D-60 明令禁止的结局，因此这里必须留出至少一个回答字符。
            # 只在部署真的开着自动提取时才查：用户那一侧的开关是运行时状态（启动时判不了），
            # 而它只有在部署允许时才可能被打开。
            disclosure_overhead = len(
                texts.memory_auto_capture_text(
                    memory_id=WORST_CASE_MEMORY_ID, content="", created=True
                )
            )
            if (
                disclosure_overhead + max_entry_chars + len(texts.TRUNCATION_SUFFIX)
                >= behavior.max_output_chars
            ):
                raise ConfigError(
                    f"配置 {where}.max_entry_chars 不能占满 behavior.max_output_chars："
                    "自动提取的写入披露与截断后缀还要留在同一条消息里"
                )
        _check_memory_root_dir(root_dir, knowledge_base.root_dir, storage.db_path)

    return MemoryConfig(
        enabled=enabled,
        access_mode=access_mode,
        allow_user_list=allow_user_list,
        admin_user_list=admin_user_list,
        root_dir=root_dir,
        refresh_seconds=refresh_seconds,
        queue_size=queue_size,
        max_common_entries_per_scope=max_common_entries_per_scope,
        max_private_entries_per_user=max_private_entries_per_user,
        max_candidates=max_candidates,
        max_entry_chars=max_entry_chars,
        max_file_bytes=max_file_bytes,
        max_operations=max_operations,
        common_context_tokens=common_context_tokens,
        private_context_tokens=private_context_tokens,
        max_public_entries_per_user=max_public_entries_per_user,
        max_public_subjects_per_turn=max_public_subjects_per_turn,
        public_personal_context_tokens=public_personal_context_tokens,
        writer_context_tokens=writer_context_tokens,
        writer_timeout_seconds=writer_timeout_seconds,
        auto_capture_available=auto_capture_available,
    )


def _persona(
    container: Mapping[str, Any],
    behavior: BehaviorConfig,
    knowledge_base: KnowledgeBaseConfig,
    storage: StorageConfig,
    memory: MemoryConfig,
) -> PersonaConfig:
    """构造用户画像配置（设计 §12）；关闭时只做类型与单字段范围校验。

    交叉约束只在启用时施加：一个与画像无关的默认值组合（例如把
    `behavior.max_output_chars` 调得很小）不该让默认关闭的部署启动失败。
    画像沿用记忆的存储根目录与门禁配置，因此这里的重叠检查与 `_memory` 是同一份规则。
    """
    where = "persona"
    enabled = _bool_flag(container, "enabled", where, False)
    auto_update_available = _bool_flag(container, "auto_update_available", where, True)
    blog_pages = _positive_int(container, "blog_pages", where, 10)
    message_pages = _positive_int(container, "message_pages", where, 10)
    writer_context_tokens = _positive_int(container, "writer_context_tokens", where, 12000)
    writer_timeout_seconds = _positive_number(
        container, "writer_timeout_seconds", where, 45.0
    )
    max_model_calls = _positive_int(container, "max_model_calls", where, 12)
    max_paragraph_chars = _positive_int(container, "max_paragraph_chars", where, 500)
    workflow_ttl_seconds = _positive_int(container, "workflow_ttl_seconds", where, 86400)
    update_messages = _positive_int(container, "update_messages", where, 10)
    min_update_seconds = _positive_int(container, "min_update_seconds", where, 1800)
    max_updates_per_day = _positive_int(container, "max_updates_per_day", where, 6)

    if enabled:
        # 采样扫描上限要有界：每页 50 项，翻 100 页已经是五千次列表请求。
        if blog_pages > 100 or message_pages > 100:
            raise ConfigError(
                f"配置 {where}.blog_pages 与 message_pages 不能大于 100 页"
            )
        # 一次建档至少要有「阅读 + 5 题 + 草稿」三次调用，再加一次修改的额度（设计 §4.3）。
        if max_model_calls < 4:
            raise ConfigError(f"配置 {where}.max_model_calls 不能小于 4")
        if max_paragraph_chars > behavior.max_input_chars:
            raise ConfigError(
                f"配置 {where}.max_paragraph_chars 不能大于 behavior.max_input_chars"
            )
        # 草稿要连同编号、依据与操作说明一起装进一条回复；装不下会在展示时被截断，
        # 用户就看不到「确认 / 修改一次 / 取消」。这与记忆披露的预留是同一条思路。
        if (
            max_paragraph_chars + _PERSONA_RENDER_OVERHEAD_CHARS
            >= behavior.max_output_chars
        ):
            raise ConfigError(
                f"配置 {where}.max_paragraph_chars 不能占满 behavior.max_output_chars："
                "草稿编号、依据与操作说明还要留在同一条消息里"
            )
        if min_update_seconds > workflow_ttl_seconds:
            raise ConfigError(
                f"配置 {where}.min_update_seconds 不能大于 workflow_ttl_seconds"
            )
        _check_memory_root_dir(
            memory.root_dir, knowledge_base.root_dir, storage.db_path
        )

    return PersonaConfig(
        enabled=enabled,
        auto_update_available=auto_update_available,
        blog_pages=blog_pages,
        message_pages=message_pages,
        writer_context_tokens=writer_context_tokens,
        writer_timeout_seconds=writer_timeout_seconds,
        max_model_calls=max_model_calls,
        max_paragraph_chars=max_paragraph_chars,
        workflow_ttl_seconds=workflow_ttl_seconds,
        update_messages=update_messages,
        min_update_seconds=min_update_seconds,
        max_updates_per_day=max_updates_per_day,
    )


def _blog(container: Mapping[str, Any], config_dir: str) -> BlogConfig:
    """构造定时发文配置（设计 §4.2）。

    与知识库/记忆不同，这里**没有「只在启用时才查」的交叉约束**：任务表本身就是配置事实，
    写错一个字段（比如把 probability 放在 must 任务上）在关闭态下同样是错的，
    留着它只会等到某天启用时才在启动日志里炸出来。
    `drafts_dir` 不存在**不是**配置错误：目录可以先空着，运行期按「队列空」处理。
    """
    where = "blog"
    enabled = _bool_flag(container, "enabled", where, False)

    max_posts_per_day = container.get("max_posts_per_day", 2)
    if isinstance(max_posts_per_day, bool) or not isinstance(max_posts_per_day, int):
        raise ConfigError(f"配置 {where}.max_posts_per_day 必须是整数")
    if not (
        BLOG_MAX_POSTS_PER_DAY_MIN <= max_posts_per_day <= BLOG_MAX_POSTS_PER_DAY_MAX
    ):
        raise ConfigError(
            f"配置 {where}.max_posts_per_day 必须在 {BLOG_MAX_POSTS_PER_DAY_MIN}"
            f" 到 {BLOG_MAX_POSTS_PER_DAY_MAX} 之间"
        )

    raw_tasks = container.get("tasks")
    if raw_tasks is None:
        raw_tasks = []
    if not isinstance(raw_tasks, list):
        raise ConfigError(f"配置 {where}.tasks 必须是列表")

    tasks: list[BlogTaskConfig] = []
    seen_names: set[str] = set()
    for index, raw_task in enumerate(raw_tasks):
        if not isinstance(raw_task, dict):
            raise ConfigError(f"配置 {where}.tasks 的第 {index + 1} 项必须是映射")
        task = _blog_task(raw_task, index, where, config_dir)
        if task.name in seen_names:
            raise ConfigError(f"配置 {where}.tasks 的任务名不能重复：{task.name}")
        seen_names.add(task.name)
        tasks.append(task)

    if enabled and not tasks:
        raise ConfigError(f"配置 {where}.enabled 为 true 时 tasks 不能为空")

    return BlogConfig(
        enabled=enabled,
        max_posts_per_day=max_posts_per_day,
        tasks=tuple(tasks),
    )


def _blog_task(
    raw: Mapping[str, Any], index: int, where: str, config_dir: str
) -> BlogTaskConfig:
    """解析并校验一个发文任务；所有报错都带上它在 tasks 里的位置。"""
    path = f"{where}.tasks[{index + 1}]"

    raw_name = raw.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ConfigError(f"配置 {path}.name 必须是非空字符串")
    name = raw_name.strip()

    tier = raw.get("tier")
    if tier not in (TIER_MUST, TIER_MAYBE):
        raise ConfigError(f"配置 {path}.tier 只能是 {TIER_MUST} 或 {TIER_MAYBE}")

    schedule = _blog_schedule(raw.get("schedule"), path)

    category_id = raw.get("category_id")
    if category_id is not None:
        # bool 是 int 的子类：`category_id: true` 必须被挡住，否则会当成栏目 1。
        if isinstance(category_id, bool) or not isinstance(category_id, int):
            raise ConfigError(f"配置 {path}.category_id 必须是正整数")
        if category_id < 1:
            raise ConfigError(f"配置 {path}.category_id 必须是正整数")

    probability = _blog_probability(raw.get("probability"), path)
    if tier == TIER_MAYBE and probability is None:
        raise ConfigError(f"配置 {path}.probability 在 {TIER_MAYBE} 任务上是必填的")
    if tier == TIER_MUST and probability is not None:
        # `must` 恒发起，写一个概率在这里只会让人以为它有用。
        raise ConfigError(f"配置 {path}.probability 只能出现在 {TIER_MAYBE} 任务上")

    raw_prompt = raw.get("prompt")
    raw_drafts_dir = raw.get("drafts_dir")
    if (raw_prompt is None) == (raw_drafts_dir is None):
        raise ConfigError(f"配置 {path} 必须恰好给出 prompt 与 drafts_dir 中的一个")

    prompt: str | None = None
    drafts_dir: str | None = None
    if raw_prompt is not None:
        if not isinstance(raw_prompt, str) or not raw_prompt.strip():
            raise ConfigError(f"配置 {path}.prompt 必须是非空字符串")
        prompt = raw_prompt
    else:
        if not isinstance(raw_drafts_dir, str) or not raw_drafts_dir.strip():
            raise ConfigError(f"配置 {path}.drafts_dir 必须是非空路径字符串")
        drafts_dir = _blog_drafts_dir(raw_drafts_dir.strip(), config_dir)

    return BlogTaskConfig(
        name=name,
        tier=tier,
        schedule=schedule,
        category_id=category_id,
        probability=probability,
        prompt=prompt,
        drafts_dir=drafts_dir,
        prefer_submissions=_bool_flag(raw, "prefer_submissions", path, False),
    )


def _blog_probability(value: Any, path: str) -> float | None:
    """校验 maybe 任务的概率；未给出返回 None。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"配置 {path}.probability 必须是数字")
    probability = float(value)
    if not math.isfinite(probability):
        # NaN 会让每一次比较都为假，也就是「永远不发起」——静默失效，必须挡住。
        raise ConfigError(f"配置 {path}.probability 必须是有限数字")
    if not 0 < probability <= 1:
        raise ConfigError(f"配置 {path}.probability 必须大于 0 且不大于 1")
    return probability


def _blog_schedule(value: Any, path: str) -> tuple[str, ...]:
    """校验调度点列表：非空、每项严格 HH:MM、同任务内不重复。"""
    if not isinstance(value, list) or not value:
        raise ConfigError(f"配置 {path}.schedule 必须是非空的 HH:MM 列表")
    schedule: list[str] = []
    for item in value:
        if not isinstance(item, str) or not _SCHEDULE_RE.match(item.strip()):
            raise ConfigError(
                f"配置 {path}.schedule 的每一项必须是 00:00 到 23:59 之间的 HH:MM"
            )
        schedule.append(item.strip())
    if len(set(schedule)) != len(schedule):
        raise ConfigError(f"配置 {path}.schedule 不能出现重复的调度点")
    return tuple(schedule)


def _blog_drafts_dir(value: str, config_dir: str) -> str:
    """把稿库路径解析成绝对路径；相对路径以配置文件所在目录为基准。"""
    if os.path.isabs(value):
        return os.path.normpath(value)
    return os.path.normpath(os.path.join(config_dir, value))


def _submissions(
    container: Mapping[str, Any],
    config_dir: str,
    *,
    blog: BlogConfig,
    ops: OpsConfig,
    secrets: Secrets,
    foreign_dirs: Mapping[str, str],
) -> SubmissionConfig:
    """构造投稿子系统配置；关闭时不查交叉项与凭据，启用时缺项在加载期失败。"""
    where = "submissions"
    enabled = _bool_flag(container, "enabled", where, False)
    if not enabled:
        return SubmissionConfig(enabled=False)

    if not blog.enabled:
        raise ConfigError("配置 submissions.enabled 为 true 需要同时开启 blog.enabled")
    if not any(task.prefer_submissions for task in blog.tasks):
        raise ConfigError(
            "配置 submissions.enabled 为 true 时 blog.tasks 至少一项 prefer_submissions 为 true"
        )

    raw_host = container.get("host", "127.0.0.1")
    if not isinstance(raw_host, str) or not raw_host.strip():
        raise ConfigError("配置 submissions.host 必须是非空字符串")
    host = raw_host.strip()

    port = container.get("port", 8081)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError("配置 submissions.port 必须是 1 到 65535 之间的整数")
    if port == ops.port:
        raise ConfigError("配置 submissions.port 不得与 ops.port 相同")

    raw_origin = container.get("public_origin", "https://logos.raricy.com")
    if not isinstance(raw_origin, str) or not raw_origin.strip():
        raise ConfigError("配置 submissions.public_origin 必须是非空字符串")
    origin = raw_origin.strip().rstrip("/")
    try:
        parsed_origin = urllib.parse.urlsplit(origin)
        origin_port = parsed_origin.port
    except ValueError as exc:
        raise ConfigError("配置 submissions.public_origin 不是合法 URL") from exc
    if (
        parsed_origin.scheme not in ("https", "http")
        or not parsed_origin.hostname
        or parsed_origin.username is not None
        or parsed_origin.password is not None
        or parsed_origin.query
        or parsed_origin.fragment
        or parsed_origin.path not in ("", "/")
        or origin_port is not None and not 1 <= origin_port <= 65535
    ):
        raise ConfigError("配置 submissions.public_origin 必须是仅含 scheme、主机和可选端口的 origin")
    if parsed_origin.scheme == "http" and parsed_origin.hostname not in (
        "localhost", "127.0.0.1", "::1"
    ):
        raise ConfigError("配置 submissions.public_origin 除本机调试外必须使用 https")

    raw_storage = container.get("storage_dir", "./data/submissions")
    if not isinstance(raw_storage, str) or not raw_storage.strip():
        raise ConfigError("配置 submissions.storage_dir 必须是非空路径字符串")
    storage_dir = _blog_drafts_dir(raw_storage.strip(), config_dir)
    target_real = os.path.normcase(os.path.realpath(os.path.abspath(storage_dir)))
    db_path_abs = os.path.abspath(foreign_dirs["storage_db"])
    # 允许放在 data/ 目录里面（Docker 可写卷就在 data/），但不得等于或包住 bot.db、稿库等。
    if _path_contains(storage_dir, db_path_abs):
        raise ConfigError("配置 submissions.storage_dir 不得与 storage.db_path 目录重叠")
    for name, foreign in foreign_dirs.items():
        if name == "storage_db" or not foreign:
            continue
        other_real = os.path.normcase(os.path.realpath(os.path.abspath(foreign)))
        if target_real == other_real or _path_contains(storage_dir, foreign) or _path_contains(foreign, storage_dir):
            raise ConfigError(f"配置 submissions.storage_dir 不得与 {name} 目录重叠")

    session_ttl = _positive_int(container, "session_ttl_seconds", where, 604800)
    max_upload_bytes = _positive_int(
        container, "max_upload_bytes", where, DEFAULT_MAX_UPLOAD_BYTES
    )
    oauth_timeout = _positive_number(container, "oauth_timeout_seconds", where, 15.0)

    if not secrets.oauth_client_id:
        raise ConfigError(
            f"缺少环境变量 {OAUTH_CLIENT_ID_ENV}",
            field=OAUTH_CLIENT_ID_ENV,
            kind=KIND_MISSING,
        )
    if not secrets.oauth_client_secret:
        raise ConfigError(
            f"缺少环境变量 {OAUTH_CLIENT_SECRET_ENV}",
            field=OAUTH_CLIENT_SECRET_ENV,
            kind=KIND_MISSING,
        )

    return SubmissionConfig(
        enabled=True,
        host=host,
        port=port,
        public_origin=origin,
        storage_dir=storage_dir,
        session_ttl_seconds=session_ttl,
        max_upload_bytes=max_upload_bytes,
        oauth_timeout_seconds=oauth_timeout,
        oauth_client_id=secrets.oauth_client_id,
        oauth_client_secret=secrets.oauth_client_secret,
    )


def _stickers(container: Mapping[str, Any]) -> StickerConfig:
    """构造表情包配置（设计 §4.3）；**只在启用时**读取并校验条目。

    关闭即不介入：`enabled: false` 时连 `collection` 与 `entries` 都不读，写错的
    名字不会阻止一个从不发送表情的部署启动，与其它可选子系统的总开关一致。

    校验的取值一律**不回显**：报错只用 `stickers.entries[3].name` 这类位置信息，
    因为被拒绝的条目正是模型可能写错的名字，不该被写进启动日志。

    碰撞检测必须在与运行期查表**同一归一口径**下进行（都走
    `stickers.normalize_clue`）：否则全角与半角写法会生成两个不同的键，
    配得出来的重名会在运行期悄悄覆盖彼此。
    """
    where = "stickers"
    enabled = _bool_flag(container, "enabled", where, False)
    if not enabled:
        return StickerConfig()

    collection = container.get("collection", STICKER_COLLECTION)
    if collection != STICKER_COLLECTION:
        # 首版不扩展成任意合集支持：换个合集名需要配套的素材语义，先拒绝。
        raise ConfigError(f"配置 {where}.collection 首版必须是 {STICKER_COLLECTION}")

    raw_entries = container.get("entries", [])
    if raw_entries is None:
        raw_entries = []
    if not isinstance(raw_entries, list):
        raise ConfigError(f"配置 {where}.entries 必须是列表")

    # 归一后的查表键 -> 它在配置里的位置。键口径与 stickers.normalize_clue 完全一致。
    seen: dict[str, str] = {}

    def claim(value: str, path: str) -> None:
        """把一个名称或别名登记进查表键空间；重复或归一后为空即配置错误。"""
        key = stickers.normalize_clue(value)
        if not key:
            raise ConfigError(f"配置 {path} 归一后为空")
        if key in seen:
            raise ConfigError(f"配置 {path} 与 {seen[key]} 归一后重复")
        seen[key] = path

    entries: list[StickerEntryConfig] = []
    for index, raw_entry in enumerate(raw_entries):
        # 与 blog.tasks 一样用 1 起数的位置定位，方便维护者对着 YAML 找。
        path = f"{where}.entries[{index + 1}]"
        if not isinstance(raw_entry, dict):
            raise ConfigError(f"配置 {path} 必须是映射")

        raw_name = raw_entry.get("name")
        reason = stickers.validate_sticker_name(raw_name)
        if reason is not None:
            # 契约里的坑（名字含 `_` 在线上会静默变成字面量）在这里挡在启动期；
            # reason 是固定短句，不含被拒绝的取值。
            raise ConfigError(f"配置 {path}.name 非法：{reason}")
        name: str = raw_name
        claim(name, f"{path}.name")

        raw_aliases = raw_entry.get("aliases", [])
        if raw_aliases is None:
            raw_aliases = []
        if not isinstance(raw_aliases, list) or any(
            not isinstance(alias, str) for alias in raw_aliases
        ):
            raise ConfigError(f"配置 {path}.aliases 必须是字符串列表")
        aliases: list[str] = []
        for alias_index, alias in enumerate(raw_aliases):
            # 别名只做查表键、永远不写进出站 token，因此不做名称那套字符集校验；
            # 但它们与任何规范名、彼此之间仍然不得在归一后相撞。
            claim(alias, f"{path}.aliases[{alias_index + 1}]")
            aliases.append(alias)
        entries.append(StickerEntryConfig(name=name, aliases=tuple(aliases)))

    return StickerConfig(enabled=True, collection=collection, entries=tuple(entries))


def _image_generation(
    container: Mapping[str, Any], secrets: Secrets
) -> ImageGenerationConfig:
    """构造独立图像配置（设计 §3）。

    **关闭时不介入**：`enabled: false` 只校验总开关与密钥环境变量名，地址、模型、
    尺寸、质量等都是此刻未使用的字段，不要求合法（与 `stickers` 同一口径）。这既
    保证旧配置继续可加载，也允许「先写好地址、拿到密钥再打开」的部署顺序。

    启用时才要求地址、模型、格式与密钥齐备。密钥只从环境变量读，且**不回退**到
    `LLM_API_KEY`；缺密钥按「还没填」分类（KIND_MISSING），让 Launcher 的草稿
    校验与正式启动得到不同的结果。
    """
    where = "image_generation"
    enabled = _bool_flag(container, "enabled", where, False)
    raw_env = container.get("api_key_env", IMAGE_API_KEY_ENV)
    if not isinstance(raw_env, str) or not _ENV_NAME_RE.fullmatch(raw_env.strip()):
        raise ConfigError(
            f"配置 {where}.api_key_env 必须是合法的环境变量名",
            field=f"{where}.api_key_env",
        )
    api_key_env = raw_env.strip()

    if not enabled:
        return ImageGenerationConfig(enabled=False, api_key_env=api_key_env)

    base_url = _optional_base_url(container, where)
    model = _required_text(container, "model", f"{where}.model")
    output_format = container.get("output_format", "webp")
    if output_format not in IMAGE_OUTPUT_FORMATS:
        raise ConfigError(
            f"配置 {where}.output_format 只能是 {'/'.join(IMAGE_OUTPUT_FORMATS)}",
            field=f"{where}.output_format",
        )
    quality = container.get("quality", "low")
    if quality not in IMAGE_QUALITIES:
        raise ConfigError(
            f"配置 {where}.quality 只能是 {'/'.join(IMAGE_QUALITIES)}",
            field=f"{where}.quality",
        )
    size = container.get("size", "1024x1024")
    if not isinstance(size, str) or not _IMAGE_SIZE_RE.match(size.strip()):
        raise ConfigError(
            f"配置 {where}.size 必须是 宽x高（如 1024x1024）", field=f"{where}.size"
        )
    if not secrets.image_api_key:
        raise ConfigError(
            f"缺少环境变量 {api_key_env}", field=api_key_env, kind=KIND_MISSING
        )

    return ImageGenerationConfig(
        enabled=True,
        base_url=base_url,
        model=model,
        api_key_env=api_key_env,
        timeout_seconds=_positive_number(container, "timeout_seconds", where, 180.0),
        size=size.strip(),
        quality=quality,
        output_format=output_format,
        output_compression=_int_in_range(
            container, "output_compression", where, 80, 0, 100
        ),
        max_reference_bytes=_max_reference_bytes(container),
        concurrency=_positive_int(container, "concurrency", where, 2),
        queue_size=_positive_int(container, "queue_size", where, 10),
    )


def _optional_base_url(container: Mapping[str, Any], where: str) -> str:
    """取可选的 base_url；缺省用官方地址，给了就必须过传输安全校验。"""
    if container.get("base_url") is None:
        return DEFAULT_IMAGE_BASE_URL
    return _base_url(container, where)


def _int_in_range(
    container: Mapping[str, Any],
    key: str,
    where: str,
    default: int,
    low: int,
    high: int,
) -> int:
    """取闭区间内的整数配置；布尔不算整数。"""
    value = container.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"配置 {where}.{key} 必须是整数", field=f"{where}.{key}")
    if not low <= value <= high:
        raise ConfigError(
            f"配置 {where}.{key} 必须在 {low} 到 {high} 之间", field=f"{where}.{key}"
        )
    return value


def _max_reference_bytes(container: Mapping[str, Any]) -> int:
    """单张编辑参考图上限：正整数且不超过站点图床的 10 MiB 硬上限。"""
    value = _positive_int(container, "max_reference_bytes", "image_generation", 5242880)
    if value > MAX_IMAGE_BYTES:
        raise ConfigError(
            f"配置 image_generation.max_reference_bytes 不得超过 {MAX_IMAGE_BYTES}",
            field="image_generation.max_reference_bytes",
        )
    return value


def _mcp_args(value: Any, server: str) -> tuple[str, ...]:
    """校验 stdio 命令参数。"""
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ConfigError(f"配置 mcp.servers.{server}.args 必须是字符串列表")
    return tuple(value)


def _mcp_env_map(value: Any, server: str, *, allow_secret: bool) -> dict[str, str]:
    """校验子进程环境映射；敏感字段只允许通过 env_from 提供。"""
    if not isinstance(value, dict):
        key = "env_from" if allow_secret else "env"
        raise ConfigError(f"配置 mcp.servers.{server}.{key} 必须是映射")
    result: dict[str, str] = {}
    key_name = "env_from" if allow_secret else "env"
    for raw_key, raw_value in value.items():
        # Exa 多工具开关使用逗号分隔名称；凭据映射仍必须是单个环境变量名。
        is_tool_list = (
            not allow_secret
            and raw_key == "ENABLED_TOOLS"
            and isinstance(raw_value, str)
            and all(_ENV_NAME_RE.fullmatch(item.strip()) for item in raw_value.split(","))
        )
        if (
            not isinstance(raw_key, str)
            or not _ENV_NAME_RE.fullmatch(raw_key)
            or not isinstance(raw_value, str)
            or (not _ENV_NAME_RE.fullmatch(raw_value.strip()) and not is_tool_list)
        ):
            raise ConfigError(
                f"配置 mcp.servers.{server}.{key_name} 必须使用合法的环境变量名和值"
            )
        if not allow_secret and any(part in raw_key.upper() for part in _SECRET_ENV_PARTS):
            raise ConfigError(
                f"配置 mcp.servers.{server}.env 不得直接包含疑似敏感环境变量"
            )
        result[raw_key] = raw_value.strip() if allow_secret else raw_value
    return result


def _mcp_feature(
    container: Mapping[str, Any],
    name: str,
    servers: Mapping[str, McpServerConfig],
) -> McpFeatureConfig:
    """构造 feature 配置并执行首版安全上限校验。"""
    enabled = _bool_flag(container, "enabled", f"mcp.features.{name}", True)
    raw_bindings = container.get("bindings", [])
    if not isinstance(raw_bindings, list):
        raise ConfigError(f"配置 mcp.features.{name}.bindings 必须是列表")
    bindings: list[McpBindingConfig] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_bindings:
        if not isinstance(item, dict):
            raise ConfigError(f"配置 mcp.features.{name}.bindings 项必须是映射")
        server = item.get("server")
        tool = item.get("tool")
        if not isinstance(server, str) or not server.strip() or not isinstance(tool, str) or not tool.strip():
            raise ConfigError(f"配置 mcp.features.{name}.bindings 必须包含 server/tool")
        server, tool = server.strip(), tool.strip()
        if server not in servers:
            raise ConfigError(f"配置 mcp.features.{name} 引用了未知服务器：{server}")
        pair = (server, tool)
        if pair in seen:
            raise ConfigError(f"配置 mcp.features.{name} 存在重复工具绑定：{server}/{tool}")
        seen.add(pair)
        bindings.append(McpBindingConfig(server=server, tool=tool))

    # 白名单与绑定上限取自能力表（capabilities.py）—— 命令解析、帮助文案和这里用的是
    # 同一份声明，所以它们不可能各自漂移。未知 feature 名在这里就被拒绝：能力表是封闭的，
    # 加第五个能力要加一行表，而不是在 YAML 里随手写一个名字。
    spec = CAPABILITY_BY_FEATURE.get(name)
    if spec is None or spec.source != SOURCE_MCP:
        raise ConfigError(f"配置 mcp.features.{name} 不是已声明的 MCP 能力")
    if enabled and name not in IMPLEMENTED_FEATURES:
        # 没有适配器时 Registry 会走通用透传：把上游原文截断后直接交给模型。
        # 那既不是评审过的清洗形态，也绕过了逐条 token 上限，所以宁可在启动时报错。
        raise ConfigError(f"配置 mcp.features.{name} 的能力尚未实现，不能启用")
    if enabled and not bindings:
        raise ConfigError(f"配置 mcp.features.{name} 必须至少绑定一个工具")
    for binding in bindings:
        if binding.tool not in spec.allowed_tools:
            raise ConfigError(
                f"配置 mcp.features.{name} 不允许绑定工具：{binding.tool}"
            )
    if len(bindings) > spec.max_bindings:
        raise ConfigError(
            f"配置 mcp.features.{name} 的绑定数量不能超过 {spec.max_bindings}"
        )

    if spec.fixed_result_count is None:
        result_count = _positive_int(container, "result_count", f"mcp.features.{name}", 5)
        if result_count > 5:
            raise ConfigError(f"配置 mcp.features.{name}.result_count 不能大于 5")
    else:
        # 能力表把整条路的预算钉死成一档时，默认值与唯一合法值都是它 ——
        # 配成别的值不是「调参」，而是暗中把 result_count × result_item_token_limit
        # 这一个整体预算放大若干倍。
        result_count = _positive_int(
            container, "result_count", f"mcp.features.{name}", spec.fixed_result_count
        )
        if result_count != spec.fixed_result_count:
            raise ConfigError(
                f"配置 mcp.features.{name}.result_count 必须为 {spec.fixed_result_count}"
            )
    if spec.result_shape == SHAPE_SINGLE and result_count != 1:
        # `single` 的能力本轮只产出一条答案，`result_count` 参与的是
        # `result_count × result_item_token_limit` 这个整体上限，配成 5 就是 5 倍预算。
        raise ConfigError(
            f"配置 mcp.features.{name} 是整条答案型能力，result_count 必须为 1"
        )
    item_limit = _positive_int(
        container, "result_item_token_limit", f"mcp.features.{name}", spec.default_result_item_token_limit
    )
    history_limit = _positive_int(
        container, "history_item_token_limit", f"mcp.features.{name}", 500
    )
    if history_limit > item_limit:
        raise ConfigError(
            f"配置 mcp.features.{name}.history_item_token_limit 不能大于 result_item_token_limit"
        )
    # 默认值取能力表给该能力的上限，而不是全局的 500：知乎上游只收 2..100 字符，
    # 用 500 当默认会让每一个「看起来正常」的知乎配置在加载期就失败。
    max_query_chars = _positive_int(
        container, "max_query_chars", f"mcp.features.{name}", spec.max_query_chars
    )
    if max_query_chars > spec.max_query_chars:
        raise ConfigError(
            f"配置 mcp.features.{name}.max_query_chars 不能大于 {spec.max_query_chars}"
        )
    max_tool_calls = _positive_int(
        container, "max_tool_calls_per_turn", f"mcp.features.{name}", 1
    )
    if max_tool_calls != 1:
        raise ConfigError(f"配置 mcp.features.{name}.max_tool_calls_per_turn 必须为 1")
    max_concurrency = _positive_int(
        container, "max_concurrency", f"mcp.features.{name}", 1
    )
    if max_concurrency != 1:
        raise ConfigError(f"配置 mcp.features.{name}.max_concurrency 首版必须为 1")
    min_interval = _positive_number(
        container, "min_interval_seconds", f"mcp.features.{name}", 2.0
    )
    return McpFeatureConfig(
        name=name,
        enabled=enabled,
        bindings=tuple(bindings),
        result_count=result_count,
        result_item_token_limit=item_limit,
        history_item_token_limit=history_limit,
        max_query_chars=max_query_chars,
        max_tool_calls_per_turn=max_tool_calls,
        max_concurrency=max_concurrency,
        min_interval_seconds=min_interval,
    )


def _ops_host(container: Mapping[str, Any]) -> str:
    """取运维监听地址。"""
    value = container.get("host", "0.0.0.0")
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("配置 ops.host 必须是非空字符串")
    return value


def _ops_port(container: Mapping[str, Any]) -> int:
    """取运维监听端口，合法区间 1..65535。"""
    value = container.get("port", 8080)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("配置 ops.port 必须是整数")
    if not 1 <= value <= 65535:
        raise ConfigError("配置 ops.port 必须在 1 到 65535 之间")
    return value


def _secret(env: Mapping[str, str], name: str) -> str:
    """从环境变量读取密钥；缺失或全为空白则报错（不打印取值）。"""
    value = env.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"缺少环境变量 {name}", field=name, kind=KIND_MISSING)
    return value


def _optional_secret(env: Mapping[str, str], name: str) -> str:
    """读可选密钥；缺失或全为空白返回空串，不报错（不打印取值）。

    图像密钥只在 `image_generation.enabled` 为真时才必需，而这里还没有解析配置
    语义；是否要求非空由 `parse_config` 在启用分支判定，避免关闭功能时也强制
    宿主提供 `IMAGE_API_KEY`。
    """
    value = env.get(name)
    if not isinstance(value, str) or not value.strip():
        return ""
    return value


def _image_api_key_env(raw: Mapping[str, Any]) -> str:
    """从原始映射里预读图像密钥的环境变量名（供 load_config 取值用）。

    取值非法时回落到默认名：真正的报错由 `parse_config` 在字段上给出，这里只负责
    在还没校验语义时挑一个可以安全查表的名字。
    """
    section = raw.get("image_generation")
    if isinstance(section, dict):
        value = section.get("api_key_env", IMAGE_API_KEY_ENV)
        if isinstance(value, str) and _ENV_NAME_RE.fullmatch(value.strip()):
            return value.strip()
    return IMAGE_API_KEY_ENV
