# PCAR · 以人格为中心的 AI 伴侣系统

PCAR（Persona-Centric Agent Runtime）是一款开源的 AI 伴侣软件。你可以自己写人设，也可以[从 DeepSeek 导入聊天记录](docs/user/minecraft.md#从-deepseek-接着聊)。

**角色的身份和记忆由 PCAR 管理。** 人设、你们的关系和历次交谈都保存在你的电脑上。更换模型、切换聊天入口或重启程序后，同一个角色仍能使用这些资料。

> **内测先行 · 未经真实调用测试。** 本次提前发布，方便内测用户直接通过 GitHub 下载更新并反馈问题。开发者将结合反馈亲自完成全链路验收。 [提交反馈](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)时请注明版本、模型服务、任务类型和复现步骤，勿附密钥、私聊原文或数据库。

**[下载 Windows 2.3.2 安装器](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.3.2/PCAR-2.3.2-Windows-x64-Setup.exe)** · [模型管理手册](docs/user/model-management.md) · [使用手册](docs/user/社区版.md) · [发行说明](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.2) · [其他版本与源码](docs/product/release-version-index.md)

安装包从 1.2.0 起提供公开下载。更早版本只保留源码标签。

> **升级前请先备份。** PCAR 2.2 以前的数据库不再支持自动升级迁移。如有重要聊天记录需要迁移至新版本，请[联系项目开发者协助](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues/new)。只需说明原版本、系统和想保留的记录类型，请勿在公开问题中上传数据库、聊天内容、密钥或配对文件。
>
> 早期发布的 Windows 安装器可能直接打开旧资料目录。若最后使用的是 2.0、2.1.x 或不确定版本，请先[备份并确认版本](docs/user/minecraft.md#已有-pcar-角色)，不要直接覆盖安装。

> **PCAR 2.3.2 更新 · 没开代理也能连接模型**
>
> 简易方案的 DeepSeek 官方请求优先直连，连接失败后才检查 Windows 系统代理。高级方案的主模型和备用模型各自先走代理，代理缺失或连接失败时尝试直连。已发出但结果不明的请求不会自动重发。
>
> **四类任务可以分别选择模型**
>
> 可以让擅长长文本的模型整理人设，保留熟悉的聊天模型。游戏里已有的 Jev 分工可以继续使用。更换实际动作决策模型后需要重新确认游戏控制权。

> **PCAR 2.2 更新 · 用自然语言指挥车万女仆**
>
> **原版车万女仆的 21 种工作模式**现已全部支持自然语言委托。你可以在工作台或 Minecraft 私聊里直接安排工作。装上对应模组后，还能指定**拔刀剑「重锋」的剑技**或 **TaCZ 原版枪械（默认枪包）**。
>
> 女仆仍可能误解指令。我们正在持续改进她对目标、数量和装备名称的理解。[查看支持范围与用法](docs/user/maid-work.md)

## PCAR 2.3.1 DLC · 给用 AI 写代码的普通人

趁 2.3.0 的多模型管理中心进入内测，我也在试着改进自己和 AI 一起开发的方式。PCAR 恰好是一块很合适的试验田。

比如这次做多模型管理，“我想换个模型”和“我只想换个模型来整理人设，平时陪我聊天的那个别动”，做出来的设置页可能完全不同。偏偏后半句，常常要等我一边试、一边说才想得起来。

所以我做了 **Prompt Polish（提示词润色）**。想到哪儿就说到哪儿，说错了接着改口。它会结合项目现状，先把准备做的事写成一小段给你看。你可以直接批准，自己改几个字，或者再补一句。确认后才开工。

我希望它能帮普通人少遇到一点“AI 写屎山”的苦恼。哪怕只是在第一行代码写出来之前，发现有个功能其实根本不用加，也值了。

**[在本仓库读《口述提示词指南》](docs/user/口述提示词指南.md)** · [去 GitHub 看 Prompt Polish](https://github.com/FoxMoreland/Prompt-Polish) · [下载 2.3.1 DLC](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.1-dlc)

直接读指南就能试。Prompt Polish 在 Codex 里使用，无需升级 PCAR。

![PCAR 项目插画，社区角色大肥鱼](assets/readme/superfish-vision.webp)

*大肥鱼是 PCAR 的展示角色。你可以自定义角色的名字、性格和称呼。[插画来源与署名](assets/readme/ATTRIBUTION.md)*

[工作台实拍](#工作台实拍) · [长期记忆](#长期记忆与纠错) · [开始使用](#开始使用) · [MC 联动](#minecraft-与车万女仆联动) · [手机 QQ](#手机-qq需自行接入)

## PCAR 的开发标准

自 PCAR 立项以来，在开发和调试上已经累计消耗接近两百亿 Token，我们希望长期相处的角色有自己的判断和喜好，保持一贯的说话习惯，也记得我们之间发生过的事。这些影响核心使用感受的功能和模块，我们不计成本开发，只为追求更沉浸式的体验。

**我们对人机味、失忆和记忆漂移零容忍。** 以下三类问题都是会持续排查的产品缺陷：

- **人机味**　反复套用客套话，听不出角色自己的语气。
- **失忆**　换个窗口，已经说清楚的事又得重新交代。
- **记忆漂移**　把角色的推测记成你说过的话，更正后还在沿用旧说法。

## 以人格为主体的设计

在 PCAR 里，角色是对话的主体。你可以写明她在意什么、平时怎样称呼你、遇到分歧时怎样表达自己的意见。已有聊天记录时，也可以请模型根据双方的原话起草人设。

![工作台展示小汐的人设草稿、原话依据、待核对的问题和编辑入口](assets/readme/2.1/draft.png)

**人设草稿**　先对照「原话依据」核对内容，点「带回人物页编辑」就能修改。小汐是测试角色，草稿由 DeepSeek 生成。

Windows 版的一份资料对应一位角色。在「管理 → 人物与版本」中可以修改人设、查看旧版或恢复某个版本。恢复旧设定时，后来积累的交谈仍会保留。

## 怎样减少对话里的人机味

- **按角色的习惯表达。** 模型会参考人设和双方先前的原话，包括角色自己曾经怎么回答。
- **把连续发言放在一起理解。** 一段话可以分几条发。同一轮里切换平台，PCAR 优先在你最后发言的地方回复。
- **保留原本的语气。** 回复中的用词、标点、空行和表情都会保留。游戏动作另行判断，聊天回复可以先显示。

### 工作台实拍

![大肥鱼工作台的全部消息，左侧按来源筛选，顶部按原话和日期查找，聊天区连续显示 Minecraft 与工作台消息](assets/readme/2.1/return.png)

**同一段交谈**　「全部消息」中，23:41 的消息来自 Minecraft，23:42 的回复来自工作台。消息上方标明了发言人、来源和时间。

## 长期记忆与纠错

**聊天历史保留在本机，模型每次只读取其中一部分。** PCAR 结合关键词和中文语义检索旧话，把相关原文和相邻问答一起交给模型。选择「另起一段记录」只会给历史分段，仍能接着之前的话题聊。

![Minecraft 的全部记录页显示 DeepSeek 原话、说话人、来源和网页补录标记](assets/readme/2.1/history.png)

**游戏里的历史记录**　点「全部记录」可以查看其他入口的原话。图中标明「网页补录」的是导出限频时按原文补入的演示记录，正式版使用官方 ZIP 导入。

| 你想做什么 | 在工作台怎么操作 |
| --- | --- |
| 找到当时的说法 | 按来源、日期或原话查找，点「引用」带上原文继续聊 |
| 更正或撤回 | 在自己发出的消息上点「更正」。旧说法、当时的回复及依赖它们的记忆会退出后续对话 |
| 保留原有人设 | 追加经历时沿用当前设定，单独选择要采纳的人设变化 |

<details>
<summary>查看记忆和跨端交谈的测试方法</summary>

[长期记忆测试](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.2.0/tests/test_conversation_memory.py#L55-L79)用数字样本检查旧记录能否被找回。测试在首轮问答后追加 52 轮交谈并分段。再次提到相同数字时，首轮已经不在近期消息中，检索结果里仍能找到原话和对应的回复。测试还检查了撤回消息与重建索引后的结果。

[跨端交谈测试](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.2.0/tests/test_unified_conversation.py#L78-L112)检查同一批输入的合并、回复去向和重复投递。两组测试验证 PCAR 怎样提供对话材料和传递消息。模型对材料的理解仍可能出错。

</details>

## 开始使用

在 Windows 11 x64 安装 PCAR，从开始菜单打开「PCAR 社区版」。准备好自己的模型 API Key，按现有资料选择一种方式。

- **新建角色**　填写名字、人设和相处方式。保存手写人设无需调用模型。[首次设置](docs/user/社区版.md#从哪里开始)
- **已在使用 PCAR**　先核对当前版本。[备份和旧记录迁移协助](docs/user/minecraft.md#已有-pcar-角色)
- **已有 DeepSeek 记录**　确认 App 里的消息已同步到网页，导出官方 ZIP v3。在 PCAR 首次设置中点「从 DeepSeek 继续」。以后可用新的导出包[追加经历](docs/user/minecraft.md#以后再追加)。

![PCAR 导入界面同时选择两个 DeepSeek 窗口，第二个窗口已展开分支、起止行和排除行](assets/readme/2.1/pick.png)

**选择聊天范围**　勾选属于同一位角色的窗口，展开「选择范围」，再点「预览所选对话」。图中两个窗口共有六条原话，本次选取其中四条。

### 模型、费用和数据

默认使用 DeepSeek Flash，无需先开启系统代理。**模型调用按服务商规则计费。** [配置说明](docs/user/社区版.md#模型与费用)

<details>
<summary>自定义模型和数据使用范围</summary>

在「管理 → 模型管理中心」添加服务连接，再选择或手动输入模型 ID。兼容 OpenAI Chat Completions 的服务可使用自定义地址。更换模型后保留原人物和交谈。

默认填写一把 DeepSeek Key 就可以开始。你也可以另存[高级方案](docs/user/model-management.md)，分别选择聊天、人设分析、游戏动作和主动联系的模型，调整参数、指定备用、查看用量和预估费用。

中文语义检索在本机运行。生成回复时，所选服务会收到人设、当前发言、近期对话、相关回忆和已接入的游戏现场。生成或分析人设会发送选中的材料。

</details>

Windows 安装器未签名，下载后请[核对 SHA-256](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.3.2/SHA256SUMS-Windows.txt)。[Android 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v1.6.0-android/PCAR-1.6.0-Android-arm64.apk) 独立发行。[Windows 1.6.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v1.6.0) 保留多角色管理和联网检索，资料与 2.x 分开。

## 应用场景

**电脑工作台、手机 QQ 和 Minecraft 连接的是同一位 AI 伴侣。** PCAR 内核已经打通三端的消息链路。接入后，三个入口共用一份人设、聊天记录和对话上下文。

### 电脑工作台

工作台集中管理角色、人设版本和模型。关掉网页，PCAR 主机仍在系统托盘运行。你可以继续在已接入的手机或游戏里和她聊天。[查看工作台界面](docs/user/minecraft.md#工作台与游戏的记录)

想把角色接入 Minecraft，先在「连接与配对」里点「开始配对」。回到单人世界，对准自己驯服的女仆按 **J**，在工作台核对六位码并确认。

![工作台配对设置显示鱼跃小院、当前 YSM 外观和允许在交谈中执行游戏动作的选项](assets/readme/2.1/pairing.png)

**游戏操作权限**　图中已完成配对，世界尚未运行。要请她行动，勾选「允许在交谈中执行游戏动作」并保存设置。

### Minecraft 与车万女仆联动

**PCAR 2.2 与[车万女仆（Touhou Little Maid）](https://tlmwiki.cfpa.team/wiki/intro/)联动，让 AI 伴侣在 Minecraft 里有了自己的实体。** 你在工作台培养的角色可以跟随你探索世界、接受委托，在存档里有自己的位置、背包和作息。

<img src="assets/readme/2.1/west-window.png" width="49%" alt="大肥鱼在主屋窗边坐下"> <img src="assets/readme/2.1/bridge.png" width="49%" alt="同一只女仆起身后跟随玩家走上廊桥">

**坐下与跟随**　两张实拍来自同一存档、同一只女仆。图中使用 [ccci202 的大肥鱼模型](https://ysmhub.top/models/model-1793433361353)，也可以保留车万女仆的原生外观。

#### 在同一个输入框聊天和安排任务

按 **J** 打开私聊。她回复时可以参考游戏时间、与你的距离、手持物品、当前状态（车万女仆模组的各种模式）、附近的生物和任务进度。你可以直接请她跟随、坐下、起身、看家、攻击敌对生物、下矿时候帮你插火把，或调整白天、夜间和全天作息。

![PCAR 的游戏私聊窗口，右上角为全部记录，底部为当前角色在线状态和消息输入框](assets/readme/2.1/lamp.png)

**游戏私聊**　闲聊和行动请求共用下方的输入框。右侧显示当前角色是否在线。

#### 2.2 支持哪些工作

工作台和游戏私聊共用一份委托进度。女仆缺火把时，先把火把放进她的背包，她会从已经放好的数量接着干。你也可以临时请她处理眼前的敌人，再接着照亮原来的路。在游戏里手动切换模式时，原委托会暂停，等你决定何时继续。

| 车万女仆的工作 | 可以直接和她商量的事 |
| --- | --- |
| 空闲和战斗 | 收工，近战护卫，用弓、弩、御币或三叉戟对付敌人 |
| 农事和清理 | 播种、收庄稼、种甘蔗和可可、收瓜、采蜜、清草留花、扫雪 |
| 日常照料 | 喂食、剪毛、挤奶、给动物配种、沿路插火把、钓鱼、灭火 |
| 一起下棋 | 等她入座，空手右键点棋盘下第一手。五子棋分出胜负才算一局，睡觉离席会中断对局 |

#### 拔刀剑与枪械

把武器交给女仆后，在同一个聊天框里告诉她想用哪一把、要对付谁。

- **拔刀剑「重锋」**　可以点名让她用阎魔刀使出次元斩，也可以只交代护卫，让她自己决定何时出招。PCAR 2.2.0 联动测试曾覆盖重锋 2.2.3 的八种剑技。
- **TaCZ 原版枪械**　支持默认枪包。可以按型号让她换枪、持枪护卫。缺弹时，她会等你补给，再继续原来的委托。
- **Superb Warfare**　也可以单独安装这个模组，使用手枪或步枪护卫。

[查看各项工作的条件、武器版本和实测剑技](docs/user/maid-work.md)

#### 查看持续委托的进度

例如，玩家在 MC 里和女仆游玩时候，需要羊毛或生牛排等材料时，可以向女仆发送自然语言消息：“去帮我杀几只羊回来”，这个消息可以直接在游戏里对着女仆发送，也可以从工作台里发，甚至在接入 QQ 之后，通过和她的 QQ 私聊发送消息，不需要在电脑旁、在 MC 里发送。女仆在接受指定要猎取的牛羊数量后，女仆会在世界里寻找并攻击目标。你可以追问进度、修改数量、暂停、继续或取消委托。同样，在 MC 、工作台和手机 QQ 里都可以问，毕竟全链路共用同一份聊天上下文。

![白桦林中的游戏私聊，下方任务栏显示牛 2/2 已完成](assets/readme/2.1/progress.png)

**牛 2/2 · 已完成**　游戏确认了两次击杀。任务栏显示实际进度，下一轮对话也会用到完成结果。[查看游戏内的任务进度](docs/user/minecraft.md#游戏私聊与行动请求)

世界暂停或关闭时，游戏里的行动随之暂停，工作台仍可聊天。正常重进原存档，仍在执行的工作可以自动接续。完成委托或需要补给时，她可以主动联系你。

### 手机 QQ（需自行接入）

**在 MC 里和女仆聊到一半，换到手机就能直接追问。** 接通 QQ 后，PCAR 会从共同记录中取出相关原话。手机发来的消息也会出现在工作台，回到游戏后同样可以接着聊。

**在 QQ 发出委托，让女仆在 MC 里执行。** 开启游戏操作后，保持 PCAR 主机和单人世界运行，即可从手机安排任务。

| 入口 | 同一项委托如何跨端处理 |
| --- | --- |
| 手机 QQ | 在私聊里请女仆猎取两只羊，随时追问还差几只，或请她先停下来 |
| Minecraft | 女仆在世界里执行委托，私聊界面显示任务执行的进度 |
| 电脑工作台 | 对照最初的请求、女仆的回复和实际进度，调整数量或继续同一项委托 |

**QQ 接入方式**　腾讯加强风控后，项目为降低账号受限的风险暂停了 QQ 接入开发。Windows 2.3.2 暂不支持直接接入 QQ。

开发者可通过源码保留的[私聊接口](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.2.0/persona_runtime/conversation.py#L101-L139)自行对接账号登录、消息收发和投递回执。离线补录的旧消息仅作为聊天记录保存。

**通过 QQ 主动汇报结果**　接入方可以监听 PCAR 的任务状态，配置完成和异常通知，让女仆在做完任务或遇到问题时主动联系你。

[共用交谈的实现说明](docs/unified-conversation.md) · [跨端接续测试](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/blob/pcar-v2.2.0/tests/test_unified_conversation.py#L17-L112)

### 车万女仆联动 · 安装与扩展

Windows **2.3.2** 沿用 **2.2.0** 联动附属。已经安装该版本的用户只需更新工作台。首次安装或从更早的附属升级，请退出游戏，确保 `mods` 里只保留一份 PCAR 附属。配套环境为 Minecraft Java 版 1.21.1、NeoForge 21.1.268 和车万女仆 1.5.4。

[下载联动附属](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.3.2/pcar-tlm-2.2.0-mc1.21.1.jar) · [安装与配对](docs/user/minecraft.md#装好游戏和附属) · [常见问题](docs/user/minecraft.md#遇到问题)

**后续扩展方向**　我们计划把自然语言委托和进度反馈扩展到[车万女仆的自定义工作模式](https://tlmwiki.cfpa.team/wiki/modpack/kjs-task/)，让女仆也能独立下矿、做饭。

<details>
<summary>更多游戏实拍 · 存档环境、重进存档与 YSM 换装</summary>

![鱼跃小院单人存档中的主屋、工作室与廊桥](assets/readme/2.1/house.png)

**存档环境**　鱼跃小院是实测联动使用的单人世界。主屋、工作室和廊桥由玩家在创造模式下建造。

<img src="assets/readme/2.1/night.png" width="49%" alt="重新打开原存档后，女仆仍保持坐姿和原来的外观"> <img src="assets/readme/2.1/ysm.png" width="49%" alt="YSM 的大肥鱼模型选择界面和作者署名">

**重进存档与换装**　左图可见再次进档后的女仆，右图是 YSM 模型选择界面。更换外观会保留人物和交谈记录。

</details>

*工作台的交谈与配对截图使用 PCAR 2.1.1 和演示记录的隔离副本。截图中的玩家消息由 Codex 按作者指定的原话发送，角色回复由 DeepSeek 生成。[素材说明](assets/readme/ATTRIBUTION.md)*

## 参与项目

欢迎反馈角色口吻变化、忘记旧事、记错发言人和更正后仍使用旧信息等问题。提交时请附版本、使用的模型、经过脱敏的必要上下文和实际回复。请勿上传密钥、完整聊天记录或私人存档。

PCAR 也在招募美术与平面设计伙伴，欢迎参与界面、交互、Logo 和图标设计。

[提交反馈](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/issues) · [开发手册](docs/development/README.md) · [贡献说明](CONTRIBUTING.md) · [从源码构建](docs/product/build-2.3.md) · [文档导航](docs/index.md) · [产品路线](docs/product/roadmap.md) · [历史发行](docs/product/release-version-index.md)

由 [FoxMoreland](https://github.com/FoxMoreland) 维护。PCAR 源码及联动附属采用 [AGPL-3.0-only](LICENSE)。大肥鱼插画为 AI 辅助二创，设定参考 [YunYueSama 的项目](https://github.com/YunYueSama/codex-deepseek-pet)，详见[形象来源与许可](assets/readme/ATTRIBUTION.md)、[代码来源](docs/REUSE.md)及[模型许可](docs/licenses/THIRD-PARTY-MODELS.md)。

本项目的 Minecraft 联动为非官方作品，与 Mojang 和 Microsoft 无关联。模组为车万女仆的附属模组，运行前需要安装车万女仆及其支持项。
