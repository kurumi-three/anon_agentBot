//! 把「state + 一道题」拼成 Laya 要的一条序列。
//!
//! ```text
//! [CLS] <题型> question: <题干> [SEP] [MASK] opt0 [MASK] opt1 … [SEP] <state> [SEP]
//! ```
//!
//! 每个选项前面那个 `[MASK]` 是"槽位标记"：模型只取这些位置的隐藏状态去打分，
//! 再在选项组内做 softmax —— 一次前向答一道题。
//!
//! 题目形状用契约层的 [`Question`]，不再另造一套：本地后端与远端后端的差别
//! 应该只在"怎么拼进模型"，而不是在"什么是问题"。

use harness_api::model::protocol::{Question, QuestionKind};
use tokenizers::Tokenizer;

use super::bundle::{Bundle, Truncate};

/// Laya 的三种题型（`type_emb` 的下标）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Choice,
    Score,
    Noul,
}

impl Kind {
    /// 从契约层题型映射。
    pub fn of(kind: &QuestionKind) -> Self {
        match kind {
            QuestionKind::Choice { .. } => Self::Choice,
            QuestionKind::Score { .. } => Self::Score,
            QuestionKind::Noul => Self::Noul,
        }
    }

    /// `type_emb` 的下标。
    pub fn index(self) -> usize {
        match self {
            Self::Choice => 0,
            Self::Score => 1,
            Self::Noul => 2,
        }
    }

    /// 拼进题面的题型标签（与训练时的 `<choice|score|noul>` 一致）。
    pub fn label(self) -> &'static str {
        match self {
            Self::Choice => "choice",
            Self::Score => "score",
            Self::Noul => "noul",
        }
    }
}

/// 一道题拼好后的样子。
#[derive(Debug, Clone)]
pub struct Item {
    /// 整条序列的 token。
    pub ids: Vec<u32>,
    /// `[MASK]` 在 `ids` 里的下标，按选项顺序。
    pub markers: Vec<usize>,
    pub qtype: usize,
    pub kind: Kind,
    /// 每个选项给调用方的标签（choice 是选项原文，score 是档位文本，noul 是 false/true）。
    pub labels: Vec<String>,
}

/// 选项文本 → 要拼进序列的文本形态。
fn option_texts(question: &Question, kind: Kind) -> Result<Vec<String>, String> {
    match (kind, &question.kind) {
        (Kind::Choice, QuestionKind::Choice { options }) => {
            if options.is_empty() {
                return Err(format!("choice 没有选项：{}", question.instructions));
            }

            Ok(options.clone())
        }
        (Kind::Score, QuestionKind::Score { options }) => {
            if options.len() < 2 {
                return Err(format!("score 至少两个档位：{}", question.instructions));
            }

            Ok(options
                .iter()
                .enumerate()
                .map(|(index, level)| format!("level {index}: {level}"))
                .collect())
        }
        // noul 的候选是固定的一对：契约里没有候选文本
        (Kind::Noul, _) => Ok(vec![
            String::from("false: no, the statement does not hold"),
            String::from("true: yes, the statement holds"),
        ]),
        // 题型与选项不配对是调用方传错了，点出来而不是硬拼
        (kind, other) => Err(format!(
            "题型与选项不匹配：{} 收到 {:?}",
            kind.label(),
            other
        )),
    }
}

/// 给调用方的标签（与拼进序列的文本分开：score 的标签不带 `level N:` 前缀）。
fn option_labels(question: &Question, kind: Kind) -> Vec<String> {
    match kind {
        Kind::Choice => question.kind.options().to_vec(),
        Kind::Score => question.kind.options().to_vec(),
        Kind::Noul => vec![String::from("false"), String::from("true")],
    }
}

/// 拼一条序列。
pub fn build(
    tokenizer: &Tokenizer,
    bundle: &Bundle,
    state: &str,
    question: &Question,
) -> Result<Item, String> {
    let kind = Kind::of(&question.kind);
    let special = bundle.special;
    let texts = option_texts(question, kind)?;

    // 题面：`<题型> question: <题干>`
    let instruction = format!("{} question: {}", kind.label(), question.instructions);
    let mut head_ids = encode(tokenizer, &instruction)?;

    // 选项：每个前面一个 `[MASK]` 槽位，单项最多 48 token
    let mut option_ids = Vec::with_capacity(texts.len());
    for text in &texts {
        let mut ids = vec![special.mask];
        ids.extend(encode(tokenizer, &format!(" {text}"))?.into_iter().take(48));
        option_ids.push(ids);
    }

    // 题面预算：选项总长超了就按 Python 侧规则每项截到至少 4 个 token
    let mut option_budget = bundle.head_max_len as isize - sum_len(&option_ids) as isize;

    if option_budget < 16 {
        let per = ((bundle.head_max_len as isize - 16) / option_ids.len() as isize).max(4) as usize;

        for ids in &mut option_ids {
            ids.truncate(per);
        }

        option_budget = bundle.head_max_len as isize - sum_len(&option_ids) as isize;
    }

    head_ids.truncate(option_budget.max(8) as usize);

    let mut ids = Vec::with_capacity(bundle.budget_cap);
    ids.push(special.cls);
    ids.extend(head_ids);
    ids.push(special.sep);

    let mut markers = Vec::with_capacity(option_ids.len());
    for option in &option_ids {
        markers.push(ids.len());
        ids.extend(option);
    }
    ids.push(special.sep);
    let head_len = ids.len();

    // state 占剩下的空间（先留一个收尾 `[SEP]`）
    let state_text = state.replace(&bundle.mask_text, " ");
    let state_ids = encode(tokenizer, &state_text)?;
    let state_tokens_total = state_ids.len();
    let state_tokens = state_tokens_total.min(bundle.state_room(head_len, state_tokens_total));
    let keep = match bundle.truncate {
        Truncate::Tail => &state_ids[state_tokens_total - state_tokens..],
        Truncate::Head => &state_ids[..state_tokens],
    };
    ids.extend(keep);
    ids.push(special.sep);
    ids.truncate(bundle.budget_cap);
    markers.retain(|position| *position < ids.len());

    Ok(Item {
        ids,
        markers,
        qtype: kind.index(),
        kind,
        labels: option_labels(question, kind),
    })
}

fn sum_len(lists: &[Vec<u32>]) -> usize {
    lists.iter().map(Vec::len).sum()
}

/// 一段文本 → token ids（不加特殊符，与训练时的 `add_special_tokens=False` 一致）。
pub fn encode(tokenizer: &Tokenizer, text: &str) -> Result<Vec<u32>, String> {
    tokenizer
        .encode(text, false)
        .map(|encoding| encoding.get_ids().to_vec())
        .map_err(|error| format!("分词失败：{error}"))
}
