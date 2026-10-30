//! jev 判别模型后端：进程内加载 DeBERTa-v3 权重并推理。
//!
//! 模型目录（`open-jev-deberta-v3-large/`）里各文件的用途：
//!
//! | 文件 | 用途 |
//! | --- | --- |
//! | `config.json` | HF 架构参数（24 层 / hidden 1024 / 16 头 / vocab 128100）→ `DebertaV2Config` |
//! | `open_jev_config.json` | 模型自己的参数：`pool` / `temperature` / `max_state_tokens` / `max_len` |
//! | `tokenizer.json` | 分词器（配 `spm.model`、`added_tokens.json` 使用） |
//! | `model.safetensors` | 主干权重（1.7 GB） |
//! | `head.safetensors` | 决策头权重（12.6 MB），键名 `0.*` 与 `2.*` |
//!
//! # 我们写什么、不写什么
//!
//! 张量运算与 **DeBERTa-v3 架构**（disentangled attention、relative position buckets、
//! `share_att_key`、`p2c`/`c2p` 三分量）由 `candle-transformers` 提供：那是通用架构，
//! 重写一遍只会多一份要跟上游维护的副本，而且抄错是**静默掉精度**，不是崩溃。
//!
//! **本模块写的是这个模型特有的部分**：输入拼装（[`collator`]）、span pooling、
//! 决策头、temperature softmax 与 readout。
//!
//! # 前向形状
//!
//! ```text
//! (1, L) input_ids ─▶ DebertaV2Model ─▶ (1, L, 1024) hidden
//!   按 seg 分段平均 ─▶ (Qm*Om + Qm, 1024)
//!   取 [问题均值 q, 选项均值 g, q*g] 拼接 ─▶ (Qm, Om, 3H)
//!   ─▶ Linear(3H→H) ─▶ gelu ─▶ Linear(H→1) ─▶ (Qm, Om) logits
//!   ─▶ 除以 temperature ─▶ 逐问题 softmax ─▶ 概率
//! ```

pub mod collator;

use std::cmp::Ordering;
use std::path::{Path, PathBuf};

use candle::{DType, Device, Tensor};
use candle_nn::{Linear, Module, VarBuilder, linear, ops::softmax};
use candle_transformers::models::debertav2::{Config as DebertaConfig, DebertaV2Model};
use harness_api::model::protocol::{
    Answer, Answers, OptionProbability, Question, QuestionKind, Response,
};
use harness_api::model::{DecisionModel, Model, ModelRef};
use serde::Deserialize;

use harness_api::provider::{LoadError, LoadSpec, Provider};

use self::collator::{Collator, Encoded, options_of};

/// 加载与推理的失败原因。
#[derive(Debug)]
pub enum JevError {
    /// 模型自带的某个文件缺失。
    MissingFile { path: PathBuf },
    /// `config.json` 或 `open_jev_config.json` 读不了 / 字段不对。
    Config { path: PathBuf, reason: String },
    /// 分词器加载失败。
    Tokenizer { path: PathBuf, reason: String },
    /// 分词器里没有模型要求的特殊标记。
    MissingToken { name: &'static str, path: PathBuf },
    /// 权重读不了（缺失、格式不对、损坏）。
    Weights { path: PathBuf, reason: String },
    /// 池化方式不是本模块支持的那种。
    UnsupportedPool { found: String },
    /// 权重精度不是本模块支持的那种。
    UnsupportedDtype { found: String },
    /// 拼装输入失败（候选项为空……）。
    Encode { reason: String },
    /// 拼出来的序列超过模型的 token 上限。
    TooLong { length: usize, max_len: usize },
    /// 主干或决策头前向失败。
    Backend { reason: String },
}

impl std::fmt::Display for JevError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::MissingFile { path } => write!(formatter, "模型文件缺失（{}）", path.display()),
            Self::Config { path, reason } => {
                write!(formatter, "模型配置读不了（{}）：{reason}", path.display())
            }
            Self::Tokenizer { path, reason } => {
                write!(formatter, "分词器加载失败（{}）：{reason}", path.display())
            }
            Self::MissingToken { name, path } => write!(
                formatter,
                "分词器缺少标记 {name}（{}）—— 模型目录可能不对",
                path.display()
            ),
            Self::Weights { path, reason } => {
                write!(formatter, "权重加载失败（{}）：{reason}", path.display())
            }
            Self::UnsupportedPool { found } => {
                write!(formatter, "只支持 pool=span，模型配置为 {found}")
            }
            Self::UnsupportedDtype { found } => {
                write!(formatter, "只支持 dtype=f32，配置为 {found}")
            }
            Self::Encode { reason } => write!(formatter, "输入拼装失败：{reason}"),
            Self::TooLong { length, max_len } => write!(
                formatter,
                "序列 {length} token 超过上限 {max_len} —— 缩短 state 或减少问题"
            ),
            Self::Backend { reason } => write!(formatter, "前向失败：{reason}"),
        }
    }
}

