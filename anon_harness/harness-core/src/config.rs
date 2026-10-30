//! 应用配置：`~/.harness/config.json`。
//!
//! 与 [`crate::manifest`]（`harness.json`：数据目录标记 + 格式版本声明）刻意分开：
//! 那份描述**数据**，这份是**用户可编辑的运行配置**。混在一起会让"改配置"与"迁移数据"互相牵连。
//!
//! 三条约定：
//!
//! 1. **文件不存在不算错误** —— [`load`] 返回空配置，全部模型走降级件，链路照常跑通；
//! 2. **首次运行生成模板** —— [`ensure`] 写一份只有形状、没有条目的配置
//!    （与 [`crate::manifest::ensure`] 生成 `harness.json` 同一手法），让用户有地方下手改；
//! 3. **已存在就绝不覆盖** —— 内容读不懂时明确报错，不拿模板盖掉用户写的东西。
//!
//! 手写的配置不该因为少写一段就整个读不出来，所以结构体是 `default` + 逐字段 `default`。

use std::collections::BTreeMap;
use std::error::Error;
use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::paths;

/// 配置文件名。
pub const FILE_NAME: &str = "config.json";

/// 一条模型后端的配置。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelEntry {
    /// 提供商名字（`Provider::kind`），如 `"jev"` / `"deepseek"`。
    pub kind: String,
    /// 权重与模型自带的配置文件所在目录。
    ///
    /// **远端后端（HTTP）没有目录，可以不写** —— 所以是可选的：
    /// 需要目录的后端会在装载时自己报"缺 dir"，而不是让所有后端都被迫填一个无意义的路径。
    #[serde(default)]
    pub dir: Option<PathBuf>,
    /// 该提供商自己的参数，由它自己解释成强类型；缺省视为全用默认值。
    #[serde(default)]
    pub params: serde_json::Value,
}

/// 应用配置。
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct AppConfig {
    /// 从磁盘加载的内置模型后端：能力槽位名 → 配置。
    ///
    /// **只覆盖宿主自带的"从磁盘加载"路径**。插件实现自己的模型时直接注册进
    /// 模型目录即可，不经过这份配置。
    pub models: BTreeMap<String, ModelEntry>,
}

/// 读配置时的失败原因。文件不存在**不在此列**（那不是失败）。
#[derive(Debug)]
pub enum ConfigError {
    /// 读文件失败（权限、不是文件、编码非法……）。
    Read { path: PathBuf, source: io::Error },
    /// 内容不是合法 JSON，或字段类型对不上。
    Parse {
        path: PathBuf,
        source: serde_json::Error,
    },
    /// 写模板失败。
    Write { path: PathBuf, source: io::Error },
}

impl fmt::Display for ConfigError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Read { path, source } => {
                write!(formatter, "读取配置失败（{}）：{source}", path.display())
            }
            Self::Parse { path, source } => {
                write!(formatter, "解析配置失败（{}）：{source}", path.display())
            }
            Self::Write { path, source } => {
                write!(formatter, "写入配置失败（{}）：{source}", path.display())
            }
        }
    }
}

impl Error for ConfigError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Read { source, .. } => Some(source),
            Self::Parse { source, .. } => Some(source),
            Self::Write { source, .. } => Some(source),
        }
    }
}

/// 配置文件在给定数据根目录下的路径。
pub fn path_at(root: &Path) -> PathBuf {
    paths::file_at(root, FILE_NAME)
}

/// 读数据根目录下的配置。
pub fn load(root: &Path) -> Result<AppConfig, ConfigError> {
    load_at(&path_at(root))
}

/// 从指定路径读配置；文件不存在时返回空配置。
///
/// 与 [`load`] 分开是为了让测试注入自己的路径，而不是被迫走数据根目录。
pub fn load_at(path: &Path) -> Result<AppConfig, ConfigError> {
    let text = match fs::read_to_string(path) {
        Ok(text) => text,
        // 没有配置文件是正常状态：全部走降级件
        Err(source) if source.kind() == io::ErrorKind::NotFound => return Ok(AppConfig::default()),
        Err(source) => {
            return Err(ConfigError::Read {
                path: path.to_path_buf(),
                source,
            });
        }
    };

    serde_json::from_str(&text).map_err(|source| ConfigError::Parse {
        path: path.to_path_buf(),
        source,
    })
}

/// 首次运行生成的模板：只有形状，没有条目。
///
/// 刻意**不写示例条目** —— 写进去就会被真的装配一遍，报一堆 `UnknownKind`，
/// 比空白更难懂。形状靠 `$comment` 说明；serde 默认忽略未知字段，所以它不影响解析。
pub const TEMPLATE: &str = r#"{
  "$comment": "模型后端配置。models 的键是能力槽位：llm（生成）/ decision（判别）/ embedding（向量）。kind 是提供商名，dir 是权重后端需要的模型目录（远端后端可省），params 由各提供商自己解释。密钥建议走环境变量，不要写进本文件。改完重启宿主生效。",
  "models": {}
}
"#;

