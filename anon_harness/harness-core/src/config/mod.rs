//! 系统配置：`~/.harness/config.json`（用户可编辑）。
//!
//! 没有第二套路径系统：**所有文件与目录都从 [`files`] 里的 [`FileSpec`] 常量出发**，
//! 取路径统一走 `harness_api` 的 `FileManager`（首次生成、原子写、命名空间隔离都在那里）。
//!
//! 分层：
//!
//! - [`files`]：数据目录（根路径解析 + 全局文件系统 + 宿主条目声明 + 默认提示词种子）；
//! - [`Config`]：在本进程的 `FileManager` 上加载配置 —— 解析 → 版本闸门 → 形状校验；
//! - 各段（[`models`] / [`sandbox`] / [`exec`] / [`prompt`]）：形状、默认值与校验。
//!
//! 两条纪律：
//!
//! 1. **读出来的配置就是校验过的配置**：取值问题一次报全，宿主不带病启动；
//! 2. **消费方只接自己那段**（`config.sandbox()` / `config.exec()` / `config.models()`），
//!    整份 [`AppConfig`] 只在装配点出现一次。

mod error;
pub(crate) mod files;
mod template;

pub mod exec;
pub mod models;
pub mod prompt;
pub mod sandbox;

pub use error::{ConfigError, Problem};
pub use models::ModelEntry;

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use harness_api::NamespacedKey;
use harness_api::config::{FileManager, FileSpec};
use serde::{Deserialize, Serialize};

use self::exec::Exec;
use self::models::Models;
use self::prompt::Prompt;
use self::sandbox::Sandbox;

/// 配置文件名。
pub const FILE_NAME: &str = "config.json";

/// 配置格式版本。
///
/// 改配置形状时 +1，并在 [`parse_config`] 的版本闸门后面补一条迁移；
/// 比它新的文件一律拒绝（不猜、不迁移、不覆盖）。
pub const FORMAT_VERSION: u32 = 1;

/// 应用配置。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct AppConfig {
    /// 配置格式版本；旧文件没有这个字段时按当前版本处理。
    pub version: u32,
    /// 从磁盘加载的内置模型后端（插件自己的模型不经过这份配置）。
    pub models: Models,
    /// 沙箱段。
    pub sandbox: Sandbox,
    /// 系统提示段。
    pub prompt: Prompt,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            version: FORMAT_VERSION,
            models: Models::default(),
            sandbox: Sandbox::default(),
            prompt: Prompt::default(),
        }
    }
}

impl AppConfig {
    /// 形状级校验：**一次返回全部问题**，不是第一个就返回。
    ///
    /// 路径能否落地（存在、是目录、能创建）不在这里 —— 那是装配期的事
    /// （`PolicyResolver`），那边同样一次报全。
    pub fn validate(&self) -> Vec<Problem> {
        let mut problems = self.models.validate();
        problems.extend(self.sandbox.validate());
        problems.extend(self.prompt.validate());

        problems
    }
}

/// 已加载的配置：本进程的文件系统 + 强类型配置。
#[derive(Debug)]
pub struct Config {
    files: Arc<FileManager>,
    path: PathBuf,
    app: AppConfig,
}

impl Config {
    /// 定位数据目录并加载配置（首次运行会生成模板）。
    pub fn open() -> Result<Self, ConfigError> {
        let root = files::root_from_env()?;
        fs::create_dir_all(&root).map_err(|source| ConfigError::Create {
            path: root.clone(),
            source,
        })?;

        Self::with_files(files::install(&root))
    }

    /// 本进程的文件系统（登记 / 生成 / 读写）。
    pub fn files(&self) -> &FileManager {
        &self.files
    }

    /// 配置文件路径。
    pub fn path(&self) -> &Path {
        &self.path
    }

    /// 模型槽位段。
    pub fn models(&self) -> &Models {
        &self.app.models
    }

    /// 沙箱段。
    pub fn sandbox(&self) -> &Sandbox {
        &self.app.sandbox
    }

    /// 程序执行段（沙箱里的子段）。
    pub fn exec(&self) -> &Exec {
        &self.app.sandbox.exec
    }

    /// 系统提示段。
    pub fn prompt(&self) -> &Prompt {
        &self.app.prompt
    }

    fn with_files(files: Arc<FileManager>) -> Result<Self, ConfigError> {
        let spec = config_spec();
        files.ensure(&spec)?;

        let path = files.path(&spec)?;
        let app = parse_config(&files.read(&spec)?, &path)?;

        Ok(Self { files, path, app })
    }
}

/// 一次提示词种子的安装结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SeedReport {
    /// 目录相对路径（`agents` / `characters` / `skills`）。
    pub dir: &'static str,
    /// 实际写入的条目路径；空表示目录本来就在、什么都没做。
    pub written: Vec<&'static str>,
}

/// 安装默认提示词种子：**目录不存在**时创建并写入默认文件，目录已存在则什么都不做。
///
/// 这是「目录级一次性种子」，不是 `ensure` 的「文件级补齐」：用户删掉某个默认文件
/// 就是明确表示不用它，下次启动不会被写回来。宿主的提示词文本因此全部来自数据目录，
/// 代码里只剩渲染逻辑。
pub fn seed_prompts(files: &FileManager) -> Result<Vec<SeedReport>, ConfigError> {
    let seeds = [
        (&files::AGENTS, &files::AGENT_DEFAULT),
        (&files::CHARACTERS, &files::CHARACTER_DEFAULT),
        (&files::SKILLS, &files::SKILL_DEFAULT),
    ];

    let mut reports = Vec::with_capacity(seeds.len());

    for (dir, default) in seeds {
        let written = files.seed(dir, &[default])?;

        reports.push(SeedReport {
            dir: dir.path,
            written,
        });
    }

    Ok(reports)
}

/// 配置文件自己的声明（默认内容是动态生成的模板，所以不是常量）。
fn config_spec() -> FileSpec {
    FileSpec::file(NamespacedKey::new("harness", "config"), FILE_NAME)
        .with_default(template::render())
}

/// 解析 + 版本闸门 + 形状校验。
fn parse_config(text: &str, path: &Path) -> Result<AppConfig, ConfigError> {
    let config: AppConfig = serde_json::from_str(text).map_err(|source| ConfigError::Parse {
        path: path.to_path_buf(),
        source,
    })?;

    if config.version > FORMAT_VERSION {
        return Err(ConfigError::Unsupported {
            path: path.to_path_buf(),
            found: format!("version={}", config.version),
        });
    }

    let problems = config.validate();

    if !problems.is_empty() {
        return Err(ConfigError::Invalid {
            path: path.to_path_buf(),
            problems,
        });
    }

    Ok(config)
}
