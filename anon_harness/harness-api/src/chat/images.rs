//! 请求级图片预算：超预算时把最老的历史图片换成文本占位。
//!
//! 图片挂在历史消息上常驻，而每次请求都会把它们重新编码进请求体。没有上限时，
//! 一条长会话最终会撞上服务端或网关的请求体上限，此后**每一次**请求都失败 ——
//! 会话再也走不动，只能新开。预算约束的是"这次请求带几张"，不动历史：
//! 被挤掉的图片换成一行稳定占位文本，模型仍知道那里曾有图，需要时用 `read_image` 重读。

use std::borrow::Cow;

use crate::context::message::{ImagePart, Message};

/// 一条路线一次请求能带多少图片。
///
/// 两个上限都按**实际发送的形状**算：协议里图片是 `data:` URL，所以字节记账用 base64 长度。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ImageBudget {
    /// 保留的图片张数上限；[`usize::MAX`] 表示不限。
    pub max_images: usize,
    /// 保留图片的 base64 字节总量上限；[`usize::MAX`] 表示不限。
    pub max_bytes: usize,
    /// 张数溢出时一次移除的整张数（向上取整到该量子，避免每加一张就重写一次请求前缀）。
    pub count_quantum: usize,
    /// 字节溢出时一次移除的整数字节数（向上取整到该量子）。
    pub byte_quantum: usize,
}

impl ImageBudget {
    /// 不设上限：投影退化为原样返回。
    pub const UNLIMITED: Self = Self {
        max_images: usize::MAX,
        max_bytes: usize::MAX,
        count_quantum: 1,
        byte_quantum: 1,
    };

    /// 是否一项上限都没设。
    pub const fn is_unlimited(&self) -> bool {
        self.max_images == usize::MAX && self.max_bytes == usize::MAX
    }
}

impl Default for ImageBudget {
    /// 50 张 / 20 MiB（base64 后）/ 张数量子 10 / 字节量子 1 MiB。
    ///
    /// 张数取 50：主流视觉路线的单请求图片上限在 50 上下；字节取 20 MiB：够放十几张
    /// 1 MiB 的图片，又给系统提示、历史与工具声明留出请求余量。两个值都是能配的默认，
    /// 不是硬约束。
    fn default() -> Self {
        Self {
            max_images: 50,
            max_bytes: 20 * 1024 * 1024,
            count_quantum: 10,
            byte_quantum: 1024 * 1024,
        }
    }
}

/// 按预算投影一次请求的上下文。
///
/// 返回借用（没有图片超预算）或一份浅拷贝：图片字节是 `Arc<[u8]>`，克隆消息不复制图片，
/// 只有被挤掉的那些图片从 `images` 里移除、并在同一消息的正文末尾追加占位行。
pub fn project<'a>(messages: &'a [Message], budget: &ImageBudget) -> Cow<'a, [Message]> {
    if budget.is_unlimited() {
        return Cow::Borrowed(messages);
    }

    let lengths = base64_lengths(messages);
    let drop = offloaded_prefix_count(&lengths, budget);

    if drop == 0 {
        return Cow::Borrowed(messages);
    }

    let mut projected = messages.to_vec();
    let mut remaining = drop;

    for message in projected.iter_mut() {
        if remaining == 0 {
            break;
        }

        if message.images.is_empty() {
            continue;
        }

        // 最老优先：消息顺序即出现顺序，消息内也按数组顺序取前缀
        let take = remaining.min(message.images.len());
        let dropped: Vec<ImagePart> = message.images.drain(..take).collect();

        let mut text = message.content.take();

        for image in &dropped {
            append_placeholder(&mut text, image);
        }

        message.content = text;
        remaining -= take;
    }

    Cow::Owned(projected)
}

/// 按出现顺序收集每张保留图片的 base64 编码长度（最老优先）。
fn base64_lengths(messages: &[Message]) -> Vec<usize> {
    let mut lengths = Vec::new();

    for message in messages {
        for image in &message.images {
            lengths.push(image.data.len().div_ceil(3) * 4);
        }
    }

    lengths
}

/// 要挤掉多少张最老的图片。
///
/// 只有张数或字节超限时才移除；移除量按量子向上取整，所以一次溢出会顺带清掉同一量子内
/// 的其余图片 —— 请求前缀因此不会每加一张图就重写一次。
fn offloaded_prefix_count(lengths: &[usize], budget: &ImageBudget) -> usize {
    let total: usize = lengths.iter().sum();
    let excess_count = lengths.len().saturating_sub(budget.max_images);
    let excess_bytes = total.saturating_sub(budget.max_bytes);

    if excess_count == 0 && excess_bytes == 0 {
        return 0;
    }

    let count_quantum = budget.count_quantum.max(1);
    let byte_quantum = budget.byte_quantum.max(1);
    let remove_count = if excess_count == 0 {
        0
    } else {
        excess_count.div_ceil(count_quantum) * count_quantum
    };
    let remove_bytes = if excess_bytes == 0 {
        0
    } else {
        excess_bytes.div_ceil(byte_quantum) * byte_quantum
    };

    let mut count = 0;
    let mut removed = 0;

    for &length in lengths {
        // 字节量子大于 1 时要求严格越过目标：量子对齐本身就是"多清一点"，
        // 只溢出几字节却停在边界上，下一张又要重算一次前缀
        let bytes_met = remove_bytes == 0
            || if byte_quantum == 1 {
                removed >= remove_bytes
            } else {
                removed > remove_bytes
            };

        if count >= remove_count && bytes_met {
            break;
        }

        removed += length;
        count += 1;
    }

    count
}

/// 把占位行追加到正文末尾；正文为空时占位行就是正文。
fn append_placeholder(content: &mut Option<String>, image: &ImagePart) {
    let mut text = content.take().unwrap_or_default();

    if !text.is_empty() && !text.ends_with('\n') {
        text.push('\n');
    }

    text.push_str(&omitted_image_line(image));
    *content = Some(text);
}

/// 模型看到的占位：名字、类型、大小，以及"怎么再看到图"。
fn omitted_image_line(image: &ImagePart) -> String {
    let label = image.label.as_deref().unwrap_or("image");

    format!(
        "[image omitted to fit the request image budget: \"{label}\" ({}, {}); call read_image to view it again]",
        image.media_type.mime(),
        human_bytes(image.data.len())
    )
}

/// 字节数的人类可读形状（KiB / MiB 一位小数）。
fn human_bytes(bytes: usize) -> String {
    const KIB: usize = 1024;

    if bytes < KIB {
        return format!("{bytes} bytes");
    }

    let kib = bytes as f64 / KIB as f64;

    if kib < KIB as f64 {
        return format!("{kib:.1} KiB");
    }

    format!("{:.1} MiB", kib / KIB as f64)
}
