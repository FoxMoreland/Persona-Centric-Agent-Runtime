# PCAR 内部开发与部署

## 2026-12-30 · 0.7.0.dev1

本工作树位于 `codex/internal-v0.7`，来自 `codex/internal-v0.6` 的 `bc6b6bc80581b29f4178e86813ed5026b5dfa297`，纳入 WineFox P6 已核对的源码。目标版本 2.0.0，使用配置 4、运行库 42 和聊天库 7。只创建新实例。旧目录和旧安装留在此前版本。Windows 本机联调从项目的 `WineFox-Dev/UC` 启动。真实 QQ 继续停用。详见[本版说明](docs/unified-conversation.md)。

## 0.6 系列历史记录

以下正文记录旧版本。其中对“当前”的描述以各段原日期为准。

当前内部开发版为 **0.6.1.dev1**。新功能、修复与内测验收从远端 [内部开发分支](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/codex/internal-v0.6) 的最新提交起步。本次基线是 [0.6.1.dev1 检查点](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/commit/b5fe0dfbb3ebca3c8d577cd733dc9c5c13d174fb)，该检查点采用结构 39。当前内测分支采用配置结构 4、运行库结构 41 和聊天库结构 6。

当前内测安装使用新配对的运行库结构 41 和独立聊天库结构 6。本机内测已按授权从空库切换。开发留档和内部受控升级入口见[聊天记录库与旧结构冻结](docs/chat-record-store-41.md)。

## 新建实例

以下示例按本机实际路径填写。

```powershell
$PcarProgram = 'C:\PCAR-0.6.0'
$PcarData = 'C:\PCAR数据'
$PcarBasePython = 'C:\Python312\python.exe'
Set-Location -LiteralPath $PcarProgram
.\scripts\Prepare-Desktop.ps1 -RuntimeHome $PcarData -BasePython $PcarBasePython -Frontend webview -LocalModelSource '.\public-model'
$PcarPython = Join-Path $PcarData '.venv\Scripts\python.exe'
& $PcarPython -B -m persona_runtime --home $PcarData doctor
```

准备程序安装锁定依赖和包内的公开 BGE 检索模型。双击 **启动PCAR-新版.bat** 进入新版工作台，按实际使用配置模型及接收方，创建或导入角色。`启动PCAR.bat` 也进入新版工作台。候选版 Key 验证和导入流程见[从 DeepSeek 对话创建角色](docs/user/DeepSeek%20对话导入.md)。原实例仍在运行时，启动器会尝试唤回对应窗口。

## 登记实例与搜索

用本机 Python 3.12 登记本代装配。材料文件应包含本实例和人物范围、接收方摘要、发言资产、译问资产、决策节点和使用场景。登记后启动工作台并配置会话授权。全量迁移仅接收同代导出包。

## 登记已审私聊装配

在解压目录使用所选实例的解释器。先核对装配的实例、人物、模型接收方、必要的本地检索模型和用途，批准对应文件的准确版本。下列变量由操作者指定。

```powershell
& $PcarPython -B -m persona_runtime.ordinary_providers --home $PcarData --bundle $PcarReviewedBundle --reviewed-sha256 $PcarReviewedHash
& $PcarPython -B -m scripts.pcar_local_knowledge --help
```

重开该实例后选择目标人物和会话。完全退出工作台后，可用 `python -m persona_runtime.ordinary_providers --home <实例目录> --retire` 停用这份登记。新机按新实例的审阅和授权重新登记。将真实模型或联网试用安排在用户确认相应资料范围之后。工作台关闭时所属服务随之退出。

[产品路线](docs/product/roadmap.md) · [第三方模型许可](docs/licenses/THIRD-PARTY-MODELS.md)
