"""媒体转存与正文引用改写（INTERFACES §64、D-172）。

规则：
- 只在**非代码区间**处理；代码块与行内代码原样保留、不计数（与站方引用展开口径一致）。
- `data:image/...;base64,...`、`.docx` 内嵌媒体 -> 传到 Logos 图床 -> `[@<10位ID>]`；
  `data:audio/...` -> 传到音频床 -> `[@音频/<10位ID>]`（与图片 ID 不同，必须带「音频/」）。
- 已经是链接的（`http(s)://`、`//`、站内 `/...`）与已有的合法 `[@...]` token 一律不动；
  服务端**从不下载用户给的外部 URL**（防 SSRF）。
- 本地相对路径图片/媒体引用无法由服务器读取，直接拒绝并给出明确提示。
- 字节按 `(kind, sha256)` 全局去重复用 ID；床配额满/限频/不确定失败整篇拒绝、不入库。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import re
from collections.abc import Callable, Sequence
from typing import Any

from PIL import Image, UnidentifiedImageError

from .. import texts
from ..core.content_refs import protected_code_spans
from ..site.client import SiteClient, SiteError
from ..submission_records import (
    MAX_AUDIOS_PER_DOC,
    MAX_IMAGES_PER_DOC,
    MAX_IMAGE_PIXELS,
    MEDIA_MAX_BYTES,
)
from .parse import MediaChunk, Part, TextChunk

_MAX_B64_CHARS: int = 15 * 1024 * 1024

_IMAGE_MIME_MAP: dict[str, tuple[str, str]] = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "GIF": ("image/gif", ".gif"),
    "WEBP": ("image/webp", ".webp"),
}
_M4A_BRANDS: frozenset[bytes] = frozenset(
    {b"M4A ", b"M4B ", b"mp42", b"mp41", b"isom", b"iso2"}
)

_MD_IMG_RE = r"!\[[^\]]*\]\((?P<md_img_inner>[^)]*)\)"
_MD_LINK_RE = r"(?<!!)\[[^\]]*\]\((?P<md_link_inner>[^)]*)\)"
_HTML_IMG_RE = r"<img\b[^>]*>"
_HTML_AUDIO_RE = r"<audio\b[^>]*>(?:\s*</audio\s*>)?"
_BARE_DATA_RE = (
    r"data:(?P<bare_mime>[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+);base64,"
    r"(?P<bare_payload>[A-Za-z0-9+/]+={0,2})"
)

_MEDIA_RE_NAMED = re.compile(
    rf"(?P<md_img>{_MD_IMG_RE})"
    rf"|(?P<html_img>{_HTML_IMG_RE})"
    rf"|(?P<html_audio>{_HTML_AUDIO_RE})"
    rf"|(?P<md_link>{_MD_LINK_RE})"
    rf"|(?P<bare_data>{_BARE_DATA_RE})",
    re.IGNORECASE | re.DOTALL,
)

_SRC_RE = re.compile(
    r"""\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE
)
_DATA_URI_RE = re.compile(
    r"^data:([a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+);base64,(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_DATA_URI_HEAD_RE = re.compile(
    r"^data:([a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)",
    re.IGNORECASE,
)

