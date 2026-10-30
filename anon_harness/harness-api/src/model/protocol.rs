/// 问题类型。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum QuestionKind {
    /// 单选：从候选项里挑一个。
    Choice {
        /// 候选项，顺序即展示顺序。
        options: Vec<String>,
    },
    /// 有序评分：候选项是一组**有先后顺序**的等级，答案是等级下标的期望值。
    ///
    /// 注意后端实测的最弱项就是"没见过的新量表"，所以等级措辞要么贴近训练分布，
    /// 要么先用自有数据标定。
    Score {
        /// 由低到高排列的等级。
        options: Vec<String>,
    },
    /// 是非：只要「是」的概率。
    Noul,
}

impl QuestionKind {
    /// 候选项；是非题没有候选，返回空切片。
    pub fn options(&self) -> &[String] {
        match self {
            Self::Choice { options } | Self::Score { options } => options,
            Self::Noul => &[],
        }
    }
}

/// 一个问题。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Question {
    /// 问题标识：调用方用它把答案对回问题。
    pub id: String,
    /// 类型与候选项。
    pub kind: QuestionKind,
    /// 给模型看的自然语言说明。
    pub instructions: String,
}

impl Question {
    /// 单选问题。
    pub fn choice(
        id: impl Into<String>,
        instructions: impl Into<String>,
        options: impl IntoIterator<Item = impl Into<String>>,
    ) -> Self {
        Self::new(
            id,
            QuestionKind::Choice {
                options: collect(options),
            },
            instructions,
        )
    }

    /// 有序评分问题。
    pub fn score(
        id: impl Into<String>,
        instructions: impl Into<String>,
        options: impl IntoIterator<Item = impl Into<String>>,
    ) -> Self {
        Self::new(
            id,
            QuestionKind::Score {
                options: collect(options),
            },
            instructions,
        )
    }

    /// 是非问题。
    pub fn noul(id: impl Into<String>, instructions: impl Into<String>) -> Self {
        Self::new(id, QuestionKind::Noul, instructions)
    }

    /// 直接给三件套。
    pub fn new(id: impl Into<String>, kind: QuestionKind, instructions: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            kind,
            instructions: instructions.into(),
        }
    }
}

/// 候选项上的概率。
#[derive(Debug, Clone, PartialEq)]
pub struct OptionProbability {
    /// 候选项原文。
    pub option: String,
    /// 该候选的概率。
    pub probability: f32,
}

impl OptionProbability {
    /// 直接给两项。
    pub fn new(option: impl Into<String>, probability: f32) -> Self {
        Self {
            option: option.into(),
            probability,
        }
    }
}

/// 一个问题的答案。
#[derive(Debug, Clone, PartialEq)]
pub enum Answer {
    /// 单选题的答案。
    Choice {
        /// 被选中的候选。
        choice: String,
        /// 全部候选的概率分布。
        probabilities: Vec<OptionProbability>,
        /// 后端给出的置信度。
        confidence: f32,
    },
    /// 评分题的答案。
    Score {
        /// 等级下标的期望值。
        score: f32,
        /// 各等级的概率分布。
        probabilities: Vec<OptionProbability>,
        /// 后端给出的置信度。
        confidence: f32,
    },
    /// 是非题的答案。
    Noul {
        /// 「是」的概率。
        noul: f32,
        /// 后端给出的置信度。
        confidence: f32,
    },
}

impl Answer {
    /// 置信度：三种题型都有。
    pub fn confidence(&self) -> f32 {
        match self {
            Self::Choice { confidence, .. }
            | Self::Score { confidence, .. }
            | Self::Noul { confidence, .. } => *confidence,
        }
    }

    /// 概率分布；是非题没有分布，返回空切片。
    pub fn probabilities(&self) -> &[OptionProbability] {
        match self {
            Self::Choice { probabilities, .. } | Self::Score { probabilities, .. } => probabilities,
            Self::Noul { .. } => &[],
        }
    }

    /// **领先度**：最高概率与次高概率之差。
    ///
    /// 它是双闸门的第二道 —— 实测中单看置信度挡不住噪声输入，
    /// "明确命中"与"沾边"的区别主要落在领先度上。
    /// 候选不足两个（含是非题）时没有领先度可言，返回 `None`。
    pub fn lead(&self) -> Option<f32> {
        let probabilities = self.probabilities();
        if probabilities.len() < 2 {
            return None;
        }

        let mut top = [f32::NEG_INFINITY; 2];
        for item in probabilities {
            if item.probability > top[0] {
                top[1] = top[0];
                top[0] = item.probability;
            } else if item.probability > top[1] {
                top[1] = item.probability;
            }
        }

        Some(top[0] - top[1])
    }
}

