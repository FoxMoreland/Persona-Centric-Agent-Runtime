# PCAR 当前状态

[首次使用](user/getting-started.md) · [开发手册](development/README.md) · [当前交接](HANDOFF.md) · [全部发行版本](product/release-version-index.md)

| 范围 | 适用版本与状态 |
| --- | --- |
| Windows 工作台 | 2.3.2 内测先行，未经真实调用测试，一位主人和一个角色共用工作台与已绑定入口的对话 |
| 开发协作 DLC | [2.3.1](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.1-dlc) 提供[口述提示词指南](user/口述提示词指南.md)和独立的 [Prompt Polish](https://github.com/FoxMoreland/Prompt-Polish)，工作台与附属版本不变 |
| Minecraft 附属 | 2.2.0，单人世界，动作执行以游戏回执为准。详见[委托与限制](user/maid-work.md) |
| Windows 旧版 | 1.6.0 独立保留，数据库与 2.x 分开 |
| Android | 1.6.0 独立发行与维护，主线的 Windows 目录调整不代表 Android 已同步 |
| QQ | 真实接入暂停。仓库保留开发接口和历史资料，正式版不提供直接登录 |
| 开发主线 | main。内部版本 0.7.0.dev1，配置 4、运行库 42、聊天库 7、伴侣扩展 1 |

## Windows 2.3.2

简易方案的 DeepSeek 官方请求优先直连，连接失败后才检查 Windows 系统代理。高级方案的主模型和备用模型各自先走代理，代理缺失或连接失败时尝试直连。常规生成、目录和能力检测共用连接选择逻辑。

[PROVIDER-003 · 多模型管理与任务分配](development/model-management.md)为 Windows 社区版增加可独立保存的高级方案。[隔离测试与待验范围](development/model-management-checks.md) · [发行说明](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.2)。本次提前发布供内测用户直接更新，待开发者结合反馈完成真实验收。

## 资料和版本

早于 2.2 的数据库不再支持自动升级迁移。重要记录请保留原件并[联系项目开发者协助](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)。请勿在公开渠道上传资料库、聊天内容或凭据。[版本识别和备份](development/database.md)

开发主线和已下载的安装器可能不同。以对应的[发行说明](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases)及附件校验文件为准。仓库重组本身不代表新产品已经发布。

## 研发资料

[架构导览](architecture/README.md) · [验证与限制](development/checks.md) · [旧号检索](archive/aliases.md) · [历史状态全文](archive/core/CORE-001-工程规划与协作/状态沿革.md)