_IMAGE_REF_COUNT_RE = re.compile(r"\[@\s*[A-Za-z0-9]{10}\s*\]")
_AUDIO_REF_COUNT_RE = re.compile(r"\[@\s*音频\s*/\s*[A-Za-z0-9]{10}\s*\]")
_MD_IMG_COUNT_RE = re.compile(r"!\[[^\]]*\]\(")
_HTML_IMG_COUNT_RE = re.compile(r"<img\b", re.IGNORECASE)
_CATT_RE = re.compile(r"<\s*cattca\b", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


class MediaReject(Exception):
    """投稿内容/媒体被拒绝；`http_status` 与 `message` 可直接返回给投稿用户。"""

    def __init__(self, http_status: int, message: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.message = message


def _outside_code_text(text: str) -> str:
    """拼接非代码区片段（中间用换行隔开，防止跨代码段拼出假 token）。"""
    spans = protected_code_spans(text)
    pieces: list[str] = []
    cursor = 0
    for start, end in spans:
        pieces.append(text[cursor:start])
        pieces.append("\n")
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _is_link_target(url: str) -> bool:
    return url.startswith(("http://", "https://", "//", "/"))


def _decode_b64(payload: str, *, is_audio: bool) -> bytes:
    clean = _WS_RE.sub("", payload)
    if not clean or len(clean) > _MAX_B64_CHARS:
        if len(clean) > _MAX_B64_CHARS:
            raise MediaReject(
                400,
                texts.SUBMISSION_ERR_AUDIO_TOO_LARGE if is_audio else texts.SUBMISSION_ERR_IMAGE_TOO_LARGE,
            )
        raise MediaReject(400, texts.SUBMISSION_ERR_MEDIA_BASE64)
    clean += "=" * (-len(clean) % 4)
    try:
        return base64.b64decode(clean, validate=True)
    except (binascii.Error, ValueError):
        raise MediaReject(400, texts.SUBMISSION_ERR_MEDIA_BASE64) from None


def _normalize_image(data: bytes) -> tuple[bytes, str, str]:
    """校验图片真实字节并返回 `(bytes, mime, ext)`；BMP 转 PNG。"""
    if len(data) > MEDIA_MAX_BYTES:
        raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_TOO_LARGE)
    if not data:
        raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_FORMAT)
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = (probe.format or "").upper()
            width, height = int(probe.size[0]), int(probe.size[1])
            # 像素上限低于 Pillow 默认告警阈值，避免 DecompressionBombWarning（测试 warning 即错误）。
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_FORMAT)
            if fmt == "BMP":
                rgb = probe.convert("RGBA" if "A" in probe.getbands() else "RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="PNG")
                rgb.close()
                out = buf.getvalue()
                if len(out) > MEDIA_MAX_BYTES:
                    raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_TOO_LARGE)
                return out, "image/png", ".png"
            if fmt not in _IMAGE_MIME_MAP:
                raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_FORMAT)
        with Image.open(io.BytesIO(data)) as verify_probe:
            verify_probe.verify()
    except MediaReject:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_FORMAT) from None
    mime, ext = _IMAGE_MIME_MAP[fmt]
    return data, mime, ext


def _is_mp3_frame(data: bytes) -> bool:
    if len(data) < 4 or data[0] != 0xFF or (data[1] & 0xE0) != 0xE0:
        return False
    version = (data[1] >> 3) & 0x03
    layer = (data[1] >> 1) & 0x03
    bitrate = (data[2] >> 4) & 0x0F
    sample_rate = (data[2] & 0x0C) >> 2
    return version != 0x01 and layer != 0 and bitrate not in (0, 0x0F) and sample_rate != 0x03


def _sniff_audio(data: bytes) -> tuple[str, str, str]:
    """按魔数识别 MP3 / M4A / OGG，返回 `(mime, ext, 无扩展名外的后缀)`。"""
    if len(data) > MEDIA_MAX_BYTES:
        raise MediaReject(400, texts.SUBMISSION_ERR_AUDIO_TOO_LARGE)
    head = data[:64]
    if data[:4] == b"OggS" and any(tag in head for tag in (b"vorbis", b"OpusHead", b"fLaC")):
        return "audio/ogg", ".ogg", "ogg"
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in _M4A_BRANDS:
        return "audio/mp4", ".m4a", "m4a"
    if data[:3] == b"ID3" or _is_mp3_frame(data):
        return "audio/mpeg", ".mp3", "mp3"
    raise MediaReject(400, texts.SUBMISSION_ERR_AUDIO_FORMAT)


class MediaUploader:
    """在进程内串行执行媒体转存（共享一把 asyncio.Lock），配合 SQLite 哈希缓存去重。"""

    def __init__(
        self,
        *,
        client: SiteClient,
        store: object,
        clock: Callable[[], float],
        lock: asyncio.Lock | None = None,
    ) -> None:
        self._client = client
        self._store = store
        self._clock = clock
        self._lock = lock if lock is not None else asyncio.Lock()

    async def upload_image(self, raw: bytes) -> str:
        data, mime, ext = _normalize_image(raw)
        sha = hashlib.sha256(data).hexdigest()
        async with self._lock:
            cached = await self._store.get_media_cache("image", sha)  # type: ignore[attr-defined]
            if cached is not None:
                return cached
            await self._precheck_quota("image")
            try:
                item = await self._client.upload_image(
                    data, mime, f"submission{ext}", compress=True
                )
            except SiteError as exc:
                raise _map_bed_error(exc) from None
            await self._store.put_media_cache("image", sha, item.id, self._clock())  # type: ignore[attr-defined]
            return item.id

    async def upload_audio(self, raw: bytes) -> str:
        mime, ext, _kind = _sniff_audio(raw)
        data = raw
        sha = hashlib.sha256(data).hexdigest()
        async with self._lock:
            cached = await self._store.get_media_cache("audio", sha)  # type: ignore[attr-defined]
            if cached is not None:
                return cached
            await self._precheck_quota("audio")
            try:
                item = await self._client.upload_audio(data, mime, f"submission{ext}")
            except SiteError as exc:
                raise _map_bed_error(exc) from None
            await self._store.put_media_cache("audio", sha, item.id, self._clock())  # type: ignore[attr-defined]
            return item.id

    async def _precheck_quota(self, kind: str) -> None:
        """配额已为 0 时提前给出明确提示；配额接口本身异常不阻塞上传主流程。"""
        try:
            quota = (
                await self._client.image_quota()
                if kind == "image"
                else await self._client.audio_quota()
            )
        except SiteError:
            return
        if quota.remaining_bytes <= 0:
            raise MediaReject(400, texts.SUBMISSION_ERR_BED_QUOTA)


