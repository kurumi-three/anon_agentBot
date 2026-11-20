//! HTTP 传输：只管"把一段 JSON 发出去、把响应体拿回来"，不懂协议也不懂方言。
//!
//! 与协议（[`super::wire`]）、方言（[`super::dialect`]）分开，是为了让「超时 / 状态码 /
//! 错误正文截断」这三条与具体服务商无关的事实只写一份。
//!
//! 两个 agent 是刻意的：
//!
//! | agent | 用途 | 超时 |
//! | --- | --- | --- |
//! | `http` | 一次生成请求 | 由调用方给（远端 120 s、本地 llama 600 s） |
//! | `probe` | `/health` 探活 | 固定 2 s |
//!
//! 探活不能等一个生成请求的超时：否则一个挂掉的后端会让界面卡满 600 s 才显示"未接入"。

use std::io::{BufRead, BufReader};
use std::time::Duration;

use ureq::Agent;

/// 探活超时：固定 2 s，与生成请求分开。
pub const HEALTH_TIMEOUT: Duration = Duration::from_secs(2);

/// 错误正文最多回显多少字符（避免把整页 HTML 灌进界面）。
const ERROR_LIMIT: usize = 300;

/// 阻塞式 HTTP 客户端；`ureq::Agent` 内部共享连接池，克隆便宜。
pub struct Transport {
    http: Agent,
    probe: Agent,
}

impl Transport {
    /// 装配两个 agent。
    ///
    /// `request_timeout` 是**一次生成请求**的时限，由后端类型决定：
    /// 远端 API 给 120 s，本地 CPU 推理给 600 s（按远端时限会误杀慢模型）。
    pub fn new(request_timeout: Duration) -> Self {
        let http: Agent = ureq::Agent::config_builder()
            .timeout_global(Some(request_timeout))
            // 非 2xx 也要拿到响应体：错误原因在 body 里，比一个状态码有用
            .http_status_as_error(false)
            .build()
            .into();

        let probe: Agent = ureq::Agent::config_builder()
            .timeout_global(Some(HEALTH_TIMEOUT))
            .http_status_as_error(false)
            .build()
            .into();

        Self { http, probe }
    }

    /// POST 一段 JSON，成功返回响应体原文。
    ///
    /// 失败时把状态码与截断后的响应体一起给出 —— 后端的错误原因几乎总在 body 里。
    pub fn post_json(
        &self,
        url: &str,
        headers: &[(&'static str, String)],
        body: &str,
    ) -> Result<String, String> {
        let mut request = self
            .http
            .post(url)
            .header("Content-Type", "application/json");

        for (name, value) in headers {
            request = request.header(*name, value);
        }

        let mut response = request
            .send(body)
            .map_err(|error| format!("请求失败：{error}"))?;
        let status = response.status();
        let text = response
            .body_mut()
            .read_to_string()
            .map_err(|error| format!("读取响应失败：{error}"))?;

        if !status.is_success() {
            return Err(format!(
                "后端返回 {}：{}",
                status.as_u16(),
                truncate(&text, ERROR_LIMIT)
            ));
        }

        Ok(text)
    }

    /// POST 一段任意字节（multipart 上传等），成功返回响应体原文。
    ///
    /// 与 [`post_json`](Self::post_json) 的差别只有 Content-Type 与请求体形态：
    /// 文件上传不是 JSON。
    pub fn post_bytes(
        &self,
        url: &str,
        headers: &[(&'static str, String)],
        content_type: &str,
        body: &[u8],
    ) -> Result<String, String> {
        let mut request = self.http.post(url).header("Content-Type", content_type);

        for (name, value) in headers {
            request = request.header(*name, value);
        }

        let mut response = request
            .send(body)
            .map_err(|error| format!("请求失败：{error}"))?;
        let status = response.status();
        let text = response
            .body_mut()
            .read_to_string()
            .map_err(|error| format!("读取响应失败：{error}"))?;

        if !status.is_success() {
            return Err(format!(
                "后端返回 {}：{}",
                status.as_u16(),
                truncate(&text, ERROR_LIMIT)
            ));
        }

        Ok(text)
    }

    /// POST 一段 JSON，返回**按行读取**的响应体（SSE 等流式响应）。
    ///
    /// 非 2xx 直接变成错误（把响应体前 300 字符带出来）；成功时把 body 包成
    /// 行读取器交给调用方，由协议层逐行解析。
    pub fn post_json_stream(
        &self,
        url: &str,
        headers: &[(&'static str, String)],
        body: &str,
    ) -> Result<Box<dyn BufRead>, String> {
        let mut request = self
            .http
            .post(url)
            .header("Content-Type", "application/json");

        for (name, value) in headers {
            request = request.header(*name, value);
        }

        let mut response = request
            .send(body)
            .map_err(|error| format!("请求失败：{error}"))?;
        let status = response.status();

        if !status.is_success() {
            let text = response
                .body_mut()
                .read_to_string()
                .map_err(|error| format!("读取响应失败：{error}"))?;

            return Err(format!(
                "后端返回 {}：{}",
                status.as_u16(),
                truncate(&text, ERROR_LIMIT)
            ));
        }

        Ok(Box::new(BufReader::new(response.into_body().into_reader())))
    }

    /// 探活：`/health` 返回 200 才算就绪。
    pub fn healthy(&self, url: &str) -> bool {
        match self.probe.get(url).call() {
            Ok(response) => response.status().as_u16() == 200,
            Err(_) => false,
        }
    }
}

/// 截断过长文本（按字符，不切坏 UTF-8）。
fn truncate(text: &str, limit: usize) -> String {
    let trimmed = text.trim();

    if trimmed.chars().count() <= limit {
        return trimmed.to_string();
    }

    let head: String = trimmed.chars().take(limit).collect();

    format!("{head}…")
}
