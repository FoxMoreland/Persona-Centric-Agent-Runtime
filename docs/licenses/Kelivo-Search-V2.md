# Kelivo 复用来源：Search V2

上游：[Chevey339/kelivo](https://github.com/Chevey339/kelivo)，固定提交 [136708fa538874abf8d6af1cac92a3a16537a309](https://github.com/Chevey339/kelivo/commit/136708fa538874abf8d6af1cac92a3a16537a309)，许可证为 [GNU AGPL v3](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/LICENSE)。

PCAR 的 [Search V2 协议适配](../../persona_runtime/retrieval/web/search_v2_protocol.py) 参考并以 Python 适配下列实现，保留上游归属。不分发 Kelivo 应用或 Dart 源文件，不引入其 Flutter/MCP 依赖。

| 固定上游入口 | 本地适配 |
| --- | --- |
| [DeepSeek Search / Fetch provider](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/lib/core/services/search/providers/deepseek_search_service.dart#L9-L111) | Search 不取正文，摘要缺失时用 snippet；Fetch 保留 Markdown；站点与时间仍是结构化元数据。HTTP 使用 PCAR 已有官方传输。 |
| [客户端工具回执编排](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/lib/core/services/api/providers/openai/openai_tool_transcript.dart#L108-L121)和 [DeepSeek 空推理兼容测试](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/test/openai_deepseek_compat_test.dart#L366-L461) | 工具结果按供应商产生的 ID 配对回传，保留推理字段；供应商省略空值时补齐空字段，保留已有非空值。 |
| [网页正文窗口](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/lib/core/services/search/web_fetch_tool_service.dart#L83-L115) | 完整响应先入回执，模型只收到输入预算内的资料视图。保留原始顺序和可用元数据，截断时记录机械标识；不新增上游工具参数。 |
| [客户端持续调用循环](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/lib/core/services/api/generation/tool_loop_runner.dart#L105-L158)与 [并行读取请求的复用](https://github.com/Chevey339/kelivo/blob/136708fa538874abf8d6af1cac92a3a16537a309/lib/core/services/search/web_fetch_service.dart#L133-L180) | [S3 Agent](../../persona_runtime/retrieval/web/search_v2_agent.py)沿用执行、追加已结算回执、续请求的分工。同一获准任务内的相同工具输入归并为一笔物理调用；逐个回传原工具 ID。保持冷缓存、不跨任务复用，也不移植上游自动重试。 |

工具声明使用作者批准的施工计划 §4 定义，不移植 Kelivo 的工具描述、自然语言模板或附加功能。PCAR 继续使用仓库的 [AGPL-3.0-only 许可证](../../LICENSE)。
