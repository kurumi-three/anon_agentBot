//! 装配器：配置 → 提供商注册表 → 目录。只在装配期跑一次，逐条容错。
//!
//! 提供商从[注册表](harness_api::provider::ProviderRegistry)按 `kind` 查；
//! 表里没有的 `kind` 一律报 [`LoadError::UnknownKind`]，不静默成功。

use harness_api::NamespacedKey;
use harness_api::model::{KEY_DECISION, KEY_EMBEDDING, KEY_LLM, ModelService};
use harness_api::provider::{LoadError, LoadSpec, ProviderRegistry};

use crate::config::models::{ModelEntry, Models};

/// 可配置的能力槽位：配置里的名字 → canonical key + 要求的能力名。
///
/// 封闭表，不是"任意字符串到 key 的映射"；`NamespacedKey` 的字段是 `&'static str`，
/// 从配置文本构造只能靠泄漏字符串，所以槽位在编译期定死。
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

/// 按配置的 `models` 段装配全部模型后端，逐条返回结果。
///
/// 只接自己那一段（不是整份 `AppConfig`）：加别的配置段时这里不必改。
/// 用宿主那张全局注册表（含内置提供商 + 插件在 `on_enable` 里注册的）。
pub fn assemble(models: &Models, catalog: &dyn ModelService) -> Vec<LoadReport> {
    // `&*` 是必需的：注册表包在 LazyLock 里，要解引用后才能当 trait object 用
    assemble_with(&*crate::provider::PROVIDER_REGISTRY, models, catalog)
}

/// 同上，但提供商来源由调用方给出。
///
/// 与 [`assemble`] 分开是为了可测：测试注入自己的注册表与目录，
/// 不必先去实现一个真实后端（`config::home::resolve_root` 与 `Config::open` 是同一手法）。
pub fn assemble_with(
    providers: &dyn ProviderRegistry,
    models: &Models,
    catalog: &dyn ModelService,
) -> Vec<LoadReport> {
    // BTreeMap 保证顺序确定，日志与测试都可复现
    models
        .0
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