class _LocalCheckUploader:
    """预检用的本地上传替身：只做字节/格式/大小校验，不发任何网络请求、不写库。"""

    async def upload_image(self, raw: bytes) -> str:
        _normalize_image(raw)
        return "AbCdEf1234"

    async def upload_audio(self, raw: bytes) -> str:
        _sniff_audio(raw)
        return "AbCdEf1234"


def _map_bed_error(exc: SiteError) -> MediaReject:
    """把 `SiteError.status` 映射成对用户安全且准确的固定文案（不看上游 message）。"""
    code = exc.status
    if code == 429:
        return MediaReject(429, texts.SUBMISSION_ERR_BED_RATE_LIMIT)
    if code in (401, 403):
        return MediaReject(502, texts.SUBMISSION_ERR_BED_FORBIDDEN)
    if code in (400, 413):
        return MediaReject(400, texts.SUBMISSION_ERR_BED_BAD_REQUEST)
    if code == 0:
        return MediaReject(503, texts.SUBMISSION_ERR_BED_UNCONFIRMED)
    return MediaReject(502, texts.SUBMISSION_ERR_BED_UPLOAD)


async def _sub_segments_outside_code(
    text: str, repl: Callable[[re.Match[str]], object]
) -> str:
    """对非代码片段执行异步替换，代码段逐字拼回。"""
    async def process_plain(segment: str) -> str:
        out: list[str] = []
        last = 0
        for match in _MEDIA_RE_NAMED.finditer(segment):
            out.append(segment[last:match.start()])
            out.append(await repl(match))  # type: ignore[misc]
            last = match.end()
        out.append(segment[last:])
        return "".join(out)

    spans = protected_code_spans(text)
    pieces: list[str] = []
    cursor = 0
    for start, end in spans:
        pieces.append(await process_plain(text[cursor:start]))
        pieces.append(text[start:end])
        cursor = end
    pieces.append(await process_plain(text[cursor:]))
    return "".join(pieces)


def _extract_src(tag: str) -> str | None:
    m = _SRC_RE.search(tag)
    if not m:
        return None
    for group in m.groups():
        if group is not None:
            return group
    return None


async def rewrite_media(
    parts: Sequence[Part],
    *,
    uploader: MediaUploader,
    max_body_units: int | None = None,
) -> str:
    """先用本地校验空跑一遍拒绝坏稿，再做真实转存改写（坏稿不白传任何一张图）。

    预览用的假 ID 与真实站方 ID 同为 10 位字母数字，因此预览正文的 UTF-16 长度与真实正文一致。
    """
    from ..blog.codec import utf16_length

    preview = await _render_parts(parts, uploader=_LocalCheckUploader())  # type: ignore[arg-type]
    if max_body_units is not None and utf16_length(preview) > max_body_units:
        raise MediaReject(400, texts.SUBMISSION_ERR_CONTENT_LEN)
    return await _render_parts(parts, uploader=uploader)


