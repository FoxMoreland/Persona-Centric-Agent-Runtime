# PCAR 当前开发基线

## Windows 2.0.0 · 统一交谈版 · 2026-12-30

一个人物和一位主人共用一份长期交谈。Windows 主机可以独立常驻。工作台支持按原话和日期查找、引用、更正、撤回及分段，本机提供全文和中文语义检索。默认填写人设与 DeepSeek 官方 Key。高级设置支持自定义正文 URL、API Key 和模型，也可独立启用 Jev 动作判断。

本次按产品使用方式和核心存储架构变化升主版本。内部基线 0.7.0.dev1，运行库 42、聊天库 7。2.0 新建独立空库，保留 1.6 数据。1.6 的聊天导入建卡、多角色管理与联网检索未随包提供。公开包不含真实 QQ 和私人游戏配置。Android 保持 1.6.0。

本次发行从标签 `pcar-v2.0.0` 的 Windows 打包入口构建。下载并核对 SHA-256 后运行安装器。[Windows 2.0.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.0.0) · [使用说明](user/社区版.md)

## 历史记录

下文保留原有版本的说明，按各自的版本和日期查阅。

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
