//! Qwen3-0.6B：GGUF 量化权重 + ChatML 模板 + 本地采样 → [`LlmModel`]。
//!
//! 与 llama-server 那条路的区别只有一个：**推理在本进程里跑**。传输层、HTTP、
//! 子进程管理都不存在，`encode` 产出的是渲染好的 prompt 而不是 JSON 请求体。
//!
//! 工具调用：本地 0.6B 模型没有 function calling 能力，工具清单**不参与渲染**。
//! 这不是静默丢弃 —— 工具清单不是上下文消息，忽略不会损坏对话；但会打一条
//! `warn`，且 `Message` 里真的出现 `tool_calls` / `tool_call_id` 时仍然报错。

mod sampler;
mod template;

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use candle_core::quantized::gguf_file;
use candle_core::{Device, Tensor};
use candle_transformers::models::quantized_qwen3::ModelWeights;
use harness_api::agent::Usage;
use harness_api::context::Message;
use harness_api::model::{Delta, Fatal, LlmModel, Model, ModelRef, Reply};
use harness_api::provider::{LoadError, LoadSpec, Provider};
use harness_api::tool::Tool;
use serde::Deserialize;
use tokenizers::Tokenizer;

use self::sampler::{Sampler, Sampling};
use crate::state::Slot;
use crate::weights;

/// 注册进提供商容器的静态实例。
pub static PROVIDER: Qwen3Provider = Qwen3Provider;

/// Qwen3 的提供商：`kind = "qwen3-local"`（与 llama-server 那条 `llama` 区分）。
pub struct Qwen3Provider;

impl Provider for Qwen3Provider {
    fn kind(&self) -> &'static str {
        "qwen3-local"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        // 分词器与权重都要；GGUF 文件具体是哪个由参数决定（目录里可以有多个）
        let dir = weights::required(spec, "qwen3-local", &["tokenizer.json"])?;
        let params: Qwen3Params = parse_params(spec)?;
        let gguf = resolve_gguf(&dir, params.model.as_deref())?;

        let model = Qwen3 {
            label: format!("qwen3-local:{}", weights::dir_name(&gguf)),
            dir,
            gguf,
            params,
            slot: Slot::new(),
        };

        Ok(ModelRef::Llm(Box::leak(Box::new(model))))
    }
}

/// `params` 段的形状（由本提供商解释）。
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
struct Qwen3Params {
    /// GGUF 文件名（相对 `dir`）或绝对路径；缺省在 `dir` 里找唯一一个 `.gguf`。
    model: Option<String>,
    /// 上下文上限（prompt + 生成）；缺省 [`DEFAULT_CONTEXT`]。
    context: Option<usize>,
    /// 单次生成的 token 上限；缺省 [`DEFAULT_MAX_TOKENS`]。
    max_tokens: Option<usize>,
    /// 是否打开思考模式；缺省关闭。
    thinking: bool,
    /// 采样温度；缺省 [`DEFAULT_TEMPERATURE`]。
    temperature: Option<f64>,
    /// 核采样阈值；缺省 [`DEFAULT_TOP_P`]。
    top_p: Option<f64>,
    /// top-k；缺省 [`DEFAULT_TOP_K`]。
    top_k: Option<usize>,
    /// 重复惩罚；缺省 [`DEFAULT_REPETITION_PENALTY`]。
    repetition_penalty: Option<f32>,
    /// 随机种子；缺省按时间取。
    seed: Option<u64>,
}

/// 默认上下文上限：0.6B 的权重支持 40k，但 CPU 上 4k 已经够一次对话。
pub const DEFAULT_CONTEXT: usize = 4096;
/// 默认单次生成上限。
pub const DEFAULT_MAX_TOKENS: usize = 512;
/// 默认温度：0.6B 小模型再高就开始编。
pub const DEFAULT_TEMPERATURE: f64 = 0.7;
/// 默认核采样阈值。
pub const DEFAULT_TOP_P: f64 = 0.9;
/// 默认 top-k（与 qwen3 探针一致）。
pub const DEFAULT_TOP_K: usize = 40;
/// 默认重复惩罚。
pub const DEFAULT_REPETITION_PENALTY: f32 = 1.1;