async def _render_parts(
    parts: Sequence[Part],
    *,
    uploader: Any,
) -> str:
    """把文档片段列表改写为最终 Markdown 正文（含媒体 token，链接不动）。"""
    rendered_parts: list[str] = []

    async def replace_in_text(match: re.Match[str]) -> str:
        original = match.group(0)
        md_img_inner = match.group("md_img_inner")
        md_link_inner = match.group("md_link_inner")
        html_img = match.group("html_img")
        html_audio = match.group("html_audio")
        bare_mime = match.group("bare_mime")

        if md_img_inner is not None or md_link_inner is not None:
            inner = (md_img_inner if md_img_inner is not None else md_link_inner).strip()
            if inner.lower().startswith("data:"):
                dm = _DATA_URI_HEAD_RE.match(inner)
                if not dm:
                    raise MediaReject(400, texts.SUBMISSION_ERR_MEDIA_BASE64)
                mime = dm.group(1).lower()
                if mime.startswith("image/"):
                    image_id = await uploader.upload_image(_decode_b64(dm.group(2), is_audio=False))
                    return f"[@{image_id}]"
                if mime.startswith("audio/"):
                    audio_id = await uploader.upload_audio(_decode_b64(dm.group(2), is_audio=True))
                    return f"[@音频/{audio_id}]"
                return original
            if md_img_inner is not None:
                # 图片：链接不动；本地相对/blob 路径拒绝并提示。
                if _is_link_target(inner):
                    return original
                raise MediaReject(400, texts.SUBMISSION_ERR_MEDIA_LOCAL_REF)
            # 普通 Markdown 链接：原样不动。
            return original

        if html_img is not None or html_audio is not None:
            src = _extract_src(html_img or html_audio)
            if src is None:
                return original
            s = src.strip()
            if s.lower().startswith("data:"):
                dm = _DATA_URI_RE.match(s)
                if not dm:
                    raise MediaReject(
                        400,
                        texts.SUBMISSION_ERR_AUDIO_FORMAT if html_audio else texts.SUBMISSION_ERR_MEDIA_BASE64,
                    )
                mime = dm.group(1).lower()
                payload = dm.group(2)
                if html_img is not None:
                    if not mime.startswith("image/"):
                        raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_FORMAT)
                    image_id = await uploader.upload_image(_decode_b64(payload, is_audio=False))
                    return f"[@{image_id}]"
                if not mime.startswith("audio/"):
                    raise MediaReject(400, texts.SUBMISSION_ERR_AUDIO_FORMAT)
                audio_id = await uploader.upload_audio(_decode_b64(payload, is_audio=True))
                return f"[@音频/{audio_id}]"
            if _is_link_target(s):
                return original
            raise MediaReject(400, texts.SUBMISSION_ERR_MEDIA_LOCAL_REF)

        if bare_mime is not None:
            payload = match.group("bare_payload") or ""
            if bare_mime.lower().startswith("image/"):
                image_id = await uploader.upload_image(_decode_b64(payload, is_audio=False))
                return f"[@{image_id}]"
            if bare_mime.lower().startswith("audio/"):
                audio_id = await uploader.upload_audio(_decode_b64(payload, is_audio=True))
                return f"[@音频/{audio_id}]"
            return original

        return original

    for part in parts:
        if isinstance(part, MediaChunk):
            if part.kind_hint == "audio":
                audio_id = await uploader.upload_audio(part.data)
                rendered_parts.append(f"[@音频/{audio_id}]")
            else:
                image_id = await uploader.upload_image(part.data)
                rendered_parts.append(f"[@{image_id}]")
        elif isinstance(part, TextChunk):
            rendered_parts.append(
                await _sub_segments_outside_code(part.text, replace_in_text)
            )
        else:
            raise MediaReject(400, texts.SUBMISSION_ERR_DRAFT_INVALID)

    body = "".join(rendered_parts)
    plain = _outside_code_text(body)

    image_count = (
        len(_IMAGE_REF_COUNT_RE.findall(plain))
        + len(_MD_IMG_COUNT_RE.findall(plain))
        + len(_HTML_IMG_COUNT_RE.findall(plain))
    )
    if image_count > MAX_IMAGES_PER_DOC:
        raise MediaReject(400, texts.SUBMISSION_ERR_IMAGE_COUNT)

    audio_count = len(_AUDIO_REF_COUNT_RE.findall(plain))
    if audio_count > MAX_AUDIOS_PER_DOC:
        raise MediaReject(400, texts.SUBMISSION_ERR_AUDIO_COUNT)

    if _CATT_RE.search(plain):
        raise MediaReject(400, texts.SUBMISSION_ERR_UNSUPPORTED_BLOCK)
    if not body.strip():
        raise MediaReject(400, texts.SUBMISSION_ERR_CONTENT_EMPTY)
    return body
