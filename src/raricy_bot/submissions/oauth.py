"""raricy.com OAuth 2.0 客户端（`profile` scope，上游 `docs/oauth.md` v1，D-171）。

站方 OAuth 端点返回的是**裸 JSON**（`access_token` / `sub`），不是站内 `{"code":200}` 信封。
不设置 `Origin` / `Referer`；令牌端点走 HTTP Basic 客户端鉴权（站方对 `/api/oauth/token`
豁免 CSRF）。access_token 只在登录瞬间用于读取 userinfo，之后不持久化。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from ..logging_setup import secret_registry

_MAX_OAUTH_RESPONSE_BYTES: int = 65_536
_MAX_ACCESS_TOKEN_CHARS: int = 4096


class OAuthError(Exception):
    """OAuth 交换或用户信息读取失败；`.code` 是稳定短 token，不含敏感数据。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OAuthUser:
    """`GET /api/oauth/userinfo` 的已校验资料。"""

    sub: str
    username: str
    avatar_url: str | None


def _clean_identity_text(value: Any, max_chars: int) -> str | None:
    if not isinstance(value, str) or not value or len(value) > max_chars:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    return value


class RaricyOAuthClient:
    """只负责 code 换 token 与读 userinfo；调用方持有并负责 `aclose()`。"""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        base_url: str,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            headers={"Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _bounded_json(
        self, method: str, path: str, **kwargs: Any
    ) -> tuple[int, dict[str, Any] | None]:
        try:
            async with self._client.stream(method, path, **kwargs) as response:
                status = int(response.status_code)
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > _MAX_OAUTH_RESPONSE_BYTES:
                        return status, None
                    chunks.append(chunk)
        except httpx.HTTPError:
            # 原 httpx 异常对象持有 request（含 Authorization 头），用 from None 断开链条，
            # 防止异常回溯或 __context__ 把 Basic/Bearer 凭据带出去。
            raise OAuthError("network_error") from None

        raw = b"".join(chunks)
        try:
            loaded = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return status, None
        if not isinstance(loaded, dict):
            return status, None
        return status, loaded

    async def exchange_code(self, code: str, redirect_uri: str) -> str:
        """用一次性 code 换 access_token；失败抛 `OAuthError` 且不重试。"""
        if not isinstance(code, str) or not code or len(code) > 512:
            raise OAuthError("invalid_code")
        status, payload = await self._bounded_json(
            "POST",
            "/api/oauth/token",
            auth=httpx.BasicAuth(self._client_id, self._client_secret),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
        if status != 200 or payload is None:
            raise OAuthError("token_exchange_failed")
        token = payload.get("access_token")
        if (
            not isinstance(token, str)
            or not token
            or len(token) > _MAX_ACCESS_TOKEN_CHARS
            or any(ord(ch) < 33 or ord(ch) == 127 for ch in token)
        ):
            raise OAuthError("token_exchange_failed")
        token_type = payload.get("token_type")
        if token_type is not None and (
            not isinstance(token_type, str) or token_type.lower() != "bearer"
        ):
            raise OAuthError("token_exchange_failed")
        secret_registry().register(token)
        return token

    async def fetch_userinfo(self, access_token: str) -> OAuthUser:
        """读取 userinfo；被封号或令牌失效时站方返回非 200/invalid_token。"""
        status, payload = await self._bounded_json(
            "GET",
            "/api/oauth/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if status != 200 or payload is None:
            raise OAuthError("userinfo_failed")
        sub = _clean_identity_text(payload.get("sub"), 128)
        username = _clean_identity_text(payload.get("username"), 64)
        avatar = payload.get("avatar_url")
        if avatar is not None and (
            not isinstance(avatar, str)
            or len(avatar) > 2048
            or any(ord(ch) < 32 for ch in avatar)
        ):
            avatar = None
        if sub is None or username is None:
            raise OAuthError("userinfo_invalid")
        return OAuthUser(sub=sub, username=username, avatar_url=avatar)
