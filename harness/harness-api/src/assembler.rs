//! 分片 → 完整助手回合的增量组装。
//!
//! 适配器只负责产出分片，拼接文本、按 `index` 合并工具调用、记录用量这些活都在这里，
//! 因此每个适配器都只需要实现"翻译"一件事。

use std::collections::BTreeMap;

use futures::StreamExt;

use crate::error::ProviderError;
use crate::message::Message;
use crate::stream::{ChatStream, FinishReason, StreamChunk, Usage};
use crate::tool::ToolCall;

/// 组装完成的助手回合。
#[derive(Debug, Clone, PartialEq)]
pub struct AssistantTurn {
    /// 可见文本。
    pub content: String,
    /// 推理内容（可能为空，取决于模型与是否开启 thinking）。
    pub reasoning: String,
    pub tool_calls: Vec<ToolCall>,
    pub usage: Usage,
    /// 终止分片给出的结束原因；正常收流时必定为 `Some`。
    pub finish_reason: Option<FinishReason>,
}

impl AssistantTurn {
    /// 转成可追加进历史的助手消息。
    ///
    /// 推理内容会一并带上：thinking 模式下只要回合带工具调用，下一轮请求就必须回传它，
    /// 否则提供方会直接拒绝（DeepSeek 报 `Missing reasoning_content field ...`）。
    pub fn into_message(self) -> Message {
        let AssistantTurn {
            content,
            reasoning,
            tool_calls,
            ..
        } = self;

        let mut message = if tool_calls.is_empty() {
            Message::assistant(content)
        } else {
            let mut message = Message::assistant_tool_calls(tool_calls);
            message.content = content;
            message
        };

        if !reasoning.is_empty() {
            message.reasoning = Some(reasoning);
        }

        message
    }

    /// 是否请求了工具调用。
    pub fn wants_tools(&self) -> bool {
        !self.tool_calls.is_empty()
    }
}

/// 正在拼接中的工具调用。
#[derive(Debug, Default, Clone)]
struct PartialToolCall {
    id: Option<String>,
    name: Option<String>,
    arguments: String,
}

/// 增量组装器。
///
/// 同一个 `index` 的分片按到达顺序拼接；不同 `index` 各自独立，最终按 index 升序输出。
#[derive(Debug, Default)]
pub struct BlockAssembler {
    text: String,
    reasoning: String,
    tool_calls: BTreeMap<u32, PartialToolCall>,
    usage: Usage,
    finish_reason: Option<FinishReason>,
    saw_any_chunk: bool,
}

impl BlockAssembler {
    pub fn new() -> Self {
        Self::default()
    }

    /// 推入一个分片。
    ///
    /// 终止分片之后再推入任何分片都会失败——那说明适配器没有遵守"`Finish` 之后无内容"的协议。
    pub fn push(&mut self, chunk: StreamChunk) -> Result<(), ProviderError> {
        if self.finish_reason.is_some() {
            return Err(ProviderError::MalformedResponse(
                "收到终止分片后仍有内容分片".to_string(),
            ));
        }

        self.saw_any_chunk = true;

        match chunk {
            StreamChunk::TextDelta(text) => self.text.push_str(&text),
            StreamChunk::ReasoningDelta(text) => self.reasoning.push_str(&text),
            StreamChunk::ToolCallDelta {
                index,
                id,
                name,
                arguments,
            } => {
                let slot = self.tool_calls.entry(index).or_default();

                if let Some(id) = id {
                    slot.id = Some(id);
                }

                if let Some(name) = name {
                    slot.name = Some(name);
                }

                slot.arguments.push_str(&arguments);
            }
            StreamChunk::Usage(usage) => self.usage = usage,
            StreamChunk::Finish(reason) => self.finish_reason = Some(reason),
        }

        Ok(())
    }

    /// 是否已经收到终止分片。
    pub fn is_finished(&self) -> bool {
        self.finish_reason.is_some()
    }

    /// 收尾，产出完整回合。
    pub fn finish(self) -> Result<AssistantTurn, ProviderError> {
        if !self.saw_any_chunk {
            return Err(ProviderError::EmptyResponse);
        }

        let mut tool_calls = Vec::with_capacity(self.tool_calls.len());
        for (index, partial) in self.tool_calls {
            let name = partial.name.ok_or_else(|| {
                ProviderError::MalformedResponse(format!("第 {index} 个工具调用缺少工具名"))
            })?;
            // 少数兼容实现不在首片给 id，这里补一个稳定的本地 id，保证结果能回传。
            let id = partial.id.unwrap_or_else(|| format!("tool_call_{index}"));

            tool_calls.push(ToolCall::new(id, name, partial.arguments));
        }

        Ok(AssistantTurn {
            content: self.text,
            reasoning: self.reasoning,
            tool_calls,
            usage: self.usage,
            finish_reason: self.finish_reason,
        })
    }
}

