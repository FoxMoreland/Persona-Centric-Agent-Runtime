# 从入口到回执

[开发手册](../development/README.md) · [模块路径对照](../development/module-map.md) · [版本与数据](../development/database.md)

PCAR 把一次交谈保存在本机。工作台和已配对的游戏提供输入与显示，宿主管理调度，数据库保存原话和处理状态。外部模型可以更换，人物身份和消息记录仍由当前实例持有。

## 一条消息由谁处理

```mermaid
flowchart TD
  desktop[Windows 工作台] --> host[ConversationHost 本机宿主]
  world[配对的 MC 世界] --> host
  host --> endpoint[Endpoint 受理和确认]
  endpoint --> input[IngressService 持久化输入和分批]
  input --> engine[ChatEngine 对话轮次]
  engine --> memory[人格、记忆和检索材料]
  memory --> engine
  engine --> model[按当前通道选择供应商]
  model --> engine
  engine --> persist[回复原文、分段和投递任务]
  persist --> target[目标端领取]
  target --> receipt[显示或游戏动作回执]
  receipt --> endpoint
```

这是职责图。各条回复路径使用自己的持久化与回执流程。阅读时先确认消息来自哪个入口、属于哪个人物，再看处理到哪一步。

1. **启动与装配。** Windows [启动器](../../scripts/community_launcher.cpp) 调用 [community_launch](../../persona_runtime/community_launch.py)。它检查资料、取得单实例锁，装配 [Workbench](../../persona_runtime/channels/desktop/local_workbench.py) 和 [ConversationHost](../../persona_runtime/channels/local/conversation_runtime.py)。桌面窗口退出与宿主彻底退出有不同含义。
2. **输入与归属。** [Conversation 和 Endpoint](../../persona_runtime/conversation.py) 处理设备、会话和请求编号。[IngressService](../../persona_runtime/dialogue/ingress.py) 受理消息、处理输入批次。[聊天原件库](../../persona_runtime/persistence/chat_record_store.py) 提供原文与来源。显示时间、分段和引用定位不能替换原始消息。
3. **轮次与模型。** [ChatEngine](../../persona_runtime/dialogue/chat.py) 管理轮次、恢复、取消和重试。社区版用 [EmbodiedDecisions](../../persona_runtime/dialogue/winefox_decisions.py) 处理工作台与游戏场景。通用模型通信看 [客户端](../../persona_runtime/providers/client.py)、[错误及响应类型](../../persona_runtime/providers/contracts.py) 和 [流式解析](../../persona_runtime/providers/chat_stream.py)。通用客户端的调用次数不能代表所有通道的真实调用次数。
4. **写入。** 通用回复路径将结果交给 [finish_reply](../../persona_runtime/dialogue/replies/persistence.py)。校验记录可以单独保存。写原文、分段、显示计划、投递任务和完成状态共用最终事务，提交前再次检查取消和版本。查看轮次状态时只投影[允许显示的字段](../../persona_runtime/dialogue/turn_view.py)。
5. **确认。** [投递服务](../../persona_runtime/dialogue/replies/delivery.py) 保留任务及状态。共享会话的目标端沿 `pending → take → confirm` 接续。投递结果未知时先核对已有回执，避免重复生成或重复投递。参见[完整消息与投递边界](whole-model-messages.md)。

## PROVIDER-003 · 模型选择如何生效

Windows 社区版在[管理中心](../development/model-management.md)保存简易与高级方案。每个新任务从当前方案解析连接、模型、参数和备用。对话在输入批次受理时确定分配，人设分析在用户确认资料时确定，主动联系在认领有效事件时确定。模型选择与凭据引用写入任务，密钥不随任务传递。

外发前核对当前接收方、授权、资料、凭据版本和时限。模型完成一次调用后记一次用量，消息投递、人设采纳和游戏动作仍由对应模块完成。已发命令只按原操作编号核对回执。切换方案不能重新派发同一动作。

## 读写边界

| 要修改的内容 | 主要实现位置 | 不应破坏的条件 |
| --- | --- | --- |
| 实例选择与配置 | [foundation](../../persona_runtime/foundation/) · [operations](../../persona_runtime/operations/) | 源码、运行数据和测试资料分离，启动路径不回落到其他实例 |
| 数据库和原始记录 | [persistence](../../persona_runtime/persistence/) · [schema](../../persona_runtime/persistence/schema/) | 结构号、事务、实例配对与备份按各自版本验证 |
| 人格、关系与版本 | [characters](../../persona_runtime/characters/) · [身份编辑](../../persona_runtime/dialogue/companion/companion_identity.py) | 角色设定、可见身份与当前使用的材料版本一致 |
| 长期记忆和检索 | [memory](../../persona_runtime/memory/) · [retrieval](../../persona_runtime/retrieval/) | 分清原文、记忆、候选证据和最终采用内容。撤回、权限和来源边界继续生效 |
| 角色卡和历史导入 | [imports](../../persona_runtime/imports/) · [历史接续](../../persona_runtime/imports/companion_history.py) | 区分来源窗口、分支、重入与撤回。导出包和数据库属于不同格式 |
| 模型、流式传输和失败 | [providers](../../persona_runtime/providers/) | 保留请求标识、取消语义、实际调用次数与用量未知状态 |
| 桌面界面与管理服务 | [desktop](../../persona_runtime/channels/desktop/) · [管理请求](../../persona_runtime/dialogue/management.py) | 保留宿主鉴权、当前人物归属和单实例边界。界面线程不做阻塞调用 |
| 研究代码 | [learning](../../persona_runtime/learning/) · [experiments](../../experiments/) | 历史实验不能因移动文件自动启用或取得真实调用授权 |

`foundation/` 放置通用类型和环境配置。各领域保留自己的行为，由装配入口连接。已存在的延迟导入有初始化顺序要求。增加顶层导入前，请在两个方向分别做冷启动检查。不要将新的业务模块继续平铺到包根。

## MC-001 · 从委托到游戏动作

1. [Plans.execute](../../persona_runtime/dialogue/winefox_decisions.py) 核对角色权限、世界状态、计划时效和已有任务。
2. [Commissions.order](../../persona_runtime/channels/minecraft/maid_commissions.py) 管理原生工作委托。狩猎类任务另见 [winefox_hunt](../../persona_runtime/channels/minecraft/winefox_hunt.py)。同一请求重到时应沿用已有处理记录。
3. [WorldLink.pulse](../../persona_runtime/channels/minecraft/world_link.py) 协调现场信息和动作，游戏附属通过 [LocalWire](../../integrations/minecraft/src/main/java/team/winefox/local/LocalWire.java) 交换数据。工作执行与结果可分别追到 [MaidWork](../../integrations/minecraft/src/main/java/team/winefox/local/MaidWork.java) 和 [WorkReceipts](../../integrations/minecraft/src/main/java/team/winefox/local/WorkReceipts.java)。
4. 本机按游戏上报更新进度。排查“已说要做但没动作”时，先看是否有有效计划，再看委托是否入队、现场是否允许、游戏是否执行和回执是否被接收。

[委托离线测试](../../tests/test_maid_commissions.py) 使用模拟世界与时钟。[游戏实测](../../integrations/minecraft/README.md) 要另行核对版本、依赖、人物绑定和存档。测试存档与真实存档分开。QQ 适配仅供源码研究，当前正式版的接入状态见[项目状态](../STATUS.md)。

## 技术背景

[共同交谈内核原始说明](../unified-conversation.md) · [历史架构记录](../archive/core/CORE-001-工程规划与协作/历次架构说明.md) · [旧号对照](../archive/aliases.md)
