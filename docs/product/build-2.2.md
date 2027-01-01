# 构建 PCAR 2.2.0

[pcar-v2.2.0](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/pcar-v2.2.0) 保留原始发行时的代码。当前公开的 Windows 安装器和手工源码包使用[维护修订 9f9d1b41](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/tree/9f9d1b419383dd994e37c06a414bb69e039f70ec)，增加了旧库识别。MC 附属仍为原发行文件。安装使用见[三端指南](../user/minecraft.md)。源码中 `0.7.0.dev1` 指内部运行时，Windows 启动器与安装器使用 `2.2.0`，Minecraft 附属使用 `2.2.0`。正式安装器从干净的 Git 提交读取版本与跟踪文件。下面的命令检出维护修订，保留 `.git` 供构建脚本读取。

## 准备工作台

本次在 Windows 11 x64 使用完整安装的 CPython 3.12.10 x64、uv、Git、带 x64 C++ 工具链的 Visual Studio 和 Inno Setup 7.1.1。需要 MSVC 运行库目录和简体中文语言文件。在能运行 `cl.exe` 的 x64 开发者 PowerShell 中，从空的工作区执行下列命令。构建区和模型区都放在仓库外。示例路径请按本机情况调整。

```powershell
git clone https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime.git PCAR-2.2.0
Set-Location PCAR-2.2.0
git switch --detach 9f9d1b419383dd994e37c06a414bb69e039f70ec
git status --porcelain
$base = Join-Path (Split-Path -Parent $PWD.Path) "pcar-build"
$env:UV_PROJECT_ENVIRONMENT = Join-Path $base "venv"
uv sync --frozen --no-dev --python 3.12.10 --extra character-semantic --extra workbench-webview
$python = Join-Path $env:UV_PROJECT_ENVIRONMENT "Scripts\python.exe"
$env:PERSONA_RUNTIME_HOME = Join-Path $base "assets"
$asset = (Get-Content -LiteralPath model-assets.json -Raw -Encoding UTF8 | ConvertFrom-Json).character_embedding
```

如果本地已有同版语义模型，可以把 `PERSONA_RUNTIME_HOME` 指向只含公开 `models` 的独立资源根目录。新准备时使用下面的命令，它会通过系统代理获取[固定版本的公开模型](../../model-assets.json)。请先查看[模型许可](../licenses/THIRD-PARTY-MODELS.md)。模型文件放在 `models/character-embedding/<fingerprint>`，目录内有 `manifest.json`。

```powershell
New-Item -Path $env:PERSONA_RUNTIME_HOME -ItemType Directory -Force
& $python -X utf8 -B scripts/prepare_character_embedding.py --revision $asset.revision --report (Join-Path $env:PERSONA_RUNTIME_HOME "model-report.json")
```

## 构建 Windows x64 安装器

核对 Git 工作树为空，确认使用的是全新虚拟环境。构建工具会复制虚拟环境的运行依赖。工作目录 `windows` 必须尚未创建。以下命令构建未签名安装器，准备的公开模型会在复制前后分别核对。

```powershell
$redist = Join-Path $env:VCToolsRedistDir "x64\Microsoft.VC143.CRT"
$iscc = "C:\Program Files (x86)\Inno Setup 7\ISCC.exe"
& $python -E -s -B -X utf8 -m scripts.build_community_setup --work (Join-Path $base "windows") --public-model $env:PERSONA_RUNTIME_HOME --vc-runtime $redist --iscc $iscc
```

产物目录中有安装器、`build.json` 和 `payload/release.json`。核对目标版本、提交、公告、签名状态、运行库 42、交谈库 7 和伴侣扩展 1。`--field-test` 仅用于单独的测试安装身份。发行附件以本次实际上传文件和 [SHA-256 清单](https://github.com/FoxMoreland/Persona-Centric-Agent-Runtime/releases/download/pcar-v2.2.0/SHA256SUMS-Windows.txt)为准，自行重编译的安装器时间等信息可能不同。

## 构建联动附属

按[附属构建说明](../../integrations/minecraft/README.md)准备 JDK、同版游戏和上游模组，在附属目录运行 `build.py`。实测使用 JDK 22 编译为 Java 21。产物为 `pcar-tlm-2.2.0-mc1.21.1.jar`，单独放入对应的 `mods`。附属与主机使用 `pcar-offer-v1`、`pcar-local-v1` 和 `pcar-companion-v1` 完成配对、通信和存档绑定。2.2 的控制文件附带 `maid_orders=1`。在线后按实际能力启用工作委托。保留旧配对格式，换用 2.1 附属时只提供原有功能。

## 检查

在独立测试资料目录中运行下面的选定项目。公开截图只按已核准的路径和字节校验放行。新版升级请先退出原主机，保留配套存档与资料备份。

```powershell
$env:PERSONA_RUNTIME_HOME = Join-Path $base "test-home"
& $python -X utf8 -B -m unittest tests.test_publication_readme_assets tests.test_release_bundle tests.test_companion_history tests.test_companion_drafts tests.test_companion_world
```

[发行对应关系](release-version-index.md) · [贡献入口](../../CONTRIBUTING.md) · [AGPL-3.0-only](../../LICENSE)