/// 确保配置可用：不存在就写模板，已存在就校验后读回。
///
/// 与 [`crate::manifest::ensure`] 同一手法。区别是这里**已存在的文件读不懂就报错**，
/// 绝不拿模板覆盖 —— 配置里有用户写的东西。
pub fn ensure(root: &Path) -> Result<AppConfig, ConfigError> {
    let path = path_at(root);

    if !path.exists() {
        fs::write(&path, TEMPLATE).map_err(|source| ConfigError::Write {
            path: path.clone(),
            source,
        })?;
    }

    load_at(&path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    /// 每个测试用自己的临时文件，绝不碰真实家目录。
    fn temp_path(tag: &str) -> PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("系统时间不该早于 Unix 纪元")
            .as_nanos();

        env::temp_dir().join(format!("harness-config-{tag}-{unique}.json"))
    }

    use std::env;

    /// 每个测试用自己的临时目录（涉及生成文件的用例需要目录，不只是文件）。
    fn temp_dir(tag: &str) -> PathBuf {
        let dir = temp_path(tag)
            .with_extension("")
            .with_file_name(format!("harness-config-dir-{tag}"));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("临时目录应当能创建");

        dir
    }

    #[test]
    fn missing_file_is_an_empty_config_not_an_error() {
        let path = temp_path("missing");

        let config = load_at(&path).expect("配置文件不存在不应算失败");

        assert_eq!(config, AppConfig::default());
        assert!(config.models.is_empty());
    }

    #[test]
    fn empty_object_parses_as_an_empty_config() {
        let path = temp_path("empty");
        fs::write(&path, "{}").expect("写临时文件应当成功");

        let config = load_at(&path).expect("空对象应当能解析");

        assert!(config.models.is_empty());

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn model_entry_keeps_kind_dir_and_params() {
        let path = temp_path("entry");
        fs::write(
            &path,
            r#"{
              "models": {
                "decision": {
                  "kind": "jev",
                  "dir": "/models/open-jev",
                  "params": { "dtype": "f32", "maxLen": 512 }
                }
              }
            }"#,
        )
        .expect("写临时文件应当成功");

        let config = load_at(&path).expect("完整配置应当能解析");
        let entry = config.models.get("decision").expect("decision 槽位应当在");

        assert_eq!(entry.kind, "jev");
        assert_eq!(entry.dir, Some(PathBuf::from("/models/open-jev")));
        assert_eq!(entry.params["maxLen"], 512);

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn a_remote_backend_may_omit_dir() {
        let path = temp_path("no-dir");
        fs::write(
            &path,
            r#"{"models":{"llm":{"kind":"deepseek","params":{"model":"deepseek-flash"}}}}"#,
        )
        .expect("写临时文件应当成功");

        let config = load_at(&path).expect("缺 dir 应当能解析");
        let entry = config.models.get("llm").expect("llm 槽位应当在");

        assert_eq!(entry.dir, None, "远端后端没有权重目录");

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn params_may_be_omitted() {
        let path = temp_path("no-params");
        fs::write(
            &path,
            r#"{"models":{"embedding":{"kind":"bge","dir":"/models/bge"}}}"#,
        )
        .expect("写临时文件应当成功");

        let config = load_at(&path).expect("缺 params 应当能解析");
        let entry = config
            .models
            .get("embedding")
            .expect("embedding 槽位应当在");

        assert!(
            entry.params.is_null(),
            "缺省参数应当是 null：{:?}",
            entry.params
        );

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn broken_json_reports_a_parse_error_with_the_path() {
        let path = temp_path("broken");
        fs::write(&path, "{ not json").expect("写临时文件应当成功");

        let error = load_at(&path).expect_err("坏 JSON 应当报解析错误");

        assert!(
            matches!(&error, ConfigError::Parse { path: reported, .. } if reported == &path),
            "解析错误应当带上文件路径：{error}"
        );

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn wrong_field_type_reports_a_parse_error() {
        let path = temp_path("wrong-type");
        fs::write(&path, r#"{"models":{"decision":{"kind":42,"dir":"/x"}}}"#)
            .expect("写临时文件应当成功");

        assert!(
            load_at(&path).is_err(),
            "kind 类型不对时应当报错，而不是静默忽略这一条"
        );

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn template_parses_and_tolerates_its_comment() {
        let path = temp_path("template");
        fs::write(&path, TEMPLATE).expect("写模板应当成功");

        let config = load_at(&path).expect("模板本身必须能解析");

        assert!(config.models.is_empty(), "模板不该带条目");

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn ensure_writes_a_template_on_first_run() {
        let root = temp_dir("ensure-first");
        let path = path_at(&root);

        assert!(!path.exists(), "前置条件：配置还不该存在");

        let config = ensure(&root).expect("首次 ensure 应当成功");

        assert!(path.is_file(), "首次 ensure 应当把配置写到磁盘");
        assert!(config.models.is_empty(), "模板不该带任何条目");

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn ensure_second_run_reads_the_same_file_back() {
        let root = temp_dir("ensure-again");

        let first = ensure(&root).expect("首次 ensure 应当成功");
        let second = ensure(&root).expect("再次 ensure 应当读回已存在的配置");

        assert_eq!(first, second, "已存在时应当原样读回，不重新生成");

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn ensure_keeps_an_existing_file_untouched() {
        let root = temp_dir("ensure-existing");
        let path = path_at(&root);
        let written = r#"{"models":{"decision":{"kind":"jev","dir":"/models/jev"}}}"#;
        fs::write(&path, written).expect("写文件应当成功");

        let config = ensure(&root).expect("已存在的配置应当读回");

        assert_eq!(config.models.len(), 1, "已有条目不得被模板覆盖");
        assert_eq!(fs::read_to_string(&path).expect("原文件应当还在"), written);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn ensure_reports_a_broken_file_without_overwriting_it() {
        let root = temp_dir("ensure-broken");
        let path = path_at(&root);
        fs::write(&path, "{ not json").expect("写文件应当成功");

        assert!(ensure(&root).is_err(), "坏配置应当报错，而不是被模板替换");
        assert_eq!(
            fs::read_to_string(&path).expect("原文件应当还在"),
            "{ not json",
            "拒绝时不得覆盖用户写的内容"
        );

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn path_at_joins_without_creating_anything() {
        let root = PathBuf::from("/tmp/harness-root");
        let path = path_at(&root);

        assert_eq!(path, root.join(FILE_NAME));
        assert!(!path.exists(), "拼路径不该产生任何文件");
    }
}
