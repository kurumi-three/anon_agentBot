//! 读 Laya 的 bundle：主干配置、决策头参数、特殊 token。
//!
//! bundle 目录里要有：
//!
//! ```text
//! model.safetensors        # encoder.* / head.* / scorer.* / type_emb.* 权重（f16）
//! encoder_config.json      # ModernBERT 配置（HF 原始形态，rope_parameters 在这里）
//! rl_agent_config.json     # 决策头参数：head_layers / max_len / head_max_len / temperature
//! tokenizer.json
//! tokenizer_config.json
//! ```

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use candle_transformers::models::modernbert;
use serde::Deserialize;
use tokenizers::Tokenizer;

/// 拼序列要用的特殊 token。
#[derive(Debug, Clone, Copy)]
pub struct Special {
    pub cls: u32,
    pub sep: u32,
    pub mask: u32,
}

/// state 超长时丢哪一头。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Truncate {
    /// 留最近的内容：对话历史、工单追加都该这样。
    Tail,
    /// 留开头。
    Head,
}

impl Truncate {
    /// 解析配置里的取值；不认识的取值明确报出来，不静默退回默认。
    pub fn parse(text: &str) -> Result<Self, String> {
        match text {
            "tail" => Ok(Self::Tail),
            "head" => Ok(Self::Head),
            other => Err(format!("不认识的截断方式「{other}」（只有 tail / head）")),
        }
    }
}

/// 一个可跑的模型 bundle。
pub struct Bundle {
    pub encoder: modernbert::Config,
    pub head_layers: usize,
    /// 一次前向的 token 上限（`params.maxLen` 可覆盖 bundle 默认）。
    pub budget_cap: usize,
    /// 题面（指令 + 选项）的 token 预算。
    pub head_max_len: usize,
    pub truncate: Truncate,
    pub temperature: [f64; 3],
    pub temperature_by_options: BTreeMap<String, f64>,
    pub special: Special,
    /// tokenizer 里 `[MASK]` / `<mask>` 的字面量：拼 state 前要把它换成空格。
    pub mask_text: String,
}

/// `rl_agent_config.json` 的原始形状。
#[derive(Debug, Deserialize)]
struct RawAgent {
    #[serde(default = "default_head_layers")]
    head_layers: usize,
    #[serde(default)]
    max_len: Option<usize>,
    head_max_len: usize,
    #[serde(default = "default_temperature")]
    temperature: Vec<f64>,
    #[serde(default)]
    temperature_by_options: BTreeMap<String, f64>,
}

fn default_head_layers() -> usize {
    2
}

fn default_temperature() -> Vec<f64> {
    vec![1.0, 1.0, 1.0]
}

/// 默认的一次前向上限：4k 在这类模型上约 2.5 GB，留得下余量。
pub const DEFAULT_CAP: usize = 4096;

impl Bundle {
    /// 从目录读配置；`cap` 覆盖 bundle 里的一次前向上限。
    pub fn load(
        dir: &Path,
        tokenizer: &Tokenizer,
        cap: Option<usize>,
        truncate: Truncate,
    ) -> Result<Self, String> {
        let encoder_path = first_existing(dir, &["encoder_config.json", "encoder/config.json"])?;
        let agent_path = first_existing(dir, &["rl_agent_config.json"])?;

        let encoder_raw = read_json(&encoder_path)?;
        let agent: RawAgent = serde_json::from_value(read_json(&agent_path)?)
            .map_err(|error| format!("rl_agent_config 解析失败：{error}"))?;

        let encoder = parse_encoder(&encoder_raw)?;
        let special = special_tokens(dir, tokenizer, &encoder_raw)?;

        if agent.temperature.len() != 3 {
            return Err(format!(
                "temperature 要是 3 个浮点数，收到 {} 个",
                agent.temperature.len()
            ));
        }

        let mut temperature = [1.0f64; 3];
        for (index, value) in agent.temperature.iter().take(3).enumerate() {
            temperature[index] = *value;
        }

        // 上限不能超过主干的位置编码表：candle 在表外直接报错
        let requested = cap.or(agent.max_len).unwrap_or(DEFAULT_CAP);
        let budget_cap = requested.min(encoder.max_position_embeddings);

        Ok(Self {
            encoder,
            head_layers: agent.head_layers,
            budget_cap,
            head_max_len: agent.head_max_len,
            truncate,
            temperature,
            temperature_by_options: agent.temperature_by_options,
            special,
            mask_text: mask_text(dir),
        })
    }

    /// state 能占的 token 数：题面之后剩下的空间（留一个收尾 `[SEP]`）。
    pub fn state_room(&self, head_len: usize, state_total: usize) -> usize {
        (head_len + 1 + state_total)
            .min(self.budget_cap)
            .saturating_sub(head_len + 1)
    }

