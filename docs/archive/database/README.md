# 数据存储与迁移

[全部领域](../README.md) · [旧编号对照](../aliases.md) · [开发手册](../../development/README.md)

- [DATA-001 · 消息原件与引用](#data-001)
- [DATA-002 · 备份与跨机恢复](#data-002)
- [DATA-003 · 实例创建与初始配置](#data-003)
- [DATA-004 · 数据库版本与迁移支持](#data-004)

## DATA-001

**消息原件与引用**

主线定位 · [persona_runtime/persistence/chat_record_store.py](../../../persona_runtime/persistence/chat_record_store.py)

主线定位 · [persona_runtime/persistence/transcript.py](../../../persona_runtime/persistence/transcript.py)

| 文档 | 记录类型 | 旧号 | 文中日期 |
| --- | --- | --- | --- |
| [原始档案与检索验收准备](DATA-001-消息原件与引用/原始档案与检索验收准备.md) | 操作与准备 | M7 | 2026-10-28 |
| [原始档案与精确引用实施计划](DATA-001-消息原件与引用/原始档案与精确引用实施计划.md) | 方案与决策 | M7.0 | 2026-10-28 |
| [启动异常修复-20261028](DATA-001-消息原件与引用/启动异常修复-20261028.md) | 实施记录 | M7.0 | 2026-10-28 |
| [开发准备](DATA-001-消息原件与引用/开发准备.md) | 操作与准备 | M7 | 2026-10-28 |
| [暂停验收与控制台生命周期交接-20261028](DATA-001-消息原件与引用/暂停验收与控制台生命周期交接-20261028.md) | 暂停或决策记录 | M7.0 | 2026-10-28 |
| [最终收尾-20261028](DATA-001-消息原件与引用/最终收尾-20261028.md) | 验证记录 | M7.0 | 2026-10-28 |
| [机器验收结论](DATA-001-消息原件与引用/机器验收结论.md) | 验证记录 | M7.0 | 2026-10-28 |
| [续验交接-20261028](DATA-001-消息原件与引用/续验交接-20261028.md) | 实施记录 | M7.0 | 2026-10-28 |
| [原始档案与检索实施计划](DATA-001-消息原件与引用/原始档案与检索实施计划.md) | 方案与决策 | M7 | 2026-10-29 |
| [阶段收尾与M8.A开工衔接](DATA-001-消息原件与引用/阶段收尾与M8.A开工衔接.md) | 验证记录 | M7 | 2026-10-31 |
| [chat-record-store-41](DATA-001-消息原件与引用/chat-record-store-41.md) | 实施记录 | — | — |
| [原始档案与精确引用验收手册](DATA-001-消息原件与引用/原始档案与精确引用验收手册.md) | 操作与准备 | M7.0 | — |
| [开工与验收执行计划](DATA-001-消息原件与引用/开工与验收执行计划.md) | 验证记录 | M7.0 | — |
| [阶段说明](DATA-001-消息原件与引用/阶段说明.md) | 实施记录 | M7.0 | — |

## DATA-002

**备份与跨机恢复**

主线定位 · [persona_runtime/operations/automatic_backup.py](../../../persona_runtime/operations/automatic_backup.py)

主线定位 · [docs/development/database.md](../../development/database.md)

| 文档 | 记录类型 | 旧号 | 文中日期 |
| --- | --- | --- | --- |
| [PCAR-环境解耦与跨机迁移](DATA-002-备份与跨机恢复/PCAR-环境解耦与跨机迁移.md) | 实施记录 | — | 2026-11-14 |
| [PCAR-解耦与跨机迁移结项](DATA-002-备份与跨机恢复/PCAR-解耦与跨机迁移结项.md) | 验证记录 | — | 2026-11-15 |
| [巡检备份退出安装与本地修复](DATA-002-备份与跨机恢复/巡检备份退出安装与本地修复.md) | 实施记录 | 修补包6 | — |

## DATA-003

**实例创建与初始配置**

主线定位 · [persona_runtime/foundation/paths.py](../../../persona_runtime/foundation/paths.py)

主线定位 · [persona_runtime/operations/installation.py](../../../persona_runtime/operations/installation.py)

| 文档 | 记录类型 | 旧号 | 文中日期 |
| --- | --- | --- | --- |
| [人格复制与回收站](DATA-003-实例创建与初始配置/人格复制与回收站.md) | 实施记录 | — | 2026-10-29 |
| [功能默认开启与人格初始化](DATA-003-实例创建与初始配置/功能默认开启与人格初始化.md) | 实施记录 | — | 2026-11-08 |

## DATA-004

**数据库版本与迁移支持**

主线定位 · [docs/development/database.md](../../development/database.md)
