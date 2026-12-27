# 文档索引

现行行为由代码和测试验证；站方 API 契约优先于本项目设计。发现代码与契约不一致时，
先核对相关决策和消费者，不能把差异自动视为新的约定。

## 按任务查阅

| 任务 | 文档 |
|---|---|
| 快速启动、功能概览 | [根 README](../README.md)、[配置示例](../config.example.yaml) |
| 开发约定 | [AGENTS.md](../AGENTS.md) |
| Light 独立发行版、首次配置与后台静默运行（L0–L5 已实现；干净 Windows 与真实站点验收待做） | [LIGHT_EDITION_DESIGN.md](design/LIGHT_EDITION_DESIGN.md)：完整版保留，包含架构、配置/凭据、进程控制、API、打包与验收设计 |
| Light 下一代（N0–N4 已实施，N5 发行验收未做）：账号更换/删除、托盘与 Windows 登录启动 | [LIGHT_NEXT_GENERATION.md](design/LIGHT_NEXT_GENERATION.md)：现有代码审查、复现证据、档案事务、桌面集成、迁移与验收 |
| 跨模块行为与代码入口 | [INTERFACES.md](design/INTERFACES.md) |
| 用户画像（Linux 完整版） | [功能介绍与使用建议](usage/PERSONA_INTRO.md)；[USAGE.md §3.5](usage/USAGE.md#35-用户画像-persona)：命令与审查流程；[INTERFACES.md §63](design/INTERFACES.md#63-用户画像linux-完整版)：采样、存储、更新与访问契约 |
| 本次代码审查四项修复的问题、理由与替代关系 | [DESIGN_DECISIONS.md](design/DESIGN_DECISIONS.md) 的 D-115–D-118；已实施，一次性计划见[归档索引](ARCHIVE.md) |
| 行为的理由、例外与取舍 | [DESIGN_DECISIONS.md](design/DESIGN_DECISIONS.md)（D-1–D-173；网页读取见 D-163，用户画像见 D-164–D-166，个人记忆命令退役见 D-167，全局记忆管理见 D-168，模型自主知识库检索见 D-169，聊天流式输出见 D-170，用户投稿 OAuth/落盘/抽稿见 D-171–D-173） |
| 用户投稿站点（logos.raricy.com，默认关闭，真实站点验收待做） | [使用与部署说明](usage/USAGE.md#用户投稿站点)；跨模块契约 [INTERFACES.md §64](design/INTERFACES.md#64-logos-用户投稿submissions) 与 D-171–D-173 |
| 系统提示词规范 | [SYSTEM_PROMPTS.md](design/SYSTEM_PROMPTS.md)；文档不参与运行，配置提示词须同步到部署配置，静态附加说明须同步 `texts.py`；第三类静态来源（表情包，由已校验的部署配置渲染）见 §1.10、D-119 |
| 用户命令、隐私说明、定时发文操作与待验收项 | [USAGE.md](usage/USAGE.md) |
| 图像生成与编辑（完整版） | [使用方式](usage/USAGE.md#34-image-与-image-edit)、[部署配置](usage/DEPLOYMENT.md#图像接口配置)、[跨模块契约](design/INTERFACES.md#62-图像生成与编辑) |
| Light 桌面版安装、升级、排障与未验收项 | [LIGHT.md](usage/LIGHT.md) |
| 部署、升级、恢复、排障 | [DEPLOYMENT.md](usage/DEPLOYMENT.md) |
| Exa 多 Key 池与本地知识库 | [EXA_POOL_AND_KB.md](usage/EXA_POOL_AND_KB.md) |
| Exa 网页读取 `/fetch` | [启用方式](../README.md#网页读取-fetch)、[工具契约 §21](design/INTERFACES.md#21-聊天区-mcp-工具合同) |
| 尚未定案的线上异常 | [INCIDENTS.md](usage/INCIDENTS.md)；保留取证清单，不随已完成设计归档 |
| 已完成设计、实施计划与旧版契约 | [归档索引](ARCHIVE.md)；仅作历史参考 |

## materials/：上游契约与资料

站方文件保留原样，只按上游新版本整份替换并更新此表。发布文案与知识库来源说明是项目资料，
不具有 API 契约效力。

| 文件 | 用途与版本 |
|---|---|
| [chat-bot.md](materials/chat-bot.md) | 聊天 API 契约，上游 `36bd6f8a`（2026-12-18），含 §7.8 流式生成 |
| [comment-bot.md](materials/comment-bot.md) | 评论、通知与限频契约，同上 |
| [blog-bot.md](materials/blog-bot.md) | 博客读写契约，用户于 2026-09-30 提供的原文；未附上游提交号，SHA-256：`1496554cd5d7d563a82e935c7e52051235bb34f7fa8fbc6b848fb338fc7415bd` |
| [image-bot.md](materials/image-bot.md) | 整份同步网站图床契约，上游 `6f7245fa`（2026-10-09）；SHA-256：`c2c1495bbfae843df811ba6822d208ad7b89a9035cb08d4019f02c3069fcaa9a` |
| [audio-bot.md](materials/audio-bot.md) | 整份同步网站音频床契约，上游提交 `611c3deabc0f3a774dc81784df505f21738f241f`；SHA-256：`8268c6e06847244f4f169d523111ce0483c00218cea0f90bff71d2e8b7f77128` |
| [SITE_DOCS_SOURCE.md](materials/SITE_DOCS_SOURCE.md) | 知识库的许可、锁定版本、逐篇来源与更新复核步骤；改 `knowledge/` 前阅读 |
| [推文-Logos-发布稿.md](materials/推文-Logos-发布稿.md) | 机器人形象发布文案 |
| [推文-长期记忆-发布稿.md](materials/推文-长期记忆-发布稿.md) | 长期记忆 Beta 的对外发布文案 |

内容引用的补充读接口见 D-50；博客接口以 blog-bot.md 为依据，替代关系见 D-106、D-157。上游提供某项 API，
不代表机器人已经支持对应功能。新取得但尚未核对来源的材料不据此列为现行契约。

## 维护规则

- `design/` 保留仍需维护的行为契约、决策和提示词；签名、字段与默认值直接链接代码，避免手抄副本。
- 变更行为时同步相关 § / D 条目、测试和使用说明；明确标出替代关系，不让新旧规则同时生效。
- 设计与计划完成后移到 `archive/`，更新归档索引；未完成的验收、运维待办先移入 `usage/`。
- 保留 §0–§53 与 D 编号。旧版细分节号、实施期 R/A 编号通过归档索引追溯，不再扩写任务交接历史。
- 现有忽略策略不变：`archive/`、`AGENTS.md`、`CLAUDE.md`、`tests/` 等是本地文件。
  归档不等于提交或备份；曾入库的版本可从 Git 恢复，未入库材料须保留本地副本。

构建期 MCP 版本唯一来源是 [mcp-tools.package.json](../mcp-tools.package.json)（D-92）；
[capture_mcp_fixture.py](../tools/capture_mcp_fixture.py) 仅供开发取样，运行期不导入。
