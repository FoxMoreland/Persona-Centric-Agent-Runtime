# 运行时架构

PCAR 持有身份和对话历史。不同设备和工作台接入同一段交谈，模型服务负责生成和决策，投递端报告实际结果。原话与投递回执分别记录。一次请求可能被分成多次显示，但每个显示片段都应能追溯到同一条原文。

[开发手册](../development/README.md) · [消息边界](whole-model-messages.md) · [旧版交谈内核](../unified-conversation.md) · [数据库约束](../development/database.md)
