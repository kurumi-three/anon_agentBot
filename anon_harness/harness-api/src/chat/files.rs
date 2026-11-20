//! Files API 客户端：把图片上传成 `file_id`，消息里只带引用。
//!
//! 属于 Anthropic 兼容 Messages 协议族：`POST {root}/files`（multipart）→ `{id}`，
//! 之后消息里写 `{type:"image", source:{type:"file", file_id}}`。
//! OpenAI 兼容 `/chat/completions` 没有这个能力（`image_url` 不收 `file_id`）。
//!
//! 本版只做上传 + 进程内缓存（同一张图只传一次）；dsh 的配额回收、过期清理、
//! stale-id 重试留给后续阶段 —— 缓存到期（7 天前 1 小时）会重新上传。

use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::Deserialize;

use crate::context::message::{ImageMediaType, ImagePart};

use super::messages::ANTHROPIC_VERSION;
use super::transport::Transport;

/// 引用文件所需的 beta 头：没有它服务端不认 `source.type = "file"`。
pub const FILES_BETA: &str = "files-api-2025-04-14";

/// 上传文件的存活时间：7 天（服务端允许 `3600..=2592000`）。
const FILE_EXPIRY_SECONDS: u32 = 7 * 24 * 60 * 60;

/// 缓存刷新余量：到期前 1 小时重新上传（与 dsh 的默认余量一致）。
const REFRESH_MARGIN: Duration = Duration::from_secs(60 * 60);

/// 一次上传的时限：图片几 MB，给足余量。
const UPLOAD_TIMEOUT: Duration = Duration::from_secs(60);

/// 上传成功后拿到的文件引用。
struct FileRef {
    id: String,
    refresh_at: Instant,
}

/// Files API 客户端 + 进程内缓存。
pub struct FilesClient {
    /// 完整上传地址：`{root}/v1/files`。
    url: String,
    api_key: String,
    transport: Transport,
    cache: Mutex<HashMap<u64, FileRef>>,
}

impl FilesClient {
    /// 按基础地址装配；空地址返回 `None`（视为不启用上传）。
    pub fn new(base: &str, api_key: String) -> Option<Self> {
        let url = files_url(base);

        if url.is_empty() {
            return None;
        }

        Some(Self {
            url,
            api_key,
            transport: Transport::new(UPLOAD_TIMEOUT),
            cache: Mutex::new(HashMap::new()),
        })
    }

    /// 确保这张图有一个可用的 `file_id`：缓存命中直接返回，否则上传。
    pub fn file_id(&self, image: &ImagePart) -> Result<String, String> {
        let key = image_key(image);

        if let Some(id) = self.cached(key) {
            return Ok(id);
        }

        let id = self.upload(image)?;
        self.cache.lock().unwrap().insert(
            key,
            FileRef {
                id: id.clone(),
                refresh_at: Instant::now() + REFRESH_MARGIN,
            },
        );

        Ok(id)
    }

    /// 查缓存；过了刷新点就作废（下次重新上传）。
    fn cached(&self, key: u64) -> Option<String> {
        let mut cache = self.cache.lock().unwrap();
        let record = cache.get(&key)?;

        if record.refresh_at <= Instant::now() {
            cache.remove(&key);

            return None;
        }

        Some(record.id.clone())
    }

    /// 上传一张图，返回服务端给的文件 id。
    fn upload(&self, image: &ImagePart) -> Result<String, String> {
        let filename = match image.label.as_deref() {
            Some(label) => sanitize_filename(label),
            None => format!("image.{}", extension(image.media_type)),
        };
        let (content_type, body) = multipart(image, &filename);
        let headers = vec![
            ("anthropic-version", ANTHROPIC_VERSION.to_string()),
            ("anthropic-beta", FILES_BETA.to_string()),
            ("x-api-key", self.api_key.clone()),
        ];

        let response = self
            .transport
            .post_bytes(&self.url, &headers, &content_type, &body)?;
        let file: UploadedFile = serde_json::from_str(&response)
            .map_err(|error| format!("Files API 上传响应解析失败：{error}"))?;

        if file.id.trim().is_empty() {
            return Err("Files API 上传响应没有给出文件 id".to_string());
        }

        Ok(file.id)
    }
}

/// 上传响应：只关心 id，其余字段（`mime_type` / `size_bytes` / 时间）用不上。
#[derive(Deserialize)]
struct UploadedFile {
    id: String,
}

/// 图片在缓存里的键：内容 + 媒体类型（同一张图换个名字不重复上传）。
pub(crate) fn image_key(image: &ImagePart) -> u64 {
    let mut hasher = DefaultHasher::new();
    image.media_type.hash(&mut hasher);
    image.data.hash(&mut hasher);

    hasher.finish()
}

/// 基础地址 → 完整上传地址（缺 `/v1` 时补上）。
pub fn files_url(base: &str) -> String {
    let base = base.trim().trim_end_matches('/');

    if base.is_empty() {
        return String::new();
    }

    if base.ends_with("/v1") {
        format!("{base}/files")
    } else {
        format!("{base}/v1/files")
    }
}

/// 构造 multipart 请求体：`expires_after` 两个字段 + `file` 二进制。
fn multipart(image: &ImagePart, filename: &str) -> (String, Vec<u8>) {
    let boundary = format!(
        "harness-{:x}",
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|duration| duration.as_nanos())
            .unwrap_or_default()
    );
    let mut body = Vec::with_capacity(image.data.len() + 512);

    body.extend_from_slice(
        format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"expires_after[anchor]\"\r\n\r\ncreated_at\r\n"
        )
        .as_bytes(),
    );
    body.extend_from_slice(
        format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"expires_after[seconds]\"\r\n\r\n{FILE_EXPIRY_SECONDS}\r\n"
        )
        .as_bytes(),
    );
    body.extend_from_slice(
        format!(
            "--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: {}\r\n\r\n",
            image.media_type.mime()
        )
        .as_bytes(),
    );
    body.extend_from_slice(&image.data);
    body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());

    (format!("multipart/form-data; boundary={boundary}"), body)
}

/// 文件名进 multipart 头：去掉引号与换行（否则会破坏分段）。
fn sanitize_filename(label: &str) -> String {
    let cleaned: String = label
        .chars()
        .filter(|character| !matches!(character, '"' | '\r' | '\n'))
        .collect();

    if cleaned.trim().is_empty() {
        "image".to_string()
    } else {
        cleaned
    }
}

/// 媒体类型 → 扩展名（没有 label 时用）。
fn extension(media_type: ImageMediaType) -> &'static str {
    match media_type {
        ImageMediaType::Png => "png",
        ImageMediaType::Jpeg => "jpg",
        ImageMediaType::Webp => "webp",
        ImageMediaType::Gif => "gif",
    }
}
