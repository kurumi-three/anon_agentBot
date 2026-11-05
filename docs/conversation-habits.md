# 对话习惯：让桌宠记住"你希望它怎么说话"

## 背景问题

用户提出"我想让桌宠记住我和它对话的习惯"。现有 `memory/facts.py` 覆盖不了这个需求——
它记的是**事实**，不是**互动方式**。

按 LangMem 的记忆分类：

| 类别 | 内容 | 现状 |
|---|---|---|
| semantic（语义） | "我用 Unity 2022.3"、"项目用 ECS 架构" | ✅ `memory/facts.py` |
| episodic（情节） | "上周三我们讨论过 X" | ✅ `memory/recall.py`，见 [长期记忆](long-term-memory.md) |
| **procedural（程序性）** | **"回复要短"、"别每次都问我"** | ✅ `memory/habits.py`，本文档的实现 |

而且这不是"改改抽取提示词"能解决的。`memory/facts.py` 的抽取规则里明确写着：

> 禁止把用户对本轮任务的一次性要求（"这次先别跑测试""这里用中文回复"）当成长期偏好

这条规则**是对的**——防止一句话变成永久规则。但它同时把真实的长期习惯一起挡在门外。

根本差异在**成立条件**：

- 事实说一次就成立："我用 Unity" → 直接记
- 习惯要反复出现才成立：一句"这次短点"不该变成永久规则

所以不能塞进 `userPreferences` 复用同一套读写逻辑，需要**带证据计数**的独立桶。

## 技术选型

调研了几个业界方案，借鉴概念但不照搬架构：

- **Letta（原 MemGPT）** — core memory 的 `human` block 是常驻 system prompt 的用户画像，
  模型自己持续改写。→ 借鉴其"常驻注入"模式；本项目把它放在 `build_prompt_parts`
  的**稳定段**里（进 system），习惯没变就不会破坏前缀缓存。
- **mem0** — 抽取时让模型决定 ADD / UPDATE / DELETE。→ 借鉴"习惯要能被推翻"。
- **Zep** — 给事实加时间有效性。→ 借鉴"旧结论会失效"。
- **LangMem** — 上表的三分法，直接定位了缺口。

这些都是**服务端记忆层**，假设有向量库和独立 LLM 预算。本项目是本地优先、
扁平 JSON 存储（`memory/facts.py` 连向量检索都没有，`search_memory` 是关键词命中计数）。
因此习惯层只借鉴概念分层与写入决策，**不引入向量库**。
2026-09-26 新增的对话情节层使用 SQLite 全文检索，可选外部/本地 embedding 接口，
向量仍保存在本机 SQLite，默认不开启；不改变此处的习惯存储与学习策略。

## 方案

### 存储

`.personai/memory/conversation-habits.json`，与 `memory/facts.py` 完全同构：
`atomic_write_json` 原子写 + `load_json_guarded` 损坏隔离 + `threading.Lock` 写锁。

```jsonc
{
  "version": 1,
  "signals": {              // 规则层滚动统计，只累积不判断
    "msgCount": 42, "totalChars": 780,
    "voiceCount": 30, "typedCount": 12,
    "hourHistogram": {"22": 15}
  },
  "habits": {
    "reply_length": {
      "value": "回复要简短，先给结论，别铺垫",
      "evidence": 3,               // 证据累计
      "source": "user_feedback",   // user_feedback | statistical | llm
      "active": true               // evidence >= 2 才注入
    }
  }
}
```

### 三层学习

统一由 `AgentHost` 在轮次成功落库后交给 `agent/conversation_learning.py` 的后台线程处理，
覆盖桌面和主人 QQ 私聊，排除好友、群聊及子任务（已有"规则层先行"的先例
`capture_urls_from_message`），统一入口 `observe_turn()`，每层各自 try/except 静默失败。

**第一层 · 明确反馈（规则，+2 证据，一次即生效）**

用户直接说出口的风格要求，正则匹配 `_FEEDBACK_RULES`：

| 命中 | 维度 | 结论 |
|---|---|---|
| 太长了 / 说重点 / 别废话 | reply_length | 回复要简短，先给结论 |
| 详细点 / 展开说说 | reply_length | 可以详细展开 |
| 说人话 / 别这么正式 | tone | 口语化、别端着 |
| 别老问我 / 直接做 | autonomy | 少确认，能判断的直接做 |
| 列个清单 / 分点说 | structure | 用分点组织 |

不依赖 LLM——provider 挂了也照学。同一维度只取第一条命中，避免一句话里正反规则互相抵消。

**第二层 · 机械统计（规则，+1 证据）**

每轮更新 `signals`，样本量到 `MIN_SAMPLES_FOR_STATS = 20` 才下结论（前几轮就断言太草率）：

- 平均消息 < 20 字 → 倾向简短交流
- 语音占比 > 70% → 口语化、短句（语音用户听大段文字尤其痛苦）
- 某时段占比 ≥ 40% → 记录活跃时段

语音/打字来源：`submit_text`（语音入口）置 `_last_input_via_voice = True`，
`_send`（打字入口）置 `False`。不改 `_send_text` 签名。

**第三层 · LLM 归纳（+1 证据，要两次）**

独立提示词（**不复用** `_extraction_system_prompt`，那份是抽事实的），只问
"这轮用户展现了什么互动偏好"。复用 `ModelService.complete_chat`，20s 超时、静默失败。

### 证据机制（与事实记忆的核心区别）

```
明确反馈  +2 → 一次达标，立即生效
统计/LLM  +1 → 需两次独立命中
反例出现  -N → 归零即删除，让位给新结论
封顶 5      → 但仍可被推翻，否则老习惯永远改不动
超 12 条    → 淘汰证据最少且最旧的
```

"一次弱反例不翻盘、但会削弱到失效"是刻意设计：既不让噪声推翻已确立的习惯，
也不让过时的规则继续影响回复。

### 注入

```
角色 → 当前时间 → [对话习惯] → 长期记忆 → 当前上下文 → knowledge → pack
```

习惯是"怎么说话"，紧跟角色定义；记忆是"知道什么"，放后面。
只渲染 `active: true` 的条目——观察期的不该影响回复。段末带
"用户当前明确要求与此冲突时以当前为准"，避免旧习惯压过当下指令。

### UI 与开关

Web 管理后台的“记忆”页面提供“对话习惯”标签，
可查看、编辑和删除已学习的习惯。

开关 `conversationHabitsEnabled` **独立于** `autoMemoryEnabled`——
想要事实记忆但不想被揣摩性格是合理诉求。

## 新增文件

- `personai/memory/habits.py` — 存储、三层学习、证据机制、注入
- `tests/test_conversation_habits.py` — 单测
- 改动：`desktop/chat_panel.py`（学习入口 + 输入来源）、`prompt_builder.py`（注入）、
  Web 管理后台的记忆页面（管理 UI + 开关）

`data_manager.py` 无需改动：新文件在 `.personai/memory/` 下，备份/清空规则已覆盖。

## 验证

以下独立测试与验证脚本仅留本地，全新克隆不含这些文件；执行前提见 [开发规范](development-standards.md#6-按影响范围验证)。

```bash
uv run --locked python -m unittest tests.test_conversation_habits -v
uv run --locked python -m unittest discover -s personai -t . -p "test_*.py"
```

端到端：启动桌宠 → 说"以后回复短一点" → `conversation-habits.json` 出现
`reply_length` 且 `active: true` → 设置页"长期记忆"可见可删 → 下一轮回复明显变短。
