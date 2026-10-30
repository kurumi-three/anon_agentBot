//! 宿主内置的模型目录：服务表 `harness:model` 的默认实现。
//!
//! 契约在 [`harness_api::model`]（`Model` / `LlmModel` / `DecisionModel` / `Embedding` /
//! `ModelRef` / `ModelService`），这里只放**实现** —— 与 `harness-core/src/event` 对
//! `EventService` 的分工完全同构。
//!
//! 各模型的**装载**是 `provider` 模块的事（按配置从磁盘或远端装出来），本模块只管登记与取用。
//!
//! [`DefaultModelService::new`] 会为三个 canonical key 预置**默认件**（全都是 [`offline`] 的降级件），
//! 所以 `get` 对这些 key 永不返回 `None`：任何机器上链路都能跑通，
//! 真实后端（DeepSeek / jev / embedding）到货时登记同一个 key 即可接替。

pub mod offline;

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use harness_api::NamespacedKey;
use harness_api::model::{
    KEY_DECISION, KEY_EMBEDDING, KEY_LLM, ModelRef, ModelService, ModelStatus,
};

/// 宿主提供的默认目录（服务表 `harness:model` 的初始提供者）。
pub static DEFAULT_SERVICE: LazyLock<DefaultModelService> = LazyLock::new(DefaultModelService::new);

/// 生成模型的降级默认件。
static OFFLINE_LLM: offline::UnavailableLlm = offline::UnavailableLlm;

/// 判别模型的降级默认件。
static OFFLINE_DECISION: offline::UnavailableDecision = offline::UnavailableDecision;

/// 向量模型的降级默认件。
static OFFLINE_EMBEDDING: offline::UnavailableEmbedding = offline::UnavailableEmbedding;

/// 模型目录的默认实现：一张 `key → 模型` 的表。
pub struct DefaultModelService {
    entries: Mutex<HashMap<NamespacedKey, ModelRef>>,
}

impl DefaultModelService {
    /// 预置三个 canonical key 的默认件。
    ///
    /// 预置而不是留空，是为了让 `get` 对 canonical key **永不返回 `None`**：
    /// 调用方不必到处写 `unwrap_or(降级)`，真实后端到货时按同一个 key 登记即可接替。
    ///
    /// 三个默认件都是 [`offline`] 的降级件：**只说不，不编造**。
    /// 生成能力的降级件因此会拒绝请求（走失败路径，界面显示原因、上下文不新增助手消息），
    /// 而不是编一段回显 —— 编出来的助手消息会被写进上下文，变成后续轮次里的假事实。
    pub fn new() -> Self {
        let service = Self {
            entries: Mutex::new(HashMap::new()),
        };

        service.register(KEY_LLM, ModelRef::Llm(&OFFLINE_LLM));
        service.register(KEY_DECISION, ModelRef::Decision(&OFFLINE_DECISION));
        service.register(KEY_EMBEDDING, ModelRef::Embedding(&OFFLINE_EMBEDDING));

        service
    }
}

impl Default for DefaultModelService {
    fn default() -> Self {
        Self::new()
    }
}

impl ModelService for DefaultModelService {
    fn register(&self, key: NamespacedKey, model: ModelRef) -> Option<ModelRef> {
        self.entries.lock().unwrap().insert(key, model)
    }

    fn get(&self, key: NamespacedKey) -> Option<ModelRef> {
        self.entries.lock().unwrap().get(&key).copied()
    }

    fn names(&self) -> Vec<String> {
        let mut names: Vec<String> = self
            .entries
            .lock()
            .unwrap()
            .keys()
            .map(NamespacedKey::to_string)
            .collect();

        names.sort();
        names
    }

    fn prewarm(&self) {
        // 先在锁内取快照，再在锁外调用 —— 后端预热期间登记新模型不会死锁
        let models: Vec<ModelRef> = self.entries.lock().unwrap().values().copied().collect();
        for model in models {
            model.model().prewarm();
        }
    }

