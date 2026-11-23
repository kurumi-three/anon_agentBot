# 语音唤醒优化：拼音模糊匹配 + KWS 声学唤醒

## 2026-09-09 更新：文字输入隔离与后台音频转换

本节补充当前实现，后面的章节保留早期方案的演进背景。

- 打字发送后停止当前录音/识别、待执行的监听定时器和语音合并缓冲。
  回复结束、TTS 结束及工具确认轮询不会自动重新开麦；点击麦克风解除文字输入状态。
  这是本次运行的状态，不会改写全局常驻监听配置。
- 只有语音发起的回复才开启免唤醒续聊窗口。自动朗读回复是独立设置，仍可保留。
- 朗读期间只在声学唤醒可用时监听。唤醒词无法编译或模型加载、解码失败时会暂停麦克风。朗读结束后恢复常驻监听，并按配置使用声学唤醒或转写后的文本匹配。
- KWS 音频约每 200ms 合批，主线程只投递字节和格式信息；格式转换、重采样、
  numpy 转换和 KWS 解码由已有后台工作线程执行，不在后台访问 Qt 音频对象。
- 原有队列最多保留 6 批；满时丢弃较旧待处理批次，避免无限积压。过载时可能影响
  唤醒连续性，不能将其理解成完全无损。停止标记也在解码循环内检查。
- 合批降低投递频率，并不减少总音频量；此次也没有把所有 VAD/音频工作移出主线程。

相关性能记录、测试范围和资源日志口径见
[性能与资源诊断](performance-and-diagnostics.md)。

## 背景问题

原实现的三个痛点：

1. **同音字漏唤醒**：ASR 把「小喵」转成 小猫/小苗/小妙 就错过，paraformer 不认识自定义词
2. **环境人声全量识别**：不管有没有唤醒词，每段声音都跑 ASR——CPU 白烧，云端还有隐私和费用问题
3. **能量 VAD 误触发**：电视声、键盘声都会让它开录

## 解决方案（两步走）

### 第一步：拼音模糊匹配（已完成）

`extract_wake_command` 加拼音模糊匹配——用 pypinyin 把识别文本和唤醒词都转拼音再比对：

- 「小猫/小苗/小妙」的拼音 `xiaomiao` 与「小喵」的 `xiaomiao` 编辑距离 ≤1 → 唤醒成功
- 「小明」`xiaoming` 距离 2 → 拒绝（防误唤醒）
- 纯函数，易测试（6 个新单测全过）
- 本地/云端 ASR 后端都受益

**新增测试**：
- `test_fuzzy_wakes_on_homophones` — 小猫/小苗/小妙都能唤醒
- `test_fuzzy_wake_word_only_becomes_check_in` — 只说「小猫」→ 视为打招呼
- `test_fuzzy_rejects_distant_words` — 小明/今天天气 等距离远的词不误唤醒
- `test_fuzzy_matches_longer_wake_word` — 悠小猫 能匹配「悠小喵」

### 第二步：KWS 声学唤醒（已完成）

常驻监听链路改成 **silero VAD → KWS 持续侦听 → 命中唤醒词才录命令句 → ASR 只识别命令句**。

#### 技术选型

**sherpa-onnx KeywordSpotter** + `zipformer-wenetspeech-3.3M` 中文模型：
- 关键词用**拼音在运行时指定**（`x iǎo m iāo @小喵`），改词不用重训模型
- 流式、离线、CPU 便宜（每 chunk 几毫秒）
- 模型 ~15MB（int8 量化），已有依赖 `sherpa_onnx 1.13.4` 自带 `KeywordSpotter`

#### 工作方式

1. **常驻监听启动时**：
   - 读取唤醒词配置 → pypinyin 转拼音 → 生成 keywords 文件
   - 构建 `KeywordSpotter` 并创建流（失败静默回退旧链路）

2. **音频捕获循环**：
   - 每个 chunk 先喂给 KWS；**未命中唤醒词 → 不积累音频**
   - 命中唤醒词 → 切换到录命令句状态，开始积累音频
   - 命令句用沉默断句 → 发给 ASR 识别

3. **唤醒确认传递**：
   - KWS 命中后设 `last_cycle_wake_confirmed = True`
   - 语音流程（`desktop/voice_flow.py`）读该标志 → 跳过文本匹配门槛（唤醒词音频已不在 ASR 输入里）
   - 只说唤醒词后沉默 → 视为打招呼（`你在吗？`），不当识别失败

#### 安全性与降级

- **模型缺失/配置关闭 → 静默回退旧链路**（全量 ASR + 拼音文本匹配）
- **KWS 解码崩溃 → 本轮回退，不中断监听**
- **无效音节跳过**：含模型 tokens 表不认识的音节的唤醒词自动跳过并记日志
- **一个词都编不出来 → 回退旧链路**

#### 配置项（`.personai/app-config.json`）

