# 本地决策模型（Laya）— 笔记入口

实验结论与接入要点写在文档站：`docs/laya-decision-model.md`（站点路径 `/laya-decision-model`）。

开新会话做 harness 时先读那一篇，本文只留最短的索引：

- 形态：ModernBERT + 2 层 typed decision 头，**非生成式**，一次前向出答案（choice / score / noul）
- 后端：**GGUF + llama-server `/v1/systemone`**（推荐）；candle 进程内只作离线对照
- 模型：`ggml-org/Laya-GGUF` 的 `Laya-Q8_0.gguf`（427 MiB，**英文版**，含决策头）
- 启动三件套：`-c 8192 -b 8192 -ub 8192 --parallel 1 -t $(nproc)`
- 上下文：**硬上限 8192**（`rope.scaling.type = none`），有效 1024~4096；1M 不可行
- 实测：2.5k tok ≈ 10 s / 0.5 GB；8k tok ≈ 55 s / <1 GB（candle 8k 会 OOM）
- 工程规则：默认保尾部截断、装不下别给结论、`max_len` 按输入取、debug 构建慢 40 倍
- 接入：状态由 harness 分层（8k 窗口 + 结构化摘要），不要让模型吃长文

探针项目在仓库外：`~/IdeaProjects/laya-probe`（Rust，双后端 + TUI）。
