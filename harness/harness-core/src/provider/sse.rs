//! Server-Sent Events 分帧。
//!
//! 只做协议分帧，不理解业务语义：按空行切帧、拼接同一帧内的多个 `data:` 行、
//! 忽略 `:` 开头的注释行。注释行不是可有可无的细节——DeepSeek 在等待推理开始期间
//! 会持续发送 `: keep-alive`，不忽略就会把注释当成数据去解析。

/// 一个 SSE 事件。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SseEvent {
    /// `event:` 字段；多数 OpenAI 兼容服务端不发。
    pub event: Option<String>,
    /// 拼接后的 `data:` 内容。
    pub data: String,
}

/// 增量解码器：喂入任意切分的文本块，产出完整事件。
///
/// 网络分块与 SSE 帧没有任何对应关系，一帧可能跨多个 read，一次 read 也可能包含多帧，
/// 所以必须缓冲到看见空行为止。
#[derive(Debug, Default)]
pub struct SseDecoder {
    buffer: String,
    event_name: Option<String>,
    data_lines: Vec<String>,
}

impl SseDecoder {
    pub fn new() -> Self {
        Self::default()
    }

    /// 喂入一段文本，返回本次能解析出的完整事件。
    pub fn push(&mut self, chunk: &str) -> Vec<SseEvent> {
        self.buffer.push_str(chunk);

        let mut events = Vec::new();

        while let Some(index) = self.buffer.find('\n') {
            let mut line = self.buffer[..index].to_string();
            self.buffer.drain(..=index);

            if line.ends_with('\r') {
                line.pop();
            }

            if let Some(event) = self.handle_line(&line) {
                events.push(event);
            }
        }

        events
    }

    /// 流结束时冲刷残余：少数服务端不发最后一个换行与空行。
    pub fn finish(&mut self) -> Option<SseEvent> {
        if !self.buffer.is_empty() {
            let mut line = std::mem::take(&mut self.buffer);

            if line.ends_with('\r') {
                line.pop();
            }

            self.handle_line(&line);
        }

        self.take_event()
    }

    fn handle_line(&mut self, line: &str) -> Option<SseEvent> {
        // 空行表示一帧结束
        if line.is_empty() {
            return self.take_event();
        }

        // 注释行（keep-alive），直接丢弃
        if line.starts_with(':') {
            return None;
        }

        // 首个冒号后紧跟一个可选空格，其余部分属值
        let (field, value) = match line.split_once(':') {
            Some((field, value)) => (field, value.strip_prefix(' ').unwrap_or(value)),
            None => (line, ""),
        };

        match field {
            "event" => self.event_name = Some(value.to_string()),
            "data" => self.data_lines.push(value.to_string()),
            // id / retry 等字段对本适配器没有意义
            _ => {}
        }

        None
    }

    fn take_event(&mut self) -> Option<SseEvent> {
        if self.data_lines.is_empty() {
            self.event_name = None;
            return None;
        }

        let data = self.data_lines.join("\n");
        self.data_lines.clear();

        Some(SseEvent {
            event: self.event_name.take(),
            data,
        })
    }
}
