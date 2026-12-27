"""投稿文档解析：`.md` / `.txt` / `.docx` / `.doc` 转成有序文本与内嵌媒体片段。

- `.docx` 只用标准库 `zipfile` + `xml.etree.ElementTree` 解析，绝不把 zip 条目按名解压到磁盘；
  校验未压缩体积上限、拒绝 `DOCTYPE`/`ENTITY`（防 XXE 与实体膨胀），按段落/run 顺序保留图片位置。
- `.doc` 走外部 `antiword` 子进程（只提纯文本，内嵌图片不提取），子进程隔离在 `storage_dir/tmp`
  下的独立目录里，超时 kill 并回收，stdout 写文件后有界读取。临时目录**不能放 `/tmp`**：生产
  Docker 容器根文件系统 `read_only: true` 且未挂 tmpfs。
"""

from __future__ import annotations

import asyncio
import io
import os
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .. import texts
from ..submission_records import ALLOWED_UPLOAD_SUFFIXES, MEDIA_MAX_BYTES

# zip 炸弹与超大 XML 防护（代码常量，不暴露给配置）。
MAX_DOCX_TOTAL_UNCOMPRESSED: int = 150 * 1024 * 1024
MAX_DOCX_XML_BYTES: int = 30 * 1024 * 1024
MAX_DOC_TEXT_BYTES: int = 4 * 1024 * 1024
DOC_SUBPROCESS_TIMEOUT_SECONDS: float = 15.0

_DOCX_AUDIO_EXTS: frozenset[str] = frozenset({".mp3", ".m4a", ".ogg", ".wav", ".flac"})

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*([1-6])$", re.IGNORECASE)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ParseError(Exception):
    """文档不可用；`message` 取自 `texts.py` 固定文案，`http_status` 默认 400。"""

    def __init__(self, message: str, *, http_status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True)
class TextChunk:
    text: str


@dataclass(frozen=True)
class MediaChunk:
    """文档内嵌的一段二进制媒体（图片或音频由后续魔数嗅探最终确认）。"""

    data: bytes
    kind_hint: str = "image"


Part = TextChunk | MediaChunk

# `.doc` 外部解析器签名：输入字节与可写临时根目录，返回纯文本。
DocRunner = Callable[[bytes, str], Awaitable[str]]


def _clean_plain_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_CHAR_RE.sub("", text)
    return text


def decode_text_bytes(data: bytes) -> str:
    """UTF-8（含 BOM）优先，回退 GB18030；都不行抛编码错误。"""
    if not data:
        raise ParseError(texts.SUBMISSION_ERR_CONTENT_EMPTY)
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return _clean_plain_text(data.decode(encoding))
        except UnicodeDecodeError:
            continue
    raise ParseError(texts.SUBMISSION_ERR_TEXT_ENCODING)


def parse_pasted_text(text: str) -> list[Part]:
    if not isinstance(text, str) or not text.strip():
        raise ParseError(texts.SUBMISSION_ERR_CONTENT_EMPTY)
    return [TextChunk(_clean_plain_text(text))]


async def parse_uploaded_file(
    filename: str,
    data: bytes,
    *,
    tmp_dir: str,
    doc_runner: DocRunner | None = None,
) -> list[Part]:
    """按后缀分派四种格式；不信任浏览器给的 Content-Type。"""
    if not isinstance(filename, str) or not filename.strip():
        raise ParseError(texts.SUBMISSION_ERR_FILE_REQUIRED)
    suffix = os.path.splitext(filename.strip())[1].lower()
    if suffix not in ALLOWED_UPLOAD_SUFFIXES:
        raise ParseError(texts.SUBMISSION_ERR_FILE_EXT)
    if not isinstance(data, bytes) or not data:
        raise ParseError(texts.SUBMISSION_ERR_CONTENT_EMPTY)

    if suffix in (".md", ".txt"):
        return [TextChunk(decode_text_bytes(data))]
    if suffix == ".docx":
        return await asyncio.to_thread(_parse_docx, data)

    runner = doc_runner if doc_runner is not None else run_antiword_doc
    text = await runner(data, tmp_dir)
    if not text or not text.strip():
        raise ParseError(texts.SUBMISSION_ERR_CONTENT_EMPTY)
    return [TextChunk(_clean_plain_text(text))]