/// 消费整个分片流，组装出一个完整回合。
///
/// 流在终止分片之前结束会报 `STREAM_CLOSED`，这样上层不会把半截回复当成完整结果。
pub async fn collect_turn(mut stream: ChatStream) -> Result<AssistantTurn, ProviderError> {
    let mut assembler = BlockAssembler::new();

    while let Some(item) = stream.next().await {
        let chunk = item?;
        assembler.push(chunk)?;
    }

    let turn = assembler.finish()?;

    if turn.finish_reason.is_none() {
        return Err(ProviderError::StreamClosed(
            "流在终止分片之前结束".to_string(),
        ));
    }

    Ok(turn)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::stream::FinishReason;

    fn delta(index: u32, id: Option<&str>, name: Option<&str>, args: &str) -> StreamChunk {
        StreamChunk::ToolCallDelta {
            index,
            id: id.map(str::to_string),
            name: name.map(str::to_string),
            arguments: args.to_string(),
        }
    }

    #[test]
    fn assembles_text_and_usage() {
        let mut asm = BlockAssembler::new();
        asm.push(StreamChunk::TextDelta("你".into())).unwrap();
        asm.push(StreamChunk::ReasoningDelta("想".into())).unwrap();
        asm.push(StreamChunk::TextDelta("好".into())).unwrap();
        asm.push(StreamChunk::Usage(Usage {
            prompt_tokens: 3,
            completion_tokens: 2,
            total_tokens: 5,
            cached_tokens: 1,
        }))
        .unwrap();
        asm.push(StreamChunk::Finish(FinishReason::Stop)).unwrap();

        let turn = asm.finish().unwrap();
        assert_eq!(turn.content, "你好");
        assert_eq!(turn.reasoning, "想");
        assert_eq!(turn.usage.total_tokens, 5);
        assert_eq!(turn.finish_reason, Some(FinishReason::Stop));
        assert!(!turn.wants_tools());
    }

    #[test]
    fn concatenates_tool_arguments_across_chunks() {
        let mut asm = BlockAssembler::new();
        asm.push(delta(0, Some("call_1"), Some("search"), "{\"q\":"))
            .unwrap();
        asm.push(delta(0, None, None, "\"rust\"}")).unwrap();
        asm.push(StreamChunk::Finish(FinishReason::ToolCalls)).unwrap();

        let turn = asm.finish().unwrap();
        assert!(turn.wants_tools());
        assert_eq!(turn.tool_calls[0].id, "call_1");
        assert_eq!(turn.tool_calls[0].name, "search");
        assert_eq!(turn.tool_calls[0].arguments, "{\"q\":\"rust\"}");
        assert_eq!(turn.tool_calls[0].parse_arguments().unwrap()["q"], "rust");
    }

    #[test]
    fn keeps_parallel_tool_calls_in_index_order() {
        let mut asm = BlockAssembler::new();
        // 故意乱序到达，输出必须按 index 升序
        asm.push(delta(1, Some("call_b"), Some("second"), "{}"))
            .unwrap();
        asm.push(delta(0, Some("call_a"), Some("first"), "{}"))
            .unwrap();
        asm.push(StreamChunk::Finish(FinishReason::ToolCalls)).unwrap();

        let turn = asm.finish().unwrap();
        assert_eq!(turn.tool_calls[0].name, "first");
        assert_eq!(turn.tool_calls[1].name, "second");
    }

    #[test]
    fn synthesizes_missing_tool_call_id() {
        let mut asm = BlockAssembler::new();
        asm.push(delta(0, None, Some("search"), "{}")).unwrap();
        asm.push(StreamChunk::Finish(FinishReason::ToolCalls)).unwrap();

        let turn = asm.finish().unwrap();
        assert_eq!(turn.tool_calls[0].id, "tool_call_0");
    }

    #[test]
    fn rejects_tool_call_without_name() {
        let mut asm = BlockAssembler::new();
        asm.push(delta(0, Some("call_1"), None, "{}")).unwrap();
        asm.push(StreamChunk::Finish(FinishReason::ToolCalls)).unwrap();

        let err = asm.finish().unwrap_err();
        assert_eq!(err.code(), "MALFORMED_RESPONSE");
    }

    #[test]
    fn rejects_content_after_finish() {
        let mut asm = BlockAssembler::new();
        asm.push(StreamChunk::Finish(FinishReason::Stop)).unwrap();

        let err = asm
            .push(StreamChunk::TextDelta("late".into()))
            .unwrap_err();
        assert_eq!(err.code(), "MALFORMED_RESPONSE");
    }

    #[test]
    fn empty_stream_reports_empty_response() {
        let err = BlockAssembler::new().finish().unwrap_err();
        assert_eq!(err.code(), "EMPTY_RESPONSE");
    }

    #[test]
    fn into_message_carries_reasoning_for_tool_rounds() {
        let mut asm = BlockAssembler::new();
        asm.push(StreamChunk::ReasoningDelta("先查天气".into())).unwrap();
        asm.push(delta(0, Some("call_1"), Some("weather"), "{}")).unwrap();
        asm.push(StreamChunk::Finish(FinishReason::ToolCalls)).unwrap();

        let message = asm.finish().unwrap().into_message();
        assert_eq!(message.role, crate::message::Role::Assistant);
        assert_eq!(message.reasoning.as_deref(), Some("先查天气"));
        assert_eq!(message.tool_calls.len(), 1);
        assert!(message.validate().is_ok());
    }

    #[test]
    fn into_message_of_plain_reply_has_no_tool_calls() {
        let mut asm = BlockAssembler::new();
        asm.push(StreamChunk::TextDelta("答案".into())).unwrap();
        asm.push(StreamChunk::Finish(FinishReason::Stop)).unwrap();

        let message = asm.finish().unwrap().into_message();
        assert_eq!(message.content, "答案");
        assert!(message.tool_calls.is_empty());
        assert!(message.reasoning.is_none());
    }
}
