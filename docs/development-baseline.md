# PCAR 当前开发基线

## 2026-12-30 · 0.7.0.dev1

本工作树位于 `codex/internal-v0.7`，来自 `codex/internal-v0.6` 的 `bc6b6bc80581b29f4178e86813ed5026b5dfa297`，纳入 WineFox P6 已核对的源码。目标版本 2.0.0，使用配置 4、运行库 42 和聊天库 7。只创建新实例。旧目录和旧安装留在此前版本。Windows 本机联调从项目的 `WineFox-Dev/UC` 启动。真实 QQ 继续停用。详见[本版说明](unified-conversation.md)。

## 0.6 系列历史记录

以下正文记录旧版本。其中对“当前”的描述以各段原日期为准。

当前内部开发版为 **0.6.1.dev1**，共用技术基线采用**配置结构 4、运行库结构 41、独立聊天库结构 6**。旧检查点 b5fe0df 的运行库结构 39 保留供查档。新工作从当前授权的有效分支及其最新已核对远端提交开始。 [内部核心开发分支](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/codex/internal-v0.6)

## 活跃分支

| 分支 | 用途 |
| --- | --- |
| codex/internal-v0.6 | 内部核心开发和验收 |
| main | 公共核心源码、项目入口、公开文档和发行说明，运行库结构 41、聊天库结构 6 |
| codex/qq-owner-299 | 内测主人私聊接入及独立验收，模型与窗口授权按 QQ 合同管理 |
| community/v1.1 | Windows 1.6.0 社区版，支持会话授权下的联网检索，未集成 QQ |
| community/android | Android 1.6.0 社区版，公共联网检索关闭，未集成 QQ |

Windows 和 Android 的 **1.6.0** 均已发布。内测版本与社区产品版本分别标识。社区变更从内部已验收的实现适配，平台特有能力以各自状态和交付说明为准。共同代码同步以适用能力和授权为边界。

## 历史冻结

所有旧方案、实验、回退记录和已退役分支均冻结为只读档案。过去记录里的「当前」「最新」「待办」和实施许可只对应当时的时点。新开发禁止从旧分支起步、续做旧计划或整支回合并。需要复用旧成果时，在现行基线上逐项核对并按当前要求重新验证。

下列远端分支由 GitHub 规则锁定，禁止更新和删除。 [远端冻结规则](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/rules/28332865)

- `development/v0.5`
- `feature/search-v2-prep-20261128`
- `workbench/automation-closure-20261119`
- `workbench/readonly-history-20261119`
- `community/v1.0`

旧工作树和历史快照保留供查档。0.5.x 及以前的实例配置、数据库、回执和模型装配遵循 0.6 断代规则。旧的 0.6 检查点同样作为历史证据。临时库、答后提炼、时间优先和译问装配的后续变更接续 0.6.1.dev1。永久消息审查禁令及已审模型输入的用途约定继续生效。
