//! 配置文件系统：数据目录里的**文件**（登记、首次生成、安全读写）。
//!
//! 这个模块**不依赖宿主、也不依赖插件**：它只认「根目录 + 命名空间 + 相对路径」。
//! 参照 MoeBroker `broker-api` 的 `SimpleFileManager` —— 配置系统是独立的一层，
//! 谁都可以直接依赖它：宿主用它管自己的配置，插件（将来）用它管插件目录下的文件。
//!
//! 三层职责：
//!
//! - [`FileSpec`]：一个文件的**声明**（身份 / 相对路径 / 首次生成的内容）；
//! - [`FileManager`]：登记表 + 统一纪律（首次生成不覆盖、原子写、路径不可越界）；
//! - [`FileError`]：结构性失败（冲突 / 未知 / 非法路径 / IO）。
//!
//! 只做**文本层**：不解析 JSON / YAML。格式属于调用方，框架不认识内容。
//!
//! # Examples
//!
//! ```text
//! use harness_api::config::{FileManager, FileSpec};
//! use harness_api::NamespacedKey;
//!
//! let dir = std::env::temp_dir().join("harness-api-config-doc");
//! let _ = std::fs::remove_dir_all(&dir);
//!
//! let files = FileManager::new(&dir);
//! let spec = FileSpec::file(NamespacedKey::new("harness", "config"), "config.json")
//!     .with_default("{}");
//!
//! // 声明即登记：第一次用到时自动进表
//! files.ensure(&spec).expect("首次生成");
//! assert_eq!(files.read(&spec).expect("应当可读"), "{}");
//!
//! let _ = std::fs::remove_dir_all(&dir);
//! ```

mod error;
mod manager;
mod spec;

pub use error::FileError;
pub use manager::FileManager;
pub use spec::{EntryKind, FileSpec};