```json
{
  "speechKwsEnabled": true,  // 默认 true；关掉回退旧链路
  "speechKwsThreshold": 0.55,  // 命中阈值 0.05-0.9，默认 0.55（越高越不易误唤醒）
  "speechKwsModelPath": "path/to/model",  // 可选，不填用默认模型
  "speechWakeWords": ["小喵", "悠小喵"],  // 唤醒词列表
  "speechWakeWordRequired": true,  // 是否必须唤醒词
  "speechFollowupSeconds": 8  // 免唤醒续聊窗口，0 = 每句都要唤醒
}
```

### 第三步：挡住外界环境音（已完成）

用户反馈「不只录我的，对外界声音也很敏感」。根因是**续聊窗口会整个摘掉 KWS 门**：
桌宠回一句就开 12 秒裸监听，期间任何越过能量门的声音（电视、旁人说话、关门）
都会直接进 ASR。叠加两个放大器：每次开麦把噪声底重置为 0，以及单帧能量越门即开录。

改法：

1. **续聊不再摘门**。`skip_wake_gate` 语义从「不架 KWS」改成「额外打开近讲能量门」，
   常驻监听任何时候都挂着 KWS。远场声音过不了近讲门，用户接话也不用再喊名字。
2. **近讲门更严**（`ungated_onset`）：取 `噪声底×4` 与绝对下限 `0.05` 的较大者，
   远处电视/旁人通常达不到，近讲人声可以。
3. **起说要确认**（`confirm_voice_onset`）：能量须连续超门 0.16s（续聊 0.28s）才算开口。
   键盘、关门是瞬时尖峰，会被挡掉；确认前的音频缓存在 `_onset_buf`，确认后补回，句首不丢字。
4. **噪声底跨轮保留**，并给 `0.012` 先验，开麦第一帧不再从 0 起算。
5. `VAD_ONSET_OVER_NOISE` 2.0 → 2.5，KWS 门槛默认 0.45 → 0.55，续聊窗口 12s → 8s。

`ungated_vad_open` 属性替代了聊天面板语音流程里几处对 `kws_armed` 的判断（现在在 `desktop/voice_flow.py`）——续聊现在也带门，
再用 `kws_armed` 会让 TTS 收尾、待确认问答每次都白重启一轮监听。朗读期间近讲门强制关闭，
否则扬声器里桌宠自己的声音会自我打断。

**新增测试**：`UngatedVadTests`（6 个：门高于常规门、绝对下限、跟随噪声底、
尖峰不开录、持续人声开录、超长块回算）、`FollowupGateTests.test_skip_wake_gate_still_arms_kws`、
`KwsAsyncArmTests.test_gate_ignores_ambient_audio_without_wake`。

#### 新增代码

**`personai/speech/speech_input.py`**：
- `resolve_kws_model_dir()` — 定位模型目录，缺失时返回 None
- `_kws_model_files()` — 按前缀找 encoder/decoder/joiner（优先 int8）
- `_wake_word_to_kws_line()` — 「小喵」→ `"x iǎo m iāo @小喵"`
- `build_kws_keywords_file()` — 编译唤醒词列表成 keywords 文件
- `_load_kws_spotter()` — 构建/复用 KeywordSpotter（同配置复用）
- `_arm_kws()` — 常驻监听启动时初始化 KWS
- `_feed_kws()` — 喂音频给 KWS，命中后切换到录命令句状态
- `_fail_or_checkin()` — KWS 已确认但没听到命令 → 打招呼
- `_read_available()` — 主循环：KWS armed 且未命中 → 只喂 KWS 不积累音频
- `_on_worker_failed()` — KWS 确认后识别失败 → 打招呼

**`personai/desktop/chat_panel.py`**（2026-11-07 起这段逻辑在 `desktop/voice_flow.py`）：
- 读 `speech_input.last_cycle_wake_confirmed` → KWS 已确认时跳过文本门槛

**新增测试**：
- `test_speech_input.KwsKeywordTests` — 拼音编译逻辑（3 个）
- `test_speech_input.KwsSmokeTests` — 真模型冒烟（1 个，模型未下载时跳过）

**总计新增测试**：10 个（6 拼音模糊 + 4 KWS），已有 14 个测试保持绿灯。

## 验证步骤

