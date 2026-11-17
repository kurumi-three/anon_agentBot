//! `read_image`：读取一张本地图片，把图片本身交给模型查看。
//!
//! 行为对齐 dsh 的 `read_image`：模型拿到的是图片内容（不是路径），由多模态模型自己看。
//! 当前模型路线不收图时直接失败并说清楚 —— 把路径当文本回给模型没有意义。
//!
//! 边界纪律：只读，走 `harness:fs`（读拒绝名单照样生效）；不审批（没有副作用）。

use std::path::Path;

use harness_api::context::{ImageMediaType, ImagePart};
use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 模型可见名。
pub const NAME: &str = "read_image";

/// 单张图片的字节上限：没有解码/缩放能力，超限只能拒绝。
const MAX_BYTES: u64 = 8 * 1024 * 1024;

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: ReadImage = ReadImage;

/// 读图工具。
pub struct ReadImage;

#[derive(Debug, Deserialize)]
struct Args {
    /// 要读取的图片路径；相对路径按会话工作区解析。
    path: String,
}

impl Tool for ReadImage {
    fn name(&self) -> &'static str {
        NAME
    }

    fn description(&self) -> &'static str {
        "读取本地 PNG / JPEG / WebP / GIF 图片，把图片交给模型查看。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"path":{"type":"string","description":"要读取的图片路径；相对路径按会话工作区解析，支持 .png / .jpg / .jpeg / .webp / .gif，上限 8 MiB"}},"required":["path"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok(outcome) => outcome,
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl ReadImage {
    fn run(&self, arguments: &str, context: &ToolContext) -> Result<ToolOutcome, String> {
        if !context.accepts_images {
            return Err(
                "当前模型路线未声明图片输入（配置 params.images 或设置 HARNESS_IMAGES 可声明），\
                 无法把图片交给模型查看"
                    .to_string(),
            );
        }

        let args: Args = support::parse_args(arguments)?;
        let path = support::resolve_path(context.policy, &args.path)?;
        let fs = support::fs()?;
        let metadata = fs.stat(&path).map_err(|error| error.to_string())?;

        if metadata.is_dir {
            return Err(format!("目标是目录，不能当图片读：{}", path.display()));
        }

        if !metadata.is_file {
            return Err(format!("目标不是普通文件：{}", path.display()));
        }

        if metadata.len > MAX_BYTES {
            return Err(format!(
                "图片过大（{} 字节，上限 {MAX_BYTES} 字节）：{}",
                metadata.len,
                path.display()
            ));
        }

        let media_type = media_type(&path)?;
        let data = fs
            .read_bytes(&path, Some(context.policy))
            .map_err(|error| error.to_string())?;

        verify_magic(media_type, &data, &path)?;

        let detail = match png_dimensions(&data) {
            Some((width, height)) => format!(
                "{}, {width}x{height}, {} bytes",
                media_type.mime(),
                data.len()
            ),
            None => format!("{}, {} bytes", media_type.mime(), data.len()),
        };
        let text = format!("Read image {} ({detail}).", path.display());
        let label = path
            .file_name()
            .map(|name| name.to_string_lossy().into_owned())
            .unwrap_or_else(|| "image".to_string());

        Ok(ToolOutcome::ok_with_images(
            text,
            vec![ImagePart::new(media_type, data).with_label(label)],
        ))
    }
}

/// 扩展名 → 媒体类型；不认识的格式在读到字节之前就拒绝。
fn media_type(path: &Path) -> Result<ImageMediaType, String> {
    let Some(extension) = path.extension() else {
        return Err(format!(
            "只能读取 .png / .jpg / .jpeg / .webp / .gif（没有扩展名）：{}",
            path.display()
        ));
    };

    match extension.to_string_lossy().to_ascii_lowercase().as_str() {
        "png" => Ok(ImageMediaType::Png),
        "jpg" | "jpeg" => Ok(ImageMediaType::Jpeg),
        "webp" => Ok(ImageMediaType::Webp),
        "gif" => Ok(ImageMediaType::Gif),
        other => Err(format!("不支持的图片格式 .{other}：{}", path.display())),
    }
}

/// 文件头校验：扩展名说是图片，内容也得是，否则发给模型只会换来一个 400。
fn verify_magic(media_type: ImageMediaType, data: &[u8], path: &Path) -> Result<(), String> {
    let ok = match media_type {
        ImageMediaType::Png => data.starts_with(b"\x89PNG\r\n\x1a\n"),
        ImageMediaType::Jpeg => data.starts_with(&[0xFF, 0xD8, 0xFF]),
        ImageMediaType::Gif => data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a"),
        ImageMediaType::Webp => data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP"),
    };

    if ok {
        Ok(())
    } else {
        Err(format!(
            "文件内容与扩展名不符（期望 {}）：{}",
            media_type.mime(),
            path.display()
        ))
    }
}

/// PNG 的宽高：IHDR 固定在签名之后的偏移 16..24；其它格式不解析。
fn png_dimensions(data: &[u8]) -> Option<(u32, u32)> {
    if data.len() < 24 || !data.starts_with(b"\x89PNG\r\n\x1a\n") {
        return None;
    }

    let width = u32::from_be_bytes([data[16], data[17], data[18], data[19]]);
    let height = u32::from_be_bytes([data[20], data[21], data[22], data[23]]);

    Some((width, height))
}
