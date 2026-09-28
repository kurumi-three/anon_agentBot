//! 工具（function calling）相关类型。
//!
//! 领域类型刻意不做协议序列化：请求体的形状由各适配器自己持有，
//! 这样新增提供方（例如 Anthropic Messages）不必迁就 OpenAI 的字段布局。

use serde_json::Value;

/// 提供给模型的工具声明。
#[derive(Debug, Clone, PartialEq)]
pub struct ToolSpec {
    /// 工具名，模型据此调用；同一请求内必须唯一。
    pub name: String,
    /// 给模型看的能力说明。
    pub description: String,
    /// JSON Schema 形式的参数定义，必须是 object。
    pub parameters: Value,
}

impl ToolSpec {
    /// 构造工具声明。
    pub fn new(name: impl Into<String>, description: impl Into<String>, parameters: Value) -> Self {
        Self {
            name: name.into(),
            description: description.into(),
            parameters,
        }
    }

    /// 无参数工具的快捷构造。
    pub fn without_parameters(name: impl Into<String>, description: impl Into<String>) -> Self {
        Self::new(name, description, serde_json::json!({"type": "object", "properties": {}}))
    }

    /// 校验声明是否能交给模型。
    pub fn validate(&self) -> Result<(), String> {
        if self.name.trim().is_empty() {
            return Err("工具名不能为空".to_string());
        }

        if self.description.trim().is_empty() {
            return Err(format!("工具 {} 缺少说明", self.name));
        }

        if !self.parameters.is_object() {
            return Err(format!("工具 {} 的参数定义必须是 JSON object", self.name));
        }

        Ok(())
    }
}

/// 模型请求的一次工具调用。
#[derive(Debug, Clone, PartialEq)]
pub struct ToolCall {
    /// 提供方给的调用 id，回传结果时原样带回。
    pub id: String,
    pub name: String,
    /// **原始 JSON 字符串**：流式接收期间保持模型输出的字节不变，不提前解析。
    pub arguments: String,
}

impl ToolCall {
    pub fn new(id: impl Into<String>, name: impl Into<String>, arguments: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            name: name.into(),
            arguments: arguments.into(),
        }
    }

    /// 解析参数；参数不是合法 JSON 时返回错误而不是 panic。
    pub fn parse_arguments(&self) -> Result<Value, String> {
        if self.arguments.trim().is_empty() {
            return Ok(Value::Object(serde_json::Map::new()));
        }

        serde_json::from_str(&self.arguments)
            .map_err(|err| format!("工具 {} 的参数不是合法 JSON：{err}", self.name))
    }
}

/// 工具执行结果。
#[derive(Debug, Clone, PartialEq)]
pub struct ToolResult {
    /// 对应 `ToolCall::id`。
    pub tool_call_id: String,
    pub content: String,
    /// 执行失败时置位，让模型知道这次调用没有成功。
    pub is_error: bool,
}

impl ToolResult {
    /// 成功结果。
    pub fn success(tool_call_id: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            tool_call_id: tool_call_id.into(),
            content: content.into(),
            is_error: false,
        }
    }

    /// 失败结果。
    pub fn error(tool_call_id: impl Into<String>, content: impl Into<String>) -> Self {
        Self {
            tool_call_id: tool_call_id.into(),
            content: content.into(),
            is_error: true,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validate_rejects_blank_name() {
        let spec = ToolSpec::new("  ", "说明", serde_json::json!({"type": "object"}));
        assert!(spec.validate().is_err());
    }

    #[test]
    fn validate_rejects_non_object_parameters() {
        let spec = ToolSpec::new("echo", "回显", serde_json::json!("not-an-object"));
        assert!(spec.validate().is_err());
    }

    #[test]
    fn validate_accepts_well_formed_spec() {
        let spec = ToolSpec::without_parameters("now", "返回当前时间");
        assert!(spec.validate().is_ok());
    }

    #[test]
    fn parse_arguments_treats_blank_as_empty_object() {
        let call = ToolCall::new("call_1", "now", "");
        assert_eq!(call.parse_arguments().unwrap(), serde_json::json!({}));
    }

    #[test]
    fn parse_arguments_reports_invalid_json() {
        let call = ToolCall::new("call_1", "now", "{oops");
        assert!(call.parse_arguments().is_err());
    }
}
