//! 当前时间上下文。
//!
//! 模型不知道「现在」是什么时候，而时间几乎影响每一个判断（今天、最近、还有几天），
//! 所以每次请求都带上。时区取系统本地时区。

use chrono::{DateTime, Local, Utc};

use harness_api::context::{ContextSection, ContextSource, Priority};

/// 时间来源。
pub struct TimeSource {
    /// 是否额外附上 UTC 时间。
    with_utc: bool,
}

impl TimeSource {
    pub fn new() -> Self {
        Self { with_utc: false }
    }

    /// 同时给出 UTC 时间（跨时区协作时有用）。
    pub fn with_utc(mut self) -> Self {
        self.with_utc = true;
        self
    }
}

impl Default for TimeSource {
    fn default() -> Self {
        Self::new()
    }
}

impl ContextSource for TimeSource {
    fn name(&self) -> &str {
        "time"
    }

    fn collect(&self) -> Vec<ContextSection> {
        let now: DateTime<Local> = Local::now();
        let mut body = now.format("%Y-%m-%d %H:%M:%S %:z").to_string();

        if self.with_utc {
            body.push_str(&format!(
                "\nUTC：{}",
                Utc::now().format("%Y-%m-%d %H:%M:%S")
            ));
        }

        vec![ContextSection::new(self.name(), "当前时间", body).with_priority(Priority::High)]
    }
}
