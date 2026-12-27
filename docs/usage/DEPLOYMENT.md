# 远程 Linux 服务器部署指南

## 2026-10-20 迁移至 rocky2-ts

当前生产主机为 `ssh rocky2-ts`。本次迁移现有凭据与运行数据，保持单副本及原功能开关。
下文早期部署记录中的 `rocky` 是旧主机；日常运维应连接新主机。

| 服务 | 新主机部署位置 | 运行方式与管理入口 |
|---|---|---|
| raricy_bot | `/opt/raricy_bot` | `docker compose`；运维端口仅在容器内 |
| raricy_capital | `/opt/raricy-funds`；配置 `/etc/raricy-funds`；数据 `/var/lib/raricy-funds` | `raricy-funds.service`；`127.0.0.1:8137` |
| raricy_auto_checkin | `/opt/raricy/app`；数据 `/opt/raricy/data`；独立密钥 `/opt/raricy/key` | `raricy-checkin` 容器；`127.0.0.1:5000` |

机器人沿用镜像 `raricy-bot:kb-model-tool-20261013-192011`，100 个 Python 模块与旧实例一致；
801 个部署文件、22 个持久数据文件、78 个归档文件在启动前逐项核对哈希。
配置、环境变量、知识库、稿库、记忆、画像及配额账本保留。

资金服务的 168 个运行文件（含账本、历史备份、日志与独立传输的凭据）校验一致。
先以 `live: false` 验证两只基金登录与恢复状态、创建内部备份，再恢复原 `live: true` 配置。
应用代码与原虚拟环境保留，目标系统安装 Python 3.12.15。
签到服务在新主机使用旧运行镜像作为离线构建基础重建源码，21 个代码文件和 19 项依赖版本一致；
7 个数据文件和独立密钥校验一致，19 个账号可解密，打卡与转账定时配置保留。

切换后，机器人 `/livez`、`/readyz`、`/archivez` 均为 200；资金服务两只基金已登录、
网络健康、无运行错误；签到健康、打卡状态及转账状态接口均为 200。三个服务已启用自动启动。
验收未手动触发站内消息、签到、转账或交易；生产调度沿用原配置运行。

旧主机两个容器均已停止，Docker 重启策略设为 `no`；资金服务已停止并禁用开机启动。
两个容器停止时超过 30 秒等待上限，退出码为 137；停机快照及目标数据库完整性检查均通过。
机器人启动时有一条 `app.cleanup_failed error=OperationalError`：旧实例日志中也有 123 次，
属于已有清理故障，根因尚未定位，当前健康探针正常。

迁移备份位置：机器人两端均为 `/opt/raricy_bot/.deploy-backups/migrate-rocky2-20261020`；
另两个服务在旧主机 `/home/rocky/.raricy-migrate-20261020`、新主机 `/root/.raricy-migrate-20261020`。
备份含敏感数据，目录限制访问；资金凭据与管理令牌独立传输，未混入应用及数据归档。
旧主机原数据保留。回退须先停止新实例，并将切换后的最新数据按同一单写者流程迁回；
不能直接启动旧副本或用迁移前账本覆盖新数据。

## 2026-12-21 聊天流式输出部署（rocky2-ts）

已将聊天主回复切换到站点生成任务接口（chat-bot.md §7.8，D-170），运行镜像为
`raricy-bot:chat-streaming-20261221-2305`，由旧镜像 `raricy-bot:kb-model-tool-20261013-192011`
增量构建（只替换 site-packages 中的 `raricy_bot` 包并清理旧字节码）。部署配置在
`/opt/raricy_bot/config.yaml` 的 `behavior` 下新增 `streaming_enabled: true`。

部署前一致性备份位于 `/opt/raricy_bot/.deploy-backups/chat-streaming-20261221-230244`，
含旧 `config.yaml`、旧 `docker-compose.override.yml`、旧源码树与 SQLite `bot.db` 快照。
变更模块在容器内哈希与验收源码一致；容器 healthy，`site.login`/`sse.connected` 正常，
用部署后的 `SiteClient` 对真实站点创建并取消生成任务成功（未提交分块、未发布消息）。

离线验证：新增 generation 客户端、稳定前缀、流式发送器、模型/工具流式与 App 集成用例，
相关模块与回归共 662 项通过，另有 3 项 App 流式端到端用例通过；真实聊天流式观感与
真实工具轮流式仍待用户在站内发消息验收。旧主机 rocky 上的机器人容器保持停止。

## 2026-12-27 用户投稿站点上线（rocky2-ts）

