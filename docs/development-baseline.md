# PCAR 当前开发基线

当前内部开发版为 **0.6.1.dev1**。新功能、修复与内测验收从远端 [内部开发分支](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/codex/internal-v0.6) 的最新提交起步。本次基线是 [0.6.1.dev1 检查点](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/commit/aea5686c438ec82fc62452adc70d29f08896153a)，该检查点采用运行库结构 39。当前内测分支采用配置结构 4、运行库结构 41 和独立聊天库结构 6。

## 活跃分支

| 分支 | 用途 |
| --- | --- |
| codex/internal-v0.6 | 内部核心开发和验收 |
| main | 公共核心源码、项目入口、公开文档和发行说明，运行库结构 41、聊天库结构 6 |
| codex/qq-owner-299 | 内测主人私聊接入及独立验收，模型与窗口授权按 QQ 合同管理 |
| community/v1.1 | Windows 1.6.0 社区开发，运行库结构 41、聊天库结构 6 |
| community/android | Android 1.6.0 社区开发，运行库结构 41、聊天库结构 6，联网检索关闭 |

内测版本与社区产品版本分别标识。社区变更从内部已验收的实现移植，按平台交付。

## 历史冻结

所有旧方案、实验、回退记录和已退役分支均冻结为只读档案。过去记录里的「当前」「最新」「待办」和实施许可只对应当时的时点。新开发禁止从旧分支起步、续做旧计划或整支回合并。需要复用旧成果时，在现行基线上逐项核对并按当前要求重新验证。

下列远端分支由 GitHub 规则锁定，禁止更新和删除。 [远端冻结规则](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/rules/28332865)

- `development/v0.5`
- `feature/search-v2-prep-20261128`
- `workbench/automation-closure-20261119`
- `workbench/readonly-history-20261119`
- `community/v1.0`

旧工作树和历史快照保留供查档。0.5.x 及以前的实例配置、数据库、回执和模型装配遵循 0.6 断代规则。旧的 0.6 检查点同样作为历史证据。临时库、答后提炼、时间优先和译问装配的后续变更接续 0.6.1.dev1。永久消息审查禁令及已审模型输入的用途约定继续生效。