    fn status(&self) -> Vec<ModelStatus> {
        // 锁内只取快照，**出锁之后**才调后端：`ModelStatus::of` 会调 `name()` / `ready()`，
        // 那是跨 dylib 的插件代码 —— 持锁调它，遇到回查目录的包装型模型就会自锁死
        // （与 `prewarm` 同一条纪律）
        let snapshot: Vec<(NamespacedKey, ModelRef)> = {
            let entries = self.entries.lock().unwrap();
            entries.iter().map(|(key, model)| (*key, *model)).collect()
        };

        let mut statuses: Vec<ModelStatus> = snapshot
            .into_iter()
            .map(|(key, model)| ModelStatus::of(key, model))
            .collect();

        statuses.sort_by_cached_key(|status| status.key.to_string());

        statuses
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicUsize, Ordering};

    use harness_api::RawService;
    use harness_api::model::protocol::{Answer, Answers, Question, Response};
    use harness_api::model::{DecisionModel, Embedding, Model};
    use harness_api::service::ServiceInterface;

    use super::*;

    /// 目录统一预热时累加，用来证明 `prewarm` 真的走到了后端。
    static PREWARMS: AtomicUsize = AtomicUsize::new(0);

    struct FakeDecision;

    impl Model for FakeDecision {
        fn name(&self) -> &'static str {
            "fake-decision"
        }

        fn ready(&self) -> bool {
            true
        }

