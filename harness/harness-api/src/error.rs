//! 提供方无关的失败分类。
//!
//! 分类 code 固定不随文案变化，供上层做稳定的错误处理、重试与降级判断。
//! 适配器负责把自己协议的错误（HTTP 状态、响应体、传输异常）翻译成这里的变体。

use thiserror::Error;

/// 一次模型调用的失败。
#[derive(Debug, Error)]
pub enum ProviderError {
    /// 凭据缺失、无效或被拒绝（HTTP 401/403）。
    #[error("鉴权失败：{0}")]
    Auth(String),
    /// 额度不足或账号欠费。
    #[error("额度不足：{0}")]
    Quota(String),
    /// 触发限流（HTTP 429）。
    #[error("触发限流：{0}")]
    RateLimit(String),
    /// 请求超出模型的上下文窗口。
    #[error("超出上下文窗口：{0}")]
    ContextWindowExceeded(String),
    /// 请求本身不合法：参数、模型名、工具定义等。
    #[error("请求无效：{0}")]
    InvalidRequest(String),
    /// 提供方服务端错误（HTTP 5xx）。
    #[error("服务端错误：{0}")]
    Server(String),
    /// 传输层失败：连接、DNS、TLS、代理等。
    #[error("传输失败：{0}")]
    Transport(String),
    /// 调用方主动取消。
    #[error("已取消")]
    Aborted,
    /// 超时：连接超时、响应超时或流空闲超时。
    #[error("超时：{0}")]
    Timeout(String),
    /// 响应不符合协议：JSON 解析失败、字段缺失或类型不符。
    #[error("响应格式错误：{0}")]
    MalformedResponse(String),
    /// 流在收到终止分片前关闭。
    #[error("流提前关闭：{0}")]
    StreamClosed(String),
    /// 正常结束但没有任何内容产出。
    #[error("空响应")]
    EmptyResponse,
}

impl ProviderError {
    /// 稳定的分类 code，供上层匹配。
    pub fn code(&self) -> &'static str {
        match self {
            Self::Auth(_) => "AUTH",
            Self::Quota(_) => "QUOTA",
            Self::RateLimit(_) => "RATE_LIMIT",
            Self::ContextWindowExceeded(_) => "CONTEXT_WINDOW_EXCEEDED",
            Self::InvalidRequest(_) => "INVALID_REQUEST",
            Self::Server(_) => "SERVER",
            Self::Transport(_) => "TRANSPORT",
            Self::Aborted => "ABORTED",
            Self::Timeout(_) => "TIMEOUT",
            Self::MalformedResponse(_) => "MALFORMED_RESPONSE",
            Self::StreamClosed(_) => "STREAM_CLOSED",
            Self::EmptyResponse => "EMPTY_RESPONSE",
        }
    }

    /// 是否值得重试。
    ///
    /// 只有临时性失败才重试：鉴权、请求不合法、超出上下文这类问题重试不会改变结果。
    pub fn is_retryable(&self) -> bool {
        matches!(
            self,
            Self::RateLimit(_)
                | Self::Server(_)
                | Self::Transport(_)
                | Self::Timeout(_)
                | Self::StreamClosed(_)
                | Self::EmptyResponse
        )
    }

    /// 调用方是否主动中止了这次调用。
    pub fn is_aborted(&self) -> bool {
        matches!(self, Self::Aborted)
    }
}

/// 提供方在带状态码失败时使用的分类入口。
///
/// 适配器先做最可靠的状态码判定，再由具体协议用响应体细化（例如 400 里带着
/// 上下文超限的说明时归为 `ContextWindowExceeded` 而不是笼统的 `InvalidRequest`）。
pub fn classify_status(status: u16, body: &str) -> ProviderError {
    let detail = summarize(body);

    match status {
        401 | 403 => ProviderError::Auth(detail),
        402 => ProviderError::Quota(detail),
        429 => ProviderError::RateLimit(detail),
        400..=499 if looks_like_context_overflow(&detail) => {
            ProviderError::ContextWindowExceeded(detail)
        }
        400..=499 => ProviderError::InvalidRequest(detail),
        500..=599 => ProviderError::Server(detail),
        _ => ProviderError::InvalidRequest(detail),
    }
}

/// 响应体过长时截断，避免把整段 HTML 错误页塞进错误链。
fn summarize(body: &str) -> String {
    const LIMIT: usize = 500;

    let trimmed = body.trim();
    if trimmed.chars().count() <= LIMIT {
        return trimmed.to_string();
    }

    let head: String = trimmed.chars().take(LIMIT).collect();
    format!("{head}…（已截断）")
}

/// 粗略识别上下文超限：各家的措辞不同，这里只做人尽皆知的几种匹配。
fn looks_like_context_overflow(detail: &str) -> bool {
    let lowered = detail.to_ascii_lowercase();
    const MARKERS: [&str; 5] = [
        "context length",
        "context_length",
        "maximum context",
        "too many tokens",
        "context window",
    ];

    MARKERS.iter().any(|marker| lowered.contains(marker))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn code_is_stable() {
        assert_eq!(ProviderError::Aborted.code(), "ABORTED");
        assert_eq!(ProviderError::Auth("x".into()).code(), "AUTH");
        assert_eq!(ProviderError::EmptyResponse.code(), "EMPTY_RESPONSE");
    }

    #[test]
    fn retryable_only_covers_transient_failures() {
        assert!(ProviderError::RateLimit("x".into()).is_retryable());
        assert!(ProviderError::Server("x".into()).is_retryable());
        assert!(ProviderError::Timeout("x".into()).is_retryable());
        assert!(!ProviderError::Auth("x".into()).is_retryable());
        assert!(!ProviderError::InvalidRequest("x".into()).is_retryable());
        assert!(!ProviderError::Aborted.is_retryable());
    }

    #[test]
    fn classify_maps_status_codes() {
        assert_eq!(classify_status(401, "").code(), "AUTH");
        assert_eq!(classify_status(402, "").code(), "QUOTA");
        assert_eq!(classify_status(429, "").code(), "RATE_LIMIT");
        assert_eq!(classify_status(503, "oops").code(), "SERVER");
        assert_eq!(classify_status(404, "no model").code(), "INVALID_REQUEST");
    }

    #[test]
    fn classify_detects_context_overflow() {
        let err = classify_status(400, r#"{"error":{"message":"This model's maximum context length is 65536 tokens"}}"#);
        assert_eq!(err.code(), "CONTEXT_WINDOW_EXCEEDED");
    }

    #[test]
    fn summarize_truncates_long_body() {
        let long = "x".repeat(900);
        let err = classify_status(500, &long);
        assert!(err.to_string().contains("已截断"));
    }
}