用户已授权上线，线上站点 `https://logos.raricy.com`（回调
`https://logos.raricy.com/oauth/callback`）已部署并完成基础设施与公网 HTTPS 验证；真实用户 OAuth
同意授权后的投稿与发文链路待用户浏览器验收（清单见 [USAGE.md](USAGE.md#用户投稿站点)）。

- **运行镜像与代码**：新镜像 `raricy-bot:submissions-20261227-180638`，基于线上原镜像
  `raricy-bot:chat-streaming-20261221-2305`（其 `site-packages/raricy_bot` 经哈希核对与 HEAD `9cefd3b`
  逐文件一致）构建：`apt` 安装 `antiword`（腾讯内网镜像源，含 `UTF-8.txt` 映射）+
  `pip install --no-deps --force-reinstall` 本地构建的 wheel（含 `submissions/static/*` 包数据）。
  构建前在 `--read-only --network none` 下以 uid `10001` 做过 `load_config` / `antiword` / 静态文件预检。
- **配置改动（服务器 `/opt/raricy_bot/config.yaml`）**：保留其余全部小节与 `偶发感想` 原值不动；
  `blog.tasks` 删除 `新闻速览`，`连载文学` 由服务器的 `21:00` / `maybe` / `probability: 0.5` 改为
  `tier: must`、`schedule: ["20:00"]`、`category_id: 4`、`drafts_dir: './drafts'`、
  `prefer_submissions: true`（去掉 `probability`；池空退回 `./drafts` 连载稿库）。新增
  `submissions` 段：`enabled: true`、`host: "0.0.0.0"`（容器内）、`port: 8081`、
  `public_origin: "https://logos.raricy.com"`、`storage_dir: "./data/submissions"`（容器内
  `/app/data/submissions`，位于 `bot-data` 卷）。`oauth_client_id/secret` 由用户提供，写入
  `/opt/raricy_bot/.env`（权限保持 `0600`）的 `LOGOS_OAUTH_CLIENT_ID` / `LOGOS_OAUTH_CLIENT_SECRET`；
  本地临时凭据文件 `.tmp` 核对 SHA-256 一致后已删除。用户提供的回调与代码路径完全一致。
- **Compose 覆盖**：基础 `docker-compose.yml` 未改，`docker-compose.override.yml` 固定新镜像 tag、
  注入两个 `LOGOS_OAUTH_*` 环境变量，并发布回环端口 **`127.0.0.1:18081:8081`**。**注意：本机宿主
  `8081` 已被 `reactive-md-web`（Caddy file-server）占用，所以线上不能用宿主 `8081`**。切换命令使用
  `docker compose up -d --no-build bot`（避免 Compose 按基础文件重新全量构建）。
- **域名与 TLS（Cloudflare + 边缘 Caddy，不是宿主 Nginx）**：服务器公网 IPv4 为 `140.143.121.59`
  （IPv6 `2402:4e00:c050:2800:6ece:2dc8:3a6a:0`），用机器上已有的 `CF_API_TOKEN` 创建
  `logos.raricy.com` 的 `A` / `AAAA` 记录（`proxied=false`，TTL 120）。公网 80/443 由边缘 Caddy 容器
  **`spiritality-test-edge-1`**（`network_mode: host`）监听，配置文件为
  `/opt/spiritality-test/Caddyfile.dns`（挂载 `/etc/caddy/Caddyfile:ro,Z`），沿用了同文件里其它子域的
  `tls { dns cloudflare {env.CF_API_TOKEN}; resolvers 1.1.1.1 1.0.0.1 }` DNS-01 配置。追加块已备份并
  **原地写入**（不能用 rename/replace 覆盖单文件 bind mount，否则容器仍读旧 inode），执行
  `caddy validate` 与 `caddy reload` 平滑重载。Let's Encrypt 证书已签发成功（严格 CA 校验通过）。
  块内 `reverse_proxy` 指向 `127.0.0.1:18081`，含 `request_body { max_size 64MB }` 与 `read_timeout 180s`。
- **备份位置**：机器人配置/`.env`/Compose/SQLite 一致性快照/原运行镜像信息位于
  `/opt/raricy_bot/.deploy-backups/submissions-180638/`（`.env` 权限 `0600`；回滚用原
  `image: raricy-bot:chat-streaming-20261221-2305` 并恢复对应 `config.yaml` / override 后
  `docker compose up -d --no-build bot`）。Caddyfile 备份位于
  `/opt/spiritality-test/.backups/Caddyfile.dns.before-logos-*`。另外宿主机 NAT 的 Docker 规则严格限定
  `-d 127.0.0.1/32` 且 `docker-proxy` 只监听 `127.0.0.1:18081`；公网 `http://IP:18081` 外部 HTTP 请求
  超时无法到达容器，只开放 Caddy 反代 HTTPS 入口。
- **已验证与未验证边界**：已验证容器 healthy、`site.login`/`sse.connected`、`submission.web_started`、
  回环与公网 HTTPS 落地页 200（含 CSP/`no-store`）、`/api/me` 401、静态资源 200、`/auth/login` 302 指向
  `https://raricy.com/oauth/authorize` 且 `client_id`（哈希比对）、`redirect_uri`、`scope=profile`
  精确一致、真实 Chrome 渲染零 JS/HTTP 报错、同机 `ling`/`fish`/`yaozi` HTTPS 仍 200。启动时仍出现
  `app.cleanup_failed error=OperationalError`（本文件早先迁移记录中已存在的既有问题，非本次引入）。
  另观察：本机所在腾讯云大陆机房对未备案子域的 **HTTP 80** 请求会在上游重定向到
  `dnspod.qcloud.com/webblock`（`ling`/`fish` 也一样）；**HTTPS 443 正常**，OAuth 回调走 HTTPS 不受影响。

## 全局记忆与旧个人命令退役升级

全局管理使用管理员私聊中的 `list`、`suggest <内容>`、`approve`、`reject`、`delete` 五条命令。
`list` 同时列出已生效记忆和候选，长列表分页发送；批准后的共同记忆用于私聊、大区与博客评论。
旧 GM-A / GM-L 条目和候选保留，读取时合并为全局池，个人资料统一使用 `/persona`。
用户画像介绍见 [PERSONA_INTRO.md](PERSONA_INTRO.md)，管理与迁移契约见 D-167 / D-168。

升级前保留当前镜像与源码、配置及一致性数据备份；增量镜像同步 `/app/src/raricy_bot` 和安装包目录。
候选镜像先在无网络、临时数据目录中检查全局读取、候选审批与分页，再替换单个生产容器。
切换后核对运行模块哈希、`/livez`、`/readyz` 和画像装配状态；失败时回退镜像与代码，不覆盖当前数据。

## 2026-10-12 用户画像部署记录（Linux 完整版）

2026-10-12 21:35（UTC+8）已部署画像混合引用清理补丁至 `rocky:/opt/raricy_bot`，镜像为
`raricy-bot:persona-refs-20261012-133511`。启用 `persona.enabled` 与自动更新能力；
每位用户仍须在本人私聊中通过 `/persona` 完成访谈、审查和确认。画像默认私有，
`on/off/edit` 管理使用与修改，公开需要预览并确认独立副本。Light 发行版未改动。

本次只更新画像撰写模块和相关说明；初稿及自动更新已取消来源数量、跨日期门槛。
无依据的维度不生成特征，允许空特征列表，信息有限时短文可以更短。模型请求明确列出可用引用，
特征的混合引用仅剔除未知标签，保留有效引用；清理后无有效引用、非字符串或超长列表仍拒绝。
阅读摘要继续严格校验引用，严格 JSON 与用户锁定项保护保持有效。
配置、凭据、原持久卷和现有问答保留。7 个必要离线用例及 Linux Python 3.12 候选镜像检查通过，
运行模块哈希一致，画像装配成功，
`livez`、`readyz` 均为 200。最终提示词的真实模型生成仍待验收，模拟产出未保存。
备份位于 `/opt/raricy_bot/.deploy-backups/persona-refs-20261012-133511`，包含改动文件、配置、
旧镜像标记及一致性 SQLite/记忆副本。回退遵循 §4.2.3，保留当前运行数据。
实际访谈与短文质量由用户审阅，见 [USAGE §3.5](USAGE.md#35-用户画像-persona)。

## Exa 网页读取首次部署

2026-10-12 12:34（UTC+8）已部署至 `ssh rocky:/opt/raricy_bot`，该次镜像为
`raricy-bot:fetch-20261012-043426`（标签时间为 UTC）。`mcp.features.fetch` 已启用，
Exa 工具列表包含 `web_search_exa,web_fetch_exa`，复用原授权密钥池与凭据。
使用 `/fetch 网页URL [要求]`，每轮一个 HTTP(S) URL，宿主将完整工具结果限制为 5000 字符。
部署配置追加静态 fetch 说明，其余功能配置及持久卷保留。

本地 102 项定向离线检查通过；增量镜像校验配置、实际导入目录与 5000 字符截断。
部署后 5 个改动模块哈希一致，存活、就绪均为 200，容器 healthy。
生产容器使用实际 Exa 适配器读取 `https://example.com` 成功，返回 964 字符，搜索与 fetch 均可用；
未发送站内测试消息。源码、配置、旧镜像覆盖文件与一致性 SQLite 备份位于
`/opt/raricy_bot/.deploy-backups/fetch-20261012-043426`。回退保留当前数据卷，恢复备份的
配置、源码与 Compose 镜像覆盖文件；不直接覆盖回旧数据库。功能契约见 D-163。

## 图像单次压缩与 14 天租期部署

2026-10-12 已部署至 `ssh rocky:/opt/raricy_bot`，该次镜像为
`raricy-bot:image-200-14d-20261012-033156`（标签时间为 UTC）。生成与编辑结果上传前统一转 WebP，
最长边先保留 1024 像素，起始编码质量 90，超限才降低质量和尺寸，结果严格小于 200,000 字节。
上传表单使用站方契约的 `compress=0`，避免网站再次有损编码；生成质量仍为 `low`。

新图片最多保留 14 天。仍有效且未开始删除的旧 7 天图片按原上传时间延长至 14 天，
其他更早期限保留，过期或已开始删除的图片不恢复；已有文件不重新编码，旧消息期限文案不回写。
本地定向离线检查 82 项通过；新镜像三种格式的高噪声测试图为 187102、191288、186718 字节，
另验证足够小的图片保持 1024 像素，未调用付费生图接口。
生产运行模块哈希一致，36 条已有租期已核验，黑名单与原生成确认记录保留，配置和凭据未改动；
存活、就绪均为 200，容器 healthy。源码、配置、镜像覆盖文件及一致性 SQLite 备份位于
`/opt/raricy_bot/.deploy-backups/image-200-14d-20261012-033156`。契约与迁移边界见 D-162。

## 前一次图像压缩与一周租期部署

2026-10-12 的前一次压缩部署镜像为
`raricy-bot:image-small-20261012-030906`（标签时间为 UTC）。生成质量由 `medium` 改为 `low`；
生成与编辑结果上传前统一转 WebP，最长边不超过 768 像素，文件严格小于 200,000 字节。
新旧图片按原上传时间最多保留 7 天，已有文件不重新编码；每 10 分钟维护和最旧优先淘汰仍生效。

本地定向离线检查 121 项通过，另补充核验迁移不影响其他作用域和更早期限。新镜像 Pillow 12.3.0
真实编码三种格式的测试图，结果为 144968、191288、186718 字节；未调用付费生图接口。
生产运行模块哈希一致，31 条已有租期已核验，黑名单与原生成确认记录保留，凭据未改动；
存活、就绪均为 200，容器 healthy。源码、配置、镜像覆盖文件及一致性 SQLite 备份位于
`/opt/raricy_bot/.deploy-backups/image-small-20261012-030906`。配置字段及边界见 D-161。

## 图像黑名单管理

2026-10-12 的前一次部署镜像为
`raricy-bot:image-blacklist-20261011-181129`（标签时间为 UTC）。部署时管理员指定的初始用户加入持久
黑名单，后续明确安全拦截自动加入；定向离线检查通过，20 个运行模块哈希一致，存活、就绪均为
200，容器 healthy。模型配置、凭据和原数据卷保留；源码、Compose 及一致性 SQLite 备份位于
`/opt/raricy_bot/.deploy-backups/image-blacklist-20261011-181129`。

服务器的生产镜像标签保存在本地 `docker-compose.override.yml`，由 `.git/info/exclude` 忽略；
两端 Git 中的 `docker-compose.yml` 保持相同公共模板。后续部署应更新覆盖文件中的 `image`，
Compose 会优先采用该标签。Git 同步前的源码快照保存在
`/opt/raricy_bot/.deploy-backups/git-sync-20261011-182331`，有效部署配置在同步前后保持一致。

明确安全拦截自动永久加入该用户，不影响文本。支持的稳定错误码及判断边界见 D-160；
机构只返回普通 400 时不会推测封禁，可用本地 `block` 手动添加。没有聊天解除命令。

在 `/opt/raricy_bot` 查看（可在线）：

```bash
docker compose exec -T bot python -m raricy_bot.images.admin list --db /app/data/bot.db
```

手动解除（把 `<用户ID>` 换成列表中的站点用户 ID）：

```bash
docker compose stop bot
docker compose run --rm --no-deps bot python -m raricy_bot.images.admin unblock --db /app/data/bot.db --user-id '<用户ID>'
docker compose up -d bot
```

手动添加把 `unblock` 换成 `block`。修改需停机器人以取得公共数据锁；操作失败也要执行最后的
`up -d bot` 恢复服务。默认选择唯一的图像作用域；多作用域时按列表显式提供
`--scope '<站点base_url>|<机器人用户ID>'`。路径必须指向现有数据库，输入错路径不会创建空库。
重启、`/reset`、图片 14 天清理均不解除；保留数据卷。旧镜像不执行黑名单，回滚会失去限制。

## 图像接口配置

2026-10-12 的前一次部署镜像为
`raricy-bot:image-b64-20261011-172151`（标签时间为 UTC）。该次适配第三方 Base64 响应格式并
补充图像失败日志，提供方与服务定向测试共 57 项通过；包含此前 UUID 私聊路由修复。
切换后存活与就绪均为 200，容器 healthy，运行中的 19 个变更模块哈希与验收源码一致，
图像开关已启用；用户的模型、密钥配置与数据卷保留。
本次源码与 Compose 备份在 `/opt/raricy_bot/.deploy-backups/image-b64-20261011-172151`。
第三方生图接口已通过临时 SSH 通道验证，通道随后关闭。服务器直连恢复后，生产容器调用
部署后的实际提供方生成成功：HTTP 200，6.99 秒，JPEG 234276 字节；当前无需代理。
真实编辑、上传与站内附件显示仍待用户验收；取证边界见 [事件三](INCIDENTS.md)。

首次部署时只读验证图床容量 50 MiB、图库为空，默认关闭图像功能。首次部署前的旧镜像、
配置、源码和一致性 SQLite 备份保存在
`/opt/raricy_bot/.deploy-backups/image-20261011-162543`；恢复旧镜像时保留当前数据卷，不直接覆盖回旧数据库。

完整版支持独立 OpenAI Images 接口。部署默认 `image_generation.enabled: false`，
后续在 `config.yaml` 的 `image_generation` 小节填写 `base_url`、`model`，再安全设置宿主
`.env` 的 `IMAGE_API_KEY`。密钥不得写入 YAML 或粘贴到聊天；Compose 已单独透传该变量。
自定义 `api_key_env` 时也须显式透传对应变量。不要使用文本模型 Key 的自动回退。
填好后改 `enabled: true`，执行 `docker compose up -d --force-recreate bot`，以载入新的环境变量。
字段默认值和中文说明见 [配置示例](../../config.example.yaml)。

第三方 OpenAI Images 兼容模型（如 `mgr/grok-imagine-image`）会自动请求
`response_format: b64_json`；GPT Image 家族维持其默认 Base64 协议。服务必须支持 Base64 输出，
提供方输出按实际 PNG/JPEG/WebP 字节解码，忽略输出格式参数的机构可能返回 JPEG。
上传前统一压缩成 WebP，最长边不超过 1024 像素，起始编码质量 90，严格小于 200,000 字节；
上传表单发送 `compress=0` 关闭二次压缩，失败不上传、不重新生图。
`event=image.generate_failed` 日志区分 `network`、`timeout`、`rejected`、`invalid_success` 等稳定码；
已知 HTTP 错误附数字 `http_status`。只看 HTTP 200 不等于生成、解码、上传和发送均已成功。

生成和编辑共享滚动 24 小时 50 张，账本在原数据卷 SQLite 新表中；保持单副本和同一机器人账号。
默认生成质量 `low`；新图片按首次上传后 14 天到期。仍有效且未开始删除的旧 7 天租期延长为
原上传后 14 天，其他更早期限保留，旧文件不重新压缩，过期或已开始删除的图片不恢复。
关闭生成仍维护已登记图，到期每 10 分钟软删除；容量满时只淘汰本功能最旧图。
SQLite 需一致性备份，不能只复制运行中的主文件；回滚保留数据卷和额度账本，旧版不维护图片，
需另外安排租期清理。站点软删除和缓存无法保证严格到秒的失效。

真实站点验收：私聊各一条 `/image` 与带参考图的 `/image edit`，确认两个端点、附件显示、
期限和两张共享额度；大区精确 @ 的真实触发仍待操作者验证。离线测试不替代真实接口验收。

面向第一次把这台机器人部署到远程 Linux 服务器的操作者。
每一步都给出可直接执行的命令与**预期输出**，凡是容易踩坑的地方都单独标注了原因。

正文以 Ubuntu 22.04 / Debian 12 为例；**Rocky Linux 9（以及 RHEL 系）的差异集中在
[附录 A](#附录-arocky-linux-9-差异)**，用 Rocky 的话请先扫一眼附录 A 的三处硬差异。

代码根目录约定为 `raricy_bot`，下文路径以 `/opt/raricy_bot` 为例。

---

## 1. 先读这一段：部署前必须确认的七件事

1. **机器人账号必须先手动创建并提权到 core+。**
   `chat-bot.md` §2.1 明确写了机器人账号**不开放脚本自助注册**，且注册若需要人机验证
   脚本同样无法完成。做法是人工在浏览器里注册一次，再提权。提权两条路：

   - 注册时带一个有效邀请码 → 直接就是 `core`（推荐，全自动）；
   - 或让站长在服务器上执行 `npm run cli -- promote-core <用户名>`。
     不提权的话所有聊天接口一律返回 `403 需要核心用户权限`，机器人在日志里看着像正常，
     实际一条消息也发不出去。
2. **必须人工在站点把机器人资料改成明确标注机器人身份**，并写明「消息可能发送至第三方模型处理」。
   程序无法通过公开接口修改个人资料，这一步只能人做。这是设计文档与社区约定都要求的披露。
3. **只部署一个副本。** 不要 `--scale bot=2`，也不要 `deploy.replicas: 2`。
   去重、水位、配额全部是**每个实例各自的内存 + 各自 SQLite**，两个实例会互相不知道对方
   已经回复过，结果是同一条消息被回复两遍、并双倍消耗站点配额。
   多副本选主不属于首版范围。
4. **密钥只走环境变量**，不要写进 `config.yaml`、不要写进 `docker-compose.yml`、
   不要提交到任何仓库。站点与模型凭据是 `RARICY_USERNAME`、`RARICY_PASSWORD`、
   `LLM_API_KEY`；四个 MCP 能力各自另需一个：`EXA_API_KEY`（多 Key 池则是
   `EXA_API_KEY_1..N`）、`AMAP_MAPS_API_KEY`、`WOLFRAM_APP_ID`、`ZHIHU_ACCESS_SECRET`。
   前三个只提供给对应的 stdio 子进程，最后一个只用于 SSE 的 `Authorization` 头。
   `WOLFRAM_APP_ID` 虽然名字里没有 KEY/TOKEN/SECRET，同样**不得**明文写进 `env:`
   ——它和其它凭据一样被密钥启发式拦截（D-89）。
5. **Exa 多 Key 池必须先确认授权，再上线。** 池的作用是在多个**已获授权**的 Key 之间轮询，
   它不绕过任何平台额度政策。Exa 的服务条款要求 API 使用遵守其技术文档、使用指南与调用量限制，
   官方团队文档也说明同一 Team 的成员共享该 Team 的限制；官方资料并没有承诺「为叠加免费额度
   而创建多个个人账号」是允许的。在拿到下面任一证据之前，**保持 `account_pool` 关闭**：
   - Exa 书面确认本次部署可以轮询这些账号/Key；或
   - 这些 Key 来自同一组织依法管理的独立预算，且当前合同明确允许；或
   - 改用官方 Team、充值、教育/创业额度等官方支持的容量方案。

   确认记录只保存**批准日期、适用账号范围与批准渠道**，不要把邮件正文里的 Key 抄进任何地方。
6. **知识库目录上线前必须人工清点。** 机器人会把命中的片段发给提问者、并发给第三方模型。
   密钥、Cookie、个人隐私、内部提示词、部署配置、日志、数据库、无权转交模型的版权材料，
   都不得放进挂载目录；目录名与文件名本身也会展示给提问者，所以命名同样要审。默认配置只对
   私聊白名单开放，要在大区公开必须显式改配置 —— 见 §4.2.1。
7. **永久归档默认关闭，开启前要先定好容量与备份。** `logging.archive.enabled: true` 之后
   错误事件会长期保留，**不会**自动过期。它不会自己删除旧分片，所以必须先落实宿主配额、
   独立备份目标与负责人（§10.6、§10.7），否则就是把"永久保留"变成"迟早写满磁盘"。
   容器部署已备好独立的 `bot-logs` 卷；注意 `docker compose down -v` 会把它一起删掉。

---

## 2. 服务器前提

- 一台能访问外网的 Linux（下文命令以 Ubuntu 22.04 / Debian 12 为例）。
- 出网可达：站点域名、模型服务地址。启用 MCP 能力时**按需**再加对应的上游：
  `api.exa.ai`（`/search`）、`restapi.amap.com`（`/map`）、`api.wolframalpha.com`
  （`/wolfram`）、`developer.zhihu.com`（`/zhihu`，走 SSE）。不用的能力不必放行。
  **不需要任何入站端口**——机器人只主动外连，运维端点不发布到宿主（见第 7 节）。
- 建议配置：1 核 / 512MB 内存 / 1GB 磁盘足够。SQLite 只存元数据，不存对话正文。
- **宿主机不需要装 Python 3.12 或 Node**：镜像自带 `python:3.12-slim-bookworm` 与 Node 22。
  代价是构建期要能访问 Docker Hub、PyPI 与 npm registry；运行期不访问 npm。

### 2.1 安装 Docker

```bash
# 官方脚本，最省事（Debian/Ubuntu 与 RHEL 系都支持）
curl -fsSL https://get.docker.com | sudo sh

# 把自己加进 docker 组，之后不用每条命令都 sudo（需要重新登录生效）
sudo usermod -aG docker "$USER"

# 验证
docker --version
docker compose version      # 需要 v2，命令是 `docker compose` 而不是 `docker-compose`
```

预期能看到版本号。`docker compose version` 报 `unknown command` 说明装的是只有 v1 的老包，
换成上面前两条重装。

> Rocky / RHEL 系更推荐走 Docker 官方源而不是 `get.docker.com`：系统仓库里没有 docker，
> AppStream 只有 podman。命令见[附录 A](#a2-安装-docker-ce)。
> **不要**装 `podman-docker` 这个 shim 来混用，compose 语义有差异。

### 2.2 构建期网络

`docker compose build` 会拉 Python/Node 基础镜像，在构建阶段安装 Python 依赖及三个固定版本的
MCP 服务器：`exa-mcp-server@3.4.1`、`@amap/amap-maps-mcp-server@0.0.8`、`wolfram-mcp@1.1.2`
（知乎不进镜像，它没有子进程）。运行阶段只使用镜像内的 Node 与这三个包，不执行 `npx`、
`npm install` 或访问 npm registry。Compose 同时启用只读根文件系统，运行状态只写入
`/app/data` 命名卷；三个包在运行期**不写任何文件**（静态核对：只有 wolfram 用了一次只读的
`fs.realpathSync`），所以 `read_only: true` 与它们兼容。登录成功后的公共账号锁也属于这类
运行状态：compose 把 `XDG_STATE_HOME` 指向卷内的 `/app/data/state`，否则只读根文件系统
加无家目录的 uid 10001 没有任何可写的默认状态目录，取锁会以 `account_lock_unavailable`
失败。

包与版本写在仓库根目录的 `mcp-tools.package.json` 里，Dockerfile 只负责
`npm install` 它。**不要退回 `npm install <包名>` 那种写法**：一条命令装三个包时，amap 精确
钉死的 `@modelcontextprotocol/sdk@1.0.1` 会被提升到顶层，而 wolfram 声明的 `^1.0.1` 恰好被
它满足，于是 wolfram 拿到一份没有 `server/mcp.js` 的 SDK，当场以 `ERR_MODULE_NOT_FOUND`
退出（2026-09-16）。清单里的 `overrides` 为 wolfram 单独钉一份可用的 SDK，同时不动 amap。
换版本要同步改清单、`src/raricy_bot/capabilities.py` 的白名单和 `config.example.yaml` 的注释。

国内网络可能很慢或超时。Dockerfile 已经为此固定了两处**构建期**下载源，不需要手工再补：

- PyPI：`pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple`；
- npm：`npm config set registry https://registry.npmmirror.com`（只在 mcp-tools 阶段，
  npm 与它写下的配置都不进最终镜像）。

这两处只换下载来源，不改版本口径：装什么版本仍然只由 `mcp-tools.package.json` 与
`overrides` 决定（D-92）。**镜像站有同步延迟**——升级包时若钉死的版本还没同步过来，
`npm install` 会以 `ETARGET` 明确失败，不会悄悄装成另一个版本，所以看到该错误先查镜像站，
不要直接改清单。离线或内网构建要换成自己的源时，改这两处即可。

拉基础镜像仍走 Docker Hub，慢的话再配 `/etc/docker/daemon.json` 的 `registry-mirrors`
（可用镜像站变动频繁，自行确认）。**不要把运行期的下载改回 `npx`**：镜像内不含 npm，
运行阶段不访问任何 registry。

> 现象提示：`npm install` 在非 TTY 的构建里要到依赖解析结束才打印第一行，网络慢时整步
> 长时间没有任何输出，看起来像卡死。要在构建之外确认是「慢」还是「不通」，把清单拷到
> 临时目录、用同一条命令加 `--loglevel=http` 复跑，它会逐个打印请求的 URL 与耗时：
>
> ```bash
> mkdir -p /tmp/mcp-probe && cp mcp-tools.package.json /tmp/mcp-probe/package.json
> docker run --rm -v /tmp/mcp-probe:/probe -w /probe node:22-bookworm-slim \
>   sh -c 'timeout 180 npm install --omit=dev --no-audit --no-fund --loglevel=http; echo exit=$?'
> ```
>
> 若它停在某个 `GET https://registry.npmjs.org/...` 不动，就是 registry 到这台机器不通；
> 若请求都很快，问题不在网络。

---

## 3. 把代码放到服务器

`.gitignore` 排除了 `tests/`、`docs/archive/`、`CLAUDE.md` 与 `config.yaml`/`.env`/`data/`，
同步时要自己把后三项挡在外面。三条路，按推荐顺序：

### 3.1 `tar | ssh`（推荐，两边都不需要额外装东西）

在**本机**（Windows，用 Git Bash）执行：

```bash
cd /d/Study/Code/raricy_bot

tar czf - \
  --exclude='./.git' --exclude='*/__pycache__' --exclude='./.pytest_cache' \
  --exclude='./.pytest-tmp-final' \
  --exclude='./config.yaml' --exclude='./.env' --exclude='./data' \
  . | ssh user@服务器IP 'mkdir -p /opt/raricy_bot && tar xzf - -C /opt/raricy_bot'
```

- **不需要 rsync**。Windows 10+ 自带 `tar`（Git Bash 里是 GNU tar 1.35），
  `ssh` 也是 Git Bash 自带的 OpenSSH；服务器侧只要有 `sshd` 和 `tar`，所有发行版都有。
- `--exclude` 与 rsync 的 `--exclude` 同义。**必须排除 `config.yaml`/`.env`/`data`**：
  否则服务器上已经配好的 `config.yaml` 会被本机的覆盖，本地测试库也会白传上去。
- 整个包约 400 KB（含 docs/ 与 tests/），一次传完，不需要增量。
  `tests/` 会一起过去（`tar` 不受 `.gitignore` 影响），所以服务器上可以直接跑
  `python -m pytest tests`；`Dockerfile` 只 `COPY pyproject.toml` 与 `COPY src`，
  多出来的这些不会进镜像。

**一条要记住的差别**：`tar` 没有 `--delete` 的等价物 —— 本机删掉的文件不会在服务器上消失。
要严格对齐就先删源码目录再解包：

```bash
ssh user@服务器IP 'rm -rf /opt/raricy_bot/src'
```

只删 `src`，不要删根目录（`config.yaml` / `.env` / `data/` 都在那里）。

### 3.2 管道被禁时：先传包再解开

跳板机或受限网络不允许 `ssh` 直接吃 stdin 时，拆成两步：

```bash
tar czf /tmp/raricy_bot.tgz \
  --exclude='./.git' --exclude='*/__pycache__' --exclude='./.pytest_cache' \
  --exclude='./.pytest-tmp-final' \
  --exclude='./config.yaml' --exclude='./.env' --exclude='./data' \
  .

scp /tmp/raricy_bot.tgz user@服务器IP:/tmp/
ssh user@服务器IP 'mkdir -p /opt/raricy_bot && tar xzf /tmp/raricy_bot.tgz -C /opt/raricy_bot && rm /tmp/raricy_bot.tgz'
```

**不要用 `scp -r`**：它没有排除功能，会把本机的 `config.yaml` / `.env` / `data/` 一起推上去，
静默覆盖服务器上已经能用的配置。

### 3.3 走 Git

仓库已配置远端 `origin`（`github.com/yao1145/raricy_bot.git`）；`git push` 之后在服务器上
`git clone` 即可。本机能否连通该远端请自己用 `git ls-remote origin` 确认。

注意 `.gitignore` 让 `tests/` 与 `docs/archive/` **不被跟踪**，克隆下来不会有它们；
`docs/` 的其余部分（含本文件）是入库的。若要在服务器上跑测试，
`tests/` 得另外想办法带过去。

同步完成后：

```bash
cd /opt/raricy_bot
ls
# 预期看到：Dockerfile  docker-compose.yml  pyproject.toml  src  config.example.yaml  README.md ...
```

---

## 4. 写配置文件

```bash
cd /opt/raricy_bot
cp config.example.yaml config.yaml
```

然后按实际情况改 `config.yaml` 里**至少**这三处：

```yaml
site:
  base_url: "https://站点真实域名"        # 必改，不要带结尾斜杠

model:
  base_url: "https://模型服务地址/v1"     # 必改
  model: "模型名"                          # 必改

system_prompt: |
  ...                                      # 建议按站点调性改写，但要保留「机器人身份」这一层
```

其余键保持默认即可。默认值是照设计文档定的：`concurrency: 3`、`queue_size: 50`、
`minute_attempt_limit: 100`（低于站点 120 次/分的硬限）、`daily_normal_limit: 7950`、
`daily_absolute_limit: 8000`。

### 4.1 聊天区 MCP 能力（可选）

`config.example.yaml` 中的 `mcp.enabled` 默认是 `false`。保持默认值时，机器人完全不启动
MCP，普通聊天行为不变。启用 Exa 摘要搜索时，在 `config.yaml` 中打开：

```yaml
mcp:
  enabled: true
```

并在环境中提供 `EXA_API_KEY`。配置里的 `env_from.EXA_API_KEY: EXA_API_KEY` 只表示把宿主
环境变量映射给 Exa 子进程，不是 API Key 的存储位置；不要把真实值写入 YAML、Compose、日志
或仓库。搜索仅在私聊和大厅中由用户显式发送 `/search <问题>` 触发，模型可以判断不搜索；
每轮最多执行一次 `web_search_exa`，最多返回 5 条摘要，每条最多 3000 个估算 token。评论区
不会解析任何能力命令，也不会调用 MCP。

`mcp.enabled` 是总开关；四个能力各自另有 `mcp.features.<name>.enabled`。

| 命令 | feature | 需要的环境变量 | 上游 |
| --- | --- | --- | --- |
| `/search` | `search` | `EXA_API_KEY` | Exa（stdio） |
| `/map` | `map` | `AMAP_MAPS_API_KEY` | 高德（stdio） |
| `/wolfram` | `wolfram` | `WOLFRAM_APP_ID` | Wolfram（stdio） |
| `/zhihu` | `zhihu` | `ZHIHU_ACCESS_SECRET` | 知乎（远程 SSE） |

**三个新能力在 `config.example.yaml` 里默认 `enabled: false`**，启用前先读 §4.1.2。

启动时现在会起三个子进程（原先一个）。`connect_timeout_seconds` 是全局 10 秒且按顺序启动，
所以最坏情况是一台坏服务器给启动加 10 秒；它是可接受的取舍，不是遗漏。

缺少某个能力的密钥、Node、子进程或连接失败时，**只有那一个能力**提示暂不可用，其余能力、
普通聊天、评论、`/livez` 与 `/readyz` 继续运行（三个上游在缺密钥时都是直接 `exit(1)`，
所以「缺 env 就不启动子进程」是必需的，不是优化）。更新环境变量后必须执行
`docker compose up -d`，仅 `restart` 不会重新创建容器并读取新值。

### 4.1.2 上游取样：启用 `zhihu`/`map`/`wolfram` 之前必须先做

三个上游的 npm 包**都没有 `repository` 字段**，无法证明是厂商官方。工具名与参数 schema
可以从 tarball 里逐字读出并已逐个核对（`npm view <pkg> bin` 可复核），但**结果格式只能靠
一次真调用确认**。所以在把 `mcp.features.<name>.enabled` 改成 `true` 之前：

```bash
# 在开发机上，装好三个包的对应版本（与 mcp-tools.package.json 钉的版本一致）。
# 必须装**清单**而不是逐个包名：一条命令装多个包时 npm 的提升顺序会让 wolfram 拿到
# 一份缺 server/mcp.js 的 SDK，取样还没开始子进程就已经退出了（详见 §2.2）。
mkdir -p /tmp/mcp-fixture
cp mcp-tools.package.json /tmp/mcp-fixture/package.json   # 在仓库根目录执行
cd /tmp/mcp-fixture && npm install --omit=dev --no-audit --no-fund
export PATH="/tmp/mcp-fixture/node_modules/.bin:$PATH"

export AMAP_MAPS_API_KEY=...        # 真实取值，不要提交
PYTHONPATH=src python tools/capture_mcp_fixture.py \
    --server amap --tool maps_weather --args '{"city":"上海"}' \
    --out tests/fixtures/amap_weather.json

# 同理：maps_geo、maps_text_search、wolfram_query（宿主会钉死 mode=llm）
# 知乎：--server zhihu --tool zhihu_search --args '{"query":"..."}'
```

脚本只允许写进 `tests/fixtures/`，写出的每个字符串都先过 `Redactor`（高德的异常正文里
带请求 URL，而 URL 里带 `key=`，原样转储就等于把 Key 写进文件），并且只打印变量名，
绝不回显宿主密钥。

拿到样本后按它校准解析器：高德看 `mcp/amap.py` 的 `_ITEMS`，Wolfram 看
`mcp/wolfram.py` 的 `adapt`，**知乎看 `mcp/zhihu.py` 的 `_extract_items`**。知乎最不确定 ——
官方只写 "structured XML"，没有公开标签名，所以它的解析器刻意与标签名无关（剥全部标签与
属性、只留文本、不产出未校验的链接），最坏情况是少给一点文本。**拿不到知乎样本就不发布
`/zhihu`**：把 `capabilities.py` 里的表行与 `IMPLEMENTED_FEATURES` 里的名字一起去掉，
配置校验会挡住任何启用它的尝试（D-81 / D-82）。

**版本漂移**：不要静默升级。要么留在钉住的版本并记录失败，要么当成契约变更处理 ——
重新采集该服务器**全部**样本、diff、更新 `capabilities.py` 的 `allowed_tools`、同步
本文档与 `Dockerfile` 的版本号，并补一条裁决记录。

### 4.1.1 Exa 多 Key 池（可选；上线前先读 §1 第 5 条）

> 本节只给启用步骤。字段含义、槽位状态与冷却、故障转移语义、日志与排障见
> [`EXA_POOL_AND_KB.md`](EXA_POOL_AND_KB.md) 第一部分。

确认授权之后，可以把单 Key 换成池：把 `env_from` 那两行注释掉，改用 `account_pool`。

```yaml
mcp:
  servers:
    exa:
      # env_from:            # 与 account_pool 互斥，二者只能留一个
      #   EXA_API_KEY: EXA_API_KEY
      account_pool:
        child_env: EXA_API_KEY     # 首版必须逐字是这个
        host_envs:                 # 写的是**环境变量名**，不是 Key 值
          - EXA_API_KEY_1
          - EXA_API_KEY_2
          - EXA_API_KEY_3
        strategy: round_robin      # 首版必须逐字是这个
        rate_limit_cooldown_seconds: 60
        transient_cooldown_seconds: 30
        quota_cooldown_seconds: 21600
```

每个槽位是一个独立子进程，池对模型仍然只是一个 `exa__web_search_exa` 工具；环境变量缺失
只禁用对应槽位，全部缺失才使联网搜索不可用，其余功能不受影响。日志只记槽位序号与稳定原因，
不记 Key、也不记环境变量名。

Compose 需要逐个显式透传（`docker-compose.yml` 已给出三行示例）：

```bash
# .env
EXA_API_KEY_1=第一个Key
EXA_API_KEY_2=第二个Key
EXA_API_KEY_3=第三个Key
```

**别把多个 Key 拼成一个命令行参数**（例如传 `EXA_API_KEY="k1,k2"`）：那样它会被
`ps`、日志或错误信息原样打印出来。逐个显式的变量名不会被打印。

上线前应实测确认：多个 Key 是否属于同一个 Team（同 Team 共享预算会让轮换完全没有容量收益），
以及 429 是按 Key、Team、IP 还是网络出口计的（换 Key 可能无效甚至加剧限流）。
池只提供可用性上的有界降级，**不承诺**账户、调用量或免费额度上的任何绕过。

### 4.2 启用博客评论能力（可选）

评论功能默认关闭。只有完成测试文章演练并确认机器人资料披露后，才在配置中开启：

```yaml
comments:
  enabled: true
```

评论服务与聊天使用同一账号、SQLite 和模型客户端，但队列与配额独立。它每 30 秒读取全站
最近 100 条评论、每 15 秒读取最多 5 页未读“评论回复”通知；首次启动只建立基线，不回复
历史评论或通知。两个轮询周期间新增超过 100 条时，窗口外评论可能漏失。仅精确首次
`@机器人用户名` 和直接回复机器人评论会触发，每条成功评论都会真实通知被回复的用户。
正文和不超过 1000 字的文章正文可能送往第三方模型，超过 1000 字时不提供文章正文。

评论完整树由 `comments.max_tree_nodes`（默认 10000）和
`comments.max_response_bytes`（默认 8 MiB）共同限界；超限候选会永久跳过并推进水位，
网络临时错误保留水位重试。通知基线若超过 5 页会持久保存 cutoff，直到尾页清空才完成，
actor 缺失的评论回复通知仍按 unmatched 计数。Service 在模型调用前预留独立 quota，
失败释放、成功只记一次；评论后台 task 异常影响 `/livez`，但不影响聊天 `/readyz`。
评论额度耗尽时该条评论静默跳过，不会公开发布提示。

启用前至少验证：历史 @ 不回复、新 @ 回复、直接回复继续上下文、普通旁支静默、通知延迟、
`/help`、`/reset`、重启后上下文清空但去重状态保留。评论轮询或评论禁言故障不会让聊天
`/readyz` 失败；评论后台 task 意外退出会使 `/livez` 失败，便于编排器重启。

### 4.2.1 启用本地知识库（可选；上线前先读 §1 第 6 条）

> 本节只给启用步骤。目录组织、字段含义、分块与检索行为、日志与排障见
> [`EXA_POOL_AND_KB.md`](EXA_POOL_AND_KB.md) 第二部分。

知识库默认关闭。启用前请先确认你已经按 §1 第 6 条清点过目录内容，并明确它的可见范围。
最小可用配置（只对指定的私聊用户开放）：

```yaml
knowledge_base:
  enabled: true
  auto_tool_enabled: false       # true 时完整版普通聊天由模型按需调用本地检索；/kb 始终保留
  root_dir: "./knowledge"        # 容器里解析为 /app/knowledge，即下面的只读挂载点
  access_mode: allowlist         # 默认值；必须显式列出 allowed_user_ids
  allowed_channel_kinds:
    - dm
  allowed_user_ids:
    - "站点上的用户id"            # 稳定 id，不是可改名的用户名
  refresh_seconds: 60
  top_k: 6
  max_context_tokens: 4000        # 必须 <= behavior.context_input_tokens
```

要在大区公开使用（大厅仍需精确 @ 机器人），必须**显式**改成：

```yaml
  access_mode: all_chat
  allowed_channel_kinds:
    - dm
    - lobby
```

目录与挂载：

```bash
mkdir -p /opt/raricy_bot/knowledge/电化学      # 一级目录名就是分类
chmod -R a+rX /opt/raricy_bot/knowledge        # 容器用户 uid 10001 只需可读
```

`docker-compose.yml` 里已经有一行 `./knowledge:/app/knowledge:ro`。**必须是只读挂载**，
也**不要**把资料复制进镜像：镜像层里的旧资料会一直留着，回滚镜像等于回滚资料。
Rocky/RHEL 启用 SELinux 时，按[附录 A](#附录-arocky-linux-9-差异)的方式评估 `:Z` 后缀
（先看现有目录的标签，别直接加，可能打乱已有标签）；容器只读这一点在两种发行版上都一样。

只读**递归**目录下的 `.md` 文件（扩展名大小写无关），一级子目录是分类，根目录直接放置的
文件归入保留分类 `_root`；非法编码、超大文件、隐藏文件与符号链接会被跳过，其余文件仍可检索。
命中片段只随当前这一轮发给第三方模型，不写进历史、SQLite 或日志，也不会发给 Exa；
显式 `/kb` 没有命中时直接回一句本地提示，不调用模型。开启 `auto_tool_enabled` 后，普通聊天
由模型选择调用本地工具，结果用 `role="tool"` 提供；权限和容量沿用本节配置。知识库不可用、
无权限或目录被删时，显式 `/kb` 回本地提示，自动工具轮退回普通聊天；
普通聊天、评论、`/livez`、`/readyz` 照常。

> **首次索引在启动阶段同步完成**，之后才启动 `/livez`：目录越大启动越慢，请让
> `max_files` / `max_total_bytes` 与实际资料规模相称（默认 2000 个文件、64 MiB 通常在
> 秒级完成）。停止时若正在重建索引，后台线程会跑完当前一轮，进程退出可能慢于 10 秒的优雅
> 关闭预算 —— 让编排器的 `stop_grace_period` 留出余量即可。

### 4.2.2 启用全局记忆（Beta，可选）

全局记忆与用户画像独立配置。旧 common.md 的区段和 GM-A / GM-L ID 保留作格式兼容，读取时合并为同一全局池；旧候选批准后也全局生效。`max_common_entries_per_scope` 保留旧字段名，现限制全局新增后的总条数，不自动删除已有超额条目。个人资料使用 §4.2.3 的画像功能；旧个人命令已退役，
不再用于开启、保存、公开或删除条目。已有私人文件和公开投影保留供迁移，不能直接删除数据目录。

```yaml
memory:
  enabled: false  # 共同记忆总开关，默认关闭
  access_mode: "allowlist"  # allowlist 按名单开放，all 允许所有用户读取全局记忆
  allow_user_list: []  # 接入用户的稳定 ID
  admin_user_list: []  # 共同记忆管理员 ID；allowlist 模式须为接入名单子集
  root_dir: "./data/memory"  # 容器内为 /app/data/memory，保持数据卷持久化
  auto_capture_available: false  # 旧个人条目自动提取的兼容设置，升级部署保持关闭
```

设置稳定用户 ID 名单后启用 `memory.enabled`。管理员在私聊发送 `/memory` 查看管理用法，
用 `/memory suggest <内容>` 起草候选，再用 `/memory list` 查看已生效条目与候选并审阅，
以 `/memory approve <MC-ID>` 批准或 `/memory reject <MC-ID>` 拒绝。
`/memory list` 同时查看全局生效条目与候选，长列表分页发送；`/memory delete <GM-ID>` 删除生效条目。
候选不参与聊天回答，管理员权限由 Controller 和 Service 分别检查。

验收只需核对普通账号不能审批、管理员能完成候选到生效条目的流程，以及大区不能执行管理动作。
画像关闭不取消共同记忆授权；普通用户的旧个人命令统一回 `/persona` 入口说明。

共同记忆、兼容旧条目与画像都保存在 `root_dir` 的 Markdown 中，不在 SQLite 里。
密码、Cookie、密钥不应进入记忆；正文不进日志，日志只包含稳定事件、结果与对象 ID。
已批准记忆统一用于私聊、大区与博客评论，不再接受频道范围参数。查看全局记忆使用 `/memory list`，查看画像使用 `/persona`。

备份、恢复与迁移遵循 §10.5 和 §4.2.3：停止唯一写者后保存完整数据卷，
覆盖 `common.md`、旧 `users/` / `public/` 及画像的 `personas/` 目录。
恢复后检查文件权限、名单与公开目录，避免以旧备份覆盖当前正在运行的数据。
旧私人文件继续按敏感数据管理，画像迁移和撤回失败须完成恢复后再验收。

### 4.2.3 启用用户画像（Linux 完整版）

在 `config.yaml` 增加独立部署开关，凭据仍使用现有模型环境变量：

```yaml
persona:  # 本人访谈、审查与后续自动更新
  enabled: true  # 部署启用，用户仍须确认首份画像
  auto_update_available: true  # 用户开启后允许送达后的私聊自动更新
```

访问模式与名单沿用 `memory.access_mode` / `memory.allow_user_list`；
画像开关独立于 `memory.enabled`，共同记忆仍按旧配置管理。分页、上下文与更新阈值的完整配置
见 [config.example.yaml](../../config.example.yaml)，字段和默认值以 `PersonaConfig` 为准。
Linux 配置不自动公开或批量创建用户资料，首次流程由本人 `/persona` 发起。

三类画像文件位于记忆目录的 `personas/users/`、`personas/workflows/` 和 `personas/public/`，
与旧记忆共享单写者约束；记忆目录须保持数据卷持久化，备份包含这三个目录及旧私人文件。
只有公开目录参与公开读取，问答与工作流按敏感文件管理，不加入 Git、镜像或发布包。
画像流程说明见 [USAGE §3.5](USAGE.md#35-用户画像-persona)，契约见 INTERFACES §63。

升级先保存镜像标记、代码、配置和一致性 SQLite/记忆备份，再用无网络的隔离容器完成定向测试
和候选配置解析；启动后检查 `/livez`、`/readyz` 以及画像装配状态。
失败回退只恢复代码、配置和镜像，不以旧数据备份覆盖当前运行数据。
回退到不认识画像墓碑的旧镜像时，若存在画像控制文件，须先设 `memory.enabled: false`；
否则旧镜像可能重新读取已经迁移或关闭的私人资料。关闭画像部署开关本身不删除任何 Markdown。

维护者验收：离线替身验证流程与隐私边界；实际用户的资料可访问性、模型提问和短文质量，
由本人启动 `/persona` 后审阅，不以离线测试替代真实用户验收。

### 4.3 两个不要动的默认值

改了会出问题（原因见第 7 节）：

```yaml
ops:
  port: 8080                 # 容器健康检查硬编码了 8080
storage:
  db_path: "./data/bot.db"   # 容器里解析为 /app/data/bot.db，正是数据卷挂载点
```

改任意一个都必须同步改 `Dockerfile` 与 `docker-compose.yml` 里对应的那一处，
两处文件里都写了这条不变式的注释。

### 4.4 权限：`config.yaml` 与 `.env` 要求不同，不要搞混

|          | `config.yaml`                    | `.env`                   |
| -------- | ---------------------------------- | -------------------------- |
| 谁读它   | 容器里的程序（uid**10001**） | 宿主上的`docker compose` |
| 正确权限 | **644**                      | **600**              |

`config.yaml` 按设计不含任何密钥（密钥全在 `.env`），所以 644 是安全的。
把它设成 600 会让容器用户读不到配置，容器反复重启、退出码 2 ——
这正是第 13 节记录的第一个故障之一。

```bash
chmod 644 config.yaml
```

> 只有走[第 12 节](#12-不用-docker-的部署方式systemd)的 systemd 路径时，
> 配置文件由服务用户自己读，才应该收紧到 600。

### 4.5 改完先验证配置再启动

用临时容器试加载配置，不影响正在跑的那个（首次部署可跳过，直接进第 6 节）：

```bash
docker compose run --rm bot python -c "
from raricy_bot.config import load_config
c = load_config('/app/config.yaml')
print('配置可加载')
print('站点', c.site.base_url)
print('模型', c.model.model, '| timeout', c.model.timeout_seconds, '| max_tokens', c.model.max_output_tokens)
print('日志级别', c.log_level)
print('库路径', c.db_path)
"
```

它只打印非敏感项，配置有问题会直接显示 `配置错误：具体原因`。

**不要跑 `docker compose config`**：它会把 `.env` 替换后完整打印，包括密码与 API Key 明文。

---

## 5. 提供密钥

`docker compose` 会自动读取**当前目录下**名为 `.env` 的文件，用于替换 compose 里的
`${...}`。这是最省事也最不容易泄漏到 shell 历史的方式：

```bash
cd /opt/raricy_bot
cat > .env <<'EOF'
RARICY_USERNAME=机器人用户名
RARICY_PASSWORD=机器人密码
LLM_API_KEY=模型服务的Key
# 仅 mcp.enabled=true 时需要；填写实际值，不要提交此文件
EXA_API_KEY=Exa服务的Key
# 用多 Key 池时改成逐个列出，变量名与 config.yaml 的 account_pool.host_envs 一一对应
# EXA_API_KEY_1=第一个Key
# EXA_API_KEY_2=第二个Key
# EXA_API_KEY_3=第三个Key
# 三个新能力各自一个，只在启用对应能力时填；变量名必须与 config.yaml 里逐字一致
# AMAP_MAPS_API_KEY=高德Web服务Key
# WOLFRAM_APP_ID=WolframAppID
# ZHIHU_ACCESS_SECRET=知乎开放平台访问密钥
EOF
chmod 600 .env
```

> 用 `<<'EOF'`（带引号）是为了让特殊字符原样写入，不被 shell 展开。
> 密码里含 `$`、反引号、反斜杠时尤其重要。值里含 `$`、空格时也可以直接用单引号包住：
> `RARICY_PASSWORD='p@ss$word with space'`。不要加 `export` 前缀。

`.env` 与 `.env.*` 都在 `.gitignore` 与 `.dockerignore` 里，不会被误提交、也不会被带进
构建上下文（`.env.example` 是唯一豁免，且只允许放不含真实值的模板）。Git 的历史与
旧镜像不会因为新增一条忽略规则而被清掉：**忽略规则只防止新的泄漏**。已经提交过或已经
进过镜像层的凭据要按「已泄漏」处理，另行轮换，并检查备份与旧镜像里的副本。

**如果忘了站点或模型密钥**：compose 会把变量替换成空字符串，程序以配置错误退出（退出码 2），
而 `restart: unless-stopped` 会让容器**反复重启**。看到容器不断重启、日志里是
`配置错误：...` 时，先检查 `.env` 是否存在、变量名是否拼对。若只忘了 `EXA_API_KEY`，
不会导致容器退出；仅 `/search` 返回联网暂不可用。

---

## 6. 构建并启动

```bash
cd /opt/raricy_bot

docker compose build         # 首次约 1-3 分钟
docker compose up -d

docker compose ps            # 看 STATUS 列
```

**预期**：`STATUS` 先是 `Up (health: starting)`，约 30 秒后变成 `Up (healthy)`。

`start_period` 给了 30 秒，所以刚起来时的 `starting` 是正常的，不要立刻判定失败。

---

## 7. 网络与端口：为什么服务器上不用开任何入站端口

- 机器人只**主动外连**站点与模型服务，不需要被连接。
- 运维端点（`/livez`、`/readyz`）监听容器内的 `0.0.0.0:8080`，
  但 compose 用的是 `expose`，**不是 `ports`** —— 它只对容器网络可见，宿主上根本没有这个端口。
  这是刻意的（决策 D-10）：运维端点不暴露到公网。
- 因此 **firewalld / ufw 什么都不用配**，运维端点也不会暴露到公网。
- **例外（默认关闭）**：启用用户投稿站点（`submissions.enabled: true`）时，需要在公网通过
  `https://logos.raricy.com` 访问它，因此必须放行 443（或反代入口端口）入站并由宿主 Nginx/Caddy
  反代到回环 `127.0.0.1:8081`；运维端口 `8080` 仍然只 `expose` 不发布，绝不因此暴露公网。
  完整步骤见下文[用户投稿站点部署](#用户投稿站点部署)。

要访问它们，从容器内部查：

```bash
docker compose exec bot python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/readyz').read())"
# 预期：b'ready'
```

两个端点的**区别很重要**，别混用：

| 端点        | 含义                                                | 谁在用                                   |
| ----------- | --------------------------------------------------- | ---------------------------------------- |
| `/livez`  | 事件循环与关键任务还活着                            | 容器健康检查用它                         |
| `/readyz` | 已登录 + SSE 已连接 + 队列可用 + 不在权限不可用状态 | **判断「现在到底能不能干活」用它** |

容器健康检查特意用 `/livez` 而不是 `/readyz`：站点临时故障时 `/readyz` 会返回 503，
若拿它当健康检查，Docker 会把一个其实很健康的容器反复重启，形成重启风暴。
启用评论能力后，`/livez` 还要求评论后台任务存活；`/readyz` 仍然只反映聊天通路。

---

## 8. 验证部署成功

按顺序做，每步都有明确的预期。

```bash
# 1) 容器健康
docker compose ps
#   预期 STATUS 含 (healthy)

# 2) 就绪状态
docker compose exec bot python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/readyz').read())"
#   预期 b'ready'
#   若返回 b'not ready'：说明未登录 / SSE 未连上 / 队列满 / 处于权限不可用状态，
#   去看日志（下一步）分辨是哪一种。

# 3) 日志：应当看到启动与 SSE 连接，且**不含**任何密码、API Key、Cookie、消息正文
docker compose logs --tail=50 bot
#   看到 event=app.started 即启动完成

# 4) 端到端：用你自己的普通账号，在站点大区里发一条
#    @机器人名 你好
#   预期机器人回复，且回复引用了你那条消息。
#   然后私聊机器人发一条「你好」，预期同样回复。

# 5) 确认没有重复回复
#   同一条消息只应有一条回复。若出现两条，说明可能起了多个副本（见第 1 节第 3 条）。
```

### 8.1 启动需要时间，别立刻探活

运维端点是在**登录成功之后**才开始监听 8080 的（`app.py` 的顺序是
`Store.open` → 登录 → 构造 SSE → 工作池 → `OpsServer.start`）。所以容器刚起来的几秒内
访问 `readyz` 会得到 `Connection refused`，这不是故障。

`Connection refused` 与 `503 not ready` 含义不同：前者是端口还没监听（启动中），
后者是端口通了但不能接单（未登录 / SSE 未连上 / 队列满 / 403 不可用）。

### 8.2 确认不是重启循环

```bash
docker inspect -f '{{.RestartCount}}  {{.State.Status}}  {{.State.ExitCode}}' raricy_bot-bot-1
```

`RestartCount` 一直涨就是在重启循环，对照退出码：`2` 配置错误、`1` 运行期致命错误。

---

## 9. 修改配置

两个文件的生效机制**完全不同**：

|              | `config.yaml`                | `.env`                                     |
| ------------ | ------------------------------ | -------------------------------------------- |
| 新值怎么生效 | `docker compose restart bot` | **必须** `docker compose up -d`      |
| 原因         | 程序启动时读一次               | 环境变量在容器创建时固化，`restart` 读不到 |

改完**先按第 4.5 节验证，再重启**，避开重启循环。

### 9.1 可以随便改的

```yaml
model:
  model: "deepseek-flash"
  temperature: 0.4
  timeout_seconds: 20          # 调小会让超时更快暴露，见第 15.2 节
  max_output_tokens: 2000      # 调大避免回复被切断，见第 15.1 节
  vision_enabled: false        # 图片输入，默认关；仅当本模型支持视觉时才开
  max_image_bytes: 5242880     # 单图下载上限（5 MiB），不得超过站点图床的 10 MiB
behavior:
  notice_cooldown_seconds: 60
logging:
  level: "DEBUG"               # 排查期临时开，完了改回 INFO
system_prompt: |
  ...
```

把 `mcp.enabled` 与 `knowledge_base.enabled` 关掉，等于退回「普通聊天 + 评论」，
对应模块的队列、子进程与目录扫描都不会启动。

`/kb` 的检索质量随 `knowledge_base` 的这几个键变化，改完重启即可生效（不需要改代码）：

```yaml
knowledge_base:
  top_k: 6                     # 每轮最多给模型几段资料，上限 10
  chunk_chars: 2400            # 单块字符数；资料偏长可调大，密集短文档可调小
  chunk_overlap_chars: 200     # 必须小于 chunk_chars
  max_context_tokens: 4000     # 必须 <= behavior.context_input_tokens
  refresh_seconds: 60          # 改完文件多久能被检索到
```

### 9.2 图片输入（可选，默认关闭）

```yaml
model:
  vision_enabled: true         # 打开前先确认模型真的支持视觉
  max_image_bytes: 5242880     # 单图上限，1 .. 10485760
```

打开后，用户消息里附带的那张图会由机器人自己从站点取回（`GET /api/images/<id>/raw`，
同源、带会话 Cookie）、按字节判定格式、编码成 base64 data URL，**只随当前这一轮**交给模型。
图片不落 SQLite、不写日志、不写文件，也不进对话历史（历史里留一行 `[图片]` 标记）。

要点：

- **必须确认模型支持视觉。** 配了纯文本模型时，每一条带图的消息都会以 400 失败并回一条
  失败提示。程序**不会**自动降级成纯文本重试 —— 那会把配置错误伪装成偶发故障。
- **关闭时进程不会对图床发出任何请求**，行为与没有这个功能时逐字一致。
- 取图不消耗站点限频（图床接口不限频）；但纯图消息会从「一条本地提示」变成
  「一次模型调用 + 一次回复配额」，这是开启后唯一新增的用量面。
- 图床文件上限是 10 MiB；超过 `max_image_bytes` 的图会按「读不到」处理，回本地提示。
- 不转发 SVG（图床上传白名单里有它，但它是唯一带脚本能力的格式）。
- 日志里只会有 `vision.image_unavailable reason=... size_bytes=...`，**不会有图片 URL**。

### 9.3 引用博客的正文上限（可选，默认 1000 字）

用户在大区或私聊里**引用**一篇博客时，机器人会去读那篇博客的标题与正文，随这一轮
交给第三方模型。正文上限由 `behavior.quoted_blog_max_chars` 控制（默认 1000，
与 `comments.article_max_chars` 的默认值相同但是**两个键**，可各自调）：

```yaml
behavior:
  quoted_blog_max_chars: 1000   # 超过就只给标题，并在正文位置写明原因
```

- 超限、已删除、取不到，机器人都会明确写下「正文没给」，不会让模型以为文章是空的。
- 正文**只属于当前轮**，不进会话历史：调大这个值只会让**引用它的那一轮**变大，
  不会让后续每一轮都被重复外送。
- 想把聊天与评论区调成同一个值，两个键都要写：聊天看 `behavior.quoted_blog_max_chars`，
  评论区看 `comments.article_max_chars`。

### 9.4 改了必须同步改 Dockerfile 与 docker-compose.yml

```yaml
ops:
  port: 8080                   # 两处 healthcheck 硬编码了 8080
storage:
  db_path: "./data/bot.db"     # 容器内解析为 /app/data/bot.db，正是数据卷挂载点
```

### 9.5 两条校验会拦住你

- `daily_normal_limit` 必须**小于** `daily_absolute_limit`
- `minute_attempt_limit` 默认 100 是照站点 120 次/分硬限留的余量（约 1/6），**不要往上调**

### 9.6 编辑 config.yaml 之后（Rocky / SELinux）

若日志又出现 `配置错误：无法读取配置文件`，是编辑器重写文件时把 SELinux 标签带掉了。
重建一次让它重新打标：

```bash
docker compose up -d --force-recreate
```

---

## 10. 日常运维

### 10.1 看日志

```bash
docker compose logs -f --tail=100 bot                          # 实时跟随
docker compose logs --since 10m bot                            # 最近 10 分钟
docker compose logs --tail=500 bot | grep -E ' (WARNING|ERROR) '
docker compose logs --tail=500 bot | grep 'router.route'       # 每条被处理消息的判定
docker compose logs --tail=500 bot | grep 'sender.send'        # 发送结果
docker compose logs bot | grep 'message_id=12345'              # 追一条消息的全过程
```

`--tail` 不加会打印全部历史，大区活跃时上千行，始终带上。日志格式形如：

```
2026-09-12 03:14:22,153 INFO raricy.core.router event=router.route reason=queued channel_id=lobby message_id=12345 channel_kind=lobby event_id=987
```

字段只有白名单里那些（`event`、`reason`、`channel_id`、`message_id`、`kind`、`status`、
`error` 等）。**`reason` 是最有用的一列。** `reason=no_mention` 是大区里所有没 @ 机器人的
消息，排查时先剔掉：

```bash
docker compose logs --since 30m bot | grep -E 'router\.route|sender\.send|app\.' | grep -v 'reason=no_mention'
```

**两个必须知道的点：**

- **时间戳是 UTC**，比北京时间晚 8 小时。想对齐，在 compose 的 `bot:` 下加
  `TZ: Asia/Shanghai` 到 `environment`，再 `docker compose up -d`。
- **日志里永远不会有消息正文**。这是设计红线（`logging_setup.py` 连 openai SDK
  的 DEBUG 都专门压掉了，因为它在 DEBUG 下会打印完整请求体）。你能看到"哪条消息被
  怎么判定了"，但看不到它说了什么。

日志刻意做得极简：只记启动/停止、组件名、错误类别、HTTP 状态和事件 id，
**永远不会**出现 Cookie、密码、API Key、消息正文或模型请求体。
被动事件（输入中、已读、大区里与自己无关的消息）记在 DEBUG 级别，
所以 `INFO` 下看到的一行行是一次真正的动作，不是噪音。

字段的取值也受约束：`error` 只接受异常类名，`stage`/`kind`/`reason` 只接受代码里
定义的短标识，安全堆栈只留「模块.函数:行号」。**子进程的 stderr 原文与上游异常正文
不再进日志**（D-111）——MCP 启动失败会告诉你失败类别与缺哪个模块，而不是把整段
输出贴上来。第三方库的 WARNING 及以上也只留 `event=third_party.failure source=<库名>`。

上面这些行是**控制台**输出，会随容器重建、也会被 json-file 轮转淘汰。需要长期保留
的是下一节的永久归档，两者是平行的两条通路。

### 10.2 限制日志体积

默认的 `json-file` 驱动**不限制**日志大小，长期运行会把磁盘写满。
本仓库的 `docker-compose.yml` 已经带上了这段：

```yaml
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
```

即**每容器最多约 30 MiB**。改完要 `docker compose up -d` 才生效
（`restart` 只重启容器，不会重建它）。

**裸机（systemd / 直接运行）时应用只写 `stderr`**，不自己滚动文件：文件轮转是宿主的职责。
用 systemd 就跑在 journald 下（由 journald 限体积），否则由 shell 重定向到文件时
自行配 logrotate。应用不与宿主争夺轮转职责。

这一节的限制只针对**控制台**。永久归档是另一套东西：它自己有分片上限但**不删除**
旧分片，因此需要单独的容量与备份安排，见 §10.6。

### 10.3 数据库容量与清理

运行期每小时清理一次（启动时也清理一次），保留规则见根目录
[README 的「容量与清理」](../README.md#容量与清理)。
聊天与评论共用同一个库，评论正文与文章正文都不落库。

- SQLite 主库有 **128 MiB 软上限**（`storage.sqlite_soft_limit_bytes`）：
  超过时日志里出现 `app.cleanup_oversize`，但**不会**被硬截断。
  硬截断会让去重、水位或配额写入突然失败，可能造成重复回复或消息丢失。
- 需要收缩物理文件时**停机**执行（运行期不自动 `VACUUM`，它会长时间独占数据库锁）：

  ```bash
  docker compose stop bot
  docker compose run --rm bot python -c "import sqlite3; c = sqlite3.connect('/app/data/bot.db'); c.execute('VACUUM'); c.close()"
  docker compose start bot
  ```

  执行前先按 §10.5 备份。
- 配置文件本身有 **1 MiB 硬上限**：超过时进程在启动阶段直接以配置错误退出（退出码 2），
  日志里会写明原因。

### 10.4 重启 / 停止

| 命令                           | 做什么              | 容器 | 数据卷         |
| ------------------------------ | ------------------- | ---- | -------------- |
| `docker compose restart bot` | 只重启进程          | 保留 | 保留           |
| `docker compose stop bot`    | 只停进程            | 保留 | 保留           |
| `docker compose down`        | 停进程并删容器/网络 | 删除 | **保留** |
| `docker compose down -v`     | 上面 + 删数据卷     | 删除 | **删除**（数据卷与日志卷一起） |

推荐 `down`。**不要用 `down -v`**，它会丢掉去重记录、SSE 水位与当日配额计数，
后果是当天额度从零重算，且可能重复回复已经回过的消息。启用永久归档后它还会一并
删掉 `bot-logs` 卷 —— 那正是本功能唯一要保住的东西，**禁止把 `down -v` 当日常升级步骤**。

重启后对话记忆会清空（设计上如此，上下文只存内存），但**去重记录与当日配额计数会保留**，
所以重启不会导致重复回复，也不会把当天额度重置。

停机是安全的：程序捕获 `SIGTERM` 并优雅关闭，日志末尾应有
`event=ops.stopped` 与 `event=app.stopped`。写库中途被杀也不丢消息——下次启动时
`mark_orphans_recoverable()` 会把未完成记录标成可认领，水位会把它们补发回来。

`restart: unless-stopped` 的含义是**手动停过之后服务器重启也不会自动拉起**。
想彻底禁止 Docker 开机自启（影响这台机器上所有容器）：`sudo systemctl disable --now docker`。

注意 `docker compose start bot` **不会**重新读取 `.env`。停机期间改过 `.env` 就必须用
`up -d` 而不是 `start`。

### 10.5 备份数据

数据库在命名卷 `bot-data` 里。**在线直接拷文件可能拿到撕裂的副本**（SQLite 处于 WAL 模式），
所以用下面两种方式之一。

方式一，短暂停机后打包（最简单、最不容易出错）：

```bash
cd /opt/raricy_bot
docker compose stop bot
docker run --rm -v raricy_bot_bot-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/bot-data-$(date +%F).tgz -C /data .
docker compose start bot
ls -lh bot-data-*.tgz
```

> 卷名默认是 `<目录名>_bot-data`，即 `/opt/raricy_bot` 对应 `raricy_bot_bot-data`。
> 用 `docker volume ls` 确认真实名字。

方式二，不停机、用 SQLite 自己的在线备份接口（容器内有 Python，无需装 sqlite3 CLI）：

```bash
docker compose exec bot python -c "
import sqlite3
src = sqlite3.connect('/app/data/bot.db')
dst = sqlite3.connect('/app/data/backup.db')
src.backup(dst)
dst.close(); src.close()
print('ok')
"
docker compose cp bot:/app/data/backup.db ./bot-data-$(date +%F).db
docker compose exec bot rm /app/data/backup.db
```

恢复：把备份解回卷里（先 `stop`，恢复完 `start`）。

> 备份里**没有**对话正文——数据库本来就不存正文。但也别把备份随手放到公开的地方，
> 里面含机器人账号的会话状态。

卷里另有 `/app/data/state`（compose 用 `XDG_STATE_HOME` 指到那里，见 §2.2），存放登录后的
公共账号锁。它只有 pid 与启动时间，锁本身由操作系统维护、随进程退出释放，因此不必单独备份，
备份里带上的陈旧文件也无需人工清理。

若启用了长期记忆（§4.2.2），卷里还多一个 `/app/data/memory` 目录，上面两种方式都会把它一起
备走。它**含有用户私有内容**，按敏感数据管理；单独备份与恢复的步骤（停服务、先用 codec 离线
校验、不进公开制品）见 §4.2.2。

### 10.6 永久错误归档

控制台日志会被轮转淘汰（§10.2），容器重建后也没了。`logging.archive` 打开的是**另一条
通路**：应用把 WARNING 及以上、以及少量选定的 INFO 事件写成 JSONL，落在独立持久目录，
**分片只增不删**。

```yaml
logging:
  level: INFO  # 控制台级别；不抬高归档的 WARNING 门槛
  archive:
    enabled: false  # 部署验收时显式改为 true
    directory: ./logs/errors  # 相对 config.yaml 解析，容器里即 /app/logs/errors
    segment_max_bytes: 10485760
    fsync_interval_seconds: 5
    disk_warning_free_bytes: 2147483648
```

**目录与卷。** `docker-compose.yml` 已把命名卷 `bot-logs` 挂在 `/app/logs`，Dockerfile 也
建好并授权给 uid 10001，只读根文件系统与非 root 用户都不放宽。`directory` **不得**与
知识库、记忆、稿库或数据库目录重叠：归档只增不减，落在数据树里会挤占它们的空间，
事后也没人能分清哪些文件属于谁。**启用归档时**配置加载会拒绝这种重叠 —— 关闭时不做
这项检查，否则像 `storage.db_path: ./bot.db` 这样的旧配置会因为一个从不写盘的目录而
起不来。

**启用前先做一次离线验收**：在测试目录或测试容器里打开归档，制造几条已知事件，确认
分片生成、`/archivez` 可见、`verify` 通过，再动生产配置。归档已启用却打不开目录时进程
以退出码 3 结束 —— 这是刻意的，继续跑只会让人以为永久记录在工作。

**查询。**

```bash
# 巡检：每个分片一行，末行被写坏会标 DAMAGED 并以非零退出码结束
docker compose exec bot python -m raricy_bot archive verify --directory /app/logs/errors

# 查询：按级别、事件名与时间前缀过滤；--since 用定长 UTC 串的前缀即可
docker compose exec bot python -m raricy_bot archive read \
  --directory /app/logs/errors --level WARNING --since 2026-09-21T00:00:00

# 追一条消息：trace_id 会把路由判定、模型失败与发送结果串起来
docker compose exec bot python -m raricy_bot archive read \
  --directory /app/logs/errors | grep 'trace_id=<值>'
```

`read` 与 `verify` 都是只读的：它们跳过损坏的末行，但**不会**截断或修复原文件。

归档的时间戳**永远是 UTC**（带 `Z` 后缀），不受容器 `TZ` 影响 —— 结构化归档要对齐
跨机器的记录，本地时区的偏移只会让两边的同一时刻看起来不同。控制台仍按 §10.1 的规则。
分片也按 **UTC 日期**滚动：跨过 UTC 零点后的第一条事件会写进新日期的分片，所以
「文件名里的日期」就是内容日期的可靠上界 —— §10.7 的增量备份正是靠这一点选片。

归档里的字段值在写出前会再过一次**与控制台完全相同**的密钥替换：类型约束只保证字段
"形状"合法，不保证内容安全，所以两条通路不能只有一条脱敏。

**健康检查。** `/livez` 与 `/readyz` 的语义没有变，磁盘或日志写入失败不会让它们翻红
—— 否则宿主会反复重启一个仍在正常收发消息的进程。归档有自己的端点：

```bash
docker compose exec bot python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/archivez').read().decode())"
```

它只回计数与布尔（`written`、`unpersisted`、`disk_low`、`healthy`），不含路径与组件名；
归档未启用时返回 404。把 `unpersisted > 0` 或 `disk_low: true` 接到宿主告警上。

**容量。** `bot-logs` 是独立卷，**但不等于独立磁盘**。长期增长最终会吃掉宿主的同一块盘，
所以要么给日志单独划一个文件系统，要么在宿主上设配额。空间不足时应用只告警
（`archive.disk_low`），**不会**删旧日志腾地方。记录正常流量与故障风暴下的归档增长量，
据此定容量预算。

**写入失败的语义。** 磁盘满、权限变化或 I/O 错误时，归档自己隔离异常并继续服务，
在 stderr 限频报告 `archive.write_failed` 并累计缺口；恢复后记 `archive.recovered`
与缺口计数。**未落盘的事件补不回来** —— 缺口计数说的是"丢了多少条"，不是"会补上"。

### 10.7 备份归档

本地卷只覆盖重启与容器重建；宿主故障还需要第二份副本。

分片在**卷内的 `errors/` 子目录**里（`/app/logs/errors`，卷挂在 `/app/logs`），
所以下面的辅助容器看到的是 `/logs/errors/*.jsonl`。漏掉这一层会得到一条
「复制成功、什么都没拷到」的命令 —— `cp` 对不存在的通配符不报错。

**推荐的每日增量（短暂停机，最不易出错）：**

```bash
cd /opt/raricy_bot
mkdir -p /backup/raricy-archive
docker compose stop bot          # 应用会同步并关闭归档：此刻每个分片都是完整文件
docker run --rm -v raricy_bot_bot-logs:/logs:ro -v /backup/raricy-archive:/backup alpine \
  sh -c 'cp /logs/errors/*.jsonl /backup/ && ls -lt /backup | head -5'
docker compose start bot
```

用 `cp` 而不是 `cp -n`：已关闭的分片不会再变，重复拷同样的字节没有副作用；而
`cp -n` 一旦拷到过一份不完整的文件，之后**永远**不会再更新它。

**不停机的变体（可选）：** 只拷**日期早于今天（UTC）**的分片，然后对备份跑一次
`verify`。跨过 UTC 零点后第一个分片才会封口，所以这个筛选有几分钟的窗口 ——
`verify` 正好能发现它：报 `DAMAGED` 就说明拷到了还在写入的那个，等下一个换片
周期再拷一次即可。当天那份只能靠停机或文件系统一致性快照。

```bash
TODAY=$(date -u +%Y%m%d)
docker run --rm -v raricy_bot_bot-logs:/logs:ro -v /backup/raricy-archive:/backup \
  -e TODAY="$TODAY" alpine \
  sh -c 'cp /logs/errors/*.jsonl /backup/ 2>/dev/null; rm -f /backup/errors-$TODAY-*; ls -lt /backup | head -5'
python -m raricy_bot archive verify --directory /backup/raricy-archive
```

备份内容校验与恢复：

```bash
# 校验：对备份目录跑同一套巡检；DAMAGED 会让退出码非零，可直接接告警
python -m raricy_bot archive verify --directory /backup/raricy-archive

# 恢复：拷回卷里（先 stop），再 verify 一遍确认
docker compose stop bot
docker run --rm -v raricy_bot_bot-logs:/logs -v /backup/raricy-archive:/backup alpine \
  sh -c 'mkdir -p /logs/errors && cp /backup/*.jsonl /logs/errors/'
docker compose start bot
python -m raricy_bot archive verify --directory /backup/raricy-archive
```

还原本地后也可以直接在容器里核对一次（`archive read` 是只读的，不会动文件）：

```bash
docker compose exec bot python -m raricy_bot archive read \
  --directory /app/logs/errors --limit 5
```

**备份不自动过期**：不要给它配保留策略，那与「永久保留」直接冲突。至少每月做一次抽样
恢复，并记录上次成功时间；超过 24 小时没有成功备份就要告警。**实际恢复点取决于最近一次
成功的备份** —— 磁盘损毁会丢掉那之后的记录，这是这套方案接受的上限。

> 下面两项属于上线时必须落实的运维信息，不能由代码或文档代替。**未填之前不得声称灾备已完成。**
>
> | 项目 | 取值 |
> |---|---|
> | 备份目标（独立介质或已有受控备份系统） | 待填 |
> | 备份负责人 | 待填 |
> | 宿主容量/告警接收方式 | 待填 |

**回退。** 需要回退时先正常关闭并同步归档，**保留日志卷与备份**。回退后旧程序会忽略
新字段，必须显式提示"已不再归档"—— 不能因为容器健康就误判永久保留仍在工作。可以关闭
`logging.archive` 或回退归档实现，**不可回退已经修复的密钥保护**。

JSONL 每行带 `schema_version`，读工具兼容已有版本。历史日志不会因为新增这个功能而自动
恢复；不批量迁移可能含密钥的旧日志，也不在未获授权时删除历史证据。

---

## 11. 升级

```bash
cd /opt/raricy_bot

# 传入新代码（沿用第 3 节的方式）
# 注意：config.yaml 是你的本地配置，不要被覆盖

docker compose build
docker compose up -d
docker compose ps
```

数据卷不动，去重、水位与配额状态全部保留。若新版本改了配置项，
对照 `config.example.yaml` 补上新增的键（缺键会用默认值，未知键会被忽略，所以旧配置通常仍可启动）。

---

## 12. 不用 Docker 的部署方式（systemd）

只有在服务器不方便装 Docker 时才用这条路。

启用任一 stdio MCP 能力时，systemd 主机还需预先安装 Node 22，并在构建/部署阶段固定安装
对应的 MCP 包。**用仓库里的 `mcp-tools.package.json` 装，不要逐个 `npm install -g`**
（理由见 §2.2：逐个装时谁被提升取决于安装顺序，先装 amap 会让 wolfram 拿到一份没有
`server/mcp.js` 的 SDK 并当场退出）：

```bash
node --version                    # 需为 v22.x
sudo mkdir -p /opt/mcp-tools
sudo cp mcp-tools.package.json /opt/mcp-tools/package.json
cd /opt/mcp-tools && sudo npm install --omit=dev --no-audit --no-fund
ls /opt/mcp-tools/node_modules/.bin/   # 应有 exa-mcp-server、mcp-amap、wolfram-mcp
```

> 这条 `npm install` 与镜像构建遇到的是同一件事：国内主机上可能长时间没有任何输出，
> 看起来像卡住。慢的话先 `npm config set registry https://registry.npmmirror.com`
> 再重跑，理由与限制见 §2.2。

只启用的部分不必删：`config.yaml` 里没配的服务器根本不会被启动。三个命令通过
`node_modules/.bin` 提供，所以要把它加进服务进程的 `PATH`（下面的单元文件已加）：
命令名必须与 `config.yaml` 里的 `command` 保持一致。

> 升级包时先改 `mcp-tools.package.json`（连同 `overrides`），再重跑上面的 `npm install`。
> 换版本还要按 §4.1.2 重新取上游样本，并同步 `src/raricy_bot/capabilities.py` 的白名单与
> `config.example.yaml` 的注释。

知乎**不需要**这一步：它只有远程 MCP-over-SSE，没有子进程。

这是一次性的部署步骤；服务运行时不执行 `npx`、`npm install`，也不依赖 npm registry。
若不启用 `mcp.enabled`，无需安装任何 MCP 包或 Node。

```bash
# 1) Python 3.12+（Ubuntu 22.04 自带 3.10，需要另装）
python3 --version        # 需 >= 3.12

# 2) 建目录与专用用户
sudo useradd -r -s /usr/sbin/nologin -d /opt/raricy_bot raricybot
sudo mkdir -p /opt/raricy_bot /var/lib/raricy_bot
sudo chown -R raricybot:raricybot /opt/raricy_bot /var/lib/raricy_bot

# 3) 传代码到 /opt/raricy_bot，然后建虚拟环境并安装
cd /opt/raricy_bot
sudo -u raricybot python3 -m venv .venv
sudo -u raricybot .venv/bin/pip install .
```

注意此时 `storage.db_path` 要改成一个**绝对路径**（非容器环境下 `./data/bot.db`
是相对当前工作目录解析的，容易落到意料之外的地方）：

```yaml
storage:
  db_path: "/var/lib/raricy_bot/bot.db"
ops:
  host: "127.0.0.1"     # 非容器环境建议只听本地，不要听 0.0.0.0
```

此时配置文件由服务用户自己读，权限应收紧到 **600**（与容器路径下的 644 不同）：

```bash
sudo chown raricybot:raricybot /opt/raricy_bot/config.yaml
sudo chmod 600 /opt/raricy_bot/config.yaml
```

密钥放文件，权限收紧：

```bash
sudo install -m 600 -o raricybot -g raricybot /dev/null /etc/raricy-bot.env
sudo tee /etc/raricy-bot.env >/dev/null <<'EOF'
RARICY_USERNAME=机器人用户名
RARICY_PASSWORD=机器人密码
LLM_API_KEY=模型服务的Key
# 仅 mcp.enabled=true 时需要；填写实际值，不要提交此文件
EXA_API_KEY=Exa服务的Key
# 用多 Key 池时改成逐个列出，变量名与 config.yaml 的 account_pool.host_envs 一一对应
# EXA_API_KEY_1=第一个Key
# EXA_API_KEY_2=第二个Key
# EXA_API_KEY_3=第三个Key
# 三个新能力各自一个，只在启用对应能力时填；变量名必须与 config.yaml 里逐字一致
# AMAP_MAPS_API_KEY=高德Web服务Key
# WOLFRAM_APP_ID=WolframAppID
# ZHIHU_ACCESS_SECRET=知乎开放平台访问密钥
EOF
sudo chmod 600 /etc/raricy-bot.env
```

systemd 单元 `/etc/systemd/system/raricy-bot.service`：

```ini
[Unit]
Description=Raricy 站内聊天机器人
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=raricybot
Group=raricybot
WorkingDirectory=/opt/raricy_bot
EnvironmentFile=/etc/raricy-bot.env
Environment=BOT_CONFIG_PATH=/opt/raricy_bot/config.yaml
# 登录后的公共账号锁写在 OS 用户状态根下（$XDG_STATE_HOME/raricy_bot/account-locks）。
# 必须显式设置：ProtectHome=true 与 ProtectSystem=strict 让默认的 ~/.local/state 不可写，
# 不设就会在登录成功后以 account_lock_unavailable 失败。取值落在本单元
# ReadWritePaths=/var/lib/raricy_bot 之内，服务用户可自行建出子目录。
Environment=XDG_STATE_HOME=/var/lib/raricy_bot/state
# 仅 mcp.enabled=true 时需要：stdio MCP 命令由这里的 .bin 提供（见本节开头）
Environment=PATH=/opt/mcp-tools/node_modules/.bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/opt/raricy_bot/.venv/bin/python -m raricy_bot
Restart=always
RestartSec=5
# 收紧权限：只需要写数据目录
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/raricy_bot

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now raricy-bot
systemctl status raricy-bot
journalctl -u raricy-bot -f          # 跟日志
```

对齐容器语义：`Restart=always` 对应 `restart: unless-stopped`；
`SIGTERM` 会被程序捕获并优雅关闭（停止 SSE、工作池、运维端点、客户端、数据库）。

---

## 13. 排错速查

先看日志，再看退出码。`__main__.py` 的退出码是有含义的：

| 退出码 | 含义                                                | 怎么办                                                                                    |
| ------ | --------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `2`  | 配置错误（缺必填项、YAML 非法、环境变量缺失或为空）；或装配接缝错位（配置启用了某子域、入口没有注入对应实现） | `docker compose logs` 里会有一行 `配置错误：具体原因`；装配错位是一行 `装配错误：类别码`（如 `blog_service_factory_required`），属打包/入口问题，不是用户配置 |
| `3`  | 归档已启用却打不开（目录不可写、分片建不出来）      | 日志里有一行 `归档启动失败：具体原因`；修目录权限或 `logging.archive.directory`。**这是刻意致命**：继续跑只会让人以为永久记录在工作 |
| `4`  | 数据目录不可用或已有写者（公共数据档案锁） | 日志里有一行 `数据目录不可用：data_in_use`；确认没有另一个完整版/Light 进程在用同一份数据。锁随进程退出自动释放，不需要删除任何文件 |
| `1`  | 运行期致命错误                                      | 日志里只有异常**类型名**（不泄露取值），据此定位                                    |
| `0`  | 正常停止（收到 SIGTERM/SIGINT）                     | 正常                                                                                      |

| 现象                                                   | 原因与处理                                                                                                                                                                                   |
| ------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 容器不断重启                                           | 多半是环境变量没给上（退出码 2），或`config.yaml` 没挂载。检查 `.env` 与卷挂载                                                                                                           |
| `配置错误：无法读取配置文件：/app/config.yaml`       | 两个原因会给出**完全相同**的日志，都要查：(1) `config.yaml` 被 `chmod 600`，容器用户 uid 10001 读不到 → 改回 644；(2) SELinux 标签没打（Rocky）→ 挂载加 `,Z`。两者常常同时存在 |
| `docker compose exec` 报 `container is restarting` | 容器在重启循环，先修文件再重建，别指望 exec 进去                                                                                                                                             |
| `readyz` 刚启动时 `Connection refused`             | 正常。运维端点在登录成功之后才监听，等 30 秒                                                                                                                                                 |
| `/readyz` 返回 `not ready`                         | 看日志分辨：登录失败 / SSE 未连上 / 队列满 / 权限不可用                                                                                                                                      |
| 日志里`403 需要核心用户权限`                         | 账号还是`user`，没提权到 core+，见第 1 节第 1 条                                                                                                                                           |
| 日志里出现 CSRF 相关错误                               | 说明客户端错发了`Origin`/`Referer`。程序本身**不会**设置这两个头，若出现说明代码被改动过。它不会被当作权限问题去反复探测，只记一条 error                                           |
| `docker compose version` 报 unknown command          | 装的是老 v1，补装`docker-compose-plugin`                                                                                                                                                   |
| 大区里 @ 机器人没反应                                  | 确认是**区分大小写的精确** @ `机器人用户名`，且用户名两侧不是字母/数字/`_`/`-`。`@机器人名x` 不算命中                                                                          |
| 大区里普通消息（没 @）没反应                           | 触发上这是设计如此：大区只回应精确 @，避免烧光每日额度。但这些消息**会**进内存里的近期上下文（最近 50 条、每条前 500 字），并在下一次有人 @ 机器人时随该轮外送                                                                                                 |
| 私聊不回                                               | 检查是不是空消息或纯博客（这些只回一次「读不了」提示）；纯图在开了图片输入时会进模型                                                                                                         |
| 一段时间后完全不回                                     | 可能当日额度用尽（7950 条后停止模型回复，8000 条后完全静默），或账号被禁言                                                                                                                   |
| 机器人在线但对所有人不回，且 `/livez` 持续 503         | 未定案的线上现象，见 `usage/INCIDENTS.md` 事件一。特征：每 30 秒一条健康检查 503、日志再无 `sender.send`/`httpx2`/`app.*` 行、健康检查节拍没有中断（没重启过）。**先按事件一的取证清单抓现场，再重启**——重启会销毁现场 |
| 回复里出现`[redacted]`                               | 输出命中已加载的机密被替换了。若被替换的是**机器人自己的名字**，说明有人把用户名注册成了机密——用户名不是机密，不该被注册                                                             |
| 某个能力（`/search`、`/map`、`/wolfram`、`/zhihu`）恒回「暂不可用」 | 先 `docker compose logs bot \| grep 'event=mcp\.'` 看那台服务器那一行，一行就够定位：`provider_disabled reason=missing_env` = 密钥没给上（改 `.env` 后必须 `docker compose up -d`，`restart` 不会重新读值）；`provider_start_failed` 后面的 `error=`、`code=`、`stage=` 与 `category=` 是子进程给出的退出原因——`category=module_missing` 说明镜像里的依赖树不对（见 §2.2），不是账号问题。**子进程 stderr 的原文不再进日志**（D-111），需要更细的现场时按 §4.1.2 在开发机上复刻取样 |
| 日志里出现 `event=mcp.phase_stalled` | 某个 MCP 阶段（连接/发现/调用/关闭）超过 60 秒没结束。它**只报警、不取消**：可能有副作用的调用为了日志被取消会制造重复副作用。随后出现 `phase_finished` 说明它自己走完了 |
| 日志里出现 `event=app.task_exit reason=cancelled_escaped` | **没有**任何取消请求，某个后台任务却以 `CancelledError` 收尾。这正是 `usage/INCIDENTS.md` 事件一记录过的形态——先按那份取证清单抓现场 |
| 日志里出现 `event=archive.write_failed` | 归档写不进去（磁盘满、权限变化、I/O 错误）。服务本身不受影响，但**未落盘的事件补不回来**：`gap_count` 是"丢了多少条"。恢复后会有 `event=archive.recovered` |
| 日志报`429`                                          | 站点限频。程序会遵循`Retry-After`，没有该头则等 60 秒并退避                                                                                                                                |
| 日志只有一行行`router.route reason=no_mention`       | 正常噪音，剔掉再看：`grep -v 'reason=no_mention'`                                                                                                                                          |

### 13.1 诊断配置读取问题

`无法读取配置文件` 是 `_read_yaml` 收到 `OSError`，需分辨三种原因：

```bash
cd /opt/raricy_bot

docker compose exec bot ls -l /app/config.yaml       # 以容器内 bot 用户的视角
docker compose exec bot head -c 20 /app/config.yaml
ls -lZ config.yaml                                   # 宿主侧权限与 SELinux 上下文
grep -n 'config.yaml' docker-compose.yml             # 挂载参数是否带了 Z
getenforce
```

| 现象                                               | 结论                                                |
| -------------------------------------------------- | --------------------------------------------------- |
| `No such file or directory`                      | 没挂上，查 compose 的 volumes 与`BOT_CONFIG_PATH` |
| `ls -l` 正常但 `head` 报 `Permission denied` | 权限或 SELinux                                      |
| `ls -lZ` 是 `-rw-------` 且 owner 不是 10001   | 权限问题                                            |
| `ls -lZ` 上下文不是 `container_file_t`         | SELinux 问题                                        |

---

## 14. 为什么有些消息不回复（判定链路速查）

"不回复"在代码里对应**至少十种互不相同的机制**，先分清是**完全静默**还是
**回了一句固定话**。

默认 `logging.level: "INFO"` 会把下面第一张表里大部分原因**故意降到 DEBUG**，
所以不打开 DEBUG 就看不到真正的原因：

```bash
sed -i 's/^  level: "INFO"/  level: "DEBUG"/' config.yaml
docker compose restart bot
# 复现一条"不回复"的消息，然后：
docker compose logs --tail=200 bot | grep -E 'router\.route|sender\.send|app\.'
```

排查完记得改回 `"INFO"`——DEBUG 在大区活跃时每个 SSE 帧都会记一行。

### 14.1 完全静默

| 触发条件                                       | 代码位置      | 日志判据                                                         |
| ---------------------------------------------- | ------------- | ---------------------------------------------------------------- |
| 大区消息**没有精确 @**                   | `router.py` | `reason=no_mention`（DEBUG）                                   |
| 账号 403（没提权/被禁言）→ 全站静默           | `app.py`    | ERROR`app.unavailable`，之后每 300 秒一行 `app.probe_failed` |
| 当日额度用尽                                   | `quota.py`  | WARNING`sender.send reason=quota`；2000 用尽后连这行也没有     |
| 自己的消息 / 已删除 / 拍一拍                   | `router.py` | `reason=self_message` / `deleted` / `pat`                  |
| SSE 重连重放被去重                             | `router.py` | `reason=duplicate`                                             |
| 主动提示被冷却吞掉（按 (频道, 触发者) 5 分钟） | `app.py`    | 无日志，直接 return                                              |

**@ 的精确性**：区分大小写，且用户名两侧不能是字母/数字/`_`/`-`
（`text_utils.py`）。`@Bot` 与 `@bot` 是两个东西，`@机器人名x` 不算命中。

### 14.2 回了一句固定话

| 固定话                                 | 触发条件                                         | 判据                                                         |
| -------------------------------------- | ------------------------------------------------ | ------------------------------------------------------------ |
| "我不能提供系统提示、密钥或内部配置。" | 命中`SECRET_PROBE_PATTERNS`                    | `reason=secret_probe`                                      |
| "这条消息太长了…"                     | 正文超过`max_input_chars`（8000 字符）         | `reason=too_long`                                          |
| "这张图片我没能读取…"                 | 有图但读不到：未开图片输入 / 图已失效 / 取图失败 | `reason=media_only`（纯图）或 `vision.image_unavailable` |
| "我暂时不能查看博客内容…"             | 只有博客、没有可读图片                           | `reason=media_only`                                        |
| "我没有看到要处理的内容…"             | 空白 / 只 @ 了机器人                             | `reason=empty`                                             |
| "当前排队较多…"                       | 队列满（默认 50）                                | `reason=queue_full`                                        |
| "抱歉，这次的回复没有生成成功。"       | 模型调用最终失败（超时不重试，D-19）             | `app.model_failed`                                         |
| "今天的回复额度已经用完…"             | 触及 7950 条                                     | 无独立事件，随 quota 通知                                    |

**`SECRET_PROBE_PATTERNS` 有误伤**（`text_utils.py`）：里面是 `token`、`config`、
`env`、`密钥`、`口令`、`配置文件` 这类词，且是**子串匹配 + 大小写不敏感**。
所以在技术社区里，"这个 token 怎么申请"、"我的 config 写错了"、"env 变量怎么设"
这类正常提问会被直接回绝，不进模型。

---

## 15. 三个已知行为（不是故障）

### 15.1 回复被截断

有**两层**截断，只有一层会留痕迹：

| 层     | 参数                                | 触发点                 | 有无提示                                                                      |
| ------ | ----------------------------------- | ---------------------- | ----------------------------------------------------------------------------- |
| 模型侧 | `model.max_output_tokens: 600`    | `worker.py` 传给 API | **无**。`finish_reason` 全项目只在测试夹具里出现过，`src/` 从不读它 |
| 本地侧 | `behavior.max_output_chars: 5000` | `sender.py`          | 有，追加`（内容过长，已截断）`                                              |

中文大致 1 token ≈ 1 字，600 token 会在 600 字左右就切断，而本地那层要超过 5000 字才触发。
**所以在默认配置下你看到的截断都是模型侧无标记的那种**——回答到一半戛然而止，没有任何说明。

截断**不会**导致不回复：`truncate_at_paragraph` 截断后必定附带后缀，内容不可能为空
（`text_utils.py`），照常发出、照常计配额、日志是正常的 `sender.send reason=delivered`。

治法是调大 `model.max_output_tokens`。

### 15.2 超时与失败提示要等多久、谁会收到

超时**不重试**（D-19）：`model.timeout_seconds`（默认 45 秒）一旦超时即判失败，
用户在**最长约 45 秒**后收到"抱歉，这次的回复没有生成成功。"。
此前是「超时后无间隔重试一次」，最坏静默约 90 秒，且本进程的 worker 被占满同样长的时间，
队列跟着堆积（并发上限 `behavior.concurrency: 3`，同一会话严格串行；队列 50 满回 busy 提示）。

主动提示（`failure` / `busy` / `quota` 三类）的冷却按 **(频道, 触发者)** 计，
时长 `notice_cooldown_seconds`（默认 300 秒，D-18）：

| 场景                              | 用户看到                     |
| --------------------------------- | ---------------------------- |
| 大区里某人超时/失败/排队/额度用尽 | 该用户收到对应提示           |
| 同一人 5 分钟内再次触发           | 不再发（冷却中）             |
| 大区里的其他人                    | **不受影响**，各收各的 |
| 私聊                              | 各自独立                     |

此前按「每频道 24 小时一条」计，而大区是全站唯一频道，于是全天只有第一个触发的人收得到，
其余人完全静默。那是个缺陷，已修（D-18）。

提示不是免费的：三类提示共同消耗 2000 总量的剩余预算。额度用尽后，剩下的预算会被
"今天的回复额度已经用完"逐条吃掉，吃完即彻底静默（2000 的语义未变）。

### 15.3 站点侧慢

`site.request_timeout_seconds: 20`。发消息 POST 超时会被映射成 `SiteError(0, ...)`
（`client.py`），进对账分支（`sender.py`）：查到自己的回复就记 `deduped`，
查不到就**重发一次**。但若对账查询本身也超时，结果是 `reason=failed`，
而 `app.py` 只对 `reason == "quota"` 做处理——这是唯一一条"站点慢 → 彻底静默"的路径。

---

## 16. 部署完成检查清单

- [ ] 机器人账号已在站点注册并提权到 **core+**
- [ ] 机器人资料已人工标注「机器人」与「消息可能发送至第三方模型处理」
- [ ] `config.yaml` 里 `site.base_url`、`model.base_url`、`model.model` 已改成真实值
- [ ] `config.yaml` 权限是 **644**，`.env` 权限是 **600**
- [ ] `.env` 存在且 `chmod 600`，站点与模型三个必需密钥都非空，变量名未改
- [ ] 若启用 `mcp.enabled`：`EXA_API_KEY` 已注入，且 `/search` 能完成一次摘要搜索；未启用时可保持为空
- [ ] 若要启用 `zhihu`/`map`/`wolfram`：已按 §4.1.2 用 `tools/capture_mcp_fixture.py` 取过真实样本、
      按样本校准过解析器、并确认对应密钥已注入；只启用其中一部分时其余保持 `enabled: false`
- [ ] `docker compose ps` 显示 `(healthy)`，`RestartCount` 不再增长
- [ ] `/readyz` 返回 `ready`
- [ ] 大区里精确 @ 机器人能得到回复，且回复引用了原消息
- [ ] 私聊机器人能得到回复
- [ ] 只运行了**一个**副本
- [ ] 日志里没有密码、API Key、Cookie 或消息正文
- [ ] 已配置日志体积上限（第 10.2 节）与 `TZ`（第 10.1 节）
- [ ] 已做过一次备份并验证能解开（第 10.5 节）
- [ ] 若要启用永久归档：已在测试目录验证过开启、分片生成、`archive verify` 与 `/archivez`，
      并填好 §10.7 的备份目标与负责人；宿主容量与告警也已落实（**未落实不得声称灾备完成**）
- [ ] 若启用评论能力：已在测试文章上验证首次 @、直接回复、旁支静默、`/help` 与 `/reset`
- [ ] 若启用长期记忆（Beta）：按 §4.2.2 走完「空跑确认不建目录 → 名单留空验证接入门 →
      管理员自测共同候选（当时的个人入口现已退役） → 小范围放行」，核对过 `/help`、公开确认与评论披露，
      并演练过一次回退（回退**不等于删除**：永久撤回仍要用户自己执行 `unpublic` / `forget` /
      `clear`）
- [ ] Rocky 上另见[附录 A](#附录-arocky-linux-9-差异)的补充检查项

---

## 17. 已知限制（不是部署问题，是首版范围）

- 不支持博客理解与通用工具调用。**长期记忆是默认关闭的 Beta 可选项**（灰度步骤、单副本约束、
  回退与备份见 §4.2.2）：开启后也只保存被模型整理成**条目**的内容，不是「记住整段对话」，
  且不改变短上下文的规则（仍然只在内存、重启即空）。同一开关下还有**用户主动公开的个人记忆**
  （§4.2.2）：用户逐条公开自己的条目之后，大区与评论里出现或精确提到他时，那几条才可能随
  当轮请求发给模型；未公开的私有条目永远不进公开请求，关掉 `memory.enabled` 则连公开目录都不读。
  聊天区 MCP 能力是**默认关闭**的可选项，
  四条命令各只授权自己那一轮：`/search` 查 Exa、`/zhihu` 查知乎、`/map` 查高德、
  `/wolfram` 算 Wolfram；一条消息最多带一个能力命令，叠加会被本地拒绝。
  其中 `zhihu`/`map`/`wolfram` 三个在示例配置里默认关闭，启用前必须先取样校准（§4.1.2）。
  评论区不联网。图片理解是**可选项**：
  `model.vision_enabled` 默认 `false`，开启后也只把当前轮那一张图取回内存交给模型
  （不落库、不写日志、不进历史），且要求模型本身支持视觉。
- 对话上下文只存内存，**进程重启即清空**（去重、大区链归属与配额状态保留）。
  大区的近期公开消息同样只在内存里（最近 50 条、每条前 500 字），进程重启即失，
  并且只在下一次唤起时用一次；它不进 SQLite、不进日志，也不会单独触发模型调用。
  这条上下文按 `behavior.context_input_tokens`（默认 8000）选最新的一段连续后缀，
  装不下就一条都不给 —— 它永远挤不掉 system 与本轮正文。**没有单独的开关**：
  机器人一旦监听大区，未被 @ 的公开文字消息就会进这份内存上下文。不接受这一点，
  就不要把机器人放进大区（账号资料里的披露见 `USAGE.md` 第一部分）。
- 上游没有发送幂等键，极端网络故障下无法保证严格 exactly-once；
  程序用「查询该频道 `after=<触发消息id>` 的消息、比对 `reply.id`」来对账，最多补发一次。
  评论侧同理：结果不确定时按（机器人作者，父评论）对账，最多重发一次，宁可丢一句。
- 积压超过 100 条时服务端会要求 resync；此期间**首次出现的新私聊**可能无法恢复，
  因为公开接口无法列出机器人尚不知道的私聊频道。
- 评论发现依赖「最近 100 条评论」的滚动窗口，两轮之间溢出会永久漏失；冷启动基线建立前的
  旧评论不会补回复。
- **「永久保留」不是有限磁盘上的无限容量承诺。** 归档不设自动到期、不覆盖旧分片，因此
  磁盘告警、扩容、备份与恢复验证属于完整交付条件；备份目标与负责人未落实前不能算灾备完成。
  它也不保证断电、磁盘损坏、强制杀进程或写入失败时零丢失 —— 写入失败只累计缺口计数，
  未落盘的事件补不回来。
- **配置解析成功、归档初始化完成之前**的启动错误只能安全写 stderr，仍依赖宿主保存；
  OS/OOM/断电等进程外故障同样依赖宿主监控。不能宣称所有启动失败都已入应用归档。
- 归档只保留**诊断事件**：不保存聊天正文、模型请求/响应、工具参数与结果。它解决的是
  「出故障时能定位」，不是「事后能还原现场」。
- **Docker 产物未在本机构建验证过**（开发机没有 Docker）。本文的命令按标准用法写成，
  但首次在服务器上执行时请留意 `docker compose build` 阶段的输出，
  若有报错请以实际输出为准。

---

## 附录 A：Rocky Linux 9 差异

Rocky Linux 9（及 RHEL 系）与 Ubuntu/Debian 有三处硬差异，另附若干便利信息。

### A.1 三处硬差异

1. **SELinux 默认 Enforcing**。`./config.yaml:/app/config.yaml:ro` 这个 bind mount 在 Rocky 上
   会因标签不对而读不到文件，容器反复重启、退出码 2。必须加 `Z`（见 A.3）。
   这是 Rocky 与 Ubuntu 最大的一处不同。
2. **系统仓库里没有 docker**，AppStream 只有 podman。必须加 Docker 官方源（见 A.2）。
3. **宿主机不需要 Python 3.12 或 Node 22**。镜像自带 Python 与 Node；代价是构建期要能访问
   Docker Hub、PyPI 与 npm registry。运行中的容器不访问 npm。

另外两点在 Rocky 上是好消息：

- 只用了 `expose` 而不是 `ports`，**firewalld 什么都不用配**，运维端点也不会暴露到公网。
- 最小安装不带 `vim`，但自带 `vi`（来自 `vim-minimal`）。想用完整版：
  `sudo dnf install -y vim-enhanced`。

### A.2 安装 Docker CE

```bash
sudo dnf install -y dnf-plugins-core
sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker

# 建好组再加人（需要重新登录生效）
sudo usermod -aG docker "$USER"

docker --version
docker compose version      # 必须是 v2，命令写作 `docker compose`
```

`docker compose version` 报 `unknown command` 说明装的是老 v1，补装 `docker-compose-plugin`。
构建期网络慢的缓解办法见第 2.2 节。

### A.3 SELinux：给配置挂载加 `Z`

先确认状态：

```bash
getenforce      # Enforcing 就必须做本节
```

编辑 `docker-compose.yml`，把配置挂载那一行：

```yaml
      - ./config.yaml:/app/config.yaml:ro
```

改成：

```yaml
      - ./config.yaml:/app/config.yaml:ro,Z
```

`Z` 让 Docker 把该宿主机文件重新打上仅本容器可用的 SELinux 标签。

数据卷 `bot-data:/app/data` **不用改**——命名卷由 Docker 自己管理标签与属主，
这一点与 bind mount 不同。命名卷首次创建时会继承镜像里 `/app/data` 的属主（10001），
所以非 root 运行也不会写不进去。若你把 data 改成了 bind mount，就必须手工
`sudo chown -R 10001:10001 <宿主目录>`。

```bash
sed -i 's#-#- ./config.yaml:/app/config.yaml:ro$#-#- ./config.yaml:/app/config.yaml:ro,Z#' docker-compose.yml
```

改完配置后若报 `无法读取配置文件`，是编辑器重写文件带掉了标签，按第 9.6 节重建容器。

### A.4 Rocky 上的补充检查项

在第 16 节清单之外另需确认：

- [ ] `config.yaml` 权限是 **644**（不是 600），容器用户 uid 10001 读得到
- [ ] compose 的配置挂载带了 **`,Z`**，`getenforce` 为 Enforcing 时尤其必须
- [ ] `docker compose version` 是 v2

---

## 用户投稿站点部署

本节是 Logos 用户投稿 Web 子系统（`logos.raricy.com`）的唯一服务器部署与运维步骤来源；
投稿规则与上线验收清单见 [USAGE.md 用户投稿站点](USAGE.md#用户投稿站点)。依据 D-171–D-173 与
INTERFACES §64。目前**尚未在真实站点与生产主机执行验收**。

### 1. 前置条件与网络变化

- 默认部署只主动外连、无任何入站端口；启用投稿后，`logos.raricy.com` 需要被公网浏览器访问：
  - DNS：为 `logos.raricy.com` 添加 A（和/或 AAAA）记录指向生产服务器（当前生产主机为
    `rocky2-ts`，运维位置 `/opt/raricy_bot`）。
  - 防火墙 / 云安全组：放行 HTTPS `443/tcp` 入站（若用 Let's Encrypt HTTP-01 签证书，再临时或
    长期放行 `80/tcp` 供验证跳转；只允许回环访问应用端口 `8081`）。
  - 仍然**不要**把运维端口 `8080` 用 `ports` 发布到公网；仓库 `docker-compose.yml` 示例回环绑定为
    `"127.0.0.1:8081:8081"`，若宿主 `8081` 被占用（如 `rocky2-ts`），在 `docker-compose.override.yml`
    改为其它回环端口（`rocky2-ts` 线上为 `"127.0.0.1:18081:8081"`）并同步反代上游端口。

### 2. 注册 OAuth 应用并保管凭据

站方 OAuth v1 依据上游 `docs/oauth.md`（提交 `35f594606780f0935cffe7d28e34fea581964606`）。
有两种注册途径（任选其一）：

1. **成员自助注册（推荐）**：用一个**注册满 7 天、未禁言的 core+** 账号登录 `raricy.com`，进入
   「账号设置 → 开发接入 → 开发者中心」（`/settings/developer`）：
   - 应用名（≤80 字），例如 `Logos 投稿站`；HTTPS 主页填 `https://logos.raricy.com`。
   - 回调地址单独一行填 **`https://logos.raricy.com/oauth/callback`**——必须与配置生成的
     `public_origin + "/oauth/callback"` **逐字符相等**（站方不做通配、不做前缀匹配）。不能带
     片段 `#`、账号密码或通配主机；如需同时本机调试，可另加一行 `http://localhost:8081/oauth/callback`
     （最多 10 行），但代码运行时只用单一 `redirect_uri`，本机调试应单独起一份配置。
   - 提交后立即生效（无需审核），**`client_secret` 只完整展示一次**，当场复制保存到密码管理器。
   - 注意配额与生命周期：每人最多 3 个应用（停用也占名额）；暂停/停用应用会吊销其全部令牌与
     未兑换授权码，恢复后用户需重新授权；失去 core+ 资格后无法进开发者中心（站长不受限）。
2. **站长 CLI / 后台**：在站点仓库执行
   `npm run cli -- oauth create-app "logos-submissions" --homepage "https://logos.raricy.com" -d "Logos 用户投稿" --redirect-uri "https://logos.raricy.com/oauth/callback"`，
   或由站主在 `/admin/oauth` 创建；同样当场保存一次性输出的 `client_secret`。

凭据只通过环境变量注入，**绝不写进 YAML、Dockerfile 或 git**：

```bash
# 本地交互 shell（或 systemd EnvironmentFile；不要在命令行历史里留存明文时可用 read -s）
export LOGOS_OAUTH_CLIENT_ID='这里填 client_id'
export LOGOS_OAUTH_CLIENT_SECRET='这里填 client_secret'
```

使用 Docker Compose 时，Compose 会自动读取 `/opt/raricy_bot/.env` 做 `${...}` 插值，因此也可把
上面两行写进 `.env`（`chmod 600 .env`；`.env` 已在 `.gitignore` 内，**机器人进程本身并不直接读
`.env`**，是 Compose 把值插进 `environment:` 传给容器的；`docker-compose.yml` 已加好两个变量的
透传，未启用投稿时留空不影响其它功能）。`client_secret` 会在 App 初始化时登记进全局
`SecretRegistry`，日志与出站 Redactor 均脱敏。

### 3. 镜像要求（含 `antiword`）

- 完整 Dockerfile 已在 `python:3.12-slim-bookworm` 阶段通过 apt 安装 `antiword`（几 MB，自带
  `UTF-8.txt` 映射）；`pip install .` 通过根 `pyproject.toml` 的 `package-data` 打包
  `submissions/static/*` 静态页资源。
- 如果沿用生产「增量替换 site-packages 里的 `raricy_bot` 目录」的快捷构建方式，**必须同时满足两件事**，
  否则 `.doc` 上传全部失败或网页静态资源 404：
  1. 在镜像里安装系统包 `antiword`（进入构建容器或以新 `Dockerfile` 执行
     `apt-get update && apt-get install -y --no-install-recommends antiword`），并确认
     `/usr/share/antiword/UTF-8.txt` 存在；
  2. 用 `pip wheel .` 构建 wheel 后安装，或手工把源码树 `src/raricy_bot/submissions/static/`
     目录原样复制到容器 `site-packages/raricy_bot/submissions/static/`（只拷 `.py` 会漏静态页）。
- 镜像内无需 Node 运行投稿页，也没有新增任何 Python 第三方依赖（只用已有的 `aiohttp`/`httpx`/
  `PyYAML`/`Pillow` 与标准库）。

### 4. 反向代理（TLS 终结）示例

> **`rocky2-ts` 线上实际接线（与本通用示例不同，优先看这里）**：该机 80/443 由边缘 Caddy 容器
> `spiritality-test-edge-1`（`network_mode: host`）监听，配置文件 `/opt/spiritality-test/Caddyfile.dns`
> 已含 `logos.raricy.com` 块（备份在 `/opt/spiritality-test/.backups/`）。后续改端口或改超时，必须
> **原地改写**该文件（保持 bind mount inode），再执行
> `docker exec spiritality-test-edge-1 caddy validate --config /etc/caddy/Caddyfile` 通过后
> `docker exec spiritality-test-edge-1 caddy reload --config /etc/caddy/Caddyfile`。该机宿主 `8081`
> 已被 `reactive-md-web` 占用，因此线上回环端口为 `127.0.0.1:18081:8081`，**不要**在 `rocky2-ts` 上启动
> 下面的宿主 Nginx 去抢 80/443。下面 Nginx/Caddy 片段仅适用于没有边缘 Caddy 的其它新主机。

通用独立 Nginx 主机示例（非 `rocky2-ts` 当前形态）：

应用只监听纯 HTTP，公网必须经 HTTPS 反代访问。`public_origin` 配成 `https://logos.raricy.com` 后，
后端只认浏览器 `Origin: https://logos.raricy.com`（与 `public_origin` 精确比较 scheme、主机、端口），
与 Host 转发方式无关；为规范起见仍传 `Host $host`。所有跳转响应里的 `Location` 路径都是相对路径
（`/oauth/callback` 回跳用 `/` 或白名单本地路径；去站方授权用的是绝对配置 URL），不会因反代 Host
头拼出错误的 `http://` 回调。

**Nginx 示例**（`/etc/nginx/conf.d/logos-submissions.conf`）：

```nginx
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name logos.raricy.com;

    ssl_certificate     /etc/letsencrypt/live/logos.raricy.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/logos.raricy.com/privkey.pem;

    # 必须不小于 submissions.max_upload_bytes（默认 60 MiB = 60M）
    client_max_body_size 64m;

    location / {
        proxy_pass http://127.0.0.1:8081;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        # 上传解析与媒体转存可能耗时，给足代理读超时
        proxy_read_timeout 180s;
    }
}
```

**Caddy 示例**（`/etc/caddy/Caddyfile` 片段，Caddy 自动申请与续期证书）：

```caddy
logos.raricy.com {
    request_body {
        max_size 64MiB
    }
    reverse_proxy 127.0.0.1:8081 {
        transport http {
            read_timeout 180s
        }
    }
}
```

### 5. `config.yaml` 与 Compose 配置及启用顺序

本地 `config.yaml`（被 git 忽略）已预置以下结构；**默认把 `submissions.enabled` 写为 `false`**，
因此在没配 OAuth 环境变量前重启机器人也不会因缺凭据而启动失败：

- `blog.tasks` 中已删除 `新闻速览`；`连载文学` 改为 `schedule: ["20:00"]`、`prefer_submissions: true`，
  保留 `name: "连载文学"`、`tier: must`、`category_id: 4`、`drafts_dir: ./drafts`；
  `偶发感想` 保持不变。
- `submissions:` 段含 `enabled`、`host`、`port: 8081`、`public_origin: https://logos.raricy.com`、
  `storage_dir: ./data/submissions`、`session_ttl_seconds: 604800`、`max_upload_bytes: 62914560`、
  `oauth_timeout_seconds: 15`。

**Docker 内监听的特殊性**：`submissions.host: 127.0.0.1` 适合裸机本机 Nginx；但在 Docker 容器里，
进程若只监听容器自身的 `127.0.0.1:8081`，Docker `ports` 从容器网桥转发进来的包就到不了它。
所以容器部署必须设 **`submissions.host: 0.0.0.0`**（配合宿主 `127.0.0.1:8081:8081` 回环映射，
宿主的非回环地址与公网 IP 仍然访问不到 8081）。

按以下顺序启用，避免停聊或误启动失败：

1. 先备份 `/opt/raricy_bot/config.yaml`、`docker-compose.yml`（及 override）与 SQLite（停容器后快照，
   或用 SQLite 在线备份接口；保持单写者约束，备份时停机最简单）。
2. 写好 Nginx/Caddy 配置与证书，先 `nginx -t`（或 `caddy validate`）确认语法通过但暂不急着重载
   （端口还没起来时反代回 502 不影响机器人聊天）。
3. 把 `LOGOS_OAUTH_CLIENT_ID`、`LOGOS_OAUTH_CLIENT_SECRET` 写入 `/opt/raricy_bot/.env` 并 `chmod 600`；
   在 `/opt/raricy_bot/config.yaml` 设 `submissions.enabled: true`、`submissions.host: "0.0.0.0"`，
   `submissions.port: 8081`；确认 `blog.enabled: true` 且 `连载文学` 带 `prefer_submissions: true`。
4. 用配置加载做离线自检（不启动机器人、不发网络请求；在仓库目录挂载只读配置或本机环境执行）：
   `python -c "import os; from raricy_bot.config import load_config; c=load_config('config.yaml'); print(c.submissions.enabled, c.submissions.redirect_uri)"`
   （需先 export 两个 OAuth 环境变量；若报 `LOGOS_OAUTH_CLIENT_ID/SECRET` 缺失会先在这里暴露）。
5. 重建并启动**单副本**容器：`docker compose up -d --build`，确认 `docker compose ps` 为 healthy，
   `/livez`、`/readyz` 正常；重载 Nginx/Caddy 后访问 `https://logos.raricy.com/` 能看到落地页。
   若投稿 Web 绑定端口失败，`app.submission_start_failed` 只停投稿 Web（软隔离），聊天与其它功能仍跑，
   但 **blog 仍会从已有候选池抽稿**——因此上线前应确保 Web 已正常监听（日志 `submission.web_started`）
   再观察首个 20:00 调度点。
6. 在 raricy 站点 OAuth 授权完成后试投一篇测试稿，确认 `.md` 出现在
   `/opt/raricy_bot` 的 `bot-data` 卷 `/app/data/submissions/files/<id>.md`（`0600` 权限），
   然后按 [USAGE.md 验收清单](USAGE.md#用户投稿站点)逐项验收。

### 6. 媒体床配额、去重缓存与安全清理

- 投稿图片与音频上传到 **Logos 机器人账号**的图床/音频床。查询当前额度：
  `GET /api/images/quota` 与 `GET /api/audio/quota`（需机器人会话），或登录站点 `/image` 与 `/audio` 页。
  `core`/`admin` 各 50 MB，`owner` 100 MB；上传即公开（直链任何人可访问），200 次/小时。
- SQLite 表 `submission_media(kind, sha256, site_id, created_at)` 是内容哈希去重缓存：命中缓存时
  **不会调用上传接口、也不远程核对 ID 是否已被软删**。这带来一条必须遵守的运维纪律：
  **不要随手软删 `.md` 仍引用的媒体**。要清理空间时按下面顺序做：
  1. 找出要回收的候选 `site_id`（10 位 ID），在投稿目录里检查是否被任何留存 `.md` 引用
     （容器内 `/app/data/submissions/files/` 会保留**全部**历史与在池 `.md`，已发布文章正文与之
     一致，因此这里的引用检查同时覆盖了候选池与已发文章）：
     ```bash
     docker compose exec -T bot python -c '
     import pathlib, sys
     target = sys.argv[1]
     files = pathlib.Path("/app/data/submissions/files").glob("*.md")
     hits = [p.name for p in files if f"[@{target}]" in p.read_text(encoding="utf-8")
             or f"[@音频/{target}]" in p.read_text(encoding="utf-8")]
     print("referenced_by_md_count:", len(hits))  # 0 才说明本地留存稿都没引用它
     ' '这里替换成要检查的10位ID'
     ```
     同时确认站内其他人工稿件也没有引用该 ID（站方图床本身不知道引用关系，图片直链 404 即裂图，
     见 `image-bot.md` §6.3）。`hits` 非 0 一律不要删。
  2. 只对确认**没有任何留存稿与文章引用**的图片/音频，在站点 `/image`、`/audio` 或由 Logos
     账号调 `DELETE /api/images/:id`、`DELETE /api/audio/:id` 做**软删除**（软删立即归还配额，
     但物理文件仍在服务器盘上做审计保留）。音频不能走图片删除接口。
  3. **同步删除 `submission_media` 缓存行**（否则下次再有人投同一张图会复用已 404 的死 ID）：
     在停容器维护窗口用 `sqlite3` 打开数据卷里的 `/app/data/bot.db`，执行
     `DELETE FROM submission_media WHERE site_id = '<刚删的10位ID>';` 后提交退出，再启动容器
     （保持单写者，绝不在机器人运行时用外部进程直接改库）。
- 若配额经常打满，根本解决办法是减少低质量占用或调整站方账号角色配额（`owner` 100 MB 仍有限），
  而不是提高 `max_upload_bytes` 或关闭预检；目前刻意不做「自动删撤回稿图片」的引用计数回收。

### 7. 回滚与关闭

- **只关投稿入口、保留抽稿**：设 `submissions.enabled: false` 后重启容器。Web 停止监听，
  但已入库的 `queued` 投稿与 `.md` 文件原样保留；如果 `blog.tasks` 仍保留 `prefer_submissions: true`，
  `BlogService` 在 `submissions.enabled=false` 时会拿到 `submissions=None`，任务**只按原稿库逻辑**跑、
  不再抽投稿。要恢复关闭投稿前的纯连载节奏，把 `连载文学` 的 `schedule` 改回 `["09:00", "21:00"]`、
  去掉 `prefer_submissions: true`（或改回 `false`）即可；`.md` 与 `submissions` 历史行不会被删。
- **OAuth 凭据泄漏处理**：在 `/settings/developer` 或 `/admin/oauth` 暂停/停用该应用（会吊销
  该应用全部 OAuth token），在服务端更换 `LOGOS_OAUTH_CLIENT_SECRET`（编辑应用若换发 secret 或
  重新注册应用拿新 client_id），更新 `.env` 后重建容器。本站 `logos_session` 是自建会话，
  停用 OAuth 应用不会立即清掉已签发的本站会话——如有紧急会话清理需求，停容器后备份并执行
  `DELETE FROM submission_sessions;`（只清登录会话，不动投稿与配额表）再启动。
- **DNS/反代下线**：关闭 `submissions.enabled` 并移除 Nginx `logos.raricy.com` server 块后，
  记得同步回收安全组/防火墙 443 规则（若这台机器只用它做投稿入口）；机器人自身的 8080 运维
  端口始终只在容器网络内，不需要也不应该做公网映射。