impl std::error::Error for JevError {}

/// `open_jev_config.json`：模型自己的参数。
#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
struct JevConfig {
    /// 池化方式，本模块只支持 `span`。
    pool: String,
    /// 选项组 softmax 的温度。
    temperature: f32,
    /// state 的 token 预算。
    max_state_tokens: usize,
    /// 整条序列的 token 上限。
    max_len: usize,
}

impl Default for JevConfig {
    fn default() -> Self {
        Self {
            pool: "span".to_string(),
            temperature: 1.0,
            max_state_tokens: 256,
            max_len: 512,
        }
    }
}

/// 配置里 `params` 段的类型（由本加载器解释）。
#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct JevParams {
    /// 权重精度；目前只支持 `f32`（模型发布的就是 f32）。
    dtype: String,
    /// 序列上限的覆盖值；`0` 表示跟随模型自带的 `max_len`。
    max_len: usize,
}

impl Default for JevParams {
    fn default() -> Self {
        Self {
            dtype: "f32".to_string(),
            max_len: 0,
        }
    }
}

/// 加载好的 jev 模型。
pub struct JevModel {
    backbone: DebertaV2Model,
    /// 决策头第一层：`3H → H`。
    head_first: Linear,
    /// 决策头第二层：`H → 1`。
    head_second: Linear,
    temperature: f32,
    collator: Collator,
    device: Device,
}

impl JevModel {
    /// 从模型目录加载。
    pub fn load(dir: &Path, params: &JevParams) -> Result<Self, JevError> {
        let dtype = match params.dtype.as_str() {
            "" | "f32" => DType::F32,
            other => {
                return Err(JevError::UnsupportedDtype {
                    found: other.to_string(),
                });
            }
        };

        let architecture_path = dir.join("config.json");
        let jev_path = dir.join("open_jev_config.json");
        let tokenizer_path = dir.join("tokenizer.json");
        let backbone_path = dir.join("model.safetensors");
        let head_path = dir.join("head.safetensors");

        for path in [
            &architecture_path,
            &jev_path,
            &tokenizer_path,
            &backbone_path,
            &head_path,
        ] {
            if !path.is_file() {
                return Err(JevError::MissingFile { path: path.clone() });
            }
        }

        let architecture: DebertaConfig = read_json(&architecture_path)?;
        let jev: JevConfig = read_json(&jev_path)?;

        if jev.pool != "span" {
            return Err(JevError::UnsupportedPool { found: jev.pool });
        }

        let max_len = if params.max_len == 0 {
            jev.max_len
        } else {
            params.max_len
        };
        let collator = Collator::load(&tokenizer_path, jev.max_state_tokens, max_len)?;

        let device = Device::Cpu;
        let backbone = DebertaV2Model::load(mmap(&backbone_path, dtype, &device)?, &architecture)
            .map_err(|error| JevError::Weights {
            path: backbone_path.clone(),
            reason: error.to_string(),
        })?;

        // head.safetensors 的键名是 "0.weight"/"0.bias" 与 "2.weight"/"2.bias"：
        // 原始实现是 Sequential(Linear, GELU, Linear)，中间那层没有参数，所以从 0 跳到 2。
        let head = mmap(&head_path, dtype, &device)?;
        let hidden = architecture.hidden_size;
        let head_first =
            linear(3 * hidden, hidden, head.pp("0")).map_err(|error| JevError::Weights {
                path: head_path.clone(),
                reason: error.to_string(),
            })?;
        let head_second = linear(hidden, 1, head.pp("2")).map_err(|error| JevError::Weights {
            path: head_path.clone(),
            reason: error.to_string(),
        })?;

        Ok(Self {
            backbone,
            head_first,
            head_second,
            temperature: jev.temperature,
            collator,
            device,
        })
    }

