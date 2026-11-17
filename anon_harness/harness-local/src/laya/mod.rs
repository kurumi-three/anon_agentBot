//! Laya：本地决策模型（ModernBERT 主干 + 决策头），产物是 [`ModelRef::Decision`]。
//!
//! 一次前向答一道题：每个选项前面一个 `[MASK]` 槽位，取槽位隐藏状态打分，
//! 再在选项组内 softmax。三种题型（choice / score / noul）共用同一套权重。
//!
//! 契约是 [`DecisionModel::decide`](harness_api::model::DecisionModel::decide)：
//! 一段 state + 一组问题进，`Answers` 出。不可用时返回 `None`（调用方走规则层）。
//!
//! 与 Python 侧的差别只在"拼进模型"的细节，题目形状用契约层的 [`Question`] ——
//! 远端与本地两种后端不该各自定义"什么是问题"。

mod bundle;
mod encode;
mod head;

use std::path::{Path, PathBuf};

use candle_core::safetensors::MmapedSafetensors;
use candle_core::{DType, Device, Tensor};
use candle_nn::VarBuilder;
use candle_transformers::models::modernbert::ModernBert;
use harness_api::model::protocol::{Answer, Answers, OptionProbability, Question, Response};
use harness_api::model::{DecisionModel, Model, ModelRef};
use harness_api::provider::{LoadError, LoadSpec, Provider};
use serde::Deserialize;
use tokenizers::Tokenizer;

use self::bundle::{Bundle, Truncate};
use self::encode::Item;
use self::head::DecisionHead;
use crate::state::Slot;
use crate::weights;

/// 注册进提供商容器的静态实例。
pub static PROVIDER: LayaProvider = LayaProvider;

/// Laya 的提供商：`kind = "laya"`。
pub struct LayaProvider;

impl Provider for LayaProvider {
    fn kind(&self) -> &'static str {
        "laya"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        // encoder 配置有两种布局（`encoder_config.json` / `encoder/config.json`），
        // 交给 bundle 自己找，这里只校验确定存在的三件
        let dir = weights::required(
            spec,
            "laya",
            &[
                "rl_agent_config.json",
                "tokenizer.json",
                "model.safetensors",
            ],
        )?;
        let params: LayaParams = parse_params(spec)?;

        let model = Laya {
            label: format!("laya:{}", weights::dir_name(&dir)),
            dir,
            params,
            slot: Slot::new(),
        };

        Ok(ModelRef::Decision(Box::leak(Box::new(model))))
    }
}

/// `params` 段的形状（由本提供商解释）。
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase", default)]
struct LayaParams {
    /// 一次前向的 token 上限；缺省用 bundle 的 `max_len`。
    max_len: Option<usize>,
    /// state 超长时丢哪一头（`tail` / `head`）；缺省 `tail`。
    truncate: Option<String>,
}

impl LayaParams {
    fn truncate(&self) -> Result<Truncate, String> {
        match self.truncate.as_deref() {
            None => Ok(Truncate::Tail),
            Some(text) => Truncate::parse(text),
        }
    }
}

/// 装好的 Laya：目录 + 参数 + 异步加载槽位。
struct Laya {
    dir: PathBuf,
    label: String,
    params: LayaParams,
    slot: Slot<Runner>,
}

impl Model for Laya {
    fn name(&self) -> &'static str {
        "laya"
    }

    fn ready(&self) -> bool {
        self.slot.ready()
    }

    /// 预热：后台读 600 MB+ 权重。同步加载会让启动卡十几秒，不能这么干。
    fn prewarm(&self) {
        let dir = self.dir.clone();
        let params = self.params.clone();

        self.slot.spawn("laya", move || Runner::load(&dir, &params));
    }

    fn label(&self) -> String {
        match self.slot.error() {
            Some(error) => format!("{}（加载失败：{error}）", self.label),
            None => format!("{}（{}）", self.label, self.slot.status()),
        }
    }
}

impl DecisionModel for Laya {
    fn decide(&self, state: &str, questions: &[Question]) -> Option<Answers> {
        let runner = self.slot.get()?;

        match runner.decide(state, questions) {
            Ok(answers) => Some(answers),
            Err(error) => {
                log::warn!(target: "local", "laya 判定失败：{error}");

                None
            }
        }
    }
}

/// 加载后的推理态。
struct Runner {
    bundle: Bundle,
    tokenizer: Tokenizer,
    backbone: ModernBert,
    head: DecisionHead,
    device: Device,
}

impl Runner {
    fn load(dir: &Path, params: &LayaParams) -> Result<Self, String> {
        let tokenizer_path = dir.join("tokenizer.json");
        let tokenizer = Tokenizer::from_file(&tokenizer_path).map_err(|error| {
            format!("读不了 tokenizer（{}）：{error}", tokenizer_path.display())
        })?;

        let bundle = Bundle::load(dir, &tokenizer, params.max_len, params.truncate()?)?;

        let device = Device::Cpu;
        let weights_path = dir.join("model.safetensors");
        let weights = unsafe { MmapedSafetensors::new(&weights_path) }
            .map_err(|error| format!("读不了权重（{}）：{error}", weights_path.display()))?;

        // 权重里的主干键是 `encoder.*`（HF 的 ModernBertModel），candle 要 `model.*`
        let mut tensors = std::collections::HashMap::with_capacity(weights.tensors().len());
        for (name, _) in weights.tensors() {
            let tensor = weights
                .load(&name, &device)
                .map_err(|error| format!("加载张量 {name} 失败：{error}"))?;
            let renamed = match name.strip_prefix("encoder.") {
                Some(rest) => format!("model.{rest}"),
                None => name.clone(),
            };
            tensors.insert(renamed, tensor);
        }
        drop(weights);

        let vb = VarBuilder::from_tensors(tensors, DType::F32, &device);
        let backbone = ModernBert::load(vb.clone(), &bundle.encoder)
            .map_err(|error| format!("主干加载失败：{error}"))?;
        let head = DecisionHead::load(
            vb,
            bundle.encoder.hidden_size,
            bundle.head_layers,
            bundle.encoder.layer_norm_eps,
        )
        .map_err(|error| format!("决策头加载失败：{error}"))?;

        Ok(Self {
            bundle,
            tokenizer,
            backbone,
            head,
            device,
        })
    }

