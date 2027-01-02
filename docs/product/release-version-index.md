# PCAR 发行版本与源码对照

> **升级前请先备份。** PCAR 2.2 以前的数据库不再支持自动升级迁移。如有重要记录需要迁移至新版本，请[联系项目开发者协助](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)。只需说明原版本、系统和想保留的记录类型，请勿在公开问题中上传数据库、聊天内容、密钥或配对文件。以下版本表只说明当时的交付情况。

GitHub Latest 提供 [Windows 2.3.2](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.2) 和联动附属 2.2.0。内测先行，未经真实调用测试。[模型管理](../user/model-management.md) · [工作台构建](build-2.3.md)。Android 1.6.0 独立发行。可下载的社区安装包从 1.2.0 起保留。

## 已发布版本

Windows 2.2.0 的维护修订版加入了旧库识别。安装器与发行页提供的手工源码包对应[修订提交 9f9d1b41](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/9f9d1b419383dd994e37c06a414bb69e039f70ec)，请用同页的 [SHA-256 清单](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.2.0/SHA256SUMS-Windows.txt)核对。原标签标记历史版本，MC 附属沿用原文件。

| 产品版本 | 平台 | 发行页 | 对应源码 | 状态 |
| --- | --- | --- | --- | --- |
| 0.1.0 | Windows x64 | 已停止公开下载 | [v0.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/v0.1) | 留存源码 |
| 0.2.0 | Windows x64 | 已停止公开下载 | [v0.2](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/v0.2) | 留存源码 |
| 0.3.0 | Windows x64 | 已停止公开下载 | [v0.3](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/v0.3) | 留存源码 |
| 0.4.0 | Windows x64 | 已停止公开下载 | [v0.4](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/v0.4) | 留存源码 |
| 1.0.0 | Windows x64 | 已停止公开下载 | [community-v1.0.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/community-v1.0.0) | 留存源码 |
| 1.1.1 | Windows x64 | 已停止公开下载 | [community-v1.1.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/community-v1.1.1) | 留存源码 |
| 1.1.1 | Android ARM64 | 已停止公开下载 | [community-android-v1.1.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/community-android-v1.1.1) | 留存源码 |
| 1.2.0 | Windows x64、Android ARM64 | [pcar-v1.2.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.2.0) | [pcar-v1.2.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.2.0) · [pcar-v1.2.0-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.2.0-android) | 历史双端发行 |
| 1.3.0 | Windows x64、Android ARM64 | [pcar-v1.3.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.3.0) | [pcar-v1.3.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.3.0) · [pcar-v1.3.0-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.3.0-android) | 历史双端发行 |
| 1.4.0 | Windows x64、Android ARM64 | [pcar-v1.4.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.4.0) | [pcar-v1.4.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.4.0) · [pcar-v1.4.0-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.4.0-android) | 历史双端发行 |
| 1.4.1 | Windows x64、Android ARM64 | [pcar-v1.4.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.4.1) | [pcar-v1.4.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.4.1) · [pcar-v1.4.1-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.4.1-android) | 历史双端发行 |
| 1.4.2 | Windows x64、Android ARM64 | [pcar-v1.4.2](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.4.2) | [pcar-v1.4.2](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.4.2) · [pcar-v1.4.2-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.4.2-android) | 历史双端发行 |
| 1.5.0 | Windows x64 | [pcar-v1.5.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.5.0) | [pcar-v1.5.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.5.0) | 历史 Windows 包 |
| 1.6.0 | Windows x64 | [pcar-v1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.6.0) | [pcar-v1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.6.0) | 历史 Windows 发行 |
| 2.0.0 | Windows x64 | [Windows 2.0.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.0.0) | [pcar-v2.0.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.0.0) | 历史 Windows 发行 |
| 2.1.0 | Windows x64、MC 1.21.1 NeoForge 附属 | [PCAR 2.1.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.1.0) | [pcar-v2.1.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.1.0) | 历史 Windows 发行 |
| 2.1.1 | Windows x64，沿用 MC 附属 2.1.0 | [PCAR 2.1.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.1.1) | [pcar-v2.1.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.1.1) | 历史 Windows 发行 |
| 2.2.0 | Windows x64，MC 1.21.1 NeoForge 附属 2.2.0 | [PCAR 2.2.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.2.0) | [维护修订](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/9f9d1b419383dd994e37c06a414bb69e039f70ec) · [原标签](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.2.0) | 历史 Windows 发行 |
| 2.3.0 | Windows x64，沿用 MC 附属 2.2.0 | [PCAR 2.3.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.0) | [pcar-v2.3.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.3.0) | 历史 Windows 发行 · 未经真实调用测试 |
| 2.3.1 DLC | 开发协作资料与 Codex Skill | [PCAR 2.3.1 DLC](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.1-dlc) | [指南](../user/口述提示词指南.md) · [Prompt Polish v0.1.0](https://github.com/FoxMoreland/Prompt-Polish/tree/v0.1.0) | 独立下载，无需升级工作台 |
| 2.3.2 | Windows x64，沿用 MC 附属 2.2.0 | [PCAR 2.3.2](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.2) | [pcar-v2.3.2](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.3.2) | GitHub Latest · 未经真实调用测试 |
| 1.6.0 | Android ARM64 | [pcar-v1.6.0-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.6.0-android) | [pcar-v1.6.0-android](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v1.6.0-android) | 当前 Android 发行 |

## 当前开发与验收指针

| 路线 | 版本和状态 | 对应源码 |
| --- | --- | --- |
| Windows 社区 | 2.3.2 内测先行，运行库 42、聊天库 7、伴侣扩展 1 | [安装器对应源码](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.3.2) |
| Windows 旧版 | 1.6.0 正式版，运行库结构 41、聊天库结构 6 | [Windows 开发分支](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/community/v1.1) · [a4198d3](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/commit/a4198d356b07a4f7b14d046ae47e2a0c27a459c6) |
| Android 社区 | 1.6.0，versionCode 14，运行库结构 41、聊天库结构 6。已使用原发行签名并通过模拟器覆盖安装。联网检索关闭，判定需要联网时直接显示拒绝 | [Android 开发分支](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/community/android) · [c307480](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/commit/c3074800e33a8dca57da22cf030e8943b6fa015f) |
| 内部核心 | 0.7.0.dev1，配置 4、运行库 42、聊天库 7 | [内部开发](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/codex/internal-v0.7) |
| 内部旧版 | 0.6.1.dev1，配置结构 4、运行库结构 41、聊天库结构 6 | [内部开发分支](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/codex/internal-v0.6) |
| QQ 主人私聊内测 | 0.6.1.dev1，已验收指定主人私聊，已对齐运行库 41 与聊天库 6 | [当前状态](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/codex/qq-owner-299/docs/STATUS.md) · [2026-11-29 原验收提交](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/commit/cd7b8c1d65f7abe326278223392bb0850e0f0c9b) |

社区 1.6.0 从独立的空库启动，旧数据库不兼容，旧会话、摘要及长期记忆不支持同步迁移。上述开发状态与已发布版本分别记录。真实 QQ 接入目前暂停，历史内测范围见下方链接。 [作者授权恢复 QQ 研发的原公告](../archive/qq/QQ-001-私聊接入与历史桥接/QQ-基础服务内部测试版-20261127.md)

内部 0.6.0 检查点与旧方案供查档，沿现行开发基线接续。 [历史冻结清单](../development-baseline.md) · [安装与升级](../user/社区版.md)