    /// 带原因的判定。
    ///
    /// [`DecisionModel::decide`] 把它压成 `None`（契约要求调用方在拿不到答案时走规则层）；
    /// 这个方法保留原因，供测试与后续诊断使用。
    pub fn try_decide(&self, state: &str, questions: &[Question]) -> Result<Answers, JevError> {
        if questions.is_empty() {
            return Err(JevError::Encode {
                reason: "没有要判定的问题".to_string(),
            });
        }

        let prepared: Vec<(String, QuestionKind)> = questions
            .iter()
            .map(|question| (question.instructions.clone(), question.kind.clone()))
            .collect();

        let encoded = self.collator.encode_one(state, &prepared)?;
        let hidden = self.forward(&encoded)?;
        let logits = self.head_logits(&hidden, &encoded)?;
        let scaled = logits
            .affine(1.0 / f64::from(self.temperature), 0.0)
            .map_err(backend)?;
        let rows = softmax(&scaled, 1)
            .and_then(|tensor| tensor.to_vec2::<f32>())
            .map_err(backend)?;

        let mut responses = Vec::with_capacity(questions.len());
        for (index, question) in questions.iter().enumerate() {
            let options = options_of(&question.kind);
            let row = rows[index].get(..options.len()).ok_or(JevError::Encode {
                reason: format!("问题 {} 的概率长度不足", question.id),
            })?;

            responses.push(Response::new(
                question.id.clone(),
                readout(&question.kind, &options, row)?,
            ));
        }

        Ok(Answers::new(responses))
    }

    /// 主干前向，返回 `(1, L, H)` 的末层隐状态。
    fn forward(&self, encoded: &Encoded) -> Result<Tensor, JevError> {
        let length = encoded.input_ids.len();
        let input_ids = Tensor::new(encoded.input_ids.as_slice(), &self.device)
            .and_then(|tensor| tensor.unsqueeze(0))
            .map_err(backend)?;

        // 单条样本：attention 全 1，token type 全 0（模型 type_vocab_size = 0，不被使用）
        let attention = Tensor::ones(length, DType::U32, &self.device)
            .and_then(|tensor| tensor.unsqueeze(0))
            .map_err(backend)?;
        let token_types = Tensor::zeros(length, DType::U32, &self.device)
            .and_then(|tensor| tensor.unsqueeze(0))
            .map_err(backend)?;

        self.backbone
            .forward(&input_ids, Some(token_types), Some(attention))
            .map_err(backend)
    }

