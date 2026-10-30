//! 装配器：配置 → 提供商注册表 → 目录。
//!
//! 只在**装配期**跑一次，逐条容错：坏的一条只让自己失败，不影响别的槽位。
//!
//! 提供商从[注册表](harness_api::provider::ProviderRegistry)按 `kind` 查 ——
//! 表里既有宿主内置的（`deepseek` / `jev`），也可以有插件注册进来的。
//! 表里没有的 `kind` 会一律报 [`LoadError::UnknownKind`]，不会静默成功。

use harness_api::NamespacedKey;
use harness_api::model::{KEY_DECISION, KEY_EMBEDDING, KEY_LLM, ModelService};
use harness_api::provider::{LoadError, LoadSpec, ProviderRegistry};

use crate::config::{AppConfig, ModelEntry};

/// 可配置的能力槽位：配置里写的名字 → canonical key + 该槽位要求的能力名。
///
/// 是一张**封闭**表，不是"任意字符串到 key 的映射"：能力就是 `ModelRef` 的那几个变体。
/// 也不在运行时构造 [`NamespacedKey`] —— 它的字段是 `&'static str`（要能出现在
/// `ServiceInterface::NAME` 这种 `const` 里），从配置文本构造只能靠泄漏字符串。
const SLOTS: &[(&str, NamespacedKey, &str)] = &[
    ("llm", KEY_LLM, "llm"),
    ("decision", KEY_DECISION, "decision"),
    ("embedding", KEY_EMBEDDING, "embedding"),
];

/// 一条装配结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LoadReport {
    /// 配置里的槽位名。
    pub slot: String,
    /// 配置里声明的提供商名。
    pub kind: String,
    /// 成功时是模型的**展示名**（`Model::label()`）。
    ///
    /// 用展示名而不是身份名：只有它带得上配置里的动态信息
    /// （`deepseek-reasoner` 与 `deepseek-flash` 的身份名都是 `deepseek`）。
    pub result: Result<String, LoadError>,
    /// 装配成功时，被替下来且**本来可用**的那个模型的展示名。
    ///
    /// 有值说明同一槽位存在第二个提供者（通常是插件已经在位）。这不是失败，
    /// 但必须让用户看见 —— 否则"谁在位"就由装配顺序默默决定了。
    pub replaced: Option<String>,
}

impl LoadReport {
    /// 是否装配成功。
    pub fn succeeded(&self) -> bool {
        self.result.is_ok()
    }

    /// 一行可读描述，给启动日志用。
    pub fn label(&self) -> String {
        match (&self.result, &self.replaced) {
            (Ok(name), Some(previous)) => format!(
                "{}（{}）→ {name}，接替了已在位的 {previous}",
                self.slot, self.kind
            ),
            (Ok(name), None) => format!("{}（{}）→ {name}", self.slot, self.kind),
            (Err(error), _) => format!("{}（{}）→ 失败：{error}", self.slot, self.kind),
        }
    }
}

/// 按配置装配全部模型后端，逐条返回结果。
///
/// 用宿主那张全局注册表（含内置提供商 + 插件在 `on_enable` 里注册的）。
pub fn assemble(config: &AppConfig, catalog: &dyn ModelService) -> Vec<LoadReport> {
    // `&*` 是必需的：注册表包在 LazyLock 里，要解引用后才能当 trait object 用
    assemble_with(&*crate::provider::PROVIDER_REGISTRY, config, catalog)
}

/// 同上，但提供商来源由调用方给出。
///
/// 与 [`assemble`] 分开是为了可测：测试注入自己的注册表与目录，
/// 不必先去实现一个真实后端（`paths::resolve` 与 `paths::root` 是同一手法）。
pub fn assemble_with(
    providers: &dyn ProviderRegistry,
    config: &AppConfig,
    catalog: &dyn ModelService,
) -> Vec<LoadReport> {
    // BTreeMap 保证顺序确定，日志与测试都可复现
    config
        .models
        .iter()
        .map(|(slot, entry)| load_one(providers, slot, entry, catalog))
        .collect()
}

/// 配置里的 `params`（JSON 值）→ 契约要的 JSON 文本。
///
/// `null`（配置里没写）映射成空串，让提供商一眼看出"没参数"，
/// 而不是拿到字面量 `null` 再解析一次。
fn params_text(params: &serde_json::Value) -> String {
    if params.is_null() {
        return String::new();
    }

    params.to_string()
}

