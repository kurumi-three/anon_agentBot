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

#[cfg(test)]
mod tests {
    use super::*;

    fn data_of(events: &[SseEvent]) -> Vec<&str> {
        events.iter().map(|event| event.data.as_str()).collect()
    }

    #[test]
    fn parses_a_single_frame() {
        let mut decoder = SseDecoder::new();
        let events = decoder.push("data: {\"a\":1}\n\n");

        assert_eq!(data_of(&events), vec!["{\"a\":1}"]);
    }

    #[test]
    fn buffers_frames_split_across_reads() {
        let mut decoder = SseDecoder::new();
        assert!(decoder.push("data: {\"a\"").is_empty());
        assert!(decoder.push(":1}").is_empty());

        let events = decoder.push("\n\n");
        assert_eq!(data_of(&events), vec!["{\"a\":1}"]);
    }

    #[test]
    fn parses_multiple_frames_in_one_read() {
        let mut decoder = SseDecoder::new();
        let events = decoder.push("data: one\n\ndata: two\n\n");

        assert_eq!(data_of(&events), vec!["one", "two"]);
    }

    #[test]
    fn handles_crlf_framing() {
        let mut decoder = SseDecoder::new();
        let events = decoder.push("data: hello\r\n\r\n");

        assert_eq!(data_of(&events), vec!["hello"]);
    }

    #[test]
    fn ignores_comment_lines() {
        let mut decoder = SseDecoder::new();
        let events = decoder.push(": keep-alive\n\n: keep-alive\n\ndata: real\n\n");

        assert_eq!(data_of(&events), vec!["real"]);
    }

    #[test]
    fn joins_multiple_data_lines_in_one_frame() {
        let mut decoder = SseDecoder::new();
        let events = decoder.push("data: line1\ndata: line2\n\n");

        assert_eq!(data_of(&events), vec!["line1\nline2"]);
    }

    #[test]
    fn keeps_event_name_when_present() {
        let mut decoder = SseDecoder::new();
        let events = decoder.push("event: ping\ndata: {}\n\n");

        assert_eq!(events[0].event.as_deref(), Some("ping"));
    }

    #[test]
    fn finish_flushes_trailing_frame_without_blank_line() {
        let mut decoder = SseDecoder::new();
        assert!(decoder.push("data: tail").is_empty());

        let event = decoder.finish().expect("应冲刷出残余帧");
        assert_eq!(event.data, "tail");
        assert!(decoder.finish().is_none());
    }

    #[test]
    fn blank_frames_produce_no_event() {
        let mut decoder = SseDecoder::new();
        assert!(decoder.push("\n\n\n").is_empty());
    }
}