/// 装好的 Qwen3：目录 + 权重路径 + 参数 + 异步加载槽位。
struct Qwen3 {
    dir: PathBuf,
    gguf: PathBuf,
    label: String,
    params: Qwen3Params,
    slot: Slot<Runner>,
}

impl Qwen3 {
    /// 一次生成的采样参数。
    fn sampling(&self) -> Sampling {
        Sampling {
            temperature: self.params.temperature.unwrap_or(DEFAULT_TEMPERATURE),
            top_p: self.params.top_p.unwrap_or(DEFAULT_TOP_P),
            top_k: self.params.top_k.unwrap_or(DEFAULT_TOP_K),
            repetition_penalty: self
                .params
                .repetition_penalty
                .unwrap_or(DEFAULT_REPETITION_PENALTY),
            seed: self.params.seed.unwrap_or(0),
        }
    }

    fn max_tokens(&self) -> usize {
        self.params.max_tokens.unwrap_or(DEFAULT_MAX_TOKENS)
    }

    fn context(&self) -> usize {
        self.params.context.unwrap_or(DEFAULT_CONTEXT)
    }
}

impl Model for Qwen3 {
    fn name(&self) -> &'static str {
        "qwen3-local"
    }

    fn ready(&self) -> bool {
        self.slot.ready()
    }

    /// 预热：后台读 GGUF（600 MB 级），不能卡启动。
    fn prewarm(&self) {
        let dir = self.dir.clone();
        let gguf = self.gguf.clone();

        self.slot
            .spawn("qwen3-local", move || Runner::load(&dir, &gguf));
    }

    fn label(&self) -> String {
        match self.slot.error() {
            Some(error) => format!("{}（加载失败：{error}）", self.label),
            None => format!("{}（{}）", self.label, self.slot.status()),
        }
    }
}

impl LlmModel for Qwen3 {
    fn is_live(&self) -> bool {
        true
    }

