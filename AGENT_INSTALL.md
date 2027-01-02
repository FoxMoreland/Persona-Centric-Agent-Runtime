# PCAR · Windows 社区版部署

## Windows 2.3.2 · 模型连接与备用切换 · 2027-01-02

**内测先行 · 未经真实调用测试。** 本次提前发布，方便内测用户直接通过 GitHub 下载更新并反馈问题。开发者将结合反馈亲自完成全链路验收。

[下载 Windows 工作台](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.3.2/PCAR-2.3.2-Windows-x64-Setup.exe) · [发布与校验](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.2) · [模型管理](docs/user/model-management.md)

简易方案的 DeepSeek 官方请求优先直连，连接失败后才检查 Windows 系统代理。高级方案的主模型和备用模型各自先走代理，代理缺失或连接失败时尝试直连。只更新 Windows 工作台。保存并退出游戏，退出托盘主机，先备份资料和存档。已安装的 2.2.0 联动附属无需更换。2.2 以前的数据库仍需开发者协助。

## Windows 2.3.0 · 多模型管理中心 · 2027-01-02

> **内测先行 · 未经真实调用测试。** 本次提前发布，方便内测用户直接通过 GitHub 下载更新并反馈问题。开发者将结合反馈亲自完成全链路验收。 [提交反馈](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)时请注明版本、模型服务、任务类型和复现步骤，勿附密钥、私聊原文或数据库。

[安装器](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.3.0/PCAR-2.3.0-Windows-x64-Setup.exe) · [发布与校验](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.0) · [模型管理](docs/user/model-management.md) · [编译说明](docs/product/build-2.3.md)

关闭工作台主机，保存并退出游戏，先备份资料和存档。使用与 2.2.0 相同的安装身份，覆盖更新 Windows 工作台。已装 2.2.0 联动附属无需替换。2.2 以前的数据库不自动迁移，重要资料请联系开发者。不要在正式资料上自动试发消息。

## Windows 2.2.0 · 车万女仆工作委托 · 2026-12-31

[发行文件与校验清单](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.2.0) · [安装、配对和还原](docs/user/minecraft.md) · [工作模式和选装武器](docs/user/maid-work.md)

从系统托盘退出旧主机，保存退出游戏，成套备份工作台资料、存档和旧附属。**升级前请先备份。** PCAR 2.2 以前的数据库不再支持自动升级迁移。如有重要记录需要迁移至新版本，请[联系项目开发者协助](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)。只需说明原版本、系统和想保留的记录类型，请勿在公开问题中上传数据库、聊天内容、密钥或配对文件。 已有旧库时停止自动接续，保留原目录，先确认原版本和备份。安装器未签名，请核对 SHA-256。MC 使用 Java 1.21.1、NeoForge 21.1.268、车万女仆 1.5.4 和 PCAR 联动附属 2.2.0。退出游戏后更换 JAR，加载目录内只留一个版本。重新进入原世界，核对配对、聊天和工作状态。只更新一端时保留旧版动作范围。

[开发环境](docs/development/README.md) · [数据库边界](docs/development/database.md) · [此前各版安装说明](docs/archive/core/CORE-001-工程规划与协作/历次安装说明.md)