    /// span pooling + 决策头，返回 `(Qm, Om)` 的 logits（无效选项为 `-inf`）。
    fn head_logits(&self, hidden: &Tensor, encoded: &Encoded) -> Result<Tensor, JevError> {
        let (batch, length, width) = hidden.shape().dims3().map_err(backend)?;
        debug_assert_eq!(batch, 1, "当前只支持 batch = 1");

        // scatter_add 要求索引连续：把 (L,) 的 seg 扩成 (1, L, H) 再求分段和
        let slots = encoded.n_slots + 1;
        let seg: Vec<u32> = encoded.seg.iter().map(|&slot| slot as u32).collect();
        let index = Tensor::new(seg.as_slice(), &self.device)
            .and_then(|tensor| tensor.unsqueeze(0))
            .and_then(|tensor| tensor.unsqueeze(2))
            .and_then(|tensor| tensor.broadcast_as((batch, length, width)))
            .and_then(|tensor| tensor.contiguous())
            .map_err(backend)?;

        let sums = Tensor::zeros((batch, slots, width), DType::F32, &self.device)
            .and_then(|zeros| zeros.scatter_add(&index, hidden, 1))
            .map_err(backend)?;
        let ones =
            Tensor::ones((batch, length, width), DType::F32, &self.device).map_err(backend)?;
        // 计数用 clamp 兜住空 span（不该出现，但除法不能是 0）
        let counts = Tensor::zeros((batch, slots, width), DType::F32, &self.device)
            .and_then(|zeros| zeros.scatter_add(&index, &ones, 1))
            .and_then(|tensor| tensor.clamp(1.0, f32::INFINITY))
            .map_err(backend)?;
        let means = (sums / counts)
            .and_then(|tensor| tensor.squeeze(0))
            .map_err(backend)?;

        let (qm, om) = (encoded.qm, encoded.om);
        let options = means
            .narrow(0, 0, qm * om)
            .and_then(|tensor| tensor.reshape((qm, om, width)))
            .map_err(backend)?;
        let questions = means
            .narrow(0, qm * om, qm)
            .and_then(|tensor| tensor.unsqueeze(1))
            .and_then(|tensor| tensor.broadcast_as((qm, om, width)))
            .map_err(backend)?;

        let product = (&questions * &options).map_err(backend)?;
        let joined = Tensor::cat(&[&questions, &options, &product], 2).map_err(backend)?;

        let head = self
            .head_first
            .forward(&joined)
            .and_then(|tensor| tensor.gelu())
            .map_err(backend)?;
        let logits = self
            .head_second
            .forward(&head)
            .and_then(|tensor| tensor.squeeze(2))
            .map_err(backend)?;

        // 选项不足 Om 的问题：把多出来的位置压成 -inf，softmax 后概率为 0
        let mask: Vec<u8> = encoded
            .opt_mask
            .iter()
            .flatten()
            .map(|&valid| u8::from(valid))
            .collect();
        let mask = Tensor::new(mask.as_slice(), &self.device)
            .and_then(|tensor| tensor.reshape((qm, om)))
            .map_err(backend)?;
        let neg_inf = Tensor::full(f32::NEG_INFINITY, (qm, om), &self.device).map_err(backend)?;

        mask.where_cond(&logits, &neg_inf).map_err(backend)
    }
}

impl Model for JevModel {
    fn name(&self) -> &'static str {
        "jev（open-jev-deberta-v3-large）"
    }

    fn ready(&self) -> bool {
        true
    }
}

impl DecisionModel for JevModel {
    fn decide(&self, state: &str, questions: &[Question]) -> Option<Answers> {
        // 失败原因由 `try_decide` 保留；契约这边只表达"这次没答案"
        self.try_decide(state, questions).ok()
    }
}

/// jev 的提供商：从权重目录装出一个判别模型。
pub struct JevProvider;

impl Provider for JevProvider {
    fn kind(&self) -> &'static str {
        "jev"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        // jev 是权重后端：目录是它的必需输入，缺了要在这一步说清
        let dir = spec.required_dir(self.kind())?;
        let params: JevParams = crate::provider::parse_params(spec)?;
        let model = JevModel::load(dir, &params).map_err(|error| LoadError::Backend {
            kind: "jev".to_string(),
            reason: error.to_string(),
        })?;

        // 进程期模型：**故意**泄漏成 'static，与"目录只存 &'static"对齐。
        // 这也是"1.7 GB 撤不掉"的来源 —— 是设计的直接推论，不是疏忽。
        Ok(ModelRef::Decision(Box::leak(Box::new(model))))
    }
}

/// 按题型把概率读成答案。
fn readout(
    kind: &QuestionKind,
    options: &[&str],
    probabilities: &[f32],
) -> Result<Answer, JevError> {
    let (index, confidence) = probabilities
        .iter()
        .enumerate()
        .max_by(|(_, left), (_, right)| left.partial_cmp(right).unwrap_or(Ordering::Equal))
        .map(|(index, &probability)| (index, probability))
        .ok_or(JevError::Encode {
            reason: "概率分布为空".to_string(),
        })?;

    let distribution: Vec<OptionProbability> = options
        .iter()
        .zip(probabilities)
        .map(|(option, &probability)| OptionProbability::new(*option, probability))
        .collect();

    Ok(match kind {
        QuestionKind::Choice { .. } => Answer::Choice {
            choice: options[index].to_string(),
            probabilities: distribution,
            confidence,
        },
        QuestionKind::Score { .. } => Answer::Score {
            // 等级下标的期望值
            score: probabilities
                .iter()
                .enumerate()
                .map(|(level, probability)| level as f32 * probability)
                .sum(),
            probabilities: distribution,
            confidence,
        },
        QuestionKind::Noul => Answer::Noul {
            // 候选项固定为 ("no", "yes")，取 yes 那一项
            noul: probabilities.get(1).copied().unwrap_or_default(),
            confidence,
        },
    })
}