    /// 按题型 / 选项数选温度（与 Python 侧的 `temp_bucket` 对齐）。
    pub fn temperature_for(&self, qtype: usize, options: usize) -> f64 {
        let bucket = match qtype {
            // choice
            0 => match options {
                0 | 1 => String::new(),
                2 => String::from("choice:2"),
                3..=5 => String::from("choice:3-5"),
                6..=10 => String::from("choice:6-10"),
                _ => String::from("choice:11+"),
            },
            // score
            1 => match options {
                2 => String::from("score:2"),
                3..=5 => String::from("score:3-5"),
                6..=10 => String::from("score:6-10"),
                _ => String::from("score:11+"),
            },
            // noul
            _ => String::from("noul:2"),
        };

        self.temperature_by_options
            .get(&bucket)
            .copied()
            .unwrap_or(self.temperature[qtype])
    }
}

fn first_existing(dir: &Path, names: &[&str]) -> Result<PathBuf, String> {
    for name in names {
        let path = dir.join(name);

        if path.is_file() {
            return Ok(path);
        }
    }

    Err(format!(
        "bundle 缺文件：{}（在 {}）",
        names.join(" 或 "),
        dir.display()
    ))
}

fn read_json(path: &Path) -> Result<serde_json::Value, String> {
    let raw = std::fs::read_to_string(path)
        .map_err(|error| format!("读不了 {}：{error}", path.display()))?;

    serde_json::from_str(&raw).map_err(|error| format!("{} 不是合法 JSON：{error}", path.display()))
}

/// HF 的 `ModernBertConfig` → candle 的 `modernbert::Config`。
///
/// 只补 candle 要的字段；`rope_parameters` 是新版配置的嵌套写法，
/// 老版是扁平的 `*_rope_theta`，两种都认。
fn parse_encoder(raw: &serde_json::Value) -> Result<modernbert::Config, String> {
    let number = |key: &str| -> Result<u64, String> {
        raw.get(key)
            .and_then(|value| value.as_u64())
            .ok_or_else(|| format!("encoder 配置缺字段 {key}"))
    };
    let rope_theta = |layer: &str, fallback: f64| -> f64 {
        raw.get("rope_parameters")
            .and_then(|value| value.get(layer))
            .and_then(|value| value.get("rope_theta"))
            .and_then(|value| value.as_f64())
            .or_else(|| {
                raw.get(format!("{layer}_rope_theta").as_str())
                    .and_then(|value| value.as_f64())
            })
            .unwrap_or(fallback)
    };

    let global_rope_theta = raw
        .get("global_rope_theta")
        .and_then(|value| value.as_f64())
        .unwrap_or_else(|| rope_theta("full_attention", 160000.0));
    let local_rope_theta = raw
        .get("local_rope_theta")
        .and_then(|value| value.as_f64())
        .unwrap_or_else(|| rope_theta("sliding_attention", 10000.0));

    Ok(modernbert::Config {
        vocab_size: number("vocab_size")? as usize,
        hidden_size: number("hidden_size")? as usize,
        num_hidden_layers: number("num_hidden_layers")? as usize,
        num_attention_heads: number("num_attention_heads")? as usize,
        intermediate_size: number("intermediate_size")? as usize,
        max_position_embeddings: number("max_position_embeddings")? as usize,
        layer_norm_eps: raw
            .get("layer_norm_eps")
            .and_then(|value| value.as_f64())
            .unwrap_or(1e-5),
        pad_token_id: number("pad_token_id").unwrap_or(0) as u32,
        global_attn_every_n_layers: number("global_attn_every_n_layers").unwrap_or(3) as usize,
        global_rope_theta,
        local_attention: number("local_attention").unwrap_or(128) as usize,
        local_rope_theta,
        classifier_config: None,
    })
}

/// tokenizer 配置里的 `mask_token` 字面量（拼 state 前要替换掉）。
fn mask_text(dir: &Path) -> String {
    let path = dir.join("tokenizer_config.json");
    let Ok(raw) = std::fs::read_to_string(&path) else {
        return String::from("[MASK]");
    };
    let Ok(config) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return String::from("[MASK]");
    };

    config
        .get("mask_token")
        .and_then(|value| value.as_str())
        .map(str::to_string)
        .unwrap_or_else(|| String::from("[MASK]"))
}

/// 特殊 token：优先 tokenizer_config 里的名字，退回落 encoder 配置的 id。
fn special_tokens(
    dir: &Path,
    tokenizer: &Tokenizer,
    encoder: &serde_json::Value,
) -> Result<Special, String> {
    let config_path = dir.join("tokenizer_config.json");
    let config: serde_json::Value = if config_path.is_file() {
        read_json(&config_path)?
    } else {
        serde_json::Value::Null
    };

    let by_name = |key: &str| -> Option<u32> {
        let name = config.get(key)?.as_str()?;
        tokenizer.token_to_id(name)
    };
    let by_id = |key: &str| -> Option<u32> { encoder.get(key)?.as_u64().map(|value| value as u32) };

    Ok(Special {
        cls: by_name("cls_token")
            .or_else(|| by_id("cls_token_id"))
            .ok_or("找不到 [CLS] / <bos> token id")?,
        sep: by_name("sep_token")
            .or_else(|| by_id("eos_token_id"))
            .ok_or("找不到 [SEP] / <eos> token id")?,
        mask: by_name("mask_token")
            .or_else(|| by_id("mask_token_id"))
            .ok_or("找不到 [MASK] / <mask> token id")?,
    })
}
