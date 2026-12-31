# 超级大肥鱼 · PCAR 文档导航

**PCAR 2.2.0 · Windows**　[工作台和车万女仆附属](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.2.0) · [图文指南](user/minecraft.md) · [工作台手册](user/社区版.md) · [女仆工作与剑技](user/maid-work.md) · [Android 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.6.0-android)

> **升级前请先备份。** PCAR 2.2 以前的数据库不再支持自动升级迁移。如有重要记录需要迁移至新版本，请[联系项目开发者协助](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)。只需说明原版本、系统和想保留的记录类型，请勿在公开问题中上传数据库、聊天内容、密钥或配对文件。

## 使用 PCAR

| 你想做的事 | 从这里开始 |
| --- | --- |
| 安装工作台，第一次和她说话 | [用户入门](user/getting-started.md) · [模型与费用](user/minecraft.md#模型和费用) |
| 在 MC 见到已经养在 PCAR 里的她 | [2.0 升级](user/minecraft.md#已有-pcar-角色) · [备份与校验](user/minecraft.md#下载和备份) |
| 接着 DeepSeek 网页或 App 的话聊 | [导出与建卡](user/minecraft.md#从-deepseek-接着聊) · [追加经历](user/minecraft.md#以后再追加) |
| 换成大肥鱼的样子，进单人世界 | [模组与外观](user/minecraft.md#装好游戏和附属) · [配对](user/minecraft.md#配对自己的女仆) · [排障](user/minecraft.md#遇到问题) |
| 查看源码和其他版本 | [附属构建](../integrations/minecraft/README.md) · [版本与源码](product/release-version-index.md) |
| 找以前的说明 | [Windows 1.6](user/社区版-1.6.0.md) · [v0.4 部署](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/v0.4/AGENT_INSTALL.md) · [双人建卡](user/双人聊天生成角色卡.md) · [历史接续](user/历史聊天接续.md) |

Windows 2.2 使用本机工作台和可选的游戏附属。真实 QQ 继续暂停。下方研发文档按记录时的版本查阅，实际安装请用同版手册。

## 了解产品

- [参与共建](../CONTRIBUTING.md)：对话体验、记忆场景、界面与开发的贡献入口。
- [产品路线图](product/roadmap.md)：当前基础、自然交流、持续生活与经历驱动成长。
- [产品目标与参考线](AI伴侣产品方向与大肥鱼参考线.md)：围绕人物和相处体验作出开发取舍。
- [远期规划](long-term/README.md)：持续人格、虚拟生活、自主能力与受控成长。

## 开发与研究

| 目的 | 入口 |
| --- | --- |
| 接续当前开发 | [协作约定](../AGENTS.md) · [当前状态](STATUS.md) · [交接](HANDOFF.md) |
| 了解已部署的场景发言 | [E.N6 接入与回退](expression/E.N6-场景发言接入与回退.md) · [E.N5 场景研究与验收](expression/E.N5-场景人设拆分与Jev决策施工指导.md) |
| 遵守模型输入创作与使用边界 | [模型输入与提示词写作总则](模型输入与提示词写作总则.md) · [E.N0否决与职责纠偏](expression/E.N0-作者否决与开发代理职责纠偏.md) |
| 部署开发候选 | [当前部署手册](../AGENT_INSTALL.md) · [模型供应商支持总则](模型供应商支持总则.md) |
| 理解持久化与运行结构 | [架构说明](architecture.md) · [命令行操作](usage.md) |
| 接续人物回复重构 | [E.N5接话修复专项](expression/E.N5-人物接话专项修复施工指导.md) · [E.N5连续桌面体验](expression/E.N5-连续桌面体验.md) · [最终基线与桌面呈现](expression/E.N4-原v8Pro基线与桌面呈现.md) · [角色的归属修复与扩测](expression/E.N3-单角色来源归属修复与扩测.md) · [E.N3角色的单角色留出对照](expression/E.N3-单角色留出对照.md) · [E.L5人物回复候选](expression/E.L5-人物回复候选接入与验收.md) · [E.N0—E.N6开发指导](expression/E阶段重构-人物回复链路开发指导.md) · [已否决候选记录](expression/E.N0-人物口吻与提示候选交付.md) · [MaiBot机制研究](research/MaiBot-活人感机制深读-20261116.md) · [PCAR 与 MaiBot 发言链路差距](research/PCAR与MaiBot发言链路差距复核-20261118.md) |
| 准备真实聊天学习语料 | [语义选材后的正文对照](expression/E.L4-语义选材后的正文对照.md) · [已审语义终选](expression/E.L4-语义终选16位真实验证与审阅.md) · [选材修订与回归](expression/E.L4-选材修订回归与语义终选待审.md) · [详细施工规划](expression/真实聊天语料与MaiBot表达学习施工规划.md) |
| 追溯此前表达方案 | [原表达施工方案](PCAR-MaiBot表达改造施工方案.md) · [原最小输入转译路线](expression/E3R-成稿转译修订路线.md) |
| 了解记忆与召回 | [自动记忆实施](M8.D-自动记忆实施记录.md) · [召回接入与验证](召回配套.3-实施与验证.md) |
| 运行相关检查 | [分级验证原则](开发验证与验收分级原则.md) · [验收目录](acceptance/README.md) |
| 更新 README 与接续其他窗口 | [README 维护与跨窗口交接指南](product/readme-maintenance.md) |
| 研究关系认知与人格演化 | [社会科学指导](social-science/README.md) · [远期研发计划](long-term/README.md) |
| 查阅总体安排 | [项目规划](pcar_project_plan_zh.md) · [规划衔接](后续开发指导与规划衔接.md) |

研发资料包含历史状态。阅读“当前”“待审阅”“下一阶段”时结合该段日期，并以 STATUS、HANDOFF 中后续生效的记录为准。

## 版本与来源

[公开发行](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases)保存可下载版本；[CHANGELOG](../CHANGELOG.md)、[当前状态](STATUS.md)和[验收目录](acceptance/README.md)记录研发变化。

[AGPL-3.0-only](../LICENSE)为项目当前许可。[代码复用记录](REUSE.md)、[第三方模型许可](licenses/THIRD-PARTY-MODELS.md)与[历史 MIT 许可](licenses/PCAR-MIT-20261028.txt)分别说明相应来源。

[返回首页](../README.md)