    /// 逐题判定；任一条失败就让整次调用失败（契约只有 `Option`，没有部分成功）。
    fn decide(&self, state: &str, questions: &[Question]) -> Result<Answers, String> {
        if questions.is_empty() {
            return Err("没有要判定的问题".to_string());
        }

        let responses = questions
            .iter()
            .map(|question| {
                let item = encode::build(&self.tokenizer, &self.bundle, state, question)?;
                let probabilities = self.forward(&item)?;

                Ok(Response::new(
                    question.id.clone(),
                    decode(&item, &probabilities),
                ))
            })
            .collect::<Result<Vec<_>, String>>()?;

        Ok(Answers::new(responses))
    }

    fn forward(&self, item: &Item) -> Result<Vec<f64>, String> {
        if item.markers.is_empty() {
            return Err("序列截断后没有剩下任何选项槽位".to_string());
        }

        let length = item.ids.len();
        let ids = Tensor::from_vec(item.ids.clone(), (1, length), &self.device)
            .map_err(|error| format!("建 ids 张量失败：{error}"))?;
        let mask = Tensor::ones((1, length), DType::U32, &self.device)
            .map_err(|error| format!("建 mask 张量失败：{error}"))?;

        let hidden = self
            .backbone
            .forward(&ids, &mask)
            .map_err(|error| format!("主干前向失败：{error}"))?;
        let hidden = self
            .head
            .forward(&hidden, item.qtype)
            .map_err(|error| format!("决策头前向失败：{error}"))?;

        let positions = Tensor::from_vec(
            item.markers
                .iter()
                .map(|value| *value as u32)
                .collect::<Vec<_>>(),
            (item.markers.len(),),
            &self.device,
        )
        .map_err(|error| format!("建 marker 张量失败：{error}"))?;
        let picked = hidden
            .index_select(&positions, 1)
            .map_err(|error| format!("取 marker 失败：{error}"))?;
        let logits = self
            .head
            .score(&picked)
            .map_err(|error| format!("打分失败：{error}"))?;

        let temperature = self.bundle.temperature_for(item.qtype, item.labels.len());
        let probabilities = head::probabilities(&logits, temperature)
            .map_err(|error| format!("softmax 失败：{error}"))?;

        probabilities
            .to_vec1::<f32>()
            .map(|values| values.into_iter().map(f64::from).collect())
            .map_err(|error| format!("读概率失败：{error}"))
    }
}

/// 概率 → 契约层的答案。
fn decode(item: &Item, probabilities: &[f64]) -> Answer {
    match item.kind {
        encode::Kind::Choice => {
            let best = argmax(probabilities);
            let choice = item.labels.get(best).cloned().unwrap_or_default();

            Answer::Choice {
                choice,
                probabilities: distribution(&item.labels, probabilities),
                confidence: normalized_confidence(probabilities) as f32,
            }
        }
        encode::Kind::Score => {
            let score: f64 = probabilities
                .iter()
                .enumerate()
                .map(|(index, probability)| index as f64 * probability)
                .sum();

            Answer::Score {
                score: score as f32,
                probabilities: distribution(&item.labels, probabilities),
                confidence: normalized_confidence(probabilities) as f32,
            }
        }
        encode::Kind::Noul => {
            let yes = probabilities.get(1).copied().unwrap_or(0.0);

            Answer::Noul {
                noul: yes as f32,
                confidence: yes.max(1.0 - yes) as f32,
            }
        }
    }
}

fn distribution(labels: &[String], probabilities: &[f64]) -> Vec<OptionProbability> {
    labels
        .iter()
        .cloned()
        .zip(probabilities.iter().copied())
        .map(|(option, probability)| OptionProbability::new(option, probability as f32))
        .collect()
}

fn argmax(values: &[f64]) -> usize {
    let mut best = 0usize;

    for (index, value) in values.iter().enumerate() {
        if *value > values[best] {
            best = index;
        }
    }

    best
}

/// `1 − 归一化熵`：与 Python 侧的 `confidence_from_probs` 同义。
fn normalized_confidence(probabilities: &[f64]) -> f64 {
    if probabilities.len() < 2 {
        return 1.0;
    }

    let entropy: f64 = probabilities
        .iter()
        .filter(|value| **value > 0.0)
        .map(|value| -value * value.ln())
        .sum();
    let max_entropy = (probabilities.len() as f64).ln();

    1.0 - entropy / max_entropy
}

/// `LoadSpec.params` → 强类型；空串视为全用默认值。
fn parse_params(spec: &LoadSpec) -> Result<LayaParams, LoadError> {
    if !spec.has_params() {
        return Ok(LayaParams::default());
    }

    serde_json::from_str(&spec.params).map_err(|error| LoadError::Params {
        reason: error.to_string(),
    })
}
