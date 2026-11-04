# 本地决策模型（Laya）实验与技术要点

> 实验时间：2026-11。探针项目在仓库外：`~/IdeaProjects/laya-probe`（Rust）。
> 本文记录**结论**与**可复用的参数**，供 harness 侧接入决策能力时直接照抄。
> 细节验证以探针代码为准，本文不复述实现。

## 0. 结论先行

Laya 可以当本地的「单次前向 + 固定选项」决策模型用，和生成式模型不是一类东西：

| 维度 | 事实 |
| --- | --- |
| 形态 | ModernBERT 主干 + 2 层 typed decision 头，**非生成式**，一次前向出答案 |
| 题型 | `choice`（多选一）/ `score`（有序档位）/ `noul`（是否） |
| 输出 | 每个选项一个概率 + 校准温度；不给自然语言 |
| 上下文 | **硬上限 8192 tok**，有效区间约 1024 ~ 4096 |
| 延迟（CPU 12 核） | 短输入（<200 tok）毫秒级；2.5k tok ≈ 10 s；8k tok ≈ 55 s |
| 内存 | GGUF Q8 常驻 ≈ 0.5 GB；candle f32 2.5k tok ≈ 1.5 GB |
| 中文 | 只有 `bundle/`（mmBERT）这份在中文分布内；**官方 GGUF 是英文版** |

推荐运行方式：**GGUF + llama-server 的 `/v1/systemone`**。
candle 进程内推理保留作离线/对照，不作为默认。

---

## 1. 模型事实

### 1.1 两个 checkpoint

| bundle | encoder | 规模 | 默认 `max_len` | 题面预算 | 语言 |
| --- | --- | --- | --- | --- | --- |
| `bundle/` | `jhu-clsp/mmBERT-base` | 22L · 768H · 12 头 · vocab 256k | 1024（配置允许 8192） | 256 | 中文 / 100+ 语言 |
| `bundle-en/` | `answerdotai/ModernBERT-large` | 28L · 1024H · 16 头 · vocab 50368 | 512 | 192 | 仅英文 |

`max_len` 是发布者微调时的训练序列长度，写在 `rl_agent_config.json`，不是模型能力上限。

### 1.2 决策头

```text
h = encoder(...) + type_emb[qtype]          # qtype: choice=0 / score=1 / noul=2
h = 2 × TransformerEncoderLayer(d, d//64, 4d, norm_first=True)
logits = scorer(h[marker_pos])              # LayerNorm → Linear(d,d) → GELU → Linear(d,1)
probs  = softmax(logits / temperature)      # 选项组内 softmax
```

FFN 用 **ReLU**（`nn.TransformerEncoderLayer` 默认），scorer 用 **GELU（erf）**。

### 1.3 序列形状（逐 token 对齐）

```text
[CLS] <type> question: <题干> [SEP] [MASK] opt0 [MASK] opt1 … [SEP] <state> [SEP]
```

每个选项前面那个 `[MASK]` 是槽位标记，模型只取这些位置的隐藏状态打分。
**一次前向答一道题** —— 多道题要多次前向（llama.cpp 可以共享 state 前缀）。

### 1.4 校准温度

`rl_agent_config.json` 的 `temperature` 是发布者拟合的（multilingual 全 1.0，
English 有按选项数的覆盖：`choice:2` / `choice:3-5` / `choice:6-10` / `choice:11+` 等）。
业务场景要重新校准，得用文档级 gold 重拟合。

---

## 2. 三种调用方式

| 方式 | 依赖 | 上下文 | 速度 | 适用 |
| --- | --- | --- | --- | --- |
| Python `laya` 包 | torch + HF | 8192 | 慢（纯 torch，无优化） | 只有验证脚本时 |
| candle 进程内 | Rust、candle | 8192（实际 4096 内安全） | 8k 会 OOM | 离线、逐 token 对照 |
| **llama.cpp GGUF** | `llama-server` | 8192 | 8k ≈ 55 s / <1 GB | **推荐** |

### 2.1 GGUF 文件

