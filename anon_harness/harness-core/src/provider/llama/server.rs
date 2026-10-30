//! llama-server 的生命周期：拉起、等就绪、关掉。
//!
//! 为什么托管一个后台服务而不是把推理塞进进程：Qwen3-0.6B 是 GGUF 量化权重，
//! 推理 kernel 在 llama.cpp（C++ SIMD）里现成；harness 是纯 Rust，没有 GGUF 推理能力。
//! 进程内加载要么换权重格式（candle），要么静态链接 C++（构建负担），都不如"HTTP 连一个进程"。
//!
//! 与 `qwen3-probe-rs` 的 `server.rs` 是同一套做法，但有一处**语义不同**：
//! probe 的服务是栈上局部变量，`Drop` 回收；harness 的模型是 `Box::leak` 的 `&'static`，
//! **永不析构**，所以关停必须显式（[`crate::provider::llama::shutdown_all`]）。
//! 本模块仍保留 `Drop`：它服务于 `start` 中途失败的局部实例，不是最终关停手段。

use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::provider::chat::Transport;

/// 拉起一个 llama-server 所需的全部参数。
pub struct ServerSpec {
    /// 可执行文件（`llama-server`，绝对路径或 PATH 里的名字）。
    pub binary: PathBuf,
    /// GGUF 权重文件。
    pub weights: PathBuf,
    /// 上下文长度。
    pub ctx: u32,
    /// 线程数；0 表示按 CPU 自动。
    pub threads: u32,
    /// 卸载到 GPU 的层数；0 表示纯 CPU。
    pub gpu_layers: u32,
    /// 等就绪的上限。
    pub boot_timeout: Duration,
    /// 服务日志目录（不存在则创建）。
    pub log_dir: PathBuf,
}

/// 已就绪的 llama-server。
pub struct Server {
    child: Child,
    base_url: String,
    log_path: PathBuf,
}

impl Server {
    /// 拉起服务并等到它能接请求。
    pub fn start(spec: &ServerSpec) -> Result<Self, String> {
        if !spec.weights.is_file() {
            return Err(format!("找不到模型权重：{}", spec.weights.display()));
        }

        let threads = match spec.threads {
            0 => std::thread::available_parallelism()
                .map(|count| count.get().saturating_sub(2).max(1) as u32)
                .unwrap_or(4),
            value => value,
        };

        let port = free_port()?;
        let base_url = format!("http://127.0.0.1:{port}");
        let log_path = open_log(&spec.log_dir)?;
        let log = std::fs::File::create(&log_path)
            .map_err(|error| format!("建不了服务日志（{}）：{error}", log_path.display()))?;

        let child = Command::new(&spec.binary)
            .arg("--model")
            .arg(&spec.weights)
            .arg("--ctx-size")
            .arg(spec.ctx.to_string())
            .arg("--threads")
            .arg(threads.to_string())
            .arg("--n-gpu-layers")
            .arg(spec.gpu_layers.to_string())
            .arg("--parallel")
            .arg("1")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg(port.to_string())
            // stdout 与 stderr 都进文件：TUI 全屏时打印会冲花画面，
            // 而启动失败的现场（缺文件、格式不对）几乎都在 stderr 里 —— 只接 stdout 会丢掉它
            .stdout(Stdio::from(
                log.try_clone()
                    .map_err(|error| format!("复制服务日志句柄失败：{error}"))?,
            ))
            .stderr(Stdio::from(log))
            .spawn()
            .map_err(|error| {
                format!("起不来 llama-server（{}）：{error}", spec.binary.display())
            })?;

        let mut server = Self {
            child,
            base_url,
            log_path,
        };
        server.wait_ready(spec.boot_timeout)?;

        Ok(server)
    }

    /// 服务地址（`http://127.0.0.1:<端口>`）。
    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    /// 关停并回收子进程。
    ///
    /// `self` 按值接收：调用方交出的是一份所有权，关停之后不该再被使用。
    pub fn shutdown(mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }

    /// 每 250 ms 检查一次：进程死了立刻失败（并带日志尾部），`/health` 200 即就绪。
    fn wait_ready(&mut self, boot_timeout: Duration) -> Result<(), String> {
        let transport = Transport::new(Duration::from_secs(5));
        let health = format!("{}/health", self.base_url);
        let deadline = Instant::now() + boot_timeout;

        while Instant::now() < deadline {
            if let Ok(Some(status)) = self.child.try_wait() {
                return Err(format!(
                    "llama-server 启动即退出（退出码 {status}）\n{}",
                    tail(&self.log_path, 20)
                ));
            }

            if transport.healthy(&health) {
                return Ok(());
            }

            std::thread::sleep(Duration::from_millis(250));
        }

        Err(format!(
            "等待 llama-server 就绪超时（{} 秒）\n{}",
            boot_timeout.as_secs(),
            tail(&self.log_path, 20)
        ))
    }
}

