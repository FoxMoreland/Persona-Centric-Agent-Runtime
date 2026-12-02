# 结构 40 · M0–M1 聊天全文与 Session 归档

本阶段在内部 0.6.1.dev1 的结构 39 上增加独立的本地记录域。实例由当前 Store 确定，窗口按人物、本地用户、渠道、bot、对端识别。已存在的事件、模型接收回执、发布文本、实际可见气泡各自保留原存储。新索引只登记来源种类、来源 ID 与分页序号；SQLite 触发器随原业务事务提交。索引删除随来源删除，同一平台回执重复确认沿原接收合同去重。

## 管理接口

沿本机管理接口 `POST /v1/manage` 传 action 和 args，使用管理员身份。QQ 桥接凭据没有该接口权限。

| action | 参数与用途 |
|---|---|
| `transcript.session` | `persona_id, session_id, channel, bot, peer`。返回窗口、Session 状态、封存时间、续接、分支锚点、清空代次及本地历史授权。桌面省略 bot 和 peer。 |
| `transcript.read` | 同上。可给 `as_of`（带时区）、`after`、`limit`（1–500）、`generation`。使用返回的 next 和 generation 继续翻页。精确读取传稳定 message_id，可指定 start、end（Unicode 字符半开区间）及 expected_digest。digest 为项目 fingerprint 对完整字符串的摘要。 |
| `transcript.authorize-history` | 同一来源窗口的 Session 与 enabled。本地显式允许后，后续同一窗口可回读这段历史；普通新 Session 无需复制旧原文。撤销立即影响新查询；已有云端会话授权的撤销也会收回本记录域的读取。模型出站仍需目标接收方授权。 |
| `transcript.clear` | 同窗口与 expected_generation，原子推进该窗口可召回边界。并发或陈旧请求返回 generation_changed。旧会话或晚到的旧轮气泡均遵循该边界。此为逻辑清空；物理清库／重新装配继续使用原归档与实例重置流程。 |

当前 Session 的本机记录默认可读，显式禁止可关闭。旧 Session 的跨段读取须由本地明确授权。分支使用现有桌面锚点前缀；同辈分支相隔离。普通输入从受理回执/原事件取全文；原生 QQ 输出须有已呈现片段及 QQ 平台凭证。桌面呈现、旧投递表、导入授权和明确证实的开场消息分别沿各自的来源读取。仅生成、未知、撤回、无法确认归属的材料不会成为可见回复。管理接口输出与底层 `transcript_speech_audit` 审计视图分开：该 SQL 视图可将原稿、发布版本、片段、状态和回执串到同一回合，包含尚未呈现的技术记录。

## 离线升级与回滚

1. 排空目标实例，正常退出其控制台和组件。先对隔离副本执行 `python -B -m persona_runtime.transcript_admin upgrade --home "<实例>" --instance "<实例ID>"`。39→40 操作校验配置、登记、数据库归属及完整性，先做 SQLite 一致性备份并记录 SHA-256。38 及更早同代实例先完成原有分段升级。
2. 迁移将旧行按时间和来源内顺序登记稳定引用。每 2,048 行提交一次游标。中途停机时，中间结构拒绝业务打开；重复执行 upgrade 继续已有游标。成功后检查四类来源数量、结构对象和全库范围异常。备份下的 mapping-report.json 汇总异常数量，transcript_unresolved 视图可取得对应 ID。重复升级已完成的 40 库为空操作。
3. 需要恢复时执行 `python -B -m persona_runtime.transcript_admin rollback --home "<实例>" --instance "<实例ID>" --backup "<39备份目录>"`。回滚核验备份身份和摘要，并先保存回滚前的数据库。返回的旧数据库按结构 39 的程序打开；本工具只切换业务 SQLite。

## 验收与阶段边界

M0 的真实私聊与付费回执仅留本机隔离验收目录。两个原模型阶段分别回放，时点由各消息受理、气泡呈现与记忆发布时间确定。M1 验证升降级、崩溃续跑、作用域、页游标、引用摘要、分支继承、撤回、清空和部分确认。自动记忆发布、Jev 三向分流与正文角色装配沿后续施工包执行。
