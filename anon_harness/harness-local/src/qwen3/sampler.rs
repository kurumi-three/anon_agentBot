//! 本地采样的最小实现：重复惩罚 → 温度 → top-k → top-p → 多项式采样。
//!
//! 不引第三方随机数库：一个 xorshift64* 足够（本地推理可复现比密码学随机重要），
//! 种子从系统时间取，测试与对照时可通过 `params.seed` 钉死。

/// 一次采样的参数。
#[derive(Debug, Clone, Copy)]
pub struct Sampling {
    /// 温度；`<= 0` 视为贪心（直接取最大 logit）。
    pub temperature: f64,
    /// 核采样阈值（`1.0` 表示不截断）。
    pub top_p: f64,
    /// 只在前 k 个候选里采样（`0` 表示不截断）。
    pub top_k: usize,
    /// 重复惩罚（`1.0` 表示不惩罚）。
    pub repetition_penalty: f32,
    /// 随机种子；`0` 表示按时间取。
    pub seed: u64,
}

impl Default for Sampling {
    fn default() -> Self {
        Self {
            temperature: 0.7,
            top_p: 0.9,
            top_k: 40,
            repetition_penalty: 1.1,
            seed: 0,
        }
    }
}

/// 采样器：持有一个 xorshift64* 状态。
pub struct Sampler {
    state: u64,
}

impl Sampler {
    /// 按种子构造；`0` 用系统时间。
    pub fn new(seed: u64) -> Self {
        let state = if seed == 0 {
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|elapsed| elapsed.as_nanos() as u64)
                .unwrap_or(0x9E37_79B9_7F4A_7C15)
        } else {
            seed
        };

        Self {
            state: state.max(1),
        }
    }

    /// xorshift64*：本地推理够用。
    fn next_u64(&mut self) -> u64 {
        let mut x = self.state;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.state = x;

        x.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// `[0, 1)` 的均匀分布。
    fn next_unit(&mut self) -> f32 {
        ((self.next_u64() >> 40) as f32) / ((1u64 << 24) as f32)
    }

    /// 从一个位置的 logits 里采下一个 token。
    ///
    /// `history` 是已生成的 token（含 prompt 尾部），用于重复惩罚。
    pub fn sample(&mut self, logits: &[f32], history: &[u32], params: &Sampling) -> u32 {
        if logits.is_empty() {
            return 0;
        }

        // 贪心：温度 <= 0 时不需要任何随机性
        if params.temperature <= 0.0 {
            return argmax(logits);
        }

        // 1. 重复惩罚：已出现过的 token，正值压低、负值抬高
        let mut scores: Vec<f32> = logits.to_vec();
        if params.repetition_penalty > 1.0 {
            for token in history {
                if let Some(score) = scores.get_mut(*token as usize) {
                    *score = if *score > 0.0 {
                        *score / params.repetition_penalty
                    } else {
                        *score * params.repetition_penalty
                    };
                }
            }
        }

        // 2. 温度
        let scale = 1.0 / params.temperature as f32;
        for score in &mut scores {
            *score *= scale;
        }

        // 3. top-k：先按分数取前 k 个下标
        let mut order: Vec<usize> = (0..scores.len()).collect();
        order.sort_unstable_by(|left, right| {
            scores[*right]
                .partial_cmp(&scores[*left])
                .unwrap_or(std::cmp::Ordering::Equal)
        });

        if params.top_k > 0 && params.top_k < order.len() {
            order.truncate(params.top_k);
        }

        // 4. softmax（数值稳定：先减最大值）
        let max = order
            .iter()
            .map(|index| scores[*index])
            .fold(f32::NEG_INFINITY, f32::max);
        let mut weights: Vec<(usize, f32)> = order
            .iter()
            .map(|index| (*index, (scores[*index] - max).exp()))
            .collect();
        let total: f32 = weights.iter().map(|(_, weight)| *weight).sum();

        if !total.is_finite() || total <= 0.0 {
            return argmax(logits);
        }

        for (_, weight) in &mut weights {
            *weight /= total;
        }

        // 5. top-p：保留累积概率刚过阈值的那一段
        if params.top_p < 1.0 {
            let mut cumulative = 0.0;
            let mut cutoff = weights.len();

            for (position, (_, weight)) in weights.iter().enumerate() {
                cumulative += *weight;

                if cumulative >= params.top_p as f32 {
                    cutoff = position + 1;
                    break;
                }
            }

            weights.truncate(cutoff.max(1));
        }

        // 6. 多项式采样
        let total: f32 = weights.iter().map(|(_, weight)| *weight).sum();
        let mut ticket = self.next_unit() * total;

        for (index, weight) in &weights {
            if ticket <= *weight {
                return *index as u32;
            }

            ticket -= *weight;
        }

        // 浮点边界：落到最后一个候选
        weights.last().map(|(index, _)| *index as u32).unwrap_or(0)
    }
}

fn argmax(logits: &[f32]) -> u32 {
    let mut best = 0usize;

    for (index, value) in logits.iter().enumerate() {
        if *value > logits[best] {
            best = index;
        }
    }

    best as u32
}