/// 装配一个槽位。
fn load_one(
    providers: &dyn ProviderRegistry,
    slot: &str,
    entry: &ModelEntry,
    catalog: &dyn ModelService,
) -> LoadReport {
    let Some((_, key, wanted)) = SLOTS.iter().find(|(name, _, _)| *name == slot) else {
        return report(
            slot,
            entry,
            Err(LoadError::UnknownSlot {
                slot: slot.to_string(),
            }),
            None,
        );
    };

    // 配了目录就必须真的是目录：本地权重后端在这一步被拦下，不必等它自己发现
    if let Some(dir) = entry.dir.as_deref()
        && !dir.is_dir()
    {
        return report(
            slot,
            entry,
            Err(LoadError::NoDir {
                dir: dir.to_path_buf(),
            }),
            None,
        );
    }

    let Some(provider) = providers.get(&entry.kind) else {
        return report(
            slot,
            entry,
            Err(LoadError::UnknownKind {
                kind: entry.kind.clone(),
            }),
            None,
        );
    };

    let spec = LoadSpec {
        dir: entry.dir.clone(),
        params: params_text(&entry.params),
    };

    let model = match provider.load(&spec) {
        Ok(model) => model,
        Err(error) => return report(slot, entry, Err(error), None),
    };

    // 能力必须与槽位对上：把判别模型写进 llm 槽位，若不拦就会一路静默到调用期才炸
    if model.capability() != *wanted {
        return report(
            slot,
            entry,
            Err(LoadError::Capability {
                slot: slot.to_string(),
                expected: wanted,
                got: model.capability(),
            }),
            None,
        );
    }

    // 报告的"成功"一栏用**展示名**：只有它带得上配置里的动态信息
    // （`deepseek-reasoner` 与 `deepseek-flash` 的 `name()` 都是 `deepseek`）。
    // 错误里的 `name` 保持身份名 —— 那是契约层 `LoadError` 的形状，不动它。
    let name = model.model().name();
    let label = model.model().label();

    // **先校验、后登记**：目录的 `register` 是无条件替换，先登记会让一个不可用的后端
    // 顶掉已在位的可用后端 —— 而旧模型是 `&'static`，没有任何代码能把它放回目录。
    if !model.model().ready() {
        return report(
            slot,
            entry,
            Err(LoadError::NotReady {
                slot: slot.to_string(),
                name,
            }),
            None,
        );
    }

    // 登记会返回被替下来的那个：它本来可用，就说明同一槽位有第二个提供者
    let replaced = catalog
        .register(*key, model)
        .filter(|previous| previous.model().ready())
        .map(|previous| previous.model().label());

    report(slot, entry, Ok(label), replaced)
}

