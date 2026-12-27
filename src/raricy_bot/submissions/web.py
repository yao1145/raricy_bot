"""Logos 投稿 Web 服务（`aiohttp.web`，INTERFACES §64、D-171）。

只暴露两类页面与四个 JSON 接口：投稿页、「我的投稿」。候选池（排队列表）不在任何
网页或接口上提供（无论是否登录）。匿名投稿的真实身份不出现在任何响应里。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from aiohttp import web

from .. import texts
from ..blog_records import utc8_day
from ..logging_setup import get_logger, log_event
from ..submission_records import (
    DAILY_SUBMISSION_LIMIT,
    OAUTH_STATE_COOKIE_NAME,
    OAUTH_STATE_TTL_SECONDS,
    SESSION_COOKIE_NAME,
    SUBMISSION_CATEGORIES,
    SUBMISSION_CONTENT_MAX_UNITS,
    SUB_PUBLISHED,
    TITLE_MAX_UNITS,
    SubmissionRow,
    SubmissionSession,
)
from .oauth import OAuthError, RaricyOAuthClient
from .service import (
    SessionIdentity,
    SubmissionFields,
    SubmissionReject,
    status_hint,
    status_label,
)

_logger = get_logger("submissions.web")

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_FILES: dict[str, tuple[str, str]] = {
    "app.css": ("app.css", "text/css"),
    "app.js": ("app.js", "application/javascript"),
    "icon.svg": ("icon.svg", "image/svg+xml"),
}

_ALLOWED_FORM_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "input_mode",
        "content",
        "anonymous",
        "origin_kind",
        "category",
        "visibility",
        "file",
    }
)
_SHORT_FIELD_BYTES: int = 64 * 1024
_MAX_PAGE: int = 100_000

_CSP_VALUE: str = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _origin_tuple(value: str) -> tuple[str, str, int] | None:
    try:
        parsed = urllib.parse.urlsplit(value.strip())
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if not host or scheme not in ("http", "https"):
            return None
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
        if parsed.username is not None or parsed.password is not None:
            return None
        return scheme, host, port
    except ValueError:
        return None


def _safe_next_path(value: str | None) -> str:
    """只允许站内相对路径，拒绝 `//host`、`\\`、控制字符等开放重定向写法。"""
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or len(value) > 512
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        return "/"
    return value


def _valid_uuid(value: str | None) -> bool:
    if not value:
        return False
    try:
        return str(uuid.UUID(value)).lower() == value.lower()
    except (ValueError, TypeError, AttributeError):
        return False


def _json_error(status: int, message: str) -> web.Response:
    return web.json_response({"code": status, "message": message}, status=status)


class SubmissionWebServer:
    """独立监听端口的 aiohttp 服务；复用共享 `Store` 与 `SubmissionService`，不拥有它们。"""

    def __init__(
        self,
        *,
        config: Any,
        site_base_url: str,
        store: Any,
        service: Any,
        oauth_client: RaricyOAuthClient,
        clock: Any,
    ) -> None:
        self._config = config
        self._site_base_url = site_base_url.rstrip("/")
        self._store = store
        self._service = service
        self._oauth = oauth_client
        self._clock = clock
        self._secure_cookies = config.public_origin.startswith("https://")
        self._expected_origin = _origin_tuple(config.public_origin)
        self._runner: web.AppRunner | None = None
        self._index_html: bytes = b""
        self._static_bytes: dict[str, tuple[bytes, str]] = {}

    async def start(self) -> None:
        if self._runner is not None:
            return
        self._index_html = (_STATIC_DIR / "index.html").read_bytes()
        self._static_bytes = {}
        for key, (filename, content_type) in _STATIC_FILES.items():
            self._static_bytes[key] = ((_STATIC_DIR / filename).read_bytes(), content_type)

        app = web.Application(
            middlewares=[self._security_middleware],
            client_max_size=self._config.max_upload_bytes,
        )
        app.on_response_prepare.append(self._on_response_prepare)
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/static/{name}", self._handle_static)
        app.router.add_get("/auth/login", self._handle_login)
        app.router.add_get("/oauth/callback", self._handle_oauth_callback)
        app.router.add_post("/auth/logout", self._handle_logout)
        app.router.add_get("/api/me", self._handle_me)
        app.router.add_get("/api/my/submissions", self._handle_my_submissions)
        app.router.add_post("/api/submissions", self._handle_create_submission)

        runner = web.AppRunner(app, shutdown_timeout=5.0)
        await runner.setup()
        try:
            site = web.TCPSite(runner, self._config.host, self._config.port)
            await site.start()
        except BaseException:
            await runner.cleanup()
            raise
        self._runner = runner
        log_event(_logger, logging.INFO, "submission.web_started", status="listening")

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        if runner is None:
            return
        await runner.cleanup()
        log_event(_logger, logging.INFO, "submission.web_stopped")

    @web.middleware
    async def _security_middleware(
        self, request: web.Request, handler: Any
    ) -> web.StreamResponse:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = exc
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", _CSP_VALUE)
        if request.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
        else:
            response.headers["Cache-Control"] = "no-store"
        return response

    async def _on_response_prepare(
        self, _request: web.Request, response: web.StreamResponse
    ) -> None:
        # 兜底：即使框架在 middleware 之外（如 body 超限 413）生成响应，也补齐安全头。
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", _CSP_VALUE)
        response.headers.setdefault("Cache-Control", "no-store")

    def _origin_ok(self, request: web.Request) -> bool:
        raw_origin = request.headers.get("Origin")
        if not raw_origin:
            referer = request.headers.get("Referer")
            if not referer:
                return False
            parsed = urllib.parse.urlsplit(referer)
            raw_origin = f"{parsed.scheme}://{parsed.netloc}"
        got = _origin_tuple(raw_origin)
        return got is not None and got == self._expected_origin

    async def _current_session(
        self, request: web.Request
    ) -> tuple[SessionIdentity | None, str | None]:
        token = request.cookies.get(SESSION_COOKIE_NAME, "")
        if (
            not isinstance(token, str)
            or not 32 <= len(token) <= 128
            or not token.isascii()
        ):
            return None, None
        token_hash = _sha256_hex(token)
        rec: SubmissionSession | None = await self._store.get_session(
            token_hash, float(self._clock())
        )
        if rec is None:
            return None, token_hash
        return SessionIdentity(rec.user_sub, rec.username, rec.avatar_url), token_hash

    async def _handle_index(self, request: web.Request) -> web.Response:
        session, _ = await self._current_session(request)
        if session is not None:
            return web.Response(
                body=self._index_html, content_type="text/html", charset="utf-8"
            )
        html = (
            "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{texts.SUBMISSION_LANDING_INTRO}</title>"
            "<link rel=\"icon\" type=\"image/svg+xml\" href=\"/static/icon.svg\">"
            "<link rel=\"stylesheet\" href=\"/static/app.css\"></head>"
            "<body class=\"landing-body\"><main class=\"landing-card card\">"
            f"<h1>{texts.SUBMISSION_LANDING_INTRO}</h1>"
            f"<p class=\"landing-text\">{texts.SUBMISSION_LANDING_DESC}</p>"
            f"<p class=\"landing-text\">{texts.SUBMISSION_LANDING_RULES}</p>"
            f"<a class=\"btn btn-primary-solid btn-lg\" href=\"/auth/login\">{texts.SUBMISSION_LANDING_LOGIN_TEXT}</a>"
            "</main></body></html>"
        )
        return web.Response(text=html, content_type="text/html", charset="utf-8")

    async def _handle_static(self, request: web.Request) -> web.Response:
        name = request.match_info.get("name", "")
        entry = self._static_bytes.get(name)
        if entry is None:
            return web.Response(status=404, text="not found")
        data, content_type = entry
        return web.Response(body=data, content_type=content_type, charset="utf-8")

    async def _handle_login(self, request: web.Request) -> web.Response:
        state = secrets.token_urlsafe(24)
        next_path = _safe_next_path(request.query.get("next", "/"))
        now = float(self._clock())
        await self._store.create_oauth_state(
            _sha256_hex(state),
            next_path,
            now + OAUTH_STATE_TTL_SECONDS,
            now,
        )
        params = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": self._config.oauth_client_id,
                "redirect_uri": self._config.redirect_uri,
                "state": state,
                "scope": "profile",
            }
        )
        response = web.Response(
            status=302,
            headers={"Location": f"{self._site_base_url}/oauth/authorize?{params}"},
        )
        response.set_cookie(
            OAUTH_STATE_COOKIE_NAME,
            state,
            max_age=OAUTH_STATE_TTL_SECONDS,
            httponly=True,
            secure=self._secure_cookies,
            samesite="Lax",
            path="/",
        )
        return response

    def _html_error(self, status: int, message: str) -> web.Response:
        import html as html_lib

        safe_msg = html_lib.escape(message)
        page = (
            "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{texts.SUBMISSION_LANDING_INTRO}</title>"
            "<link rel=\"icon\" type=\"image/svg+xml\" href=\"/static/icon.svg\">"
            "<link rel=\"stylesheet\" href=\"/static/app.css\"></head>"
            "<body class=\"landing-body\"><main class=\"landing-card card\">"
            f"<h1>{texts.SUBMISSION_LANDING_INTRO}</h1>"
            f"<div class=\"alert alert-danger\" role=\"alert\">{safe_msg}</div>"
            f"<a class=\"btn btn-primary-solid btn-lg\" href=\"/\">{texts.SUBMISSION_BACK_HOME_TEXT}</a>"
            "</main></body></html>"
        )
        return web.Response(text=page, status=status, content_type="text/html", charset="utf-8")

    async def _handle_oauth_callback(self, request: web.Request) -> web.Response:
        code = request.query.get("code", "")
        state = request.query.get("state", "")
        cookie_state = request.cookies.get(OAUTH_STATE_COOKIE_NAME, "")
        now = float(self._clock())

        if (
            not code
            or len(code) > 512
            or not state
            or len(state) > 256
            or not cookie_state
            or not hmac.compare_digest(cookie_state, state)
        ):
            resp = self._html_error(400, texts.SUBMISSION_ERR_OAUTH_STATE)
            resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
            return resp

        next_path = await self._store.consume_oauth_state(_sha256_hex(state), now)
        if next_path is None:
            resp = self._html_error(400, texts.SUBMISSION_ERR_OAUTH_STATE)
            resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
            return resp

        try:
            access_token = await self._oauth.exchange_code(
                code, self._config.redirect_uri
            )
            user = await self._oauth.fetch_userinfo(access_token)
        except OAuthError as exc:
            log_event(
                _logger,
                logging.WARNING,
                "submission.oauth_failed",
                reason=exc.code,
                error="OAuthError",
            )
            resp = self._html_error(502, texts.SUBMISSION_ERR_OAUTH)
            resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
            return resp

        session_token = secrets.token_urlsafe(32)
        token_hash = _sha256_hex(session_token)
        await self._store.create_session(
            SubmissionSession(
                token_hash=token_hash,
                user_sub=user.sub,
                username=user.username,
                avatar_url=user.avatar_url,
                created_at=now,
                expires_at=now + self._config.session_ttl_seconds,
            )
        )
        safe_next = _safe_next_path(next_path)
        response = web.Response(status=302, headers={"Location": safe_next})
        response.set_cookie(
            SESSION_COOKIE_NAME,
            session_token,
            max_age=self._config.session_ttl_seconds,
            httponly=True,
            secure=self._secure_cookies,
            samesite="Lax",
            path="/",
        )
        response.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
        return response

    async def _handle_logout(self, request: web.Request) -> web.Response:
        if not self._origin_ok(request):
            return _json_error(403, texts.SUBMISSION_ERR_CSRF)
        _session, token_hash = await self._current_session(request)
        if token_hash is not None:
            await self._store.delete_session(token_hash)
        response = web.json_response({"code": 200, "ok": True})
        response.del_cookie(SESSION_COOKIE_NAME, path="/")
        return response

    async def _handle_me(self, request: web.Request) -> web.Response:
        session, _ = await self._current_session(request)
        if session is None:
            return _json_error(401, texts.SUBMISSION_ERR_NOT_LOGGED_IN)
        now = float(self._clock())
        used = await self._store.count_submissions_for_day(
            session.user_sub, utc8_day(now)
        )
        return web.json_response(
            {
                "code": 200,
                "username": session.username,
                "avatar_url": session.avatar_url,
                "today_used": used,
                "daily_limit": DAILY_SUBMISSION_LIMIT,
                "categories": list(SUBMISSION_CATEGORIES),
                "max_title_chars": TITLE_MAX_UNITS,
                "max_content_chars": SUBMISSION_CONTENT_MAX_UNITS,
            }
        )

    def _item_json(self, row: SubmissionRow) -> dict[str, Any]:
        blog_url: str | None = None
        if row.status == SUB_PUBLISHED and _valid_uuid(row.site_blog_id):
            blog_url = f"{self._site_base_url}/blog/{row.site_blog_id}"
        return {
            "id": row.id,
            "title": row.title,
            "category": row.category,
            "origin_kind": row.origin_kind,
            "anonymous": row.anonymous,
            "visibility": row.visibility,
            "status": row.status,
            "status_label": status_label(row.status),
            "status_hint": status_hint(row.status),
            "blog_url": blog_url,
            "created_at": row.created_at,
            "day": row.day,
        }

    async def _handle_my_submissions(self, request: web.Request) -> web.Response:
        session, _ = await self._current_session(request)
        if session is None:
            return _json_error(401, texts.SUBMISSION_ERR_NOT_LOGGED_IN)
        try:
            page = int(request.query.get("page", "1"))
        except ValueError:
            page = 1
        page = min(max(page, 1), _MAX_PAGE)
        rows, total = await self._store.list_user_submissions(
            session.user_sub, page=page, per_page=20
        )
        return web.json_response(
            {
                "code": 200,
                "items": [self._item_json(r) for r in rows],
                "page": page,
                "per_page": 20,
                "total": total,
            }
        )

    @staticmethod
    async def _read_part_bounded(part: Any, limit: int, message: str) -> bytes:
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = await part.read_chunk(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise SubmissionReject(413, message)
            chunks.append(chunk)
        return b"".join(chunks)

    async def _read_multipart(
        self, request: web.Request
    ) -> dict[str, Any]:
        if request.content_type != "multipart/form-data":
            raise SubmissionReject(400, texts.SUBMISSION_ERR_MULTIPART)
        fields: dict[str, str] = {}
        file_payload: tuple[str, bytes] | None = None
        try:
            reader = await request.multipart()
            async for part in reader:
                name = part.name
                if not isinstance(name, str) or name not in _ALLOWED_FORM_FIELDS:
                    raise SubmissionReject(400, texts.SUBMISSION_ERR_UNKNOWN_FIELD)
                if part.filename is not None or name == "file":
                    if file_payload is not None:
                        raise SubmissionReject(400, texts.SUBMISSION_ERR_UNKNOWN_FIELD)
                    raw = await self._read_part_bounded(
                        part, self._config.max_upload_bytes, texts.SUBMISSION_ERR_FILE_TOO_LARGE
                    )
                    size = len(raw)
                    filename = part.filename if isinstance(part.filename, str) else ""
                    if filename or size > 0:
                        file_payload = (filename, raw)
                    continue

                limit = (
                    self._config.max_upload_bytes
                    if name == "content"
                    else _SHORT_FIELD_BYTES
                )
                raw = await self._read_part_bounded(
                    part, limit, texts.SUBMISSION_ERR_BODY_TOO_LARGE
                )
                try:
                    value = raw.decode("utf-8")
                except UnicodeDecodeError:
                    raise SubmissionReject(400, texts.SUBMISSION_ERR_TEXT_ENCODING) from None
                if name in fields:
                    raise SubmissionReject(400, texts.SUBMISSION_ERR_UNKNOWN_FIELD)
                fields[name] = value
        except web.HTTPRequestEntityTooLarge:
            raise SubmissionReject(413, texts.SUBMISSION_ERR_BODY_TOO_LARGE) from None
        except web.HTTPException:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_MULTIPART) from None
        except ValueError:
            raise SubmissionReject(400, texts.SUBMISSION_ERR_MULTIPART) from None

        return {
            "fields": fields,
            "filename": file_payload[0] if file_payload else None,
            "file_bytes": file_payload[1] if file_payload else None,
        }

    async def _handle_create_submission(self, request: web.Request) -> web.Response:
        session, _ = await self._current_session(request)
        if session is None:
            return _json_error(401, texts.SUBMISSION_ERR_NOT_LOGGED_IN)
        if not self._origin_ok(request):
            return _json_error(403, texts.SUBMISSION_ERR_CSRF)

        try:
            parsed = await self._read_multipart(request)
            fields = parsed["fields"]
            anonymous_raw = fields.get("anonymous", "")
            if anonymous_raw not in ("0", "1"):
                raise SubmissionReject(400, texts.SUBMISSION_ERR_INPUT_MODE)
            submission_fields = SubmissionFields(
                title=fields.get("title", ""),
                input_mode=fields.get("input_mode", ""),
                anonymous=(anonymous_raw == "1"),
                origin_kind=fields.get("origin_kind", ""),
                category=fields.get("category", ""),
                visibility=fields.get("visibility", ""),
                content=fields.get("content", ""),
                filename=parsed["filename"],
                file_bytes=parsed["file_bytes"],
            )
            row = await self._service.submit(
                session=session, fields=submission_fields
            )
        except SubmissionReject as exc:
            return _json_error(exc.http_status, exc.message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 兜底不泄露异常原文
            log_event(
                _logger,
                logging.ERROR,
                "submission.create_failed",
                error=type(exc).__name__,
                http_status=500,
            )
            return _json_error(500, texts.SUBMISSION_ERR_INTERNAL)

        return web.json_response(
            {"code": 200, "item": self._item_json(row)}, status=200
        )