async def run_antiword_doc(data: bytes, tmp_dir: str) -> str:
    """用 `antiword` 提取 `.doc` 纯文字（UTF-8 mapping），超时 15 秒并杀净子进程。"""
    os.makedirs(tmp_dir, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=tmp_dir, prefix="doc-") as job_dir:
            doc_path = os.path.join(job_dir, "input.doc")
            out_path = os.path.join(job_dir, "output.txt")
            with open(doc_path, "wb") as handle:
                handle.write(data)

            with open(out_path, "wb") as out_handle:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "antiword",
                        "-m",
                        "UTF-8.txt",
                        "input.doc",
                        cwd=job_dir,
                        stdout=out_handle,
                        stderr=asyncio.subprocess.PIPE,
                    )
                except OSError:
                    raise ParseError(texts.SUBMISSION_ERR_DOC_FAILED) from None

                try:
                    _stdout, _stderr = await asyncio.wait_for(
                        proc.communicate(), timeout=DOC_SUBPROCESS_TIMEOUT_SECONDS
                    )
                except asyncio.TimeoutError:
                    proc.kill()
                    try:
                        await asyncio.wait_for(proc.communicate(), timeout=5.0)
                    except asyncio.TimeoutError:
                        pass
                    raise ParseError(texts.SUBMISSION_ERR_DOC_FAILED) from None

            if proc.returncode != 0:
                raise ParseError(texts.SUBMISSION_ERR_DOC_FAILED)
            with open(out_path, "rb") as handle:
                raw = handle.read(MAX_DOC_TEXT_BYTES + 1)
            if len(raw) > MAX_DOC_TEXT_BYTES:
                raise ParseError(texts.SUBMISSION_ERR_CONTENT_LEN)
            for encoding in ("utf-8", "gb18030"):
                try:
                    text = raw.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                raise ParseError(texts.SUBMISSION_ERR_DOC_FAILED)
            return text.replace("\f", "\n\n")
    except ParseError:
        raise
    except OSError:
        raise ParseError(texts.SUBMISSION_ERR_DOC_FAILED) from None


def _safe_xml(raw: bytes) -> ET.Element:
    # 双重防护：硬字节上限 + 禁 DTD/ENTITY 声明。禁掉声明后 Expat 只会处理 XML 预定义的
    # 5 个实体（&amp; 等），不存在实体递归展开与外部实体读取面，因此无需引入第三方 XML 库。
    if len(raw) > MAX_DOCX_XML_BYTES:
        raise ValueError("xml part too large")
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError("forbidden xml directive")
    return ET.fromstring(raw)


def _xml_text_or_none(elem: ET.Element | None, name: str) -> str | None:
    if elem is None:
        return None
    child = elem.find(f"{_W}{name}")
    if child is None:
        return None
    return child.get(f"{_W}val")


def _flag_on(rpr: ET.Element | None, name: str) -> bool:
    if rpr is None:
        return False
    node = rpr.find(f"{_W}{name}")
    if node is None:
        return False
    val = node.get(f"{_W}val")
    return val not in ("0", "false", "off")


def _wrap_run_text(text: str, bold: bool, italic: bool, strike: bool) -> str:
    if not text.strip() or not (bold or italic or strike):
        return text
    if strike:
        text = f"~~{text}~~"
    if italic:
        text = f"*{text}*"
    if bold:
        text = f"**{text}**"
    return text


def _resolve_part_path(target: str) -> str:
    """把 `word/_rels/document.xml.rels` 里的 Target 解析成包内规范化路径。"""
    raw = target.strip().replace("\\", "/")
    if raw.startswith("/"):
        norm = posixpath.normpath(raw.lstrip("/"))
    else:
        norm = posixpath.normpath(posixpath.join("word", raw))
    if not norm.startswith("word/") or ".." in norm.split("/"):
        raise ValueError("unsafe docx part target")
    return norm


