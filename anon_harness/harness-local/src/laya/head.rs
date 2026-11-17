//! Laya 的决策头：`type_emb` + 两层 TransformerEncoderLayer + 一个小 scorer。
//!
//! 与 Python 侧 `DecisionModel` 对齐：
//!
//! ```text
//! h = encoder(...) + type_emb[qtype]
//! h = 2 × TransformerEncoderLayer(d, d//64, 4d, norm_first=True, batch_first=True)
//! logits = scorer(h[marker_pos])          # LayerNorm → Linear(d,d) → GELU → Linear(d,1)
//! ```
//!
//! 两处容易写错的地方：head 的 FFN 用 **ReLU**（`nn.TransformerEncoderLayer` 的默认），
//! scorer 才是 GELU（精确 erf 版本）；注意力投影在权重里叫 `in_proj_weight` / `in_proj_bias`
//! （PyTorch `nn.MultiheadAttention` 的存法），不是 `in_proj.weight`。

use candle_core::{D, Module, Result, Tensor};
use candle_nn::{
    Embedding, LayerNorm, Linear, VarBuilder, embedding, layer_norm, linear, ops::softmax,
};

/// 一层 encoder layer 的自注意力（标准 MHA，无 dropout）。
struct Attention {
    in_proj: Linear,
    out_proj: Linear,
    nhead: usize,
    head_dim: usize,
}

impl Attention {
    fn load(vb: VarBuilder, hidden: usize, nhead: usize) -> Result<Self> {
        let head_dim = hidden / nhead;

        let weight = vb.get((3 * hidden, hidden), "in_proj_weight")?;
        let bias = vb.get(3 * hidden, "in_proj_bias")?;

        Ok(Self {
            in_proj: Linear::new(weight, Some(bias)),
            out_proj: linear(hidden, hidden, vb.pp("out_proj"))?,
            nhead,
            head_dim,
        })
    }

    fn forward(&self, x: &Tensor) -> Result<Tensor> {
        let (batch, seq, hidden) = x.dims3()?;
        let qkv = self.in_proj.forward(x)?;

        let q = qkv
            .narrow(2, 0, hidden)?
            .contiguous()?
            .reshape((batch, seq, self.nhead, self.head_dim))?
            .transpose(1, 2)?
            .contiguous()?;
        let k = qkv
            .narrow(2, hidden, hidden)?
            .contiguous()?
            .reshape((batch, seq, self.nhead, self.head_dim))?
            .transpose(1, 2)?
            .contiguous()?;
        let v = qkv
            .narrow(2, 2 * hidden, hidden)?
            .contiguous()?
            .reshape((batch, seq, self.nhead, self.head_dim))?
            .transpose(1, 2)?
            .contiguous()?;

        let scale = (self.head_dim as f64).sqrt();
        let scores = (q.matmul(&k.transpose(2, 3)?.contiguous()?)? / scale)?;
        let probs = softmax(&scores, D::Minus1)?;
        let context = probs.matmul(&v)?;
        let context = context
            .transpose(1, 2)?
            .contiguous()?
            .reshape((batch, seq, hidden))?;

        self.out_proj.forward(&context)
    }
}

/// `nn.TransformerEncoderLayer(..., norm_first=True)`。
struct Layer {
    attention: Attention,
    norm1: LayerNorm,
    norm2: LayerNorm,
    linear1: Linear,
    linear2: Linear,
}

impl Layer {
    fn load(vb: VarBuilder, hidden: usize, nhead: usize, eps: f64) -> Result<Self> {
        Ok(Self {
            attention: Attention::load(vb.pp("self_attn"), hidden, nhead)?,
            norm1: layer_norm(hidden, eps, vb.pp("norm1"))?,
            norm2: layer_norm(hidden, eps, vb.pp("norm2"))?,
            linear1: linear(hidden, 4 * hidden, vb.pp("linear1"))?,
            linear2: linear(4 * hidden, hidden, vb.pp("linear2"))?,
        })
    }

    fn forward(&self, x: &Tensor) -> Result<Tensor> {
        let attended = self.attention.forward(&self.norm1.forward(x)?)?;
        let x = x.add(&attended)?;

        let feed_forward = self.linear1.forward(&self.norm2.forward(&x)?)?.relu()?;
        let feed_forward = self.linear2.forward(&feed_forward)?;

        x.add(&feed_forward)
    }
}

/// scorer：`LayerNorm → Linear(d,d) → GELU → Linear(d,1)`。
///
/// 权重下标 `0` / `1` / `3` 是 PyTorch `nn.Sequential` 里 Linear 的位置（`2` 是 GELU）。
struct Scorer {
    norm: LayerNorm,
    first: Linear,
    second: Linear,
}

impl Scorer {
    fn load(vb: VarBuilder, hidden: usize, eps: f64) -> Result<Self> {
        Ok(Self {
            norm: layer_norm(hidden, eps, vb.pp("0"))?,
            first: linear(hidden, hidden, vb.pp("1"))?,
            second: linear(hidden, 1, vb.pp("3"))?,
        })
    }

    fn forward(&self, x: &Tensor) -> Result<Tensor> {
        let x = self.norm.forward(x)?;
        let x = self.first.forward(&x)?.gelu_erf()?;

        self.second.forward(&x)
    }
}

/// 决策头。
pub struct DecisionHead {
    type_emb: Embedding,
    layers: Vec<Layer>,
    scorer: Scorer,
}

impl DecisionHead {
    /// `hidden` 是主干隐层宽度，`layers` 是 head 层数（`rl_agent_config.json` 的 `head_layers`）。
    pub fn load(vb: VarBuilder, hidden: usize, layers: usize, eps: f64) -> Result<Self> {
        let nhead = (hidden / 64).max(1);
        let mut stack = Vec::with_capacity(layers);

        for index in 0..layers {
            stack.push(Layer::load(
                vb.pp("head").pp(format!("layers.{index}")),
                hidden,
                nhead,
                eps,
            )?);
        }

        Ok(Self {
            type_emb: embedding(3, hidden, vb.pp("type_emb"))?,
            layers: stack,
            scorer: Scorer::load(vb.pp("scorer"), hidden, eps)?,
        })
    }

    /// `hidden` 是主干输出 `[1, L, d]`；返回加完 `type_emb` 并过完 head 的隐藏状态。
    pub fn forward(&self, hidden: &Tensor, qtype: usize) -> Result<Tensor> {
        let qtype = Tensor::from_vec(vec![qtype as u32], (1,), hidden.device())?;
        let type_vec = self.type_emb.forward(&qtype)?.unsqueeze(1)?; // [1, 1, d]
        let mut hidden = hidden.broadcast_add(&type_vec)?;

        for layer in &self.layers {
            hidden = layer.forward(&hidden)?;
        }

        Ok(hidden)
    }

    /// 对 gather 出来的 `[1, K, d]` 打分，得到 `[K]` logits。
    pub fn score(&self, markers: &Tensor) -> Result<Tensor> {
        self.scorer.forward(markers)?.squeeze(2)?.squeeze(0)
    }
}

/// 选项组内 softmax（`logits` 已是 1 维）。
pub fn probabilities(logits: &Tensor, temperature: f64) -> Result<Tensor> {
    softmax(&(logits / temperature)?, 0)
}