        fn prewarm(&self) {
            PREWARMS.fetch_add(1, Ordering::Relaxed);
        }
    }

    impl DecisionModel for FakeDecision {
        fn decide(&self, _state: &str, questions: &[Question]) -> Option<Answers> {
            Some(
                questions
                    .iter()
                    .map(|question| {
                        Response::new(
                            question.id.clone(),
                            Answer::Noul {
                                noul: 1.0,
                                confidence: 0.9,
                            },
                        )
                    })
                    .collect(),
            )
        }
    }

    static FAKE_DECISION: FakeDecision = FakeDecision;

    struct FakeEmbedding;

    impl Model for FakeEmbedding {
        fn name(&self) -> &'static str {
            "fake-embedding"
        }

        fn ready(&self) -> bool {
            true
        }
    }

    impl Embedding for FakeEmbedding {
        fn embed(&self, texts: &[&str]) -> Option<Vec<Vec<f32>>> {
            Some(texts.iter().map(|_| vec![0.0, 1.0]).collect())
        }
    }

    static FAKE_EMBEDDING: FakeEmbedding = FakeEmbedding;

    /// 测试用 key：不碰 canonical key，避免与降级件混淆。
    fn custom_key() -> NamespacedKey {
        NamespacedKey::new("test", "custom")
    }

    #[test]
    fn catalog_preloads_offline_placeholders() {
        let catalog = DefaultModelService::new();

        // canonical key 永不缺席：调用方不必到处兜底
        assert!(!catalog.get(KEY_DECISION).unwrap().model().ready());
        assert!(!catalog.get(KEY_EMBEDDING).unwrap().model().ready());
        // 生成能力的默认件同样是降级件：三个默认件一致地"未接入"
        assert!(!catalog.get(KEY_LLM).unwrap().model().ready());
        assert_eq!(
            catalog.get(KEY_LLM).unwrap().model().name(),
            "未接入（生成）"
        );
        assert_eq!(catalog.names().len(), 3);
    }

    #[test]
    fn unknown_key_returns_none() {
        let catalog = DefaultModelService::new();

        assert!(catalog.get(custom_key()).is_none());
    }

    #[test]
    fn registered_model_is_fetched_by_key() {
        let catalog = DefaultModelService::new();

        assert!(
            catalog
                .register(custom_key(), ModelRef::Decision(&FAKE_DECISION))
                .is_none()
        );

        let model = catalog.get(custom_key()).expect("刚登记的模型应当取得到");
        assert_eq!(model.model().name(), "fake-decision");
        assert!(model.model().ready());
    }

    #[test]
    fn replacing_a_key_returns_the_previous_model() {
        let catalog = DefaultModelService::new();

        let replaced = catalog.register(KEY_DECISION, ModelRef::Decision(&FAKE_DECISION));

        // 被替下来的是降级件，替换语义因此可见、可断言
        assert_eq!(replaced.map(ModelRef::model).map(Model::ready), Some(false));
    }

    #[test]
    fn offline_backends_answer_none() {
        let catalog = DefaultModelService::new();
        let questions = [Question::noul("q1", "是或否")];

        let ModelRef::Decision(model) = catalog.get(KEY_DECISION).unwrap() else {
            panic!("canonical 判别 key 应当是判别模型");
        };

        assert_eq!(model.decide("state", &questions), None);
    }

    #[test]
    fn dispatch_reaches_the_registered_backend() {
        let catalog = DefaultModelService::new();
        catalog.register(KEY_DECISION, ModelRef::Decision(&FAKE_DECISION));

        let ModelRef::Decision(model) = catalog.get(KEY_DECISION).unwrap() else {
            panic!("canonical 判别 key 应当是判别模型");
        };

        let answers = model
            .decide("state", &[Question::noul("q1", "是或否")])
            .expect("假后端应当作答");

        assert_eq!(answers.get("q1").map(Answer::confidence), Some(0.9));
    }

    #[test]
    fn embedding_backend_returns_one_vector_per_text() {
        let catalog = DefaultModelService::new();
        catalog.register(KEY_EMBEDDING, ModelRef::Embedding(&FAKE_EMBEDDING));

        let ModelRef::Embedding(model) = catalog.get(KEY_EMBEDDING).unwrap() else {
            panic!("canonical 向量 key 应当是向量模型");
        };

        let vectors = model.embed(&["甲", "乙"]).expect("假后端应当编码");

        assert_eq!(vectors.len(), 2);
    }

    #[test]
    fn prewarm_reaches_every_backend() {
        let catalog = DefaultModelService::new();
        catalog.register(custom_key(), ModelRef::Decision(&FAKE_DECISION));

        let before = PREWARMS.load(Ordering::Relaxed);
        catalog.prewarm();

        assert_eq!(PREWARMS.load(Ordering::Relaxed), before + 1);
    }

    #[test]
    fn status_reports_readiness_per_key() {
        let catalog = DefaultModelService::new();
        catalog.register(KEY_DECISION, ModelRef::Decision(&FAKE_DECISION));

        let statuses = catalog.status();
        let decision = statuses
            .iter()
            .find(|status| status.key == KEY_DECISION)
            .expect("判别 key 应当在状态里");

        assert!(decision.ready);
        assert_eq!(decision.label(), "harness:decision（就绪）");
    }

    #[test]
    fn names_are_sorted() {
        let catalog = DefaultModelService::new();
        catalog.register(custom_key(), ModelRef::Decision(&FAKE_DECISION));

        assert_eq!(
            catalog.names(),
            vec![
                "harness:decision",
                "harness:embedding",
                "harness:llm",
                "test:custom"
            ]
        );
    }

    #[test]
    fn service_registry_round_trips_the_model_service() {
        // 用局部注册表，避免多个测试并发写宿主那份全局表
        static CATALOG: LazyLock<DefaultModelService> = LazyLock::new(DefaultModelService::new);

        let mut registry = crate::service::registry::ServiceRegistry::new();
        let key = <dyn ModelService as ServiceInterface>::NAME.to_string();

        assert!(registry.register(&key, RawService::store::<dyn ModelService>(&*CATALOG), 2));

        let round_tripped = unsafe { registry.get(&key).load::<dyn ModelService>() }
            .expect("类型擦除往返后应当取回目录");

        assert_eq!(round_tripped.names().len(), 3);
    }
}
