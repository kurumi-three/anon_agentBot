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
