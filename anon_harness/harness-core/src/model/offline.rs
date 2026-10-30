//! 未接入时的降级实现。
//!
//! 三个 canonical key 各有一份：让链路在**没有真后端**的机器上照常跑通 ——
//! 取用方永远拿得到东西，不必到处写 `unwrap_or`。
//!
//! 共同纪律：**只说不，不编造**。三个降级件一律"没有答案 / 无法送出"，从不返回
//! 看起来像真结果的假数据 —— 假结果会被上层当成真实产出写进上下文，
//! 那比直接报错难查得多。
//!
//! - 判别 / 向量：返回 `None`，调用方按契约走规则层
//!   （这正是 `personai/decision.py` 的既有契约：未安装、加载失败、开关关闭、推理抛异常，全部 `None`）；
//! - 生成：`encode` 直接失败，于是 `complete` 走的是**既有的失败路径** ——
//!   发 `TurnEnd{Failed, error}`，界面照常把原因显示出来，而**不产生任何助手消息**。

use harness_api::context::Message;
use harness_api::model::protocol::{Answers, Question};
use harness_api::model::{DecisionModel, Embedding, Fatal, LlmModel, Model, Reply};

/// 判别模型的降级实现。
pub struct UnavailableDecision;

impl Model for UnavailableDecision {
    fn name(&self) -> &'static str {
        "未接入（判别）"
    }

    fn ready(&self) -> bool {
        false
    }
}

impl DecisionModel for UnavailableDecision {
    fn decide(&self, _state: &str, _questions: &[Question]) -> Option<Answers> {
        None
    }
}

/// 向量模型的降级实现。
pub struct UnavailableEmbedding;

impl Model for UnavailableEmbedding {
    fn name(&self) -> &'static str {
        "未接入（向量）"
    }

    fn ready(&self) -> bool {
        false
    }
}

impl Embedding for UnavailableEmbedding {
    fn embed(&self, _texts: &[&str]) -> Option<Vec<Vec<f32>>> {
        None
    }
}

/// 生成模型的降级实现。
///
/// 它不生成任何东西：请求根本构造不出来，所以 `encode` 直接失败，
/// `complete` 因此走失败路径。界面看到的是"本轮失败：未配置生成后端……"，
/// 上下文里**不会多出一条助手消息**。
pub struct UnavailableLlm;

impl Model for UnavailableLlm {
    fn name(&self) -> &'static str {
        "未接入（生成）"
    }

    fn ready(&self) -> bool {
        false
    }
}

impl LlmModel for UnavailableLlm {
    fn is_live(&self) -> bool {
        false
    }

    fn encode(&self, _messages: &[Message]) -> Result<String, Fatal> {
        Err(Fatal::build(
            "未配置生成后端：请在 config.json 的 models.llm 槽位里配置，\
             或设置 DEEPSEEK_API_KEY 环境变量",
        ))
    }

    fn decode(&self, _body: &str) -> Result<Reply, String> {
        Err("未配置生成后端".to_string())
    }

    fn complete(&self, messages: &[Message]) -> Result<Reply, String> {
        // 与其他实现同一条路：交给 encode 失败，而不是另写一句错误
        let body = self.encode(messages).map_err(|fatal| fatal.to_string())?;

        self.decode(&body)
    }
}

#[cfg(test)]
mod tests {
    use harness_api::context::user;

    use super::*;

    #[test]
    fn unavailable_decision_answers_nothing_without_panicking() {
        let model = UnavailableDecision;
        let questions = [Question::noul("q1", "是或否")];

        assert_eq!(model.decide("state", &questions), None);
        assert!(!model.ready());
    }

    #[test]
    fn unavailable_embedding_answers_nothing_without_panicking() {
        let model = UnavailableEmbedding;

        assert_eq!(model.embed(&["一段文本"]), None);
        assert!(!model.ready());
    }

    #[test]
    fn unavailable_llm_refuses_instead_of_inventing_a_reply() {
        let model = UnavailableLlm;

        assert!(!model.ready());
        assert!(!model.is_live());
        // 关键：它不返回"看起来像回复"的东西，而是失败 —— 失败不会写进上下文
        assert!(model.encode(&[user("你好")]).is_err());
        assert!(model.complete(&[user("你好")]).is_err());
    }

    #[test]
    fn the_refusal_tells_the_user_where_to_configure() {
        let error = UnavailableLlm
            .complete(&[user("你好")])
            .expect_err("降级件不该成功");

        assert!(error.contains("models.llm"), "{error}");
        assert!(error.contains("DEEPSEEK_API_KEY"), "{error}");
    }
}
