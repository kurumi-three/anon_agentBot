//! Qwen3 的对话渲染（ChatML）与生成结果拆分。
//!
//! 为什么自己渲染：模板决定输出形状里有没有 `<think>` 段，交给服务端套模板
//! 输入就不可复现了。规则取自 GGUF 内嵌的 `tokenizer.chat_template`：
//!
//! ```text
//! 不开思考：'<|im_start|>assistant\n' + '<think>\n\n</think>\n\n'
//! 开思考  ：'<|im_start|>assistant\n'
//! ```
//!
//! 不支持的字段（工具调用、`tool` 角色、图片）**报错而不是悄悄丢掉** ——
//! 丢掉字段是无声的数据损坏，而本地 0.6B 模型也确实没有工具调用能力。

use harness_api::context::Message;
use harness_api::model::Fatal;

/// 把 canonical 消息渲染成一段完整 prompt。
///
/// `thinking` 只影响 assistant 起始标记之后：关闭时注入空的 think 块，
/// 让模型的输出直接从正文开始。
pub fn render(messages: &[Message], thinking: bool) -> Result<String, Fatal> {
    let mut prompt = String::new();

    for message in messages {
        // 这几项本地模板表达不出来：报出来，别静默降级成一段看起来正常的对话
        if message.name.is_some() {
            return Err(Fatal::unsupported("name", "ChatML 模板不发送该字段"));
        }

        if !message.tool_calls.is_empty() {
            return Err(Fatal::unsupported(
                "tool_calls",
                "本地 qwen3 后端不支持工具调用",
            ));
        }

        if message.tool_call_id.is_some() {
            return Err(Fatal::unsupported(
                "tool_call_id",
                "本地 qwen3 后端不支持工具结果回传",
            ));
        }

        if !message.images.is_empty() {
            return Err(Fatal::unsupported("images", "本地 qwen3 后端是纯文本模型"));
        }

        let content = message.content.as_deref().unwrap_or("");

        prompt.push_str("<|im_start|>");
        prompt.push_str(message.role.as_str());
        prompt.push('\n');
        prompt.push_str(content);
        prompt.push_str("<|im_end|>\n");
    }

    prompt.push_str("<|im_start|>assistant\n");

    if !thinking {
        prompt.push_str("<think>\n\n</think>\n\n");
    }

    Ok(prompt)
}

/// 生成文本 → （思考内容, 正文）；没有思考段时前者为 `None`。
///
/// 流式生成时正文已经逐段发出，这里只服务 [`decode`](super::Qwen3) 那条路。
pub fn split(text: &str) -> (Option<String>, String) {
    let Some(position) = text.find("</think>") else {
        return (None, text.trim_start_matches('\n').to_string());
    };

    let head = &text[..position];
    let tail = &text[position + "</think>".len()..];
    let reasoning = head
        .strip_prefix("<think>")
        .unwrap_or(head)
        .trim_matches('\n');

    (
        if reasoning.is_empty() {
            None
        } else {
            Some(reasoning.to_string())
        },
        tail.trim_start_matches('\n').to_string(),
    )
}
