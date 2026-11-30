# Search V2 S2：Kelivo 工具适配与验收

> **历史档案（Search V2 0.5.4 隔离试验）。** 参数、权限、验收结论和接续安排对应当时的试验。现行开发从 [0.6.1.dev1 基线](../development-baseline.md) 起步。

2026-11-28。S2 在内测 0.5.4 的独立工作树通过：DeepSeek Flash HIGH 能自主调用 Search 和 Fetch，PCAR 执行官方独立 API、逐笔落盘，并按原工具 ID 回传结果。正式入口继续使用原生搜索；没有启用 S3 自动循环。

## 复用边界

- [Kelivo 复用与许可](../licenses/Kelivo-Search-V2.md)：固定上游提交 `136708fa`，采用 DeepSeek 适配器的摘要回退、客户端回执配对、空推理字段兼容，以及正文窗口做法。保留 PCAR 的 Python 依赖、官方接口、系统代理、TLS、账号保护和本地回执；不启用 Kelivo 的本地 Fetch、自动重试或跨会话缓存。
- [§4 原样声明](../../persona_runtime/search_v2_function_tools.json)冻结摘要为 `3be0fc2aba08e27aa491ba04d5426e67aa0089bb6b702b59753cbfdd40974c31`。模型仍是 `deepseek-flash`、thinking enabled / HIGH，`tool_choice=auto`。Search 请求固定 `need_content=false`；Fetch 返回 Markdown。数据映射不按权威分或站点类型过滤。
- [隔离入口](../../persona_runtime/search_v2.py)要求传入已获准的公开任务和派发授权函数。每批默认 Search 并发最多 2、Fetch 最多 3；全会话工具动作预算最多 20。账号只用于 HTTP 请求头；工具包不混入 `server_tool_calls`。不复制正式聊天、人物、记忆或业务库。
- [共享 HTTP](../../persona_runtime/knowledge_web_transport.py)继续约束固定 DeepSeek 端点、系统代理、TLS、超时和响应大小。新增 B 臂按官方 USD 费率另记工具估算，旧 A 臂和历史费用不回写。
- [隔离回执](../../persona_runtime/search_v2_receipts.py)在发出前登记，逐笔保存完整响应体及 SHA-256、状态、用量和费用估算。有明确响应失败与已发送但结果未知分列；未知费用记空值。取消不丢已完成的并行结果。已完成和未知调用均不自动重放；现有正式库结构 36 不动。

## 完整数据优先

隔离 B 臂的工具续请求默认允许 **200,000 个序列化消息字符**。初始获准公开任务仍按原配置 24,000 字符检查，正式工作台和 A 臂保持原配置。这是 PCAR 的本地工程预算；DeepSeek Flash 的 [官方 1M 上下文](https://api-docs.deepseek.com/quick_start/pricing/#model-details)按 Token 计，两者不换算成固定比例。

优先把一批工具的完整资料用一次请求回传。超出 200,000 字符时，才参考 Kelivo 的内容窗口压缩模型可见视图：优先保留来源、标题、站点和时间，以原文前缀截取摘要或 Markdown，标记截断；完整响应及其引用保留本地。不改 §4 的模型可见定义，不先派发明知超限的请求，也不就未确认的请求自动重试。原 24,000 字符实验可以显式选择当时的预算重建回执；升级预算不重放原请求。

## 真实诊断与续验

采用作者题库 V1.0 的 Q05、Q14 和 Q07 首轮原文。每题只执行一批工具和一次续请求，与后续盲测独立。

| 用例 | 实际发出的工具 | 回传结果 |
| --- | --- | --- |
| Q05 | Flash 自主生成 2 次 Search，均 HTTP 200，共取得 20 条候选摘要。 | 两份完整结果超过 24,000 字符模型输入预算，首次续请求未发出。加入内容窗口后从原回执续接：序列化消息为 23,999 字符；Flash 收到两个配对结果后继续提出 4 次 Fetch。本阶段未执行这 4 次。 |
| Q14 | 模型提出 2 个 Fetch；指定 URL 实际 Fetch 一次，HTTP 200，返回 8,574 字符 Markdown；另一个 URL 超出该诊断的授权范围，在派发前拦截。 | 两个工具 ID 各有一个回传，Flash 正常结束。 |
| Q07（200,000 字符预算） | 模型自主生成 2 次 Search，均 HTTP 200，各返回 10 条候选。 | 第一次续请求完整回传两份工具资料，共 42,025 个序列化消息字符，HTTP 200，无截断；Flash 继续提出 3 次工具调用，本阶段不执行。 |

S2 累计 **11 次** HTTP 200：模型 6 次 / 38,737 Token，Search 4 次、Fetch 1 次。五次非空独立工具按[官方费率](https://api-docs.deepseek.com/guides/search/#billing)估算合计 **USD 0.00375**，不含模型费用；实际账单未读取。另用 Q05 原回执离线核对新预算：两笔结果可以完整装配成 42,517 字符，不派发新请求。三个真实用例均已离线复验回执重建和历史预算读回，新增物理请求 0。

最终离线回归运行 76 项：**75 项通过、1 项跳过**。覆盖并发上限、HTTP 状态与计费、未知状态、取消保留已完成结果、大于 200,000 字符时的窗口降级、凭据隔离、来源中立和旧原生链路。跳过项为需要固定旧提交 `c8b1e647` 的历史 schema 33 回退测试。

## 接续

从 [ExternalSearchSession](../../persona_runtime/search_v2.py) 的 `complete → dispatch → advance` 入口接续 S3，绑定 Jev 已批准的公开任务，再验多轮停止和累积预算。若多轮已用完可回传空间，用已落盘资料收束。S4 再接资料生命周期；S5 再做正式匿名对照，并在配对开始前固定新续请求预算口径。

逐笔回执和测试日志留存在数据目录 `exports/acceptance/search-v2-s2-20261128` 与 `exports/acceptance/search-v2-s2-full-first-20261128`，不纳入源码。未部署、未切默认、未启动 QQ、未发布。