impl std::fmt::Debug for Server {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        // 被引用的子进程没有 Debug；日志与断言要的是一条能读的摘要
        write!(
            formatter,
            "Server({}，日志 {})",
            self.base_url,
            self.log_path.display()
        )
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// 借系统分配一个空闲端口（绑定后立刻释放，够用且不撞车）。
fn free_port() -> Result<u16, String> {
    let listener =
        TcpListener::bind("127.0.0.1:0").map_err(|error| format!("挑不到空闲端口：{error}"))?;
    let port = listener
        .local_addr()
        .map_err(|error| format!("拿不到端口号：{error}"))?
        .port();

    Ok(port)
}

/// 建日志目录并给出本次的日志文件路径。
fn open_log(directory: &Path) -> Result<PathBuf, String> {
    std::fs::create_dir_all(directory)
        .map_err(|error| format!("建不了日志目录（{}）：{error}", directory.display()))?;
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0);

    Ok(directory.join(format!("llama-server-{stamp}.log")))
}

/// 日志末尾若干行 —— 启动失败的现场几乎总在这几行里。
fn tail(path: &Path, lines: usize) -> String {
    let Ok(content) = std::fs::read_to_string(path) else {
        return "（读不到服务日志）".to_string();
    };
    let all: Vec<&str> = content.lines().collect();
    let start = all.len().saturating_sub(lines);

    all[start..].join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn temp_dir(tag: &str) -> PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("系统时间不该早于 Unix 纪元")
            .as_nanos();
        let path = std::env::temp_dir().join(format!("harness-llama-{tag}-{unique}"));

        fs::create_dir_all(&path).expect("建临时目录");

        path
    }

    #[test]
    fn a_missing_weight_file_is_reported_before_spawning() {
        let dir = temp_dir("missing-weights");
        let spec = ServerSpec {
            binary: PathBuf::from("llama-server"),
            weights: dir.join("nope.gguf"),
            ctx: 8192,
            threads: 1,
            gpu_layers: 0,
            boot_timeout: Duration::from_secs(1),
            log_dir: dir.clone(),
        };

        let error = Server::start(&spec).expect_err("权重不存在应当在拉起前失败");
        assert!(error.contains("找不到模型权重"), "{error}");
    }

    #[cfg(unix)]
    #[test]
    fn a_binary_that_exits_immediately_reports_the_failure() {
        // `/bin/false` 立刻以非零状态退出：这正是"启动即退出"路径
        let dir = temp_dir("immediate-exit");
        let weights = dir.join("fake.gguf");
        fs::write(&weights, b"not really a model").expect("建假权重");

        let spec = ServerSpec {
            binary: PathBuf::from("/bin/false"),
            weights,
            ctx: 8192,
            threads: 1,
            gpu_layers: 0,
            boot_timeout: Duration::from_secs(2),
            log_dir: dir.clone(),
        };

        let error = Server::start(&spec).expect_err("进程立刻退出应当失败");
        assert!(error.contains("启动即退出"), "{error}");
    }

    #[test]
    fn the_log_tail_survives_a_missing_file() {
        assert_eq!(
            tail(Path::new("/nonexistent/harness.log"), 5),
            "（读不到服务日志）"
        );
    }

    /// 真实服务冒烟：需要本机 `llama-server` 与一个 GGUF。
    ///
    /// 用 `HARNESS_LLAMA_SMOKE_GGUF` 指到权重文件（不给就跳过）。
    /// 验证的是"拉起 → 就绪 → 关停"这条链，不涉及模型调用。
    #[test]
    #[ignore = "需要本机 llama-server 与 GGUF 权重"]
    fn a_real_server_starts_and_stops() {
        let Ok(weights) = std::env::var("HARNESS_LLAMA_SMOKE_GGUF") else {
            return;
        };
        let dir = temp_dir("real");
        let spec = ServerSpec {
            binary: PathBuf::from("llama-server"),
            weights: PathBuf::from(weights),
            ctx: 2048,
            threads: 2,
            gpu_layers: 0,
            boot_timeout: Duration::from_secs(120),
            log_dir: dir,
        };

        let server = Server::start(&spec).expect("真实 llama-server 应当就绪");
        let base_url = server.base_url().to_string();

        assert!(base_url.starts_with("http://127.0.0.1:"), "{base_url}");

        // 关停之后端口应当不再回应：这条防止"以为关了其实还在跑"
        server.shutdown();
        assert!(
            !Transport::new(Duration::from_secs(2)).healthy(&format!("{base_url}/health")),
            "关停后服务仍在响应"
        );
    }
}
