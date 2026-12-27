"""完整版的投稿装配（仅 `__main__.py` 引用；Light 不打包本模块，INTERFACES §64）。

门面持有投稿 Web 服务与 OAuth HTTP 客户端的生命周期；共享的 `SiteClient`、`Store`、
`Redactor` 归 `BotApp` 所有，本模块绝不关闭它们。
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

import httpx

from ..blog_records import BlogScope
from ..site.models import Author
from .oauth import RaricyOAuthClient
from .service import SubmissionService
from .web import SubmissionWebServer


class SubmissionSubsystem:
    """拥有 `start()` / `stop()` 生命周期的投稿子系统门面。"""

    def __init__(
        self,
        *,
        config: Any,
        store: Any,
        scope: BlogScope,
        service: SubmissionService,
        web_server: SubmissionWebServer,
        oauth_client: RaricyOAuthClient,
        clock: Callable[[], float],
    ) -> None:
        self._config = config
        self._store = store
        self._scope = scope
        self._service = service
        self._web = web_server
        self._oauth = oauth_client
        self._clock = clock
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        for directory in (self._config.storage_dir, self._config.files_dir, self._config.tmp_dir):
            os.makedirs(directory, exist_ok=True)
            if os.name == "posix":
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass
        # 恢复必须先于 Web 对外服务与调度抽稿：清点上进程遗留的 selected 行。
        await self._store.recover_submission_state(
            self_user_id=self._scope.self_user_id, now=float(self._clock())
        )
        await self._web.start()
        self._started = True

    async def stop(self) -> None:
        self._started = False
        for closer in (self._web.stop, self._oauth.aclose):
            try:
                await closer()
            except Exception as exc:  # noqa: BLE001 - 关闭阶段不能因投稿清理异常阻断主关闭链
                from ..logging_setup import get_logger, log_event
                import logging

                log_event(
                    get_logger("submissions.assembly"),
                    logging.WARNING,
                    "submission.stop_failed",
                    error=type(exc).__name__,
                )


def build_submission_service(
    *,
    config: Any,
    user: Author,
    store: Any,
    client: Any,
    redactor: Any,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> SubmissionSubsystem:
    """构造投稿子系统（不创建、不持有 SiteClient 与 Store 的所有权）。"""
    sub_cfg = config.submissions
    scope = BlogScope(site_base_url=config.site.base_url, self_user_id=user.id)
    oauth_client = RaricyOAuthClient(
        client_id=sub_cfg.oauth_client_id,
        client_secret=sub_cfg.oauth_client_secret,
        base_url=config.site.base_url,
        timeout_seconds=sub_cfg.oauth_timeout_seconds,
        transport=transport,
    )
    service = SubmissionService(
        config=sub_cfg,
        store=store,
        scope=scope,
        client=client,
        redactor=redactor,
        clock=clock,
    )
    web_server = SubmissionWebServer(
        config=sub_cfg,
        site_base_url=config.site.base_url,
        store=store,
        service=service,
        oauth_client=oauth_client,
        clock=clock,
    )
    return SubmissionSubsystem(
        config=sub_cfg,
        store=store,
        scope=scope,
        service=service,
        web_server=web_server,
        oauth_client=oauth_client,
        clock=clock,
    )
