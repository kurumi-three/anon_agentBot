//! bge-small-zh-v1.5：BERT 主干 + `[CLS]` 池化 + L2 归一化 → 句向量。
//!
//! 契约是 [`Embedding`]（一批文本进、一批向量出）。池化与归一化照 bge 的官方用法：
//! 一次前向拿 `(1, L, H)`，取第 0 个位置，再归一化 —— 之后点积就是余弦。
//!
//! 权重目录（`config.json` / `tokenizer.json` / `model.safetensors`）直接取
//! `bge-probe-rs` 验证过的那份，不额外转换。

use std::path::{Path, PathBuf};

use candle_core::safetensors::MmapedSafetensors;
use candle_core::{DType, Device, Tensor};
use candle_nn::VarBuilder;
use candle_transformers::models::bert::{BertModel, Config};
use harness_api::model::{Embedding, Model, ModelRef};
use harness_api::provider::{LoadError, LoadSpec, Provider};
use tokenizers::Tokenizer;

use crate::state::Slot;
use crate::weights;

/// 注册进提供商容器的静态实例。
pub static PROVIDER: BgeProvider = BgeProvider;

/// bge 的提供商：`kind = "bge"`，装载产物是 [`ModelRef::Embedding`]。
pub struct BgeProvider;

impl Provider for BgeProvider {
    fn kind(&self) -> &'static str {
        "bge"
    }

    fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
        let dir = weights::required(
            spec,
            "bge",
            &["config.json", "tokenizer.json", "model.safetensors"],
        )?;

        let model = Bge {
            label: format!("bge:{}", weights::dir_name(&dir)),
            dir,
            slot: Slot::new(),
        };

        // 与其余本地后端同一手法：目录只存 `&'static`，进程期模型故意泄漏
        Ok(ModelRef::Embedding(Box::leak(Box::new(model))))
    }
}

/// 装好的 bge：目录 + 异步加载槽位。
struct Bge {
    dir: PathBuf,
    label: String,
    slot: Slot<Runner>,
}

impl Model for Bge {
    fn name(&self) -> &'static str {
        "bge"
    }

    fn ready(&self) -> bool {
        self.slot.ready()
    }

    /// 预热：后台读权重。BERT 只有 95 MB，但仍然走异步 —— 与另外两个模型同形，
    /// 免得"这个快所以同步"变成一个要维护的分支。
    fn prewarm(&self) {
        let dir = self.dir.clone();

        self.slot.spawn("bge", move || Runner::load(&dir));
    }

    fn label(&self) -> String {
        match self.slot.error() {
            Some(error) => format!("{}（加载失败：{error}）", self.label),
            None => format!("{}（{}）", self.label, self.slot.status()),
        }
    }
}

impl Embedding for Bge {
    /// 逐条编码；权重未就绪或任一条失败时返回 `None`（契约语义：调用方走降级路）。
    fn embed(&self, texts: &[&str]) -> Option<Vec<Vec<f32>>> {
        let runner = self.slot.get()?;
        let mut vectors = Vec::with_capacity(texts.len());

        for text in texts {
            match runner.encode(text) {
                Ok(vector) => vectors.push(vector),
                Err(error) => {
                    log::warn!(target: "local", "bge 编码失败：{error}");

                    return None;
                }
            }
        }

        Some(vectors)
    }
}

/// 加载后的推理态：分词器 + 主干 + 序列上限。
struct Runner {
    tokenizer: Tokenizer,
    model: BertModel,
    device: Device,
    max_len: usize,
}

impl Runner {
    /// 从权重目录加载（后台线程里跑）。
    fn load(dir: &Path) -> Result<Self, String> {
        let config_path = dir.join("config.json");
        let config: Config = serde_json::from_str(
            &std::fs::read_to_string(&config_path)
                .map_err(|error| format!("读不了 {}：{error}", config_path.display()))?,
        )
        .map_err(|error| format!("config.json 解析失败：{error}"))?;

        let tokenizer_path = dir.join("tokenizer.json");
        let tokenizer = Tokenizer::from_file(&tokenizer_path).map_err(|error| {
            format!("读不了 tokenizer（{}）：{error}", tokenizer_path.display())
        })?;

        let device = Device::Cpu;
        let weights_path = dir.join("model.safetensors");
        let weights = unsafe { MmapedSafetensors::new(&weights_path) }
            .map_err(|error| format!("读不了权重（{}）：{error}", weights_path.display()))?;

        // 一次性把全部张量读进内存：safetensors 的 mmap 不能活到 VarBuilder 之后
        let mut tensors = std::collections::HashMap::with_capacity(weights.tensors().len());
        for (name, _) in weights.tensors() {
            let tensor = weights
                .load(&name, &device)
                .map_err(|error| format!("加载张量 {name} 失败：{error}"))?;
            tensors.insert(name, tensor);
        }
        drop(weights);

        let vb = VarBuilder::from_tensors(tensors, DType::F32, &device);
        let model =
            BertModel::load(vb, &config).map_err(|error| format!("主干加载失败：{error}"))?;

        Ok(Self {
            tokenizer,
            model,
            device,
            max_len: config.max_position_embeddings,
        })
    }

    /// 一段文本 → L2 归一化后的 `[CLS]` 向量。
    fn encode(&self, text: &str) -> Result<Vec<f32>, String> {
        let encoding = self
            .tokenizer
            .encode(text, true)
            .map_err(|error| format!("tokenize 失败：{error}"))?;

        let mut ids = encoding.get_ids().to_vec();
        let mut mask = encoding.get_attention_mask().to_vec();
        let total = ids.len();

        // 超长截断：保留末尾的 `[SEP]`，丢掉中间的 token（与 bge 探针同一规则）
        if total > self.max_len {
            let keep = self.max_len.saturating_sub(1);
            let tail = ids[total - 1];
            let tail_mask = mask[mask.len() - 1];
            ids.truncate(keep);
            ids.push(tail);
            mask.truncate(keep);
            mask.push(tail_mask);
        }

        let length = ids.len();
        let ids = Tensor::from_vec(ids, (1, length), &self.device)
            .map_err(|error| format!("建 ids 张量失败：{error}"))?;
        let token_type_ids = Tensor::zeros((1, length), DType::U32, &self.device)
            .map_err(|error| format!("建 token_type 张量失败：{error}"))?;
        let mask = Tensor::from_vec(mask, (1, length), &self.device)
            .map_err(|error| format!("建 mask 张量失败：{error}"))?;

        let hidden = self
            .model
            .forward(&ids, &token_type_ids, Some(&mask))
            .map_err(|error| format!("主干前向失败：{error}"))?;

        // `[CLS]` 池化：第 0 个位置
        let cls = hidden
            .narrow(1, 0, 1)
            .and_then(|tensor| tensor.squeeze(1))
            .map_err(|error| format!("取 CLS 失败：{error}"))?;

        // L2 归一化：之后的点积就是余弦
        let norm = cls
            .sqr()
            .and_then(|tensor| tensor.sum_keepdim(1))
            .and_then(|tensor| tensor.sqrt())
            .map_err(|error| format!("求范数失败：{error}"))?;
        let normalized = cls
            .broadcast_div(&norm)
            .and_then(|tensor| tensor.squeeze(0))
            .map_err(|error| format!("归一化失败：{error}"))?;

        normalized
            .to_vec1::<f32>()
            .map_err(|error| format!("读向量失败：{error}"))
    }
}
