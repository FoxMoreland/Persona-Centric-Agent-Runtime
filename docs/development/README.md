# PCAR 开发手册

**从一个现象开始。** 如果角色已经回复，工作台却没有显示，先核对这一轮是否写入、投递任务是否建立、目标端是否领取。只有请求确实没有生成结果时，才需要追到模型客户端。按下面的表可以直接找到对应代码和验证入口。

[当前状态](../STATUS.md) · [架构图](../architecture/README.md) · [验证与限制](checks.md) · [模块迁移表](module-map.md) · [专题与实验](../archive/README.md) · [交接](../HANDOFF.md)

## 第一次参与

| 你现在要做什么 | 从哪里读起 | 完成的标志 |
| --- | --- | --- |
| 改进使用说明或提交反馈 | [用户入门](../user/getting-started.md) 与 [贡献说明](../../CONTRIBUTING.md) | 能指出具体版本、入口、复现条件与期望结果 |
| 从源码排查问题 | [本地验证](checks.md) 与 [架构导览](../architecture/README.md) | 能从干净检出运行离线检查，再定位有关的测试 |
| 接续另一个 Agent 的工作 | [AGENTS](../../AGENTS.md)、[项目状态](../STATUS.md) 和 [交接](../HANDOFF.md) | 能说明当前基线、已获准范围、哪些工作已验收及哪些仍待核查 |
| 维护旧版或阅读实验 | [产品与源码](../product/release-version-index.md)、[历史记录读法](history-policy.md) | 能区分方案、原始验收、后来变更和当前产品能力 |

新开发从 `main` 新建工作分支。复现具体发行问题时用对应源码和隔离资料。Windows 工作台与 MC 附属共用本项目，Android 1.6.0 单独维护。早于 2.2 的资料从[数据库边界](database.md)开始核查。

打开仓库后，先运行以下只读命令。它们不需要模型、游戏或真实聊天。

```powershell
git status --short --branch
git rev-parse HEAD
git worktree list
python -B -X utf8 scripts/topic_index.py M7.1
python -B -X utf8 scripts/check_docs.py
```