/// 读一个 JSON 配置。
fn read_json<T: serde::de::DeserializeOwned>(path: &Path) -> Result<T, JevError> {
    let text = std::fs::read_to_string(path).map_err(|error| JevError::Config {
        path: path.to_path_buf(),
        reason: error.to_string(),
    })?;

    serde_json::from_str(&text).map_err(|error| JevError::Config {
        path: path.to_path_buf(),
        reason: error.to_string(),
    })
}

/// mmap 一份 safetensors 权重。
fn mmap(path: &Path, dtype: DType, device: &Device) -> Result<VarBuilder<'static>, JevError> {
    // SAFETY: 权重文件在进程期只读，且 mmap 出来的映射由 VarBuilder 持有到模型析构
    unsafe { VarBuilder::from_mmaped_safetensors(&[path.to_path_buf()], dtype, device) }.map_err(
        |error| JevError::Weights {
            path: path.to_path_buf(),
            reason: error.to_string(),
        },
    )
}

/// candle 的错误统一折进 [`JevError::Backend`]。
fn backend(error: candle::Error) -> JevError {
    JevError::Backend {
        reason: error.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_params_are_f32_and_follow_the_model() {
        let params = JevParams::default();

        assert_eq!(params.dtype, "f32");
        assert_eq!(params.max_len, 0, "0 表示跟随模型自带的 max_len");
    }

    #[test]
    fn params_deserialize_from_config_camel_case() {
        let params: JevParams =
            serde_json::from_str(r#"{"dtype":"f32","maxLen":512}"#).expect("参数应当能解析");

        assert_eq!(params.max_len, 512);
    }

    #[test]
    fn jev_config_defaults_match_the_published_model() {
        let config = JevConfig::default();

        assert_eq!(config.pool, "span");
        assert_eq!(config.max_state_tokens, 256);
        assert_eq!(config.max_len, 512);
    }

    #[test]
    fn jev_config_ignores_fields_it_does_not_use() {
        // 模型自带的 open_jev_config.json 里还有 markers / train / metrics 等段
        let config: JevConfig = serde_json::from_str(
            r#"{"pool":"span","temperature":1.05,"max_len":512,"markers":["[STATE]"],"train":{"seed":2}}"#,
        )
        .expect("多余字段应当被忽略");

        assert_eq!(config.temperature, 1.05);
        assert_eq!(config.max_state_tokens, 256, "缺字段应当走默认值");
    }

    /// 加载一个注定失败的模型目录，把错误取出来。
    ///
    /// 不用 `expect_err`：它要求 `Ok` 侧实现 `Debug`，而 `JevModel` 里装的是 candle 的模型，
    /// 没有（也不该有）可读的 Debug 形态。
    fn load_error(dir: &str, params: &JevParams) -> JevError {
        match JevModel::load(Path::new(dir), params) {
            Ok(_) => panic!("{dir} 不该加载成功"),
            Err(error) => error,
        }
    }

    #[test]
    fn missing_directory_reports_the_first_absent_file() {
        let error = load_error("/definitely/not/here", &JevParams::default());

        assert!(
            matches!(error, JevError::MissingFile { .. }),
            "应当是 MissingFile：{error}"
        );
    }

    #[test]
    fn unsupported_dtype_is_rejected_before_touching_disk() {
        let params = JevParams {
            dtype: "f16".to_string(),
            max_len: 0,
        };

        let error = load_error("/definitely/not/here", &params);

        assert!(
            matches!(error, JevError::UnsupportedDtype { .. }),
            "应当是 UnsupportedDtype：{error}"
        );
    }

    #[test]
    fn readout_of_a_choice_picks_the_largest_probability() {
        let kind = QuestionKind::Choice {
            options: vec!["甲".to_string(), "乙".to_string(), "丙".to_string()],
        };
        let options = options_of(&kind);

        let answer = readout(&kind, &options, &[0.1, 0.7, 0.2]).expect("应当能读出答案");

        match answer {
            Answer::Choice {
                choice, confidence, ..
            } => {
                assert_eq!(choice, "乙");
                assert!((confidence - 0.7).abs() < 1e-6);
            }
            other => panic!("应当是 Choice：{other:?}"),
        }
    }

    #[test]
    fn readout_of_a_score_is_the_expected_level() {
        let kind = QuestionKind::Score {
            options: vec!["低".to_string(), "中".to_string(), "高".to_string()],
        };
        let options = options_of(&kind);

        let answer = readout(&kind, &options, &[0.1, 0.3, 0.6]).expect("应当能读出答案");

        match answer {
            Answer::Score { score, .. } => {
                // 0*0.1 + 1*0.3 + 2*0.6 = 1.5
                assert!(
                    (score - 1.5).abs() < 1e-6,
                    "期望等级应当是 1.5，实为 {score}"
                );
            }
            other => panic!("应当是 Score：{other:?}"),
        }
    }

    #[test]
    fn readout_of_a_noul_takes_the_yes_probability() {
        let kind = QuestionKind::Noul;
        let options = options_of(&kind);

        let answer = readout(&kind, &options, &[0.25, 0.75]).expect("应当能读出答案");

        match answer {
            Answer::Noul { noul, .. } => assert!((noul - 0.75).abs() < 1e-6),
            other => panic!("应当是 Noul：{other:?}"),
        }
    }

    #[test]
    fn readout_names_every_option() {
        let kind = QuestionKind::Choice {
            options: vec!["甲".to_string(), "乙".to_string()],
        };
        let answer = readout(&kind, &options_of(&kind), &[0.4, 0.6]).expect("应当能读出答案");

        let probabilities = answer.probabilities();

        assert_eq!(probabilities.len(), 2);
        assert_eq!(probabilities[0].option, "甲");
    }

    /// 与参考实现对拍 —— 本模块唯一的正确性证据。
    ///
    /// 默认忽略（要加载 1.7 GB 权重）。手动跑：
    ///
    /// ```bash
    /// HARNESS_JEV_MODEL=/path/to/open-jev-deberta-v3-large \
    ///   cargo test --release --features jev -- --ignored jev_parity
    /// ```
    ///
    /// 期望值由参考实现产出：`jev-rs --model <dir> --file <同一个用例>`。
    /// 两条路径用同一份权重、同一条前向，差别只可能来自算子实现细节，
    /// **不该有量级差异** —— 这正是它能当回归用的原因。
    #[test]
    #[ignore = "需要 1.7 GB 权重与模型目录，手动开启"]
    fn jev_parity_with_reference() {
        let dir = std::env::var("HARNESS_JEV_MODEL")
            .expect("需要设置 HARNESS_JEV_MODEL 指向 open-jev-deberta-v3-large");

        let model = JevModel::load(Path::new(&dir), &JevParams::default()).expect("模型应当能加载");

        let state = "用户要求：写一个 Rust 函数判断对象是否为空，要求代码可读性优先。";
        let questions = vec![
            Question::choice("q1", "这段 state 是否在要求写代码", ["否", "是"]),
            Question::score(
                "q2",
                "state 与「代码风格」的相关程度",
                ["无关", "沾边", "中等", "很相关", "核心"],
            ),
            Question::noul("q3", "state 是否提到了具体编程语言"),
        ];

        let answers = model.try_decide(state, &questions).expect("推理应当成功");

        match answers.get("q1") {
            Some(Answer::Choice {
                choice, confidence, ..
            }) => {
                assert_eq!(choice, "是");
                assert!(
                    (confidence - 0.695_658_5).abs() < 1e-4,
                    "choice 置信度与参考不符：{confidence}"
                );
            }
            other => panic!("q1 应当是 Choice：{other:?}"),
        }

        match answers.get("q2") {
            Some(Answer::Score { score, .. }) => {
                assert!(
                    (score - 2.176_734).abs() < 1e-3,
                    "score 与参考不符：{score}"
                );
            }
            other => panic!("q2 应当是 Score：{other:?}"),
        }

        match answers.get("q3") {
            Some(Answer::Noul { noul, .. }) => {
                assert!((noul - 0.858_548_9).abs() < 1e-4, "noul 与参考不符：{noul}");
            }
            other => panic!("q3 应当是 Noul：{other:?}"),
        }
    }
}
