# 模型通信

[全部领域](../README.md) · [旧编号对照](../aliases.md) · [开发手册](../../development/README.md)

- [PROVIDER-001 · 传输协议与服务恢复](#provider-001)
- [PROVIDER-002 · 空响应与自动重试](#provider-002)
- [PROVIDER-003 · 多模型管理与任务分配](#provider-003)

## PROVIDER-001

**传输协议与服务恢复**

主线定位 · [persona_runtime/providers/client.py](../../../persona_runtime/providers/client.py)

主线定位 · [persona_runtime/providers/contracts.py](../../../persona_runtime/providers/contracts.py)

主线定位 · [tests/test_chat_stream.py](../../../tests/test_chat_stream.py)

| 文档 | 记录类型 | 旧号 | 文中日期 |
| --- | --- | --- | --- |
| [模型连接超时排查与修复](PROVIDER-001-传输协议与服务恢复/模型连接超时排查与修复.md) | 实施记录 | — | 2026-10-30 |
| [Anthropic-Messages恢复实测](PROVIDER-001-传输协议与服务恢复/Anthropic-Messages恢复实测.md) | 验证记录 | CR3-A.1 | 2026-11-03 |
| [Anthropic-Messages验收补充](PROVIDER-001-传输协议与服务恢复/Anthropic-Messages验收补充.md) | 验证记录 | CR3-A.1 | 2026-11-03 |
| [Responses恢复实测](PROVIDER-001-传输协议与服务恢复/Responses恢复实测.md) | 验证记录 | CR3-A.1 | 2026-11-03 |
| [Responses验收补充](PROVIDER-001-传输协议与服务恢复/Responses验收补充.md) | 验证记录 | CR3-A.1 | 2026-11-03 |
| [Windows冒烟前准备](PROVIDER-001-传输协议与服务恢复/Windows冒烟前准备.md) | 操作与准备 | CR3-A.1 | 2026-11-03 |
| [供应商恢复续验](PROVIDER-001-传输协议与服务恢复/供应商恢复续验.md) | 实施记录 | CR3-A.1 | 2026-11-03 |
| [流式单组真实冒烟结果](PROVIDER-001-传输协议与服务恢复/流式单组真实冒烟结果.md) | 验证记录 | CR3-A.1 | 2026-11-03 |
| [流式恢复运行器与冒烟前收尾](PROVIDER-001-传输协议与服务恢复/流式恢复运行器与冒烟前收尾.md) | 验证记录 | CR3-A.1 | 2026-11-03 |
| [流式真实冒烟验收手册](PROVIDER-001-传输协议与服务恢复/流式真实冒烟验收手册.md) | 操作与准备 | CR3-A.1 | 2026-11-03 |
| [网关500-524诊断与流式传输修复](PROVIDER-001-传输协议与服务恢复/网关500-524诊断与流式传输修复.md) | 实施记录 | CR3-A.1 | 2026-11-03 |
| [DeepSeek-定向适配与供应商切换说明](PROVIDER-001-传输协议与服务恢复/DeepSeek-定向适配与供应商切换说明.md) | 实施记录 | — | 2026-11-15 |
| [供应商恢复续验验收补充](PROVIDER-001-传输协议与服务恢复/供应商恢复续验验收补充.md) | 验证记录 | CR3-A.1 | — |

## PROVIDER-002

**空响应与自动重试**

主线定位 · [persona_runtime/dialogue/replies/generation_retry.py](../../../persona_runtime/dialogue/replies/generation_retry.py)

| 文档 | 记录类型 | 旧号 | 文中日期 |
| --- | --- | --- | --- |
| [240秒续验手册](PROVIDER-002-空响应与自动重试/240秒续验手册.md) | 操作与准备 | M7.6.3-R3.1 | 2026-11-01 |
| [Grok47适配与续验](PROVIDER-002-空响应与自动重试/Grok47适配与续验.md) | 实施记录 | M7.6.3-R1 | 2026-11-01 |
| [Grok47适配验收手册](PROVIDER-002-空响应与自动重试/Grok47适配验收手册.md) | 操作与准备 | M7.6.3-R1 | 2026-11-01 |
| [三次自动重试与续验](PROVIDER-002-空响应与自动重试/三次自动重试与续验.md) | 实施记录 | M7.6.3-R1 | 2026-11-01 |
| [供应商空响应排查](PROVIDER-002-空响应与自动重试/供应商空响应排查.md) | 实施记录 | M7.6.3-R1 | 2026-11-01 |
| [新供应商240秒续验](PROVIDER-002-空响应与自动重试/新供应商240秒续验.md) | 实施记录 | M7.6.3-R3.1 | 2026-11-01 |
| [三次重试验收手册](PROVIDER-002-空响应与自动重试/三次重试验收手册.md) | 操作与准备 | M7.6.3-R1 | — |

## PROVIDER-003

**多模型管理与任务分配**

主线定位 · [persona_runtime/providers/community_models.py](../../../persona_runtime/providers/community_models.py)

主线定位 · [persona_runtime/providers/management/__init__.py](../../../persona_runtime/providers/management/__init__.py)

主线定位 · [docs/development/model-management.md](../../development/model-management.md)

主线定位 · [docs/user/model-management.md](../../user/model-management.md)

主线定位 · [tests/test_model_management.py](../../../tests/test_model_management.py)

主线定位 · [tests/test_model_routing.py](../../../tests/test_model_routing.py)

主线定位 · [tests/test_model_dispatch.py](../../../tests/test_model_dispatch.py)

主线定位 · [tests/test_model_progress.py](../../../tests/test_model_progress.py)

主线定位 · [tests/test_model_game.py](../../../tests/test_model_game.py)
