# PCAR 开发手册

[用户入门](../user/getting-started.md) · [当前状态](../STATUS.md) · [架构导览](../architecture/README.md) · [交接](../HANDOFF.md)

先确认要改的是主线、某个历史版本，还是独立的客户端。主线为 `main`。Windows 2.2 和游戏联动共用一套源码，Android 1.6 有单独的源码和验收范围。请勿用实际资料做开发测试。

1. 确认版本。运行 `git status --short --branch` 和 `git rev-parse HEAD`，保留未提交成果。
2. 查找专题。运行 `python scripts/topic_index.py M7.1` 或 `python scripts/topic_index.py 中文全文`。两种方式应找到同一专题。
3. 按[检查入口](checks.md)准备隔离目录，运行与你的改动相关的验证。
4. 提交前核对[贡献说明](../../CONTRIBUTING.md)、[协作约定](../../AGENTS.md)及[版本边界](database.md)。

## 登记专题

在 [topics.json](topics.json) 中按领域查重。使用领域前缀、连字符和至少三位数字，配上可单独理解的功能名。已有主题沿用原号，旧名写入别名字段，多条记录分别注明原路径、文档类型和日期。新工作开始时先合入登记，其他窗口从同一基线接续。已使用的编号不回收。

运行 `python scripts/topic_index.py --write` 生成两个索引，再运行 `python scripts/topic_index.py` 校验。领域页和旧号索引由同一登记表生成，不要分开手工维护。

[历史解释和复现](history-policy.md) · [模块迁移表](module-map.md) · [按领域浏览](../archive/README.md)