    /// 本地后端的"请求体"是渲染好的 ChatML prompt —— 可读、可复现、可直接调试。
    fn encode(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<String, Fatal> {
        if !tools.is_empty() {
            log::debug!(
                target: "local",
                "qwen3-local 不渲染工具清单（{} 个）",
                tools.len(),
            );
        }

        template::render(messages, self.params.thinking)
    }

    /// 本地后端的"响应体"就是生成出来的文本。
    fn decode(&self, body: &str) -> Result<Reply, String> {
        let (reasoning, text) = template::split(body);

        Ok(Reply {
            text,
            reasoning,
            tool_calls: Vec::new(),
            usage: None,
            finish_reason: Some(String::from("stop")),
        })
    }

    fn complete(&self, messages: &[Message], tools: &[&'static dyn Tool]) -> Result<Reply, String> {
        self.generate(messages, tools, &mut |_| {})
    }

    fn stream(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<Reply, String> {
        self.generate(messages, tools, on_delta)
    }
}

impl Qwen3 {
    /// 生成：prefill → 逐 token 采样 → 增量回调。
    fn generate(
        &self,
        messages: &[Message],
        tools: &[&'static dyn Tool],
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<Reply, String> {
        let runner = self
            .slot
            .get()
            .ok_or_else(|| "本地 qwen3 模型尚未加载完成（等待预热）".to_string())?;

        let prompt = self
            .encode(messages, tools)
            .map_err(|fatal| fatal.to_string())?;
        let prompt_ids = runner
            .tokenizer
            .encode(prompt.as_str(), false)
            .map_err(|error| format!("分词失败：{error}"))?
            .get_ids()
            .to_vec();

        // 超长直接报出来，不静默截断 ChatML（截掉的可能是开头的 system）
        if prompt_ids.len() + self.max_tokens() > self.context() {
            return Err(format!(
                "上下文超出上限：prompt {} + 生成上限 {} > {}（调大 params.context 或缩短输入）",
                prompt_ids.len(),
                self.max_tokens(),
                self.context(),
            ));
        }

        let sampling = self.sampling();
        let mut sampler = Sampler::new(sampling.seed);
        let device = Device::Cpu;

        // 推理串行化：KV cache 是模型内的可变状态，同一实例不能并发跑
        let mut weights = runner.weights.lock().unwrap();
        weights.clear_kv_cache();

        let input = Tensor::new(prompt_ids.as_slice(), &device)
            .and_then(|tensor| tensor.unsqueeze(0))
            .map_err(|error| format!("建 prompt 张量失败：{error}"))?;
        let mut logits = weights
            .forward(&input, 0)
            .and_then(|tensor| tensor.squeeze(0))
            .and_then(|tensor| tensor.to_vec1::<f32>())
            .map_err(|error| format!("prefill 失败：{error}"))?;

        // 重复惩罚只看最近一段：更早的 token 对当前词的影响可以忽略
        let mut history: Vec<u32> = prompt_ids[prompt_ids.len().saturating_sub(256)..].to_vec();
        let mut generated: Vec<u32> = Vec::new();
        let mut shown = String::new();
        let mut text = String::new();
        let mut reasoning = String::new();
        // thinking 开启时 `</think>` 之前的内容先攒着，遇到结束标记再一次性发出
        let mut pending = String::new();
        let mut body = !self.params.thinking;
        let mut finish_reason = "stop";

        for offset in (prompt_ids.len()..).take(self.max_tokens()) {
            let token = sampler.sample(&logits, &history, &sampling);

            if token == runner.eos || Some(token) == runner.im_end {
                break;
            }

            generated.push(token);
            history.push(token);

            if history.len() > 512 {
                history.remove(0);
            }

            // 增量文本：整体 decode 后与上次比较，避免把一个多字节字符拆成两半
            if let Ok(full) = runner.tokenizer.decode(&generated, true)
                && full.len() > shown.len()
                && full.starts_with(&shown)
            {
                let piece = full[shown.len()..].to_string();
                shown = full;

                dispatch(
                    piece,
                    &mut body,
                    &mut text,
                    &mut reasoning,
                    &mut pending,
                    on_delta,
                );
            }

            let input = Tensor::new(&[token], &device)
                .and_then(|tensor| tensor.unsqueeze(0))
                .map_err(|error| format!("建 token 张量失败：{error}"))?;
            logits = weights
                .forward(&input, offset)
                .and_then(|tensor| tensor.squeeze(0))
                .and_then(|tensor| tensor.to_vec1::<f32>())
                .map_err(|error| format!("前向失败：{error}"))?;

            if generated.len() >= self.max_tokens() {
                finish_reason = "length";
            }
        }

        // 思考没闭合（模型没按模板输出）：攒下的内容当正文，不吞掉
        if !body && !pending.is_empty() {
            text.push_str(&pending);
            on_delta(Delta::Text(pending));
        }

        let prompt_tokens = prompt_ids.len() as u32;
        let completion_tokens = generated.len() as u32;

        Ok(Reply {
            text,
            reasoning: if reasoning.is_empty() {
                None
            } else {
                Some(reasoning)
            },
            tool_calls: Vec::new(),
            usage: Some(Usage::new(
                prompt_tokens,
                completion_tokens,
                prompt_tokens + completion_tokens,
            )),
            finish_reason: Some(finish_reason.to_string()),
        })
    }
}

/// 一段增量文本按"是否在思考段"分发出去。
///
/// `body` 为真表示已经进入正文；thinking 关闭时一开始就是 `true`。
fn dispatch(
    piece: String,
    body: &mut bool,
    text: &mut String,
    reasoning: &mut String,
    pending: &mut String,
    on_delta: &mut dyn FnMut(Delta),
) {
    if *body {
        text.push_str(&piece);
        on_delta(Delta::Text(piece));

        return;
    }

    pending.push_str(&piece);

    let Some(position) = pending.find("</think>") else {
        return;
    };

    let head = pending[..position].to_string();
    let tail = pending[position + "</think>".len()..]
        .trim_start_matches('\n')
        .to_string();
    *body = true;
    pending.clear();

    let thought = head
        .strip_prefix("<think>")
        .unwrap_or(&head)
        .trim_matches('\n');
    if !thought.is_empty() {
        reasoning.push_str(thought);
        on_delta(Delta::Reasoning(thought.to_string()));
    }

    if !tail.is_empty() {
        text.push_str(&tail);
        on_delta(Delta::Text(tail));
    }
}

/// 加载后的推理态。
struct Runner {
    tokenizer: Tokenizer,
    weights: Mutex<ModelWeights>,
    eos: u32,
    im_end: Option<u32>,
}

impl Runner {
    fn load(dir: &Path, gguf: &Path) -> Result<Self, String> {
        let tokenizer_path = dir.join("tokenizer.json");
        let tokenizer = Tokenizer::from_file(&tokenizer_path).map_err(|error| {
            format!("读不了 tokenizer（{}）：{error}", tokenizer_path.display())
        })?;

        let mut file = std::fs::File::open(gguf)
            .map_err(|error| format!("读不了权重（{}）：{error}", gguf.display()))?;
        let content = gguf_file::Content::read(&mut file)
            .map_err(|error| format!("GGUF 头解析失败：{error}"))?;
        let weights = ModelWeights::from_gguf(content, &mut file, &Device::Cpu)
            .map_err(|error| format!("GGUF 权重加载失败：{error}"))?;

        // 结束标记：ChatML 的 `<|im_end|>` 与词表自带的 eos
        let im_end = tokenizer.token_to_id("<|im_end|>");
        let eos = char_to_id(&tokenizer, "<|endoftext|>")
            .or(im_end)
            .ok_or("tokenizer 里找不到 <|im_end|> / <|endoftext|>")?;

        Ok(Self {
            tokenizer,
            weights: Mutex::new(weights),
            eos,
            im_end,
        })
    }
}

/// 在词表里找特殊 token 的 id。
fn char_to_id(tokenizer: &Tokenizer, text: &str) -> Option<u32> {
    tokenizer.token_to_id(text)
}

/// GGUF 路径：显式给了就用它（相对 `dir` 解析），没给就在目录里找唯一一个 `.gguf`。
fn resolve_gguf(dir: &Path, model: Option<&str>) -> Result<PathBuf, LoadError> {
    let Some(model) = model.map(str::trim).filter(|value| !value.is_empty()) else {
        return find_single_gguf(dir);
    };

    let candidate = Path::new(model);
    let path = if candidate.is_absolute() {
        candidate.to_path_buf()
    } else {
        dir.join(candidate)
    };

    if !path.is_file() {
        return Err(LoadError::Backend {
            kind: "qwen3-local".to_string(),
            reason: format!("找不到权重：{}", path.display()),
        });
    }

    Ok(path)
}

/// 在目录里找唯一一个 `.gguf`；多个时报错而不是随便挑。
fn find_single_gguf(dir: &Path) -> Result<PathBuf, LoadError> {
    let entries = std::fs::read_dir(dir).map_err(|error| LoadError::Backend {
        kind: "qwen3-local".to_string(),
        reason: format!("读不了模型目录（{}）：{error}", dir.display()),
    })?;

    let mut found: Vec<PathBuf> = entries
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.extension()
                .is_some_and(|extension| extension.eq_ignore_ascii_case("gguf"))
        })
        .collect();

    match found.len() {
        0 => Err(LoadError::Backend {
            kind: "qwen3-local".to_string(),
            reason: format!("模型目录里没有 .gguf 文件：{}", dir.display()),
        }),
        1 => Ok(found.remove(0)),
        count => Err(LoadError::Backend {
            kind: "qwen3-local".to_string(),
            reason: format!(
                "模型目录里有 {count} 个 .gguf，请在 params.model 里指定一个（{}）",
                dir.display()
            ),
        }),
    }
}

/// `LoadSpec.params` → 强类型；空串视为全用默认值。
fn parse_params(spec: &LoadSpec) -> Result<Qwen3Params, LoadError> {
    if !spec.has_params() {
        return Ok(Qwen3Params::default());
    }

    serde_json::from_str(&spec.params).map_err(|error| LoadError::Params {
        reason: error.to_string(),
    })
}