以下独立测试与验证脚本仅留本地，全新克隆不含这些文件；执行前提见 [开发规范](development-standards.md#6-按影响范围验证)。

1. **拼音模糊匹配**（零新依赖，立刻可用）：
   ```bash
   uv run --locked python -m unittest tests.test_speech_input.WakeWordTests -v
   ```

2. **KWS 声学唤醒**（需下载模型）：
   - 模型已下载到 `.personai/speech-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/`
   - 运行冒烟测试：
     ```bash
     uv run --locked python -m unittest tests.test_speech_input.KwsSmokeTests -v
     ```
   - 主程序验证：重启应用 → 常驻监听 → 只说「小喵」或同音字 → 观察日志 `KWS 命中唤醒词`

## 效果

- **唤醒率提升**：同音字不再漏，声学判定比文本匹配更准
- **CPU 节省**：环境音不再跑完整 ASR，只跑轻量 KWS（3.3M vs 200M+）
- **隐私改善**：未唤醒的环境音不进 ASR 后端
- **体验优化**：只说唤醒词 → 「你在吗？」，不再当识别失败
- **零回归**：模型缺失/配置关闭时自动回退旧链路

## 文件清单

- 修改：`personai/speech/speech_input.py`（+206 行）、`personai/desktop/chat_panel.py`（+10 行）
- 修改：`tests/test_speech_input.py`（+10 个测试）
- 新增：`docs/speech-wake-optimization.md`（本文档）
- 资源：`.personai/speech-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/`（15MB，用户首次启用时自动下载或手动下载）

---

# 2026-08 实测调校：从「要喊才醒」到「说完能接着说」

前一轮修「唤醒太敏感」时（`b028edc`）一次动了两个变量，其中一个改过头了。
这次先用 `tools/diagnose_wake.py` 量了真实数据再动手，不再靠猜。

## 诊断工具

```
uv run --locked python tools\diagnose_wake.py [--seconds 25]
```

用**与桌宠完全相同**的格式协商录音，输出三段：默认输入设备、音量 RMS 分布、
以及同一段录音在 8 个 KWS 阈值上分别的命中情况。只在本机计算，不保存音频。

## 实测数据（G30 USB 耳麦，25 秒，正常音量说 16 次唤醒词）

| 阈值 | 命中数 |
|---|---|
| 0.15 – 0.45 | **16 / 16** |
| 0.55（旧默认） | 5 / 16 |
| 0.65 | 2 / 16 |

RMS：峰值 0.1682，95 分位 **0.0489**，中位 0.0141，最低 0.0004。

## 两处结论

**1. KWS 阈值 0.55 → 0.45**

0.55 只认出 31% 的唤醒词，正是「要很大声才能唤醒」。0.45 全中，再往下调没有收益，
只会增加误触发风险。挡外界噪音的是近讲能量门，与此阈值无关，所以调回来是安全的。

**2. 近讲门的隐藏下限（真 bug）**

`ungated_onset` 原本写成：

```python
floor = max(noise_floor, VAD_NOISE_FLOOR_PRIOR)   # >= 0.012
return max(base_onset, floor * 4.0, VAD_UNGATED_MIN_ONSET)   # >= 0.048
```

噪声底先验的作用本是「还没学到房间底噪时兜底」，但 `max()` 让它变成了永久下限：
无论房间多安静、无论怎么配，续聊门都不可能低于 **0.048**。

对 95 分位只有 0.0489 的麦克风，这意味着续聊窗口**基本进不去**——表现就是
「说完话想接着说，还得再叫一遍唤醒词」。

改法：先验不得高于用户设定的绝对下限，但**实测到的**噪声底照常抬门。

```python
prior = min(VAD_NOISE_FLOOR_PRIOR, min_onset / VAD_UNGATED_ONSET_OVER_NOISE)
floor = max(noise_floor, prior)
return max(base_onset, floor * VAD_UNGATED_ONSET_OVER_NOISE, min_onset)
```

实际效果（`speechNearTalkThreshold = 0.03`）：

| 实测噪声底 | 改前 | 改后 |
|---|---|---|
| 0.003 | 0.0500 | **0.0300** |
| 0.008 | 0.0500 | 0.0320 |
| 0.012 | 0.0500 | 0.0480 |
| 0.030（吵） | 0.1200 | 0.1200 ← 防护未减 |

## 采集链路看门狗（睡眠唤醒后不再变哑巴）

电脑睡眠时进程被冻结，本身不是问题；问题在**醒来之后**：USB 声卡重枚举、
耳机被拔、驱动重置都会让 `readyRead` 不再触发，而修复前：

- 没有连 `QAudioSource.stateChanged`，也没有连错误信号
- `_check_endpoint` 在常驻模式下第一行就 `return`，没有任何兜底
- `_recording` 永远停在 `True`，`chat_panel` 以为还在听

结果是「桌宠看着在运行，其实已经聋了，且永远不会自愈」，只能手动重启。

两道防线：

1. **设备错误信号** — `stateChanged` 里检查 `QAudio.Error`，非 `NoError` 即重连。
   主动 stop 期间用 `_stopping` 标记跳过，免得把自己的停止当成掉线。
2. **停摆看门狗** — 常驻监听时超过 `AUDIO_STALL_SECONDS = 10` 收不到任何音频块即判定
   链路已死。麦克风即使在安静房间也持续吐数据（静音也是数据），所以「完全收不到」
   只可能是设备没了。

两者都走 `_handle_link_lost()` → `cancel()` + `failed` 信号，
由 `chat_panel._on_speech_failed` 既有的 `_schedule_always_listening(800)` 分支重新拉起。

## 参数速查

| 键 | 现值 | 说明 |
|---|---|---|
| `speechKwsThreshold` | 0.45 | 唤醒词声学门槛。设置页可改 |
| `speechNearTalkThreshold` | 0.03 | 续聊近讲门绝对下限。**新增**，仅配置文件 |
| `speechFollowupSeconds` | 45 | 免唤醒续聊窗口；每轮对话续期。仅配置文件 |

后两个还没做进设置页。

## 相关

- `tools/diagnose_wake.py` — 诊断工具
- `tests/test_speech_input.py` — `UngatedVadTests` / `AudioLinkWatchdogTests`
