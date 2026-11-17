//! 数据目录：根路径解析 + 全局文件系统 + **宿主条目的身份声明**。
//!
//! 布局只在这里声明一次：`WORKSPACE` / `AUDIT_LOG` / `LOGS` / `HARNESS_LOG`
//! 都是 [`FileSpec`] 常量。取路径一律 `FileManager::path(&常量)`，
//! 不再有 `workspace_of()` / `audit_of()` 这类手写函数 —— 那等于第二套系统。
//!
//! 这里只声明**布局**，不决定谁写：`HARNESS_LOG` 由日志系统写、`AUDIT_LOG` 由审计系统写，
//! 配置文件由配置系统写 —— 各系统的文件操作互不经过对方。
//!
//! 定位顺序：`HARNESS_HOME` → `HOME`（Unix）→ `USERPROFILE`（Windows）。
//! 运行期不再读环境变量：根目录只在 [`install`] 时解析一次。

use std::env;
use std::path::{Path, PathBuf};
use std::sync::{Arc, OnceLock};

use harness_api::NamespacedKey;
use harness_api::config::{FileManager, FileSpec};

use super::error::ConfigError;

/// 显式指定数据目录的环境变量。
pub const HOME_ENV: &str = "HARNESS_HOME";

/// 家目录下的默认目录名。
pub const DIR_NAME: &str = ".harness";

// ── 宿主条目：数据目录布局的唯一声明处 ────────────────────────
// 配置本身（config.json）的 spec 在 `Config::open` 里构造：它的默认内容是动态生成的模板。

/// `workspace-write` 的默认写入边界。
pub const WORKSPACE: FileSpec =
    FileSpec::directory(NamespacedKey::new("harness", "workspace"), "workspace");

/// 沙箱变更审计日志。
pub const AUDIT_LOG: FileSpec =
    FileSpec::file(NamespacedKey::new("harness", "audit"), "sandbox/fs.jsonl");

/// 日志目录。
pub const LOGS: FileSpec = FileSpec::directory(NamespacedKey::new("harness", "logs"), "logs");

/// agent 级规则包目录（只允许用户/配置选择）。
pub const AGENTS: FileSpec = FileSpec::directory(NamespacedKey::new("harness", "agents"), "agents");

/// 表达风格包目录（模型可通过 `use_pack` 选择）。
pub const CHARACTERS: FileSpec =
    FileSpec::directory(NamespacedKey::new("harness", "characters"), "characters");

/// 任务流程包目录（模型可通过 `use_pack` 选择）。
pub const SKILLS: FileSpec = FileSpec::directory(NamespacedKey::new("harness", "skills"), "skills");

// ── 默认提示词：只在**目录首次创建**时写入（目录已存在就什么都不做） ──────
//
// 宿主不再有任何内置提示词文本：agent 规则、表达风格、任务流程全部来自上面三个目录。
// 种子的内容是 crate 里的 `resources/prompts/`（与 `src/` 同级），编译期编进二进制；
// 用户删掉文件就是「我不用默认提示词」，框架不会补回来 —— 那是目录级种子（`FileManager::seed`）的语义。

/// 默认 agent 提示词（`agents/default/AGENT.md`）。
pub const AGENT_DEFAULT: FileSpec = FileSpec::seeded(
    NamespacedKey::new("harness", "agent-default"),
    "agents/default/AGENT.md",
    include_str!("../../resources/prompts/agents/default/AGENT.md"),
);

/// 默认表达风格（`characters/default/CHARACTER.md`）。
pub const CHARACTER_DEFAULT: FileSpec = FileSpec::seeded(
    NamespacedKey::new("harness", "character-default"),
    "characters/default/CHARACTER.md",
    include_str!("../../resources/prompts/characters/default/CHARACTER.md"),
);

/// 默认任务流程（`skills/default/SKILL.md`）。
pub const SKILL_DEFAULT: FileSpec = FileSpec::seeded(
    NamespacedKey::new("harness", "skill-default"),
    "skills/default/SKILL.md",
    include_str!("../../resources/prompts/skills/default/SKILL.md"),
);

/// TUI 诊断与宿主运行日志（日志系统自己的文件，归 `crate::logging` 写）。
pub const HARNESS_LOG: FileSpec = FileSpec::file(
    NamespacedKey::new("harness", "harness-log"),
    "logs/harness.log",
);

// 本地后端（llama-server）的日志是**子进程输出重定向**，每次启动一个文件，
// 名字由 `provider::llama::server` 自己定 —— 它不是一条日志记录，不在这里声明。

/// 全局文件系统：宿主启动时安装一次。
static FILES: OnceLock<Arc<FileManager>> = OnceLock::new();

/// 安装全局文件系统；重复安装返回已有实例（根目录以第一次为准）。
pub fn install(root: &Path) -> Arc<FileManager> {
    Arc::clone(FILES.get_or_init(|| Arc::new(FileManager::new(root))))
}

/// 已安装的全局文件系统；没安装时为 `None`（普通进程、宿主未启动时的库调用）。
///
/// TUI 诊断日志与本地后端日志用它，因此它们不需要「被注入路径」，也不会在
/// 接口里出现第二个路径来源。
pub fn files() -> Option<&'static FileManager> {
    FILES.get().map(Arc::as_ref)
}

/// 数据根目录：`HARNESS_HOME` → `HOME` → `USERPROFILE`，只解析不创建。
///
/// 空值一律视为未设置：`HARNESS_HOME=` 不该把数据目录指到当前目录。
pub fn root_from_env() -> Result<PathBuf, ConfigError> {
    let explicit = env::var_os(HOME_ENV).filter(|value| !value.is_empty());

    if let Some(explicit) = explicit {
        return Ok(PathBuf::from(explicit));
    }

    match home_dir() {
        Some(home) => Ok(home.join(DIR_NAME)),
        None => Err(ConfigError::NoHome),
    }
}

/// 家目录：只认 `HOME` / `USERPROFILE`。
///
/// 刻意**不认** `HARNESS_HOME` —— 那是数据目录覆盖，不是家目录；配置里的 `~` 展开必须
/// 落到真正的家目录，否则 `~/.ssh` 这类读拒绝项会跟着数据目录跑。
pub fn home_dir() -> Option<PathBuf> {
    ["HOME", "USERPROFILE"].iter().find_map(|name| {
        env::var_os(name)
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
    })
}
