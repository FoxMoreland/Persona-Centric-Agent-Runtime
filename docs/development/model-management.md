# PROVIDER-003 · 多模型管理与任务分配

Windows 社区版以 2.2 主线 `2e3400f3` 为起点。普通用户沿用正文服务和可选的 Jev。高级用户可以另存一套按任务分配的方案。两个入口共用服务连接，只有启用的方案用于受理新任务。

## 责任路径

| 范围 | 实现入口 | 依赖 |
| --- | --- | --- |
| 配置与协议 | `providers/management/`、`providers/community_models.py` | 受保护的本机存储和既有服务协议 |
| 任务与授权 | `dialogue/`、`imports/`、`channels/minecraft/` | 受理记录、资料来源、游戏回执 |
| 工作台 | `workbench_web/`、`channels/desktop/conversation_host.py` | 配置预览与保存、用量、任务进度 |

切换方案时保留原任务的模型与参数，每次发出请求之前仍需核对有效凭据和授权。关闭游戏控制与禁止共享游戏资料是两项独立操作。

## 从一轮对话定位问题

1. 先查[用户选择](../../persona_runtime/providers/management/catalog.py)与[参数解析](../../persona_runtime/providers/management/resolution.py)。标识使用内部连接和模型 ID。相同名称的两个账号各自保存，跟随正文只解析到模型，不继承正文任务自己的参数。
2. 查看[受理批次](../../persona_runtime/dialogue/ingress.py)中的 `community_tasks`。封批时把受理时的选择带进 `model_snapshot`，不再复制凭据。不同分配的批次不合并。人物、会话、聊天来源照常核对。
3. [正文与动作](../../persona_runtime/dialogue/winefox_decisions.py)可以并行。两条路径的许可独立。[派发器](../../persona_runtime/providers/management/dispatch.py)在发送之前和结果返回后分别核对权限。动作决策方变化还要核对世界、许可代次与现场时限。游戏回执继续使用原操作标识。
4. [传输层](../../persona_runtime/providers/management/clients.py)按照连接和凭据版本复用会话。[连接顺序](../../persona_runtime/providers/management/routing.py)由生效方案与协议决定。简易 DeepSeek 先直连再查代理，其他公网模型先代理再直连。连接阶段确认未发出才切换网络路径。日常对话和主动联系满足改派条件后，备用模型从自己的首选路径开始。主用已发出、格式错误、投递未知或授权失败时不切换。下一轮重新选择主模型。
5. 从[请求计量](../../persona_runtime/providers/management/usage.py)核对每次尝试。正文收到回复、通知送达和动作执行是三个不同事件。同一轮的正文和动作分开统计。调用记录不保存请求正文。

## 接口和状态

两个宿主分别装配[首次设置](../../persona_runtime/community_launch.py)和[工作台](../../persona_runtime/channels/desktop/conversation_host.py)。通用面板使用 [HTML](../../persona_runtime/workbench_web/model_manager.html) 和 [JS](../../persona_runtime/workbench_web/model_manager.js)，由宿主内联加载。工作台操作走原有受保护的本机接口，首次设置使用独立草稿。浏览器只请求本机。

维护官方适配时，对照 [DeepSeek 模型目录](https://api-docs.deepseek.com/zh-cn/api/list-models/)与[对话请求字段](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。思考模式、指定工具与不同型号的采样限制分别处理。自定义 Chat Completions 服务的字段以对应服务说明为准，可参考 [OpenAI 对话接口](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)。不能仅凭型号名称推断服务地址或启用供应商特有能力。

| 操作 | 输入 | 成功条件或特殊状态 |
| --- | --- | --- |
| `model_settings` | 当前主机身份 | 只读两套方案与实际分配。只暴露是否有 Key |
| `model_preview` | 原版本、单项修改 | 返回限时预览票据、主备差异、受影响的共用连接、资料授权和游戏控制变化 |
| `model_apply`、`model_cancel` | 票据、必要确认、旧 Key 是否收尾 | 同一操作重复提交不会再次应用。版本落后要求重新核对。打开或取消预览不触发生成 |
| `model_catalog` | 指定连接 | 支持目录的连接只查询自身的模型列表。无目录、失败及读取期间连接被替换分别处理 |
| `model_check` | 模型、用途、版本、检测同意 | 使用不含私人资料的协议检查，独立计量。异常与明确不支持分开 |
| `model_usage`、`model_reminders` | 日期、连接、模型、用途等筛选条件 | 分开返回上报、估算和未知金额。每百万 Token 单价随尝试保存 |
| `list_progress`、`discard_progress` | 导入操作范围或任务 ID | 只列加密断点的摘要。用户可清除。追加分析从本机核对已授权历史，首次建卡须重新选取同一资料 |

## 数据与失败恢复

运行库、聊天库、配置和伴侣资料的主体版本分别保留 42、7、4 和 1。沿用[产品识别与版本下限](database.md)。身份或资料版本不符时，在设置恢复和写库前拒绝打开。新增记录按需建立。

- [模型设置表](../../persona_runtime/persistence/model_settings.py)只有一个当前版本。记录绑定实例，使用当前 Windows 用户保护。首次只读从既有正文与可选 Jev 构建等效分配。保存后，生效的正文与 Jev 仍提供兼容视图。
- [配置提交](../../persona_runtime/providers/community_models.py)将设置文件、服务绑定、权限见证和数据库更新放进同一次恢复流程。先记录原文件，数据库未提交时恢复原状态，已提交则使用新版本。恢复备份副本后不能自动凭旧 Key 对外发送。
- [加密进度](../../persona_runtime/imports/analysis_progress.py)按任务保存。实际使用的分段决定依赖关系，模型列出的引用可能不完整。停用来源时连带清除相关临时汇总。已正式采纳的人设不自动改写。用户主动删除与到期清理不保留原文副本。
- `model_attempts` 每个物理尝试一条。发送前先记录结果未知，完成后按尝试编号结算。账目不随草稿一同消失。既有 `model_call_meter` 继续负责限额。缺少用量不当作零，缓存或思考分项不能与已包含它们的总量相加。

## 离线复验

现有证据及仍待确认的环境见[首期 22 个验收场景](model-management-checks.md)。

按[本地验证说明](checks.md)准备隔离环境，设置绝对路径的 `PERSONA_RUNTIME_HOME`。这些测试使用数字标识、临时目录、本机模拟端点与游戏回执。禁止把实际聊天、私有人设、Key 或模拟服务的完整请求放入仓库。

```powershell
& $py -B -X utf8 -m unittest tests.test_model_routing tests.test_model_management tests.test_model_dispatch tests.test_model_progress tests.test_model_game
& $py -B -X utf8 -m unittest tests.test_community_200 tests.test_database_floor tests.test_companion_drafts tests.test_companion_history tests.test_companion_world tests.test_maid_contact tests.test_maid_commissions tests.test_world_link
```

先运行[专题与目录检查](checks.md)，再将上面的场景与基线比较。检查初设和工作台均能加载面板，新建、只保存、启用和撤权相互独立。核对窄窗、冲突提交、键盘、断点过期与未知回执。源码包检查需覆盖网页文件清单。真实安装、服务计费与实际世界执行分别验收。

## 扩展原则

新增用途先列资料范围、受理时点、输出协议、撤回影响与重复执行后果。新增原生协议先明确目录和调用地址、字段转换、限额、回执和计费方式，再接入模拟测试。保留现有业务模块的消息与投递职责，不把历史实验、内容审查或新模型输入材料带入运行路径。
