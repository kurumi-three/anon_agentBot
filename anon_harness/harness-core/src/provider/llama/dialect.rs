//! llama.cpp 的方言：本地服务、无鉴权、走 `/v1` 路径、用模板参数关思考。
//!
//! | 差异 | 值 |
//! | --- | --- |
//! | 路径 | `/v1/chat/completions`（不是 `/chat/completions`） |
//! | 鉴权 | 无（本地回环地址） |
//! | 思考开关 | `chat_template_kwargs.enable_thinking` |
//! | 就绪判定 | 必须真探 `/health`（服务没起来时不能报就绪） |

use serde_json::{Map, Value, json};

use crate::provider::chat::Transport;
use crate::provider::chat::dialect::{ChatOptions, Dialect};

/// llama-server 的方言。
pub struct LlamaDialect;

impl Dialect for LlamaDialect {
    fn path(&self) -> &'static str {
        "/v1/chat/completions"
    }

    /// 本地回环地址没有鉴权：不能发一个空的 `Authorization` 头。
    fn auth_headers(&self, _api_key: &str) -> Vec<(&'static str, String)> {
        Vec::new()
    }

    /// Qwen3 默认开思考（实测正文为空、reasoning 占满 token），
    /// 所以这里**总是显式传开关**，而不是让模型按默认值走。
    fn extend_request(&self, body: &mut Map<String, Value>, options: &ChatOptions) {
        body.insert(
            "chat_template_kwargs".to_string(),
            json!({ "enable_thinking": options.thinking }),
        );
    }

    /// 托管服务必须真探活：配置写了 `managed: true` 而服务没起来，不能报就绪。
    fn healthy(&self, transport: &Transport, endpoint: &str) -> bool {
        transport.healthy(&format!("{endpoint}/health"))
    }
}

/// 方言实例。
pub static DIALECT: LlamaDialect = LlamaDialect;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_path_is_the_v1_variant() {
        assert_eq!(DIALECT.path(), "/v1/chat/completions");
    }

    #[test]
    fn a_local_service_sends_no_authorization_header() {
        assert!(DIALECT.auth_headers("").is_empty());
        // 即使误配了密钥也不发：本地回环地址没有鉴权
        assert!(DIALECT.auth_headers("sk-test").is_empty());
    }

    #[test]
    fn thinking_is_always_explicit() {
        let mut body = Map::new();
        DIALECT.extend_request(&mut body, &ChatOptions { thinking: false });

        assert_eq!(
            body["chat_template_kwargs"],
            json!({ "enable_thinking": false })
        );
    }

    #[test]
    fn thinking_can_be_turned_on() {
        let mut body = Map::new();
        DIALECT.extend_request(&mut body, &ChatOptions { thinking: true });

        assert_eq!(
            body["chat_template_kwargs"],
            json!({ "enable_thinking": true })
        );
    }
}