def _parse_docx(data: bytes) -> list[Part]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID) from None

    with zf:
        infos = {info.filename: info for info in zf.infolist()}
        total_size = 0
        for info in zf.infolist():
            if info.flag_bits & 0x1:
                raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID)
            total_size += int(info.file_size)
            if total_size > MAX_DOCX_TOTAL_UNCOMPRESSED:
                raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID)
            if info.filename == "word/document.xml" and info.file_size > MAX_DOCX_XML_BYTES:
                raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID)
            if info.filename.startswith("word/media/") and info.file_size > MEDIA_MAX_BYTES:
                ext = os.path.splitext(info.filename)[1].lower()
                if ext in _DOCX_AUDIO_EXTS:
                    raise ParseError(texts.SUBMISSION_ERR_AUDIO_TOO_LARGE)
                raise ParseError(texts.SUBMISSION_ERR_IMAGE_TOO_LARGE)

        if "word/document.xml" not in infos:
            raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID)

        rels: dict[str, tuple[str, bool]] = {}
        try:
            if "word/_rels/document.xml.rels" in infos:
                rels_root = _safe_xml(zf.read("word/_rels/document.xml.rels"))
                for rel in rels_root.findall(f"{_REL}Relationship"):
                    rid = rel.get("Id")
                    target = rel.get("Target")
                    if isinstance(rid, str) and isinstance(target, str):
                        rels[rid] = (target, rel.get("TargetMode") == "External")
            doc_root = _safe_xml(zf.read("word/document.xml"))
        except ParseError:
            raise
        except (ET.ParseError, KeyError, ValueError, OSError, zipfile.BadZipFile):
            raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID) from None

        body = doc_root.find(f"{_W}body")
        if body is None:
            raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID)

        blocks: list[list[Part]] = []
        try:
            for child in body:
                if child.tag == f"{_W}p":
                    segs = _parse_paragraph(child, rels, zf)
                    if _segments_nonempty(segs):
                        blocks.append(segs)
                elif child.tag == f"{_W}tbl":
                    tbl_text = _parse_table(child, rels, zf)
                    if tbl_text.strip():
                        blocks.append([TextChunk(tbl_text)])
        except ParseError:
            raise
        except (KeyError, ValueError, OSError, zipfile.BadZipFile):
            raise ParseError(texts.SUBMISSION_ERR_DOCX_INVALID) from None

    flat: list[Part] = []
    for index, block in enumerate(blocks):
        if index > 0:
            flat.append(TextChunk("\n\n"))
        flat.extend(block)

    merged: list[Part] = []
    for part in flat:
        if isinstance(part, TextChunk) and not part.text:
            continue
        if isinstance(part, TextChunk) and merged and isinstance(merged[-1], TextChunk):
            merged[-1] = TextChunk(merged[-1].text + part.text)
        else:
            merged.append(part)
    if not any((p.text.strip() if isinstance(p, TextChunk) else True) for p in merged):
        raise ParseError(texts.SUBMISSION_ERR_CONTENT_EMPTY)
    return merged


def _segments_nonempty(segs: list[Part]) -> bool:
    return any(
        (isinstance(p, MediaChunk) or bool(p.text.strip())) for p in segs
    )


def _parse_paragraph(
    p: ET.Element,
    rels: dict[str, tuple[str, bool]],
    zf: zipfile.ZipFile,
) -> list[Part]:
    ppr = p.find(f"{_W}pPr")
    prefix = ""
    style = _xml_text_or_none(ppr, "pStyle")
    if isinstance(style, str):
        m = _HEADING_STYLE_RE.match(style.strip())
        if m:
            prefix = "#" * int(m.group(1)) + " "
    if ppr is not None and ppr.find(f"{_W}numPr") is not None:
        numpr = ppr.find(f"{_W}numPr")
        ilvl = _xml_text_or_none(numpr, "ilvl") if numpr is not None else None
        indent = 0
        if ilvl is not None and ilvl.isdigit():
            indent = min(int(ilvl), 5)
        prefix = ("  " * indent) + "- " + prefix

    segs: list[Part] = []
    _walk_inline(p, rels, zf, segs, False, False, False)
    if prefix and segs:
        if isinstance(segs[0], TextChunk):
            segs[0] = TextChunk(prefix + segs[0].text)
        else:
            segs.insert(0, TextChunk(prefix))
    return segs


