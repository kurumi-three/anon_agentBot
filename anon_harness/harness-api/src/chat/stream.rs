//! SSE 流式响应解析：OpenAI 兼容协议族共用。
//!
//! 逐行读 `data:` 负载，边解析边回调增量；结束时拼出与普通响应同形的 [`Reply`]。
//! 工具调用是**分片**到达的：按 `index` 归并、`arguments` 逐片拼接，最后才成为完整调用。

use std::collections::BTreeMap;
use std::io::BufRead;

use crate::agent::Usage;
use crate::context::message::ToolCall;
use crate::model::{Delta, Reply};

use super::dialect::{empty_reply_reason, into_usage};
use super::wire::StreamChunk;

/// 解析一段 SSE 流：增量交给 `on_delta`，返回最终回复。
pub(crate) fn decode_stream(
    reader: Box<dyn BufRead>,
    backend: &str,
    on_delta: &mut dyn FnMut(Delta),
) -> Result<Reply, String> {
    let mut accumulator = Accumulator::default();
    // 同一个 SSE 事件的多行 `data:` 要拼起来再解析；空行是事件边界
    let mut payload = String::new();

    for line in reader.lines() {
        let line = line.map_err(|error| format!("读取流失败：{error}"))?;
        let line = line.trim_end_matches('\r');

        if line.is_empty() {
            if !payload.is_empty() {
                let done = accumulator.consume(&payload, backend, on_delta)?;
                payload.clear();

                if done {
                    break;
                }
            }

            continue;
        }

        // 其余 SSE 字段（event: / id: / ": keep-alive"）与增量无关
        let Some(data) = line.strip_prefix("data:") else {
            continue;
        };

        if !payload.is_empty() {
            payload.push('\n');
        }

        payload.push_str(data.trim_start());
    }

    // 流没有以空行收尾时，最后一段负载也要处理
    if !payload.is_empty() {
        let _ = accumulator.consume(&payload, backend, on_delta)?;
    }

    accumulator.finish(backend)
}

/// 一次流式响应的累加状态。
#[derive(Default)]
struct Accumulator {
    /// 正文。
    text: String,
    /// 推理内容。
    reasoning: String,
    /// 工具调用分片：按 index 归并（BTreeMap 保证输出顺序稳定）。
    tool_calls: BTreeMap<usize, ToolCallBuilder>,
    /// 最后一块给出的用量。
    usage: Option<Usage>,
    /// 最后一块给出的结束原因。
    finish_reason: Option<String>,
}

/// 一次工具调用的分片累加。
#[derive(Default)]
struct ToolCallBuilder {
    id: String,
    name: String,
    arguments: String,
}

impl Accumulator {
    /// 处理一条 `data:` 负载；返回是否是结束标记 `[DONE]`。
    fn consume(
        &mut self,
        payload: &str,
        backend: &str,
        on_delta: &mut dyn FnMut(Delta),
    ) -> Result<bool, String> {
        if payload.trim() == "[DONE]" {
            return Ok(true);
        }

        let chunk: StreamChunk = serde_json::from_str(payload)
            .map_err(|error| format!("「{backend}」流式响应解析失败：{error}"))?;

        if let Some(usage) = chunk.usage {
            self.usage = Some(into_usage(usage));
        }

        for choice in chunk.choices {
            let delta = choice.delta;

            if let Some(content) = delta.content.filter(|content| !content.is_empty()) {
                self.text.push_str(&content);
                on_delta(Delta::Text(content));
            }

            if let Some(reasoning) = delta
                .reasoning_content
                .filter(|reasoning| !reasoning.is_empty())
            {
                self.reasoning.push_str(&reasoning);
                on_delta(Delta::Reasoning(reasoning));
            }

            for call in delta.tool_calls.unwrap_or_default() {
                let builder = self.tool_calls.entry(call.index).or_default();

                if let Some(id) = call.id {
                    builder.id = id;
                }

                if let Some(function) = call.function {
                    if let Some(name) = function.name {
                        builder.name.push_str(&name);
                    }

                    if let Some(arguments) = function.arguments {
                        builder.arguments.push_str(&arguments);
                    }
                }
            }

            if choice.finish_reason.is_some() {
                self.finish_reason = choice.finish_reason;
            }
        }

        Ok(false)
    }

    /// 收尾：拼成 canonical 回复；整段没有内容时按"空回复"报错。
    fn finish(self, backend: &str) -> Result<Reply, String> {
        let Self {
            text,
            reasoning,
            tool_calls,
            usage,
            finish_reason,
        } = self;

        let tool_calls: Vec<ToolCall> = tool_calls
            .into_iter()
            .filter(|(_, call)| !call.name.is_empty())
            .map(|(_, call)| ToolCall::new(call.id, call.name, call.arguments))
            .collect();

        let reasoning = if reasoning.is_empty() {
            None
        } else {
            Some(reasoning)
        };

        if text.trim().is_empty() && reasoning.is_none() && tool_calls.is_empty() {
            return Err(empty_reply_reason(&finish_reason, backend));
        }

        Ok(Reply {
            text,
            reasoning,
            tool_calls,
            usage,
            finish_reason,
        })
    }
}