/// 一问一答。
#[derive(Debug, Clone, PartialEq)]
pub struct Response {
    /// 对应的问题标识。
    pub id: String,
    /// 答案。
    pub answer: Answer,
}

impl Response {
    /// 直接给两项。
    pub fn new(id: impl Into<String>, answer: Answer) -> Self {
        Self {
            id: id.into(),
            answer,
        }
    }
}

/// 一次调用的全部答案（与问题一一对应）。
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Answers {
    responses: Vec<Response>,
}

impl Answers {
    /// 用一组作答构造。
    pub fn new(responses: Vec<Response>) -> Self {
        Self { responses }
    }

    /// 按问题标识取答案。
    pub fn get(&self, id: &str) -> Option<&Answer> {
        self.responses
            .iter()
            .find(|response| response.id == id)
            .map(|response| &response.answer)
    }

    /// 逐条遍历。
    pub fn iter(&self) -> impl Iterator<Item = &Response> {
        self.responses.iter()
    }

    /// 作答条数。
    pub fn len(&self) -> usize {
        self.responses.len()
    }

    /// 是否没有任何作答。
    pub fn is_empty(&self) -> bool {
        self.responses.is_empty()
    }
}

impl FromIterator<Response> for Answers {
    fn from_iter<I: IntoIterator<Item = Response>>(responses: I) -> Self {
        Self::new(responses.into_iter().collect())
    }
}

/// 把「元素可转成字符串」的集合收集成 `Vec<String>`。
fn collect(options: impl IntoIterator<Item = impl Into<String>>) -> Vec<String> {
    options.into_iter().map(Into::into).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn option(probability: f32) -> OptionProbability {
        OptionProbability::new(format!("选项{probability}"), probability)
    }

    #[test]
    fn choice_question_keeps_options_and_instructions() {
        let question = Question::choice("q1", "挑一个", ["甲", "乙"]);

        assert_eq!(question.id, "q1");
        assert_eq!(question.instructions, "挑一个");
        assert_eq!(question.kind.options(), ["甲", "乙"]);
    }

    #[test]
    fn noul_question_has_no_options() {
        let question = Question::noul("q1", "两段文本是否矛盾");

        assert!(question.kind.options().is_empty());
    }

    #[test]
    fn lead_is_the_gap_between_top_two() {
        let answer = Answer::Choice {
            choice: "甲".to_string(),
            probabilities: vec![option(0.449), option(0.107), option(0.020)],
            confidence: 0.449,
        };

        let lead = answer.lead().expect("三个候选应当有领先度");

        assert!((lead - 0.342).abs() < 1e-6, "领先度应为 0.342，实为 {lead}");
    }

    #[test]
    fn lead_is_none_without_two_options() {
        let answer = Answer::Noul {
            noul: 0.8,
            confidence: 0.8,
        };

        assert_eq!(answer.lead(), None);
    }

    #[test]
    fn confidence_is_readable_from_every_variant() {
        let scored = Answer::Score {
            score: 3.2,
            probabilities: vec![option(0.1), option(0.9)],
            confidence: 0.9,
        };

        assert_eq!(scored.confidence(), 0.9);
    }

    #[test]
    fn answers_lookup_by_question_id() {
        let answers = Answers::new(vec![
            Response::new(
                "q1",
                Answer::Choice {
                    choice: "甲".to_string(),
                    probabilities: vec![],
                    confidence: 0.5,
                },
            ),
            Response::new(
                "q2",
                Answer::Noul {
                    noul: 0.25,
                    confidence: 0.7,
                },
            ),
        ]);

        assert_eq!(answers.len(), 2);
        assert_eq!(answers.get("q2").map(Answer::confidence), Some(0.7));
        assert_eq!(answers.get("missing"), None);
    }

    #[test]
    fn answers_collect_from_responses() {
        let answers: Answers = [Response::new(
            "q1",
            Answer::Noul {
                noul: 1.0,
                confidence: 1.0,
            },
        )]
        .into_iter()
        .collect();

        assert_eq!(answers.len(), 1);
        assert!(!answers.is_empty());
    }
}