def _walk_inline(
    node: ET.Element,
    rels: dict[str, tuple[str, bool]],
    zf: zipfile.ZipFile,
    out: list[Part],
    bold: bool,
    italic: bool,
    strike: bool,
) -> None:
    tag = node.tag
    if tag == f"{_W}t":
        text = node.text or ""
        if text:
            _append_text(out, _wrap_run_text(text, bold, italic, strike))
        return
    if tag == f"{_W}tab":
        _append_text(out, " ")
        return
    if tag in (f"{_W}br", f"{_W}cr"):
        _append_text(out, "\n")
        return
    if tag == f"{_W}pStyle" or tag == f"{_W}pPr" or tag == f"{_W}rPr":
        return
    if tag == f"{_W}hyperlink":
        rid = node.get(f"{_R}id")
        inner: list[Part] = []
        for child in node:
            _walk_inline(child, rels, zf, inner, bold, italic, strike)
        inner_text = "".join(p.text for p in inner if isinstance(p, TextChunk)).strip()
        if rid and rid in rels and inner_text:
            url, _external = rels[rid]
            if url.startswith(("http://", "https://")):
                safe_url = url.replace("(", "%28").replace(")", "%29")
                _append_text(out, f"[{inner_text}]({safe_url})")
                return
        for child in node:
            _walk_inline(child, rels, zf, out, bold, italic, strike)
        return
    if tag in (f"{_W}drawing", f"{_W}pict"):
        for blip in node.iter(f"{_A}blip"):
            embed = blip.get(f"{_R}embed")
            link = blip.get(f"{_R}link")
            if isinstance(embed, str) and embed:
                if embed not in rels or rels[embed][1]:
                    raise ValueError("bad embed relationship")
                part_path = _resolve_part_path(rels[embed][0])
                if not part_path.startswith("word/media/"):
                    raise ValueError("media outside word/media")
                raw = zf.read(part_path)
                ext = os.path.splitext(part_path)[1].lower()
                kind_hint = "audio" if ext in _DOCX_AUDIO_EXTS else "image"
                _append_part(out, MediaChunk(raw, kind_hint))
            elif isinstance(link, str) and link and link in rels and rels[link][1]:
                url = rels[link][0]
                if url.startswith(("http://", "https://")):
                    safe_url = url.replace("(", "%28").replace(")", "%29")
                    _append_text(out, f"![]({safe_url})")
        return
    if tag == f"{_W}r":
        rpr = node.find(f"{_W}rPr")
        b = bold or _flag_on(rpr, "b")
        i = italic or _flag_on(rpr, "i")
        s = strike or _flag_on(rpr, "strike")
        for child in node:
            if child.tag != f"{_W}rPr":
                _walk_inline(child, rels, zf, out, b, i, s)
        return
    for child in node:
        _walk_inline(child, rels, zf, out, bold, italic, strike)


def _append_text(out: list[Part], text: str) -> None:
    if not text:
        return
    if out and isinstance(out[-1], TextChunk):
        out[-1] = TextChunk(out[-1].text + text)
    else:
        out.append(TextChunk(text))


def _append_part(out: list[Part], part: Part) -> None:
    out.append(part)


def _plain_cell_text(p_elems: list[ET.Element], rels: dict[str, tuple[str, bool]], zf: zipfile.ZipFile) -> str:
    chunks: list[str] = []
    for p in p_elems:
        segs: list[Part] = []
        _walk_inline(p, rels, zf, segs, False, False, False)
        text = "".join(s.text for s in segs if isinstance(s, TextChunk)).strip()
        if text:
            chunks.append(text)
    joined = " ".join(chunks)
    return joined.replace("|", "\\|").replace("\n", " ")


def _parse_table(
    tbl: ET.Element,
    rels: dict[str, tuple[str, bool]],
    zf: zipfile.ZipFile,
) -> str:
    rows: list[list[str]] = []
    for tr in tbl.findall(f"{_W}tr"):
        cells: list[str] = []
        for tc in tr.findall(f"{_W}tc"):
            ps = list(tc.findall(f"{_W}p"))
            cells.append(_plain_cell_text(ps, rels, zf))
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    for r in rows:
        while len(r) < width:
            r.append("")
    header = "| " + " | ".join(rows[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(width)) + " |"
    lines = [header, sep]
    for r in rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)
