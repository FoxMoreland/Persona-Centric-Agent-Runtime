> 公开修订说明。配对和交谈页面使用 2.1.1 经核准的演示截图，替代原始历史画面。这两张图仅用于说明入口，原始验收结论仍按当时的记录理解。

# PCAR · 以人格为中心的 AI 伴侣系统

PCAR（Persona-Centric Agent Runtime）是一款开源的 AI 伴侣软件。你可以自己写人设，也可以[从 DeepSeek 导入聊天记录](docs/user/minecraft.md#从-deepseek-接着聊)。

**角色的身份和记忆由 PCAR 管理。** 人设、你们的关系和历次交谈都保存在你的电脑上。更换模型、切换聊天入口或重启程序后，同一个角色仍能使用这些资料。

**[下载 Windows 2.1.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.1.0/PCAR-2.1.0-Windows-x64-Setup.exe)** · [使用手册](docs/user/社区版.md) · [发行说明](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.1.0)

![PCAR 项目插画，社区角色大肥鱼](assets/readme/superfish-vision.webp)

*项目插画中的大肥鱼是 PCAR 的展示角色。你可以自定义角色的名字、性格和称呼。[插画来源与署名](assets/readme/ATTRIBUTION.md)*

## PCAR 的开发标准

我在 PCAR 的开发和调试上已经用了一百多亿个 Token。长期和一个角色聊天，我最看重的是角色有自己的判断和喜好，能保持一贯的说话习惯，也记得我们之间发生过的事。

**我对人机味、失忆和记忆漂移零容忍。** 下面这些情况，我都会当作产品缺陷来排查。

- **人机味**　角色一开口就复述问题，反复使用相同的客套话，原有的性格和语气越来越难辨认。
- **失忆**　前面已经说清楚的事，换个话题或换个窗口就得重新交代。
- **记忆漂移**　把角色自己的推测记成用户说过的话，或在用户更正后继续沿用旧说法。

## 以人格为主体的设计

在 PCAR 里，角色是对话的主体。你可以写明角色在意什么、平时怎样称呼你、遇到分歧时怎样表达自己的意见。模型根据这些设定和双方的交谈生成回复。

| 你想调整的内容 | PCAR 如何处理 |
| --- | --- |
| 角色的性格、称呼、说话习惯和你们的关系 | 由人设决定。修改后保存为新版本，可以查看和恢复旧版 |
| 使用哪个模型生成回复 | 在高级设置中更换服务地址、API Key 和模型名。原人物和聊天记录继续保留 |
| 从哪里和角色交谈 | 工作台与已配对的游戏私聊共用一份记录。每条消息都标明发言人和来源 |

Windows 2.1 的一份资料对应一位角色。你可以在「管理 → 人物与版本」调整人设。恢复早期版本只会改变接下来使用的设定，之后积累的聊天记录仍然保留。

## 怎样减少对话里的人机味

**让角色按自己的习惯说话。** 生成回复时，模型会读到当前人设、近期对话、你引用的消息和与话题有关的旧记录。除了你刚说的话，模型也能看到角色自己先前是怎么回答的。

**连续发言可以合并理解。** 你可以把一段话分成几条消息发出。只要这些消息还在同一轮里，PCAR 就会把它们放在一起交给模型。中途从工作台换到游戏，回复会优先出现在最后发言的地方。

**保留原本的表达。** PCAR 保留模型回复中的用词、标点、空行和表情。启用游戏操作后，PCAR 会单独判断是否需要行动。聊天回复可以先显示，无需等待动作完成，也不会再交给另一个模型统一润色。

## 长期记忆与纠错

**聊天历史保留在本机，模型每次只读取其中一部分。** 当话题涉及很久以前的事，PCAR 会从历史记录中检索相关原文，和近期对话一起交给模型。

- **找回旧话。** 你可以按原话、日期和来源查找。自动检索会结合关键词和中文语义，措辞换了也有机会找到相关内容。找到一条旧消息后，PCAR 还会尝试带上当时的提问或回答。
- **分清谁说了什么。** 原话保留发言人、来源和可用的时间信息。直接引用某条消息时，PCAR 会优先提供这条原文，让模型知道你指的是哪句话、当时是谁说的。
- **更正或撤回。** 在工作台选中自己发出的消息，点击「更正」，可以修改这句话或撤回整轮交谈。之后的对话不再引用旧说法、当时的回复以及依赖它们的记忆。更正历史不会重做当时的游戏操作。
- **分开管理人设和经历。** 追加聊天记录时，PCAR 默认保留当前人设。只有你选中并采纳的变化才会写进新版本。

<details>
<summary>查看记忆和跨端交谈的测试方法</summary>

[长期记忆测试](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.1.0/tests/test_conversation_memory.py#L55-L79)用数字样本检查旧记录能否被找回。测试在首轮问答后追加 52 轮交谈并分段。再次提到相同数字时，首轮已经不在近期消息中，检索结果里仍能找到原话和对应的回复。测试还检查了撤回消息与重建索引后的结果。

[跨端交谈测试](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.1.0/tests/test_unified_conversation.py#L78-L112)检查同一批输入的合并、回复去向和重复投递。两组测试验证 PCAR 怎样提供对话材料和传递消息。模型对材料的理解仍可能出错。

</details>

## 开始使用

Windows 版可单独运行。准备一台 Windows 11 x64 电脑和自己的模型 API Key，安装后从开始菜单打开「PCAR 社区版」。按你已有的资料选择一种方式。

- **新建角色**　填写名字、人设和相处方式。自己填写人设时，保存这一步无需调用模型。[首次设置](docs/user/社区版.md#从哪里开始)
- **已有 PCAR 2.0 角色**　先从系统托盘退出主机，备份资料，再在原 Windows 用户下升级。直接沿用现有人物与聊天记录。[升级与备份](docs/user/minecraft.md#已有-pcar-角色)
- **已有 DeepSeek 聊天记录**　在网页端导出官方 ZIP v3，在首次设置中点「从 DeepSeek 继续」。手机 App 中的对话需要先同步到同一账号的网页端。PCAR 可以同时选取多个窗口、指定分支和范围，生成可编辑的人设草稿。以后可用新的导出包[追加经历](docs/user/minecraft.md#以后再追加)。

### 模型、费用和数据

默认使用 DeepSeek Flash。可在「管理 → 高级模型设置」填写兼容 OpenAI Chat Completions 的服务地址、密钥和模型名。远程服务需要配置 Windows 手动系统代理，指向本机可用的 HTTP 代理端口。

聊天记录保存在本机，中文语义检索也在本机运行。生成回复时，所选服务会收到人设、当前发言、近期对话、相关回忆和已接入的游戏现场。生成或分析人设会发送选中的材料。模型调用按服务商规则计费。[配置说明](docs/user/社区版.md#模型与费用)

Windows 安装器未签名，下载后请[核对 SHA-256](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.1.0/SHA256SUMS-Windows.txt)。[Android 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v1.6.0-android/PCAR-1.6.0-Android-arm64.apk) 独立发行。[Windows 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.6.0) 保留多角色管理和联网检索，资料与 2.x 分开。

## 应用场景

**电脑工作台、手机 QQ 和 Minecraft 连接的是同一位 AI 伴侣。** PCAR 内核已经打通三端的消息链路。接入后，三个入口共用一份人设、聊天记录和对话上下文。同一轮里跨平台发出的几条消息，PCAR 会放在一起理解，优先在你最后发言的地方回复。

**PCAR 2.1 与[车万女仆（Touhou Little Maid）](https://tlmwiki.cfpa.team/wiki/intro/)联动，让 AI 伴侣在 Minecraft 里有了自己的实体。** 你在工作台培养的角色可以跟随你探索世界、接受委托。你可以在游戏里当面和她说话，也可以从工作台或已接入的 QQ 给她安排任务。

### 电脑工作台 · 管理角色和完整的交谈记录

PCAR 主机运行在你的电脑上。你可以在工作台直接聊天，编辑角色的性格、称呼和相处方式，管理人设版本和模型。平时习惯在手机或游戏里交流，也可以关闭工作台网页，让主机在系统托盘里继续运行。

「全部消息」按顺序显示各个已接入渠道的交谈。你可以按日期、来源或原话查找记录，核对谁说过什么，引用其中一句继续聊，也可以更正自己发过的消息。「另起一段记录」只给历史分段，角色仍能接着前面的话题聊。[查看工作台界面](docs/user/minecraft.md#工作台与游戏的记录)

### Minecraft · 与同一位女仆交谈、行动和协作

将现有角色与单人存档中自己驯服的一只女仆配对。她保留原来的性格和你们的共同经历，在游戏里也有自己的位置、背包和作息。你可以沿用车万女仆的原生外观，也可以通过 YSM 换成大肥鱼等模型。换装后，交谈记录和任务进度都保留。

- **交流。** 配对后按 **J** 打开私聊，点「全部记录」查看跨端历史。她回复时可以参考游戏时间、与你的距离、手里拿的物品、附近的牛羊以及当前任务进度。
- **行动。** 闲聊和行动请求共用一个输入框。允许游戏操作后，直接请她跟随、坐下、起身或看家，也可以把作息调整为白天、夜间或全天活动。
- **持续委托。** 你可以指定要猎取的牛羊数量。女仆会寻找目标、靠近并攻击，游戏按实际击杀数更新进度。途中可以追问进度、修改数量、暂停、继续或取消委托。[查看游戏内的任务进度](docs/user/minecraft.md#游戏私聊与行动请求)

委托完成后，PCAR 会在下一轮交谈中提供游戏确认的结果。暂停或关闭世界，游戏里的行动随之暂停，你们仍能在工作台聊天。下次打开原存档，配对的仍是同一只女仆，未完成的委托也保留着进度。

### 手机 QQ · 跨端续聊与远程委托（需自行接入）

**接通 QQ 后，在 MC 里和女仆聊到一半，换到手机就能直接追问。** PCAR 会从共同记录中取出相关原话，女仆回答时就能用上。游戏消息无需逐条转发到 QQ。你在手机上发的消息也会进入工作台，回到游戏后同样可以接着聊。

**你还可以在 QQ 上发出委托，让女仆在 MC 里执行。** 要启用远程操作，请让电脑上的 PCAR 主机和单人世界保持运行，在工作台勾选「允许在交谈中执行游戏动作」。

| 入口 | 同一项委托如何跨端处理 |
| --- | --- |
| 手机 QQ | 在私聊里请女仆猎取两只羊，随时追问还差几只，或请她先停下来 |
| Minecraft | 女仆在世界里执行委托，私聊界面显示「羊 1/2」「羊 2/2」等实际进度 |
| 电脑工作台 | 对照最初的请求、女仆的回复和实际进度，调整数量或继续同一项委托 |

**QQ 接入方式**　腾讯加强风控后，我们为降低账号受限的风险暂停了 QQ 接入开发。Windows 2.1.0 正式版暂不支持直接接入 QQ。开发者可以通过源码保留的[私聊接口](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.1.0/persona_runtime/conversation.py#L101-L139)自行对接账号登录、消息收发和投递回执。离线补录的旧消息仅作为聊天记录保存。

**通过 QQ 主动汇报结果**　开发者还可以在接入时监听 PCAR 的任务状态，配置完成和异常通知。女仆做完任务或遇到问题时，就能主动发 QQ 消息联系你。

[共用交谈的实现说明](docs/unified-conversation.md) · [跨端接续测试](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.1.0/tests/test_unified_conversation.py#L17-L112)

### 车万女仆联动 · 安装与扩展

Windows 2.1.0 自带工作台。游戏联动需要单独安装 PCAR 附属，实测环境为 Minecraft Java 版 1.21.1、NeoForge 21.1.268 和车万女仆 1.5.4。动作判断可以使用当前模型的工具调用，也可以单独配置 Jev。

[下载联动附属](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.1.0/pcar-tlm-2.1.0-mc1.21.1.jar) · [安装与配对](docs/user/minecraft.md#装好游戏和附属) · [常见问题](docs/user/minecraft.md#遇到问题)

**后续扩展方向**　我们希望为更多[车万女仆工作模式](https://tlmwiki.cfpa.team/wiki/modpack/kjs-task/)接入自然语言控制和进度反馈，让你能从工作台、手机或游戏里直接请她**下矿、攻击敌对生物、做饭或种田**。

<details>
<summary>查看游戏实拍、私聊界面和模型来源</summary>

<img src="assets/readme/2.1/west-window.png" width="48%" alt="车万女仆使用大肥鱼 YSM 外观的坐姿"> <img src="assets/readme/2.1/house.png" width="48%" alt="联动测试使用的单人世界建筑">

![PCAR 游戏私聊界面，包含消息来源、时间、全部记录和输入框](assets/readme/2.1/lamp.png)

实拍使用 [ccci202 的大肥鱼模型](https://ysmhub.top/models/model-1793433361353)。图中玩家消息由 Codex 按作者指定的原话发送，角色回复由 DeepSeek 生成。[素材说明](assets/readme/ATTRIBUTION.md)

</details>

## 参与项目

欢迎反馈角色口吻变化、忘记旧事、记错发言人和更正后仍使用旧信息等问题。提交时请附版本、使用的模型、经过脱敏的必要上下文和实际回复。请勿上传密钥、完整聊天记录或私人存档。

PCAR 也在招募美术与平面设计伙伴，欢迎参与界面、交互、Logo 和图标设计。

[提交反馈](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues) · [贡献说明](CONTRIBUTING.md) · [从源码构建](docs/product/build-2.1.md) · [文档导航](docs/index.md) · [产品路线](docs/product/roadmap.md) · [历史发行](docs/product/release-version-index.md)

由 [FoxMoreland](https://github.com/FoxMoreland) 维护。PCAR 源码及联动附属采用 [AGPL-3.0-only](LICENSE)。大肥鱼插画为 AI 辅助二创，设定参考 [YunYueSama 的项目](https://github.com/YunYueSama/codex-deepseek-pet)，详见[形象来源与许可](assets/readme/ATTRIBUTION.md)、[代码来源](docs/REUSE.md)及[模型许可](docs/licenses/THIRD-PARTY-MODELS.md)。

本项目的 Minecraft 联动为非官方作品，与 Mojang 和 Microsoft 无关联，未经其认可。