第一条命令若显示既有工作，先辨明修改者和所属任务。不要清空工作树或覆盖他人的草稿。涉及依赖、运行时和测试环境的准备见[首次离线验证](checks.md#首次离线验证)。

## 根据问题找到代码

| 问题 | 主要入口 | 已有测试 |
| --- | --- | --- |
| 换方案、撤权或切换备用后用了哪个模型 | [多模型管理与任务分配](model-management.md) · [任务派发](../../persona_runtime/providers/management/dispatch.py) | [热切换和用量](../../tests/test_model_dispatch.py) · [游戏控制](../../tests/test_model_game.py) |
| 一次失败会不会留下半条回复 | [回复写入](../../persona_runtime/dialogue/replies/persistence.py) · [投递服务](../../persona_runtime/dialogue/replies/delivery.py) | [完成状态写入失败后的回滚](../../tests/test_m2.py) |
| 流式响应为什么重试或中止 | [模型客户端](../../persona_runtime/providers/client.py) · [流式解析](../../persona_runtime/providers/chat_stream.py) · [重试策略](../../persona_runtime/dialogue/replies/generation_retry.py) | [本机模拟服务](../../tests/test_chat_stream.py) |
| 角色和聊天记录从哪里来 | [身份版本](../../persona_runtime/dialogue/companion/companion_identity.py) · [历史导入](../../persona_runtime/imports/companion_history.py) | [重启、撤回和恢复](../../tests/test_companion_history.py) |
| 记忆或引用的来源是否正确 | [聊天原件](../../persona_runtime/persistence/chat_record_store.py) · [召回](../../persona_runtime/memory/recall_runtime.py) | [消息来源](../../tests/test_message_origin.py) |
| 旧库能否安全打开 | [启动检查](../../persona_runtime/community_launch.py) · [资料目录](../../persona_runtime/foundation/paths.py) | [版本识别](../../tests/test_database_floor.py) · [旧库原件保护](../../tests/test_legacy_database_boundary.py) |
| 同一条消息切换了设备 | [会话和设备](../../persona_runtime/conversation.py) · [本机宿主](../../persona_runtime/channels/local/conversation_runtime.py) | [多端续接](../../tests/test_unified_conversation.py) |
| 游戏委托没有进度 | [决策与计划](../../persona_runtime/dialogue/winefox_decisions.py) · [委托状态](../../persona_runtime/channels/minecraft/maid_commissions.py) · [Java 回执](../../integrations/minecraft/src/main/java/team/winefox/local/WorkReceipts.java) | [委托模拟](../../tests/test_maid_commissions.py) |
| 安装包中的资源找不到 | [Windows 构建](../../scripts/build_community_setup.py) · [桌面资料包](../../scripts/build_desktop_bundle.py) | [解包验证](../../tests/test_release_bundle.py) |

### 示例一　验证一轮回复能整体回滚

在 [ChatEngine](../../persona_runtime/dialogue/chat.py) 找到 `_finish_reply`，沿调用进入 `finish_reply`。先区分校验记录与最终写入事务。后者在登记消息、分段和投递任务后，才把轮次改为完成。查看 [test_reply_and_completion_rollback_together](../../tests/test_m2.py) 如何让最后一步失败。测试要求用户输入仍在，角色原文、分段、显示和待投递内容均未留下。

### 示例二　找回旧的检索结论

可以按旧号或主题运行任一命令。

```powershell
python -B -X utf8 scripts/topic_index.py M7.1
python -B -X utf8 scripts/topic_index.py 中文全文
python -B -X utf8 scripts/topic_index.py LT-13
```

前两次查询都应定位到 [SEARCH-001 · 中文全文与时间检索](../archive/search/README.md#search-001)。同日封存原稿尚未实施，修订方案 v2 完成了当时约定的验收。第三次查询会返回多个相关专题。要查某次试验的输入、结论或限制，继续看对应记录和原路径，不能把多轮结果相加。

### 示例三　定位游戏是否实际执行动作

按 [MC-001 的调用路径](../architecture/README.md#mc-001--从委托到游戏动作)查看计划、世界绑定、任务编号和最新游戏回执。排查时分别记下主机受理、游戏收到、动作执行和结果回传的证据。仅看到模型生成的文字、模拟回执或 JAR 构建成功，均不足以确认游戏中的动作。

## 新建专题和并行协作

1. 按领域搜索 [topics.json](topics.json)，同一功能沿用已有编号。新专题使用英文领域前缀、连字符和至少三位数字，配上能单独理解的中文名称。编号只用于组织工作，不嵌入数据库表名、消息协议或 Python 模块名。
2. 在登记表中写明 `id`、`name`、`current` 和 `records`。新专题可以没有历史记录。每条旧记录保留 `old`、`path` 和 `type`，需要时补充 `alias`、`group` 和 `date`。旧号与专题允许多对多映射，已用编号不回收。
3. 先协调登记，再让其他窗口从同一提交接续。一个窗口负责一个修改范围。涉及共享接口时，先约定输入、结果、失败语义和受影响测试。数据库版本、发布清单、统一导航各由一处合并。两个窗口同时选中相同编号时，后合入的变更重新分配编号。
4. 运行 `python -B scripts/topic_index.py --write`，再运行 `python -B scripts/topic_index.py` 与 `python -B scripts/check_docs.py`。领域页和旧号索引由登记表生成，修改源记录后重新生成。
5. 开 PR 或交接时给出主题、基线、变更路径、实际验证结果、未运行项、兼容影响和回退方式。先检查暂存差异。发布保护、模型输入审阅、真实调用、外部投递和版本发布各有自己的授权范围。

## 目录维护

- 新模块放到负责对应状态的职责包。公用类型放在基础层，具体行为在对应领域维护。根目录只增加确实需要稳定的启动或公开入口。
- 迁移代码时同时检查直接与延迟导入、字符串加载、测试替换目标、随包资源和第三方插件的独立副本。拆分事务时由同一层继续持有写入连接。
- 将用户手册留在 `docs/user/`，现行工程说明放在 `docs/development/` 和 `docs/architecture/`。已结束的实验归入 `docs/archive/<领域>/<编号>-<功能名>/`。若有程序直接读取资料，先核对读写路径和原始校验依据。
- 旧入口处置见[路径对照](module-map.md)。常用转发入口在兼容期内与新模块共享对象，仓库内部统一引用新路径。保留历史提交与运行时状态的对应关系，避免把一次内部搬迁表述成已发布的新版本。

[返回文档导航](../index.md) · [当前交接](../HANDOFF.md) · [协作与授权](../../AGENTS.md)
