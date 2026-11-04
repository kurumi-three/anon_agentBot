//! 输入拼装：把 state 与问题拼成模型认识的那条序列，并标出每个 token 的归属段。
//!
//! ```text
//! [CLS] [STATE] <state> [Q] <问题1> [OPT] <选项1a> [OPT] <选项1b> … [SEP]
//! ```
//!
//! 难点在 **span slot**：span pooling 靠它做分段平均。选项 `qi*Om+oi`、问题 `Qm*Om+qi`、
//! 其余（标记 / state / 特殊符）是垃圾槽 `n_slots`，不参与池化 —— 标记是分隔符不是内容。
//! 只支持 `pool = "span"`（Python 参考里的 `q-opt` 路径这里不实现）。

use std::path::Path;

use harness_api::model::protocol::QuestionKind;
use tokenizers::Tokenizer;

use super::JevError;

/// 三个标记，顺序与参考实现一致。
pub const MARKERS: [&str; 3] = ["[STATE]", "[Q]", "[OPT]"];

/// 题型 → 送进模型的候选项。
///
/// `noul` 在模型里就是**两个选项的单选题**，顺序固定 `("no", "yes")`；
/// 读取时取 `yes` 那一项 —— 与 Python 参考的 `readout` 一致。
pub fn options_of(kind: &QuestionKind) -> Vec<&str> {
    match kind {
        QuestionKind::Choice { options } | QuestionKind::Score { options } => {
            options.iter().map(String::as_str).collect()
        }
        QuestionKind::Noul => vec!["no", "yes"],
    }
}

/// 一次编码的结果。
pub struct Encoded {
    /// 送进主干的 token 序列。
    pub input_ids: Vec<u32>,
    /// 与 `input_ids` 等长的 span slot。
    pub seg: Vec<usize>,
    /// `(Qm, Om)` 选项掩码：某问题选项数不足 `Om` 的位置为 `false`，
    /// 后面把它们的 logit 压成 `-inf`，避免 softmax 分到概率。
    pub opt_mask: Vec<Vec<bool>>,
    /// 问题数。
    pub qm: usize,
    /// 选项数的上界（所有问题里最多的那个）。
    pub om: usize,
    /// span 总数：`Qm * Om + Qm`。
    pub n_slots: usize,
}

/// 拼装器：分词器 + 几个在构造时查好的特殊 token id。
pub struct Collator {
    tokenizer: Tokenizer,
    max_state: usize,
    max_len: usize,
    cls: u32,
    sep: u32,
    marker_state: u32,
    marker_question: u32,
    marker_option: u32,
}

impl Collator {
    /// 从模型目录里的 `tokenizer.json` 建一个。
    pub fn load(path: &Path, max_state: usize, max_len: usize) -> Result<Self, JevError> {
        let tokenizer = Tokenizer::from_file(path).map_err(|error| JevError::Tokenizer {
            path: path.to_path_buf(),
            reason: error.to_string(),
        })?;

        // 三个标记来自模型自带的 added_tokens.json；查不到就是模型目录不对
        let find = |name: &'static str| -> Result<u32, JevError> {
            tokenizer.token_to_id(name).ok_or(JevError::MissingToken {
                name,
                path: path.to_path_buf(),
            })
        };

        Ok(Self {
            cls: find("[CLS]")?,
            sep: find("[SEP]")?,
            marker_state: find(MARKERS[0])?,
            marker_question: find(MARKERS[1])?,
            marker_option: find(MARKERS[2])?,
            tokenizer,
            max_state,
            max_len,
        })
    }

    /// 一段文本的 token id；**不加**特殊符，首尾由 `encode_one` 自己放。
    fn ids(&self, text: &str) -> Result<Vec<u32>, JevError> {
        let encoding = self
            .tokenizer
            .encode(text, false)
            .map_err(|error| JevError::Encode {
                reason: error.to_string(),
            })?;

        Ok(encoding.get_ids().to_vec())
    }

    /// 拼一条序列。
    ///
    /// 调用方保证 `questions` 非空；每个问题的候选项也不能为空（选项数为 0 时
    /// 该问题没有任何 logit 可言）。
    pub fn encode_one(
        &self,
        state: &str,
        questions: &[(String, QuestionKind)],
    ) -> Result<Encoded, JevError> {
        let options: Vec<Vec<&str>> = questions.iter().map(|(_, kind)| options_of(kind)).collect();

        let qm = questions.len();
        let om = options.iter().map(Vec::len).max().unwrap_or(0);

        if om == 0 {
            return Err(JevError::Encode {
                reason: "至少需要一个候选项".to_string(),
            });
        }

        // 垃圾槽：标记、state 与首尾特殊符都落这里
        let n_slots = qm * om + qm;
        let mut input_ids = vec![self.cls, self.marker_state];
        // state 超预算就截断 —— 模型的 state 只有 256 token
        input_ids.extend(self.ids(state)?.into_iter().take(self.max_state));

        let mut seg = vec![n_slots; input_ids.len()];

        for (qi, (instructions, _)) in questions.iter().enumerate() {
            // 问题文本的槽位排在选项槽之后：Qm*Om + qi
            let question_ids = self.ids(instructions)?;
            let question_slot = n_slots - qm + qi;

            input_ids.push(self.marker_question);
            seg.push(n_slots);
            input_ids.extend(&question_ids);
            seg.extend(std::iter::repeat_n(question_slot, question_ids.len()));

            for (oi, option) in options[qi].iter().enumerate() {
                let option_ids = self.ids(option)?;
                let option_slot = qi * om + oi;

                input_ids.push(self.marker_option);
                seg.push(n_slots);
                input_ids.extend(&option_ids);
                seg.extend(std::iter::repeat_n(option_slot, option_ids.len()));
            }
        }

        input_ids.push(self.sep);
        seg.push(n_slots);

        if input_ids.len() > self.max_len {
            return Err(JevError::TooLong {
                length: input_ids.len(),
                max_len: self.max_len,
            });
        }

        // 问题选项数不足 Om 的位置留 false，后面压 -inf
        let opt_mask = options
            .iter()
            .map(|row| (0..om).map(|index| index < row.len()).collect())
            .collect();

        debug_assert_eq!(input_ids.len(), seg.len(), "ids 与 seg 必须等长");

        Ok(Encoded {
            input_ids,
            seg,
            opt_mask,
            qm,
            om,
            n_slots,
        })
    }
}
