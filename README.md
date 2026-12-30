# PCAR · 超级大肥鱼

**给你的 AI 伴侣，一个完整的一生。**

PCAR 把角色、人设和共同经历保存在你的电脑里。今天和大肥鱼聊到相册里的一张照片，隔几天再打开工作台，可以找到当时的原话，接着聊照片背后的故事。

[下载 Windows 2.0.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.0.0/PCAR-2.0.0-Windows-x64-Setup.exe) · [下载 Android 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v1.6.0-android/PCAR-1.6.0-Android-arm64.apk) · [Windows 使用指南](docs/user/社区版.md) · [历史发行与源码](docs/product/release-version-index.md)

## Windows 2.0.0 · 共同交谈

第一次打开时，填入角色名、人设和自己的 DeepSeek 官方 API Key。今后每次打开都是同一份交谈。你可以按日期和原话翻找往事，引用其中一句再说两句。另起一段记录也能接着之前的话题。

关掉网页，主机仍留在系统托盘。工作台可以随时重开。原话长期保存在本机，中文语义检索模型随包提供。聊天时 PCAR 通过本机系统代理，把角色设定、当前发言、近期对话和相关回忆交给你选定的正文服务。默认使用 DeepSeek Flash。

**高级设置** 支持自定义 OpenAI 兼容服务的 URL、API Key 与模型名，首次配置和工作台管理区都可修改。也可以另填 Jev 的服务地址、密钥和模型，独立判断动作意图。默认关闭，未绑定游戏时只记录判断结果。

**升级前请留意。** Windows 2.0 使用独立空库，一份实例对应一位角色，不迁移旧记录。1.6 的聊天导入建卡、多角色管理和联网检索未随本版提供。仍需这些功能时可继续使用 [Windows 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.6.0) 和 [原使用说明](docs/user/社区版-1.6.0.md)。请先备份旧资料，安装器沿用社区版程序目录。

公开包默认只有工作台，游戏附属和人物私有配置需另行准备。真实 QQ 没有启用。Windows 11 x64 安装器未签名，请核对[发行页](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.0.0)的 SHA-256。Android 仍为独立的 1.6.0 版。

## 远期愿景

![社区鲸鱼娘在窗边翻开相册，身旁的书信与书本象征过去的经历和未来的日常](assets/readme/superfish-vision.webp)

*愿景插画，依据社区鲸鱼娘设定进行 AI 辅助二创。[形象来源与署名](assets/readme/ATTRIBUTION.md)。*

### 她有自己的时间

在 PCAR 的远期设想里，大肥鱼醒来时，昨天读到一半的书还摊在桌上。你去忙自己的事，她可以读完那一章、试着照料一盆植物，也可以睡个午觉。等你回来，她有了自己的事想和你聊。

我们想把聊天里的连续性延伸到日常生活。读到了哪一页、窗边的植物什么时候浇过水、明天有什么安排，都能在下次醒来时接着做。

<img src="assets/readme/continuity-concept.png" width="720" alt="设计方向：同一个人格连接身份与关系、过去的经历、关切与计划、生活状态及未完成的事情">

*设计方向 · 同一个人格如何接续自己的经历、关系和计划。*

### 在经历中，成为自己

她试着照料一盆植物，记下哪扇窗的光线合适，第二天想起给它换个位置。这样的经历可以改变她下一次的选择。

![远期生活设想，按从左到右、从上到下阅读：鲸鱼娘醒来、独自阅读与记笔记、分享照料植物的发现、夜间休息](assets/readme/daily-life-vision.webp)

*远期生活设想 · 醒来、独处、重逢、休息。*

虚拟生活是 PCAR 的远期方向。我们想让角色参与活动、看到行动的结果、回顾自己的经历，慢慢形成兴趣和习惯。

休息也算进日常。远期设计里，角色睡觉时暂停模型调用，醒来再看留言、继续手头的事。全天在线由独立的云端方案探索。学习工具、制作技能和维护自身能力也在远期路线中。

[完整产品路线](docs/product/roadmap.md) · [数字人格与虚拟生活研究](docs/long-term/README.md)

## 一起把这段人生做出来

我希望 PCAR 能给用户一次眼前一亮的体验。一个角色可以接续自己的经历，在长期相处中形成习惯、兴趣和关系，也能用新获得的能力参与生活。

从已经实装的人格与记忆功能，到仓库里的研究笔记和远期路线，PCAR 都受到了前辈们对「数字生命」的探索启发。我的终极目标，是尽量做出《海绵宝宝》里痞老板的电子伴侣凯伦那样的存在。我也希望把走过的路线、遇到的问题和可复用的代码留下来，给后来研究数字生命的人一块垫脚石。

感谢开源社区的前辈们。许多我喜欢的能力，已经有人做成了可复用的工具、插件和组件。在遵循各自许可证的前提下，把合适的成果接入 PCAR，能让角色拥有更丰富的能力，也让我们有更多精力研究这些能力如何与人格和经历结合。

欢迎告诉我们，哪一句话让你觉得角色变了，或者哪一件共同经历值得在新会话里找回来。你也可以改进文档、参与开发，或提议角色在虚拟生活里可以做的一件事。

[参与共建](CONTRIBUTING.md) · [反馈问题或建议](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues) · [文档导航](docs/index.md)

项目由 [FoxMoreland](https://github.com/FoxMoreland) 维护。源码采用 [AGPL-3.0-only](LICENSE)。鲸鱼娘插画按 [CC BY-NC-SA 4.0 与相关署名条件](assets/readme/ATTRIBUTION.md) 使用。[代码来源](docs/REUSE.md)与[模型许可](docs/licenses/THIRD-PARTY-MODELS.md)保留各自记录。

## 急招美术与平面设计伙伴

PCAR 开始走向真实用户，我想认真做一次面向市场的产品化尝试，维持项目的非营利定位。现在的界面主要借助 AI 搭建，视觉风格和交互用起来还有不少我不满意的地方，连正式 Logo 也还在等人设计。我缺少美术和设计训练，希望有专业经验的朋友或业余爱好者一起做。

可以从一个具体问题开始，软件界面和平面视觉、交互流程、Logo、图标和控件绘制都欢迎。你可以在 Issue 里发作品、草图，或指出哪个流程最值得先改。[参与 PCAR 设计](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues)