来自 [`ggml-org/Laya-GGUF`](https://huggingface.co/ggml-org/Laya-GGUF)（官方转换，含决策头）：

| 文件 | 大小 | 说明 |
| --- | --- | --- |
| `Laya-BF16.gguf` | 803 MiB | 无量化 |
| `Laya-Q8_0.gguf` | 427 MiB | 推荐（漂移 0.02~0.03） |

元数据关键项：

```text
modern-bert.context_length          = 8192
modern-bert.rope.scaling.type       = none        ← 没有 YaRN，扩不了
modern-bert.attention.sliding_window = 128
modern-bert.attention.sliding_window_pattern = 3
modern-bert.decision.type           = laya
modern-bert.decision.block_count    = 2
modern-bert.decision.max_head_tokens = 192
```

> ⚠️ 这份是 **English checkpoint**（1024H / vocab 50368 / `max_head_tokens` 192），
> 对应 `bundle-en/`，**替不了中文的 `bundle/`**。中文要自己用
> `convert_hf_to_gguf.py` 转（见 §7）。

### 2.2 启动参数（三个必须）

```bash
llama-server -m Laya-Q8_0.gguf \
  -c 8192 -b 8192 -ub 8192 \    # 三件套必须一样大
  --parallel 1 \                # 否则 n_ctx 被并行槽位分掉
  -t $(nproc) \                 # CPU 线程数，默认只给 4，慢一倍
  --port 8090
```

- **`-b` / `-ub` 必须 ≥ 序列长度**：decision 模型读 embeddings 输出，`n_outputs_max = n_batch`；
  给小了会取不全 `[MASK]` marker，答案静默变形（不报错）。
- **`--parallel 1`**：`-c 8192` 分给 N 个 slot，单 slot 只有 `8192/N`。

### 2.3 `/v1/systemone` 接口

请求：

```json
{
  "state": "……工单原文……",
  "questions": {
    "q000": {
      "type": "choice",
      "instructions": "Which product area is the message about?",
      "criteria": { "fees & charges": "fees, invoice lines", "refund & dispute": "refunds" }
    },
    "q001": {
      "type": "score",
      "instructions": "How urgent is this request?",
      "criteria": ["low", "normal", "urgent"]
    },
    "q002": { "type": "noul", "instructions": "The customer is asking for a refund." }
  }
}
```

响应：

```json
{
  "model": "Laya-Q8_0.gguf",
  "answers": {
    "q000": { "type": "choice", "choice": "refund & dispute",
              "probabilities": { "fees & charges": 0.29, "refund & dispute": 0.67 },
              "confidence": 0.564 },
    "q001": { "type": "score", "score": 1.96,
              "legend": { "0": "low", "1": "normal", "2": "urgent" },
              "probabilities": { "0": 0.01, "1": 0.02, "2": 0.97 }, "confidence": 0.942 },
    "q002": { "type": "noul", "noul": 0.952 }
  },
  "usage": { "input_tokens": 242, "output_tokens": 0 }
}
```

要点：

- `criteria` 的顺序 = 选项顺序（`score` 是数组，`choice`/`noul` 是对象）。
- 选项数上限 255；`score` 服务端限制 2~10 档。
- **超 ctx 直接 500**：`input (N tokens) is too large to process`，服务端不会替你截。
- `confidence` 是 llama.cpp 的公式（choice 用 `(p_max − 1/n)/(1 − 1/n)`，
  score 用众数距离），与探针里 `1 − 归一化熵` 的口径**不同**，混用会算歪 ECE。

---

## 3. 上下文：能到多少，为什么到不了更多

| 量级 | 结果 | 原因 |
| --- | --- | --- |
| 1024 | 稳 | Laya 微调长度 |
| 2048 ~ 4096 | 可用，精度随长度漂 | mmBERT 训练内，但超出 Laya 微调分布 |
| 8192 | 能跑（GGUF），精度明显波动 | mmBERT 训练长度上限 |
| > 8192 | **不可行** | candle/llama.cpp 的 RoPE 表按 `max_position_embeddings` 预生成，超了直接报错 |
| 1M | **不可行** | 见下 |

1M 为什么不行的三个硬约束：

1. **位置编码**：GGUF 里 `rope.scaling.type = none`。要扩必须先改 RoPE（YaRN/插值），
   而模型没在长序列上训练过，外推后注意力基本失效。
2. **内存**：dense 注意力 `12 头 × L² × 4B`。8k 是 3.2 GB/层，1M 是 **52 TB**。
   就算窗口化稀疏，local 层也要 `1M × 128 × 12 × 4B ≈ 6.4 GB/层 × 22 层`。
3. **训练分布**：mmBERT 练到 8192，Laya 微调到 1024，1M 是 1000 倍。

### 3.1 实测（12 核 CPU）

| 输入 | candle f32（release） | GGUF Q8_0（`-t 12`） |
| --- | --- | --- |
| 2.5k tok | 1.5 GB / 32 s | 0.5 GB / **9.9 s** |
| 8.1k tok | **OOM（>10 GB，系统假死）** | **<1 GB / 55 s** |
| 11.9k tok | — | 截到 7920 → 61 s |

### 3.2 精度对照

同一批 10 个样本（16 题），candle(BF16 权重) vs GGUF(Q8_0)：

```text
两边都是 11/16（68.8%），平均置信 0.623 vs 0.609，ECE 0.121 vs 0.129
唯一分歧：english-长工单（disputes & refunds 0.421 vs money movement 0.398）
```

结论：Q8 的漂移只在概率极平的样本上翻转 argmax，日常可用。

---

## 4. 必须遵守的工程规则

### 4.1 截断方向默认保尾部

对话历史、工单追加都是「最近的最重要」。默认 `tail`（丢头部），
只有「前置条件在开头」的文档才用 `head`。

实测同一段文本（前 1500 tok 闲聊 + 后 600 tok 退款请求，问「客户在要求退款」）：

| 策略 | 结果 |
| --- | --- |
| 保尾部 | **p(yes) 0.959** |
| 保头部 | **p(yes) 0.118** |

### 4.2 装不下就别给结论

只装下 37% 的 state 时，答案再自信也没有依据。探针的规则：

- 截断后保留比例 < 80% → 直接报错，不输出答案
- 需要接受残缺输入时显式 `--allow-truncate`

harness 侧应把这个策略上移：**要么给够上下文，要么标记为「信息不足」**，
不要把截断后的结论伪装成正常结论。

### 4.3 `max_len` 按输入取，不要钉死 1024

发布者的 1024 是训练长度，不是业务上限。探针默认 `--max-len auto`
（按 state 实际长度取，上限 `--max-context`，默认 4096），
否则 3k 字的工单会被砍掉一大半还照常出结论。

### 4.4 构建档位

Rust 探针在 `opt-level=0` 下推理慢 **40 倍**（同一份 2694 tok：debug 500 s+ 未完成 / release 14.5 s）。
`Cargo.toml` 里要给依赖开优化：

```toml
[profile.dev]
opt-level = 1

[profile.dev.package."*"]
opt-level = 3
```

---

## 5. 对 harness 的接入建议

### 5.1 定位：能力服务，不是对话模型

Laya 适合做「一次输入、固定选项、要概率」的判断：

- 对话是否切题 / 任务是否结束
- 语音确认（同意 / 拒绝 / 反问）—— 短输入，毫秒级
- 工单分类、紧急度、是否需要退款
- 工具调用前的门禁判断

不适合：开放式生成、长文摘要、多轮推理。

### 5.2 建议的服务形状

```text
DecisionService
  decide(state: &str, questions: &[Question]) -> Result<Answers, DecisionError>
    Question { id, kind: Choice|Score|Noul, instructions, criteria }
    Answer   { kind, choice?, score?, noul?, probabilities, confidence }
```

后端选择（插件/provider 层）：

- `llama-server` 进程 + `/v1/systemone`（默认）
- 进程内 candle（离线、无外部进程需求）
- 上层不关心是哪一种，只认 `Answer` 结构

### 5.3 状态分层：上下文由 harness 管，不要靠模型吃长文

这是本文最重要的一条。决策模型不需要 1M 原文：

```text
最近 N 轮原文（≤ 8k tok，直接喂）
+ 结构化摘要（未完成事项、关键实体、当前话题标签）
```

- 摘要由 harness 维护，模型不需要「记住」全部历史
- 8192 足够，且比 1M 可控
- 被截断时明确标记「信息不足」，而不是让模型猜

### 5.4 延迟预算

| 场景 | 输入规模 | 实测 | 建议 |
| --- | --- | --- | --- |
| 语音确认 | < 100 tok | 毫秒~几十 ms | 可以直接放在交互热路径 |
| 单条工单判断 | 300 ~ 1000 tok | 3 ~ 5 s | 异步，不要卡 UI |
| 长文档判断 | 4k ~ 8k tok | 15 ~ 55 s | 后台任务 + 缓存结果 |

多题共享 state 前缀是 llama.cpp 的免费优化（`--parallel N` + 前缀共享），
比「每题一次完整前向」省一个数量级。

### 5.5 中文必须用 multilingual checkpoint

官方 GGUF 是英文版。中文场景：

- 短期：走 candle + `bundle/`（mmBERT），接受慢和内存
- 正式：自己转 GGUF（见 §7），或继续用 candle

---

## 6. 探针用法速查

```bash
# GGUF（推荐）
./serve-gguf.sh &
./laya-probe --server http://127.0.0.1:8090 -p zh --text '我上个月被重复扣款了，请退款。'
./laya-probe --server http://127.0.0.1:8090 --batch

# candle（离线 / 对照，注意用 release）
./laya-probe -p zh -f 工单.txt
./laya-probe --info

# 关键参数
--max-len auto|N       上下文预算（默认 auto，上限 --max-context 4096）
--truncate tail|head   截断方向（默认 tail）
--allow-truncate       接受截断超过 20% 的输入（默认拒绝）
```

---

## 7. 未决问题 / 下一步

1. **中文 GGUF 转换**：用 llama.cpp 的 `convert_hf_to_gguf.py` 转 `bundle/`（mmBERT）。
   脚本已支持 `ModernBertDecisionModel` 和 mmBERT 的 `▁` 空格 token 修补，
   目录结构（`encoder/config.json` + `rl_agent_config.json`）与探针的 bundle 一致。
2. **决策服务接口落进 harness-api**：契约层先定 `DecisionService`，后端做成 provider。
3. **是否保留 candle**：两套实现维护成本高；建议只留 GGUF，candle 归档。
4. **长上下文的正路**：分块 + 池化 / 检索压缩，不是调 `max_len`。
5. **校准**：出厂温度不适用于业务，需要用业务 gold 重拟合 `temperature_by_options`。
6. **`confidence` 口径统一**：llama.cpp 与探针公式不同，接入时只保留一种。

---

## 8. 参考

- 模型：<https://huggingface.co/convaiinnovations/laya>
- 官方 GGUF：<https://huggingface.co/ggml-org/Laya-GGUF>
- `/v1/systemone` 实现：llama.cpp PR #29818
- 探针：`~/IdeaProjects/laya-probe`（Rust，candle + llama.cpp 双后端）
