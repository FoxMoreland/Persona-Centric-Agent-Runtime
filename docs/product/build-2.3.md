# 构建 Windows 2.3.2 · 模型连接与备用切换

**内测先行，未经真实调用测试。** 为了让内测用户通过 GitHub 直接下载更新，本版先发布安装器。后续由开发者结合反馈完成全链路验收。

[发行文件和校验清单](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/tag/pcar-v2.3.2) · [对应源码](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.3.2) · [模型管理手册](../user/model-management.md) · [隔离验收记录](../development/model-management-checks.md)

从干净的 Git 检出构建，保留 Git 元数据。Windows 主机版本为 2.3.2，内部核心 0.7.0.dev1，配置 4、运行库 42、聊天库 7、伴侣扩展 1。模型管理记录使用独立格式 1。早于 2.2 的资料不自动升级。版本号与数据目录名称不能单独证明资料兼容。

## Windows 工作台

在 Windows 11 x64 上准备 Git、CPython 3.12.10 x64、uv、Visual Studio x64 C++ 工具链、对应的 VC143 CRT 和带简体中文语言文件的 Inno Setup 7.1.1。打开 x64 开发者 PowerShell，按实际位置填写编译器、CRT 和资源目录。公开模型的准备步骤见[构建资源说明](build-2.2.md#准备工作台)。

```powershell
git clone --branch pcar-v2.3.2 https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime.git PCAR-2.3.2
Set-Location PCAR-2.3.2
git status --porcelain
$base = Join-Path (Split-Path -Parent $PWD.Path) 'pcar-2.3-build'
$env:UV_PROJECT_ENVIRONMENT = Join-Path $base 'venv'
uv sync --frozen --no-dev --python 3.12.10 --extra character-semantic --extra workbench-webview
$py = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
$env:PERSONA_RUNTIME_HOME = Join-Path $base 'assets'
$crt = Join-Path $env:VCToolsRedistDir 'x64\Microsoft.VC143.CRT'
$iscc = 'C:\Program Files (x86)\Inno Setup 7\ISCC.exe'
& $py -E -s -B -X utf8 -m scripts.build_community_setup --work (Join-Path $base 'windows') --public-model $env:PERSONA_RUNTIME_HOME --vc-runtime $crt --iscc $iscc
```

使用新的构建目录。不要把用户实例、密钥和本机进度放进安装包。核对构建报告中的源码提交、安装器版本、公开模型指纹、公告 ID 与文件摘要。安装器未签名，重新编译的字节可能随环境和时间变化。

## Minecraft

本次未改变联动协议或附属代码，沿用 [2.2.0 附属](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.2.0/pcar-tlm-2.2.0-mc1.21.1.jar)。已经安装相同文件时无需重新下载。需要自行构建时参见[附属指南](../../integrations/minecraft/README.md)。真实游戏联动与模型服务调用仍需另行验收。