/// 拼一条报告。
fn report(
    slot: &str,
    entry: &ModelEntry,
    result: Result<String, LoadError>,
    replaced: Option<String>,
) -> LoadReport {
    LoadReport {
        slot: slot.to_string(),
        kind: entry.kind.clone(),
        result,
        replaced,
    }
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;
    use std::sync::Mutex;

    use harness_api::context::Message;
    use harness_api::model::protocol::{Answer, Answers, Question, Response};
    use harness_api::model::{DecisionModel, Embedding, Fatal, LlmModel, Model, ModelRef, Reply};
    use harness_api::provider::Provider;

    use super::*;
    use crate::model::DefaultModelService;
    use crate::provider::DefaultProviderRegistry;

    /// 加载成功且自报就绪。
    struct ReadyDecision;

    impl Model for ReadyDecision {
        fn name(&self) -> &'static str {
            "stable-decision"
        }

        fn ready(&self) -> bool {
            true
        }
    }

    impl DecisionModel for ReadyDecision {
        fn decide(&self, _state: &str, questions: &[Question]) -> Option<Answers> {
            Some(
                questions
                    .iter()
                    .map(|question| {
                        Response::new(
                            question.id.clone(),
                            Answer::Noul {
                                noul: 1.0,
                                confidence: 0.8,
                            },
                        )
                    })
                    .collect(),
            )
        }
    }

    static READY: ReadyDecision = ReadyDecision;

    /// 加载得回来（登记得进去），但**自报未就绪** —— 用来证明校验会拦下它。
    struct StaleDecision;

    impl Model for StaleDecision {
        fn name(&self) -> &'static str {
            "half-loaded-decision"
        }

        fn ready(&self) -> bool {
            false
        }
    }

    impl DecisionModel for StaleDecision {
        fn decide(&self, _state: &str, _questions: &[Question]) -> Option<Answers> {
            None
        }
    }

    static STALE: StaleDecision = StaleDecision;

    /// 判别的假后端：故意被配到 `llm` 槽位，验证能力校验。
    struct MisplacedEmbedding;

    impl Model for MisplacedEmbedding {
        fn name(&self) -> &'static str {
            "misplaced-embedding"
        }

        fn ready(&self) -> bool {
            true
        }
    }

    impl Embedding for MisplacedEmbedding {
        fn embed(&self, texts: &[&str]) -> Option<Vec<Vec<f32>>> {
            Some(texts.iter().map(|_| vec![0.0]).collect())
        }
    }

    static MISPLACED: MisplacedEmbedding = MisplacedEmbedding;

    struct ReadyProvider;

    impl Provider for ReadyProvider {
        fn kind(&self) -> &'static str {
            "ready"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Ok(ModelRef::Decision(&READY))
        }
    }

    struct StaleProvider;

    impl Provider for StaleProvider {
        fn kind(&self) -> &'static str {
            "stale"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Ok(ModelRef::Decision(&STALE))
        }
    }

    struct FailingProvider;

    impl Provider for FailingProvider {
        fn kind(&self) -> &'static str {
            "failing"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Err(LoadError::Backend {
                kind: "failing".to_string(),
                reason: "权重文件缺失".to_string(),
            })
        }
    }

    /// 能力与槽位不符：判别模型被配进 `llm` 槽位。
    struct MisplacedProvider;

    impl Provider for MisplacedProvider {
        fn kind(&self) -> &'static str {
            "misplaced"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Ok(ModelRef::Embedding(&MISPLACED))
        }
    }

    /// 需要模型目录的后端：没配 dir 时必须明确报错。
    struct NeedsDirProvider;

    impl Provider for NeedsDirProvider {
        fn kind(&self) -> &'static str {
            "needs-dir"
        }

        fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            spec.required_dir(self.kind())?;

            Ok(ModelRef::Decision(&READY))
        }
    }

    /// 测试用的假生成后端：宿主不再内置回显件，所以测试自带一个。
    struct StubLlm;

    impl Model for StubLlm {
        fn name(&self) -> &'static str {
            "stub-llm"
        }

        fn ready(&self) -> bool {
            true
        }
    }

    impl LlmModel for StubLlm {
        fn is_live(&self) -> bool {
            false
        }

        fn encode(&self, messages: &[Message]) -> Result<String, Fatal> {
            Ok(messages.len().to_string())
        }

        fn decode(&self, body: &str) -> Result<Reply, String> {
            Ok(Reply {
                text: body.to_string(),
                reasoning: None,
                usage: None,
                finish_reason: None,
            })
        }

        fn complete(&self, messages: &[Message]) -> Result<Reply, String> {
            let body = self.encode(messages).map_err(|fatal| fatal.to_string())?;

            self.decode(&body)
        }
    }

    static STUB_LLM: StubLlm = StubLlm;

    struct StubLlmProvider;

    impl Provider for StubLlmProvider {
        fn kind(&self) -> &'static str {
            "stub"
        }

        fn load(&self, _spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            Ok(ModelRef::Llm(&STUB_LLM))
        }
    }

    static STUB_LLM_PROVIDER: StubLlmProvider = StubLlmProvider;

    /// 记录收到的参数文本：验证配置里的 `params` 以 JSON 文本抵达提供商。
    static SEEN_PARAMS: Mutex<Option<String>> = Mutex::new(None);

    struct RecordingProvider;

    impl Provider for RecordingProvider {
        fn kind(&self) -> &'static str {
            "recording"
        }

        fn load(&self, spec: &LoadSpec) -> Result<ModelRef, LoadError> {
            *SEEN_PARAMS.lock().unwrap() = Some(spec.params.clone());

            Ok(ModelRef::Decision(&READY))
        }
    }

    /// 每个测试用自己的注册表：内置件不预置，避免与真实后端混淆。
    fn test_registry() -> DefaultProviderRegistry {
        let registry = DefaultProviderRegistry::new();

        registry.register(&ReadyProvider);
        registry.register(&StaleProvider);
        registry.register(&FailingProvider);
        registry.register(&MisplacedProvider);
        registry.register(&NeedsDirProvider);
        registry.register(&RecordingProvider);
        registry.register(&STUB_LLM_PROVIDER);

        registry
    }

    /// 临时目录：用真实存在的目录，好让校验走到提供商那一步。
    fn temp_dir(tag: &str) -> PathBuf {
        use std::time::{SystemTime, UNIX_EPOCH};

        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("系统时间不该早于 Unix 纪元")
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("harness-assemble-{tag}-{unique}"));

        std::fs::create_dir_all(&dir).expect("临时目录应当能创建");

        dir
    }

    fn config_with(slot: &str, kind: &str, dir: Option<PathBuf>) -> AppConfig {
        let mut config = AppConfig::default();

        config.models.insert(
            slot.to_string(),
            ModelEntry {
                kind: kind.to_string(),
                dir,
                params: serde_json::Value::Null,
            },
        );

        config
    }

    fn empty_config_with(slot: &str, kind: &str) -> AppConfig {
        config_with(slot, kind, None)
    }

    #[test]
    fn empty_config_assembles_nothing() {
        let catalog = DefaultModelService::new();

        assert!(assemble_with(&test_registry(), &AppConfig::default(), &catalog).is_empty());
    }

    #[test]
    fn unknown_slot_is_reported() {
        let catalog = DefaultModelService::new();
        let config = config_with("nonsense", "ready", Some(temp_dir("slot")));

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(matches!(
            reports[0].result,
            Err(LoadError::UnknownSlot { .. })
        ));
        assert!(!reports[0].succeeded());
    }

    #[test]
    fn missing_directory_is_reported_before_loading() {
        let catalog = DefaultModelService::new();
        let config = config_with(
            "decision",
            "ready",
            Some(PathBuf::from("/definitely/not/here")),
        );

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(matches!(reports[0].result, Err(LoadError::NoDir { .. })));
    }

    #[test]
    fn a_backend_that_needs_a_directory_reports_the_missing_field() {
        let catalog = DefaultModelService::new();
        let config = empty_config_with("decision", "needs-dir");

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(
            matches!(&reports[0].result, Err(LoadError::MissingDir { kind }) if kind == "needs-dir"),
            "缺 dir 应当由需要它的后端报出来：{:?}",
            reports[0].result
        );
    }

    #[test]
    fn unknown_kind_is_reported() {
        let catalog = DefaultModelService::new();
        let config = config_with("decision", "no-such-provider", Some(temp_dir("kind")));

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(matches!(
            reports[0].result,
            Err(LoadError::UnknownKind { .. })
        ));
    }

    #[test]
    fn backend_failure_is_reported_with_its_reason() {
        let catalog = DefaultModelService::new();
        let config = config_with("decision", "failing", Some(temp_dir("backend")));

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(
            matches!(&reports[0].result, Err(LoadError::Backend { reason, .. }) if reason == "权重文件缺失"),
            "提供商报的失败原因应当原样带出来：{:?}",
            reports[0].result
        );
    }

    #[test]
    fn a_capability_that_does_not_match_the_slot_is_reported() {
        let catalog = DefaultModelService::new();
        let config = empty_config_with("llm", "misplaced");

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(
            matches!(&reports[0].result, Err(LoadError::Capability { expected, got, .. })
                if *expected == "llm" && *got == "embedding"),
            "装出来的能力与槽位不符必须拦下：{:?}",
            reports[0].result
        );
        // 拦下之后目录里那条不能是被污染的值：仍由默认件占着
        let kept = catalog.get(KEY_LLM).expect("llm 槽位应当仍由默认件占着");
        assert_eq!(kept.capability(), "llm");
    }

    #[test]
    fn a_healthy_model_replaces_the_offline_placeholder() {
        let catalog = DefaultModelService::new();
        let config = config_with("decision", "ready", Some(temp_dir("healthy")));

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert_eq!(reports[0].result, Ok("stable-decision".to_string()));
        assert_eq!(reports[0].replaced, None, "被替下来的是降级件，不算冲突");

        // 装配完成后，调用期从目录取就是它 —— 不再经过提供商
        let ModelRef::Decision(model) = catalog.get(KEY_DECISION).expect("槽位应当被填上")
        else {
            panic!("decision 槽位应当是判别模型");
        };

        assert!(model.ready());
        assert!(
            model
                .decide("state", &[Question::noul("q1", "是或否")])
                .is_some(),
            "装配进来的模型应当真的可调用"
        );
    }

    #[test]
    fn a_model_that_reports_not_ready_is_a_load_failure() {
        let catalog = DefaultModelService::new();
        let config = config_with("decision", "stale", Some(temp_dir("stale")));

        let reports = assemble_with(&test_registry(), &config, &catalog);

        // 这是本模块存在的理由：登记成功但不可用，必须报出来而不是静默回退
        assert!(
            matches!(&reports[0].result, Err(LoadError::NotReady { slot, name })
                if slot == "decision" && *name == "half-loaded-decision"),
            "自报未就绪应当算装配失败：{:?}",
            reports[0].result
        );

        // 且它**不许顶掉已在位的东西**：目录是无条件替换，先登记再校验就会把降级件换掉
        let ModelRef::Decision(current) = catalog.get(KEY_DECISION).expect("目录里应当还有东西")
        else {
            panic!("判别槽位应当仍是判别模型");
        };

        assert_eq!(
            current.name(),
            "未接入（判别）",
            "未就绪的模型不该被登记进目录"
        );
    }

    #[test]
    fn a_broken_slot_does_not_stop_the_others() {
        let catalog = DefaultModelService::new();
        let mut config = config_with("decision", "ready", Some(temp_dir("multi-decision")));
        config.models.insert(
            "embedding".to_string(),
            ModelEntry {
                kind: "no-such-provider".to_string(),
                dir: Some(temp_dir("multi-embedding")),
                params: serde_json::Value::Null,
            },
        );

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert_eq!(reports.len(), 2);
        // BTreeMap 顺序：decision 在前
        assert!(reports[0].succeeded(), "好的一条不该被带坏");
        assert!(!reports[1].succeeded());
    }

    #[test]
    fn report_label_reads_as_a_log_line() {
        let catalog = DefaultModelService::new();
        let config = config_with("decision", "ready", Some(temp_dir("label")));

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert_eq!(reports[0].label(), "decision（ready）→ stable-decision");
    }

    #[test]
    fn a_second_provider_is_reported_as_replaced() {
        let catalog = DefaultModelService::new();
        // 模拟插件已经在位：先把一个可用模型放进槽位
        catalog.register(KEY_DECISION, ModelRef::Decision(&READY));

        let config = config_with("decision", "ready", Some(temp_dir("conflict")));
        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert!(reports[0].succeeded());
        assert_eq!(
            reports[0].replaced,
            Some("stable-decision".to_string()),
            "接替已在位的模型必须报出来，而不是被装配顺序默默决定"
        );
        assert!(reports[0].label().contains("接替了已在位的"));
    }

    #[test]
    fn the_llm_slot_accepts_a_generation_backend() {
        let catalog = DefaultModelService::new();
        let config = empty_config_with("llm", "stub");

        let reports = assemble_with(&test_registry(), &config, &catalog);

        assert_eq!(reports[0].result, Ok("stub-llm".to_string()));

        let ModelRef::Llm(model) = catalog.get(KEY_LLM).expect("llm 槽位应当被填上") else {
            panic!("llm 槽位应当是生成模型");
        };

        assert!(!model.is_live());
    }

    #[test]
    fn params_reach_the_provider_as_json_text() {
        let catalog = DefaultModelService::new();

        // 配置里没写 params → 空串（而不是字面量 "null"）
        let config = config_with("decision", "recording", Some(temp_dir("params-absent")));
        assemble_with(&test_registry(), &config, &catalog);
        assert_eq!(SEEN_PARAMS.lock().unwrap().as_deref(), Some(""));

        // 写了 → JSON 文本原样交给提供商自己解析（契约层不认识 serde_json）
        let mut config = config_with("decision", "recording", Some(temp_dir("params-given")));
        config
            .models
            .get_mut("decision")
            .expect("刚插入的槽位")
            .params = serde_json::json!({ "maxLen": 512 });

        assemble_with(&test_registry(), &config, &catalog);
        assert_eq!(
            SEEN_PARAMS.lock().unwrap().as_deref(),
            Some(r#"{"maxLen":512}"#)
        );
    }
}
