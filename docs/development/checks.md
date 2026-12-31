# 本地验证与适用范围

## 首次离线验证

准备 Windows、Git、Python 3.12 和 uv。在仓库根目录打开 PowerShell。先独立准备开发环境，再执行不需要真实账号、模型或游戏的本地检查。下载依赖时使用已配置的代理。如果锁定依赖已在缓存，可给 `uv sync` 增加 `--offline`。

```powershell
$env:PERSONA_RUNTIME_HOME = Join-Path ([IO.Path]::GetTempPath()) ("pcar-check-" + [guid]::NewGuid().ToString("N"))
$env:PERSONA_RUNTIME_HOME = (New-Item -ItemType Directory -Path $env:PERSONA_RUNTIME_HOME).FullName
uv sync --frozen --python 3.12
$py = Join-Path $PWD ".venv\Scripts\python.exe"
& $py -B -X utf8 scripts/topic_index.py
& $py -B -X utf8 scripts/check_docs.py
& $py -B -X utf8 scripts/check_layout.py --application-only
& $py -B -X utf8 scripts/verify_source_delivery.py
& $py -B -X utf8 -m unittest tests.test_catalog_boundary tests.test_database_floor tests.test_chat_stream tests.test_maid_commissions
```

逐条查看退出状态。专题索引和文档检查只需 Python 标准库。源码交付检查输出文件摘要。最后一组测试使用临时资料、离线替身和本机回环端口，覆盖目录解析、旧库识别、流式响应与游戏委托状态。无法使用回环时分开记录网络相关检查。

## 根据改动选择验证

| 改动 | 最小检查入口 | 还要注意 |
| --- | --- | --- |
| 导航、旧号或归档 | `scripts/topic_index.py` 与 `scripts/check_docs.py` | 修改登记表后先运行 `--write`。检查链接、锚点、清单依赖及 Git 是否忽略了资料。第三方原件和封存稿使用[原始链接导航](archived-links.md) |
| Python 模块或兼容路径 | `scripts/check_layout.py --application-only --imports` 与 `tests.test_runtime_layout` | 用下方完整开发环境冷启动。仓库脚本、插件和集成代码一起检查 |
| 对话与模型传输 | `tests.test_m2`、`tests.test_chat_stream`、`tests.test_message_origin` | 检查请求次数、取消、用量、来源以及事务失败后的残留 |
| 旧数据库与人物资料 | `tests.test_database_floor`、`tests.test_transcript`、`tests.test_legacy_database_boundary` | 最后一组依赖完整 Git 历史。源码 ZIP、浅克隆或只拉主线时可能跳过 |
| 聊天接续 | `tests.test_companion_history`、`tests.test_unified_conversation` | 分开核对原文、撤回、引用和投递结果 |
| MC 联动 | `tests.test_local_minecraft`、`tests.test_maid_commissions` | 另看[附属构建与环境](../../integrations/minecraft/README.md)。编译、模拟回执和真实世界结果各自记录 |
| 构建和资料保护 | `tests.test_release_bundle`、`tests.test_publication_existing_documents`、`tests.test_publication_readme_assets` | 单元测试使用人工资料，不能代替维护者在真实发布前执行的私有资料检查 |

使用桌面和语义检索依赖时，在同一环境执行以下命令。

```powershell
uv sync --frozen --python 3.12 --extra workbench-webview --extra character-semantic
& $py -B -X utf8 scripts/check_layout.py --application-only --imports
& $py -B -X utf8 -m unittest tests.test_runtime_layout tests.test_m2.M2Tests.test_reply_and_completion_rollback_together
```

## 解释检查结果

**应用与历史测试分开报告。** 不加 `--application-only` 时，目录检查还会审查历史测试。早期的 `test_knowledge_revisions.py` 和 `test_private_reply_output.py` 仍指向已移除的知识覆盖和公共查询研究模块。完整扫描会列出这些引用并以非零状态退出。完整旧用例与对应适用版本保留，不能为消除报错恢复生产中的旧调度路径。

**版本边界会改变旧测试的含义。** 数据库结构 27、32、33 的旧用例曾要求直接升级或回退。现行要求是保留原目录、拒绝自动接续。应单独运行旧程序写入与原件保护检查，同时保留旧断言的实际结果。缺少历史对象时，先核对检出方式，再判断是否为历史改写造成的回归。

**其他已知限制。** 一部分知识修订测试先触发已停用的旧检索或私聊接口。章节顺序、重复证据和时刻解析另由 `test_catalog_boundary.py` 验证。历史桌面笔记用例期望人工笔记出现在聊天原话列表中，旧实现也在此处失败。部分跨入口测试依赖仓库外的开发资料，首次贡献不需要这些资料。

**真实体验需单独确认。** 离线测试、模拟模型、构建、安装与真实联动是不同的证据。任何私人资料、模型调用、平台外发和公开发布均遵循[协作规则](../../AGENTS.md)。不要用正式资料目录跑测试，不要把人工测试包当作真实迁移包。

[开发手册](README.md) · [原有分级验证原则](validation-policy.md) · [数据库支持范围](database.md)
