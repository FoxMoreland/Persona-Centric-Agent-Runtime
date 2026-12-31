# 本地验证与适用范围

使用 Python 3.12、Git 和仓库的 uv 锁文件。Windows PowerShell 中在仓库根目录执行下列命令。独立临时目录避免写入实际实例。准备依赖需要本机允许的网络或已有下载缓存。

```powershell
$env:PERSONA_RUNTIME_HOME = Join-Path ([IO.Path]::GetTempPath()) ("pcar-check-" + [guid]::NewGuid().ToString("N"))
uv sync --frozen --python 3.12
uv run --frozen python -B scripts/topic_index.py
uv run --frozen python -B scripts/verify_source_delivery.py
uv run --frozen python -B -m unittest tests.test_database_floor tests.test_chat_stream tests.test_maid_commissions
```

[开发手册](README.md) · [分级验证](validation-policy.md) · [数据库支持范围](database.md)
