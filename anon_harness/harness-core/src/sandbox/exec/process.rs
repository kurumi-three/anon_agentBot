//! 子进程执行：spawn、stdin 写入、输出截断、超时回收。
//!
//! 这层只管"怎么把命令跑完并如实带回结果"，不决定隔离策略 —— 包装命令
//! （bwrap argv / Landlock `pre_exec`）由各后端在 [`LaunchSpec`] 之上构造。
//!
//! 四条硬要求：
//!
//! 1. **stdout / stderr 边读边截断**：超限后继续读并丢弃，否则子进程写满管道就永久阻塞；
//! 2. **超时杀进程组**：Linux 上子进程 `setsid`（`process_group(0)`），杀 `-pgid`
//!    连同孙进程一起回收；
//! 3. **不留孤儿**：等待回收（`wait`），宿主退出时再兜一次 [`ChildRegistry::kill_all`]；
//! 4. **收尾有上限**：逃出进程组的孙进程会一直持有管道写端，所以读线程用非阻塞读 +
//!    停止位，父进程最多等 [`CAPTURE_GRACE`] 就交回已收内容 —— 不能让一次 `exec`
//!    的返回时间由孤儿进程决定。

use std::collections::HashSet;
use std::ffi::{OsStr, OsString};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

/// 输出收尾宽限期：直接子进程退出后，给读线程多久把管道里剩余的输出收干。
///
/// 逃出进程组的孙进程会一直持有写端；没有宽限期，读线程的 `join` 就永不返回。
const CAPTURE_GRACE: Duration = Duration::from_millis(200);

/// 非阻塞读的轮询间隔。
const CAPTURE_POLL: Duration = Duration::from_millis(5);

/// 一次执行的启动参数：程序已解析成可执行路径，环境是全量的。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LaunchSpec {
    /// 可执行程序（已按 `PATH` 解析，通常是绝对路径）。
    pub program: PathBuf,
    /// 命令行参数（不含 argv[0]）。
    pub args: Vec<String>,
    /// 工作目录。
    pub cwd: PathBuf,
    /// 全量环境变量。
    pub env: Vec<(String, String)>,
}

/// 构造基础 [`Command`]：cwd / 全量环境 / 独立进程组。
///
/// 后端可以在这之上换程序（bwrap）或加 `pre_exec`（Landlock）。
pub fn command(spec: &LaunchSpec) -> Command {
    command_raw(
        &spec.program,
        spec.args.iter().map(OsString::from),
        &spec.cwd,
        &spec.env,
    )
}

/// 同 [`command`]，但程序与参数用可承载非 UTF-8 路径的 `OsStr` 系列。
///
/// 包装命令（bwrap）要把它自己的选项和原始参数拼在一起，不能走 `String`。
pub fn command_raw(
    program: impl AsRef<OsStr>,
    args: impl IntoIterator<Item = OsString>,
    cwd: &Path,
    env: &[(String, String)],
) -> Command {
    let mut command = Command::new(program);

    command.args(args);
    command.current_dir(cwd);
    // 不继承宿主环境：调用方给什么就是什么
    command.env_clear();
    command.envs(env.iter().map(|(key, value)| (key, value)));

    // 独立进程组：超时时能连同孙进程一起杀（pgid == 子进程 pid）
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;

        command.process_group(0);
    }

    command
}

/// 按 `PATH` 把程序名解析成可执行文件；找不到时原样返回，让 spawn 报错。
///
/// 解析在**宿主进程**里完成：`bwrap` 内部再用 `execvp` 会依赖它自己的 PATH，
/// 而调用方给的环境是权威的。
pub fn resolve_program(program: &Path, env: &[(String, String)], cwd: &Path) -> PathBuf {
    if program.as_os_str().is_empty() {
        return program.to_path_buf();
    }

    let has_separator = program.is_absolute() || program.components().count() > 1;

    if has_separator {
        return if program.is_absolute() {
            program.to_path_buf()
        } else {
            cwd.join(program)
        };
    }

    let path = env
        .iter()
        .find(|(key, _)| key == "PATH")
        .map(|(_, value)| value.as_str())
        .unwrap_or("/usr/local/bin:/usr/bin:/bin");

    for directory in std::env::split_paths(path) {
        let candidate = directory.join(program);

        if candidate.is_file() {
            return candidate;
        }
    }

    program.to_path_buf()
}

/// 探测子进程用的最小环境：只给 `PATH` 与稳定的 locale。
///
/// 探测命令（`true`）要能按 `PATH` 解析，同时不带宿主的一堆变量 ——
/// 结果才可复现。
#[cfg_attr(
    not(target_os = "linux"),
    allow(dead_code, reason = "探测只在 Linux 上发生")
)]
pub fn probe_environment() -> Vec<(String, String)> {
    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/local/bin:/usr/bin:/bin".to_string());

    vec![
        ("PATH".to_string(), path),
        ("LC_ALL".to_string(), "C".to_string()),
    ]
}

/// 截断后的输出。
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct TruncatedOutput {
    /// 保留的前缀（最多 `limit` 字节）。
    pub bytes: Vec<u8>,
    /// 是否发生过截断。
    pub truncated: bool,
}

/// 未翻译的原始执行结果。
#[derive(Debug)]
pub struct RawOutcome {
    /// 退出状态。
    pub status: ExitStatus,
    /// 标准输出。
    pub stdout: TruncatedOutput,
    /// 标准错误。
    pub stderr: TruncatedOutput,
    /// 是否因超时被杀。
    pub timed_out: bool,
}

/// 仍在运行的子进程（pgid）登记表：宿主退出时兜底回收。
#[derive(Debug, Default)]
pub struct ChildRegistry {
    running: Mutex<HashSet<u32>>,
}

impl ChildRegistry {
    /// 登记一个刚 spawn 的子进程。
    pub fn insert(&self, pid: u32) {
        self.lock().insert(pid);
    }

    /// 子进程已回收，撤销登记。
    pub fn remove(&self, pid: u32) {
        self.lock().remove(&pid);
    }

    /// 杀掉所有仍在运行的孩子（宿主退出）。
    pub fn kill_all(&self) {
        let pids: Vec<u32> = self.lock().iter().copied().collect();

        for pid in pids {
            kill_group(pid);
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, HashSet<u32>> {
        // 中毒时继续用：回收子进程比"表是否干净"更重要
        self.running
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

/// 跑完一次执行。
///
/// `output_limit` 是 stdout / stderr **各自**的上限（字节）；超限后继续读并丢弃。
pub fn run(
    mut command: Command,
    stdin: Vec<u8>,
    timeout: Duration,
    output_limit: usize,
    registry: &ChildRegistry,
) -> io::Result<RawOutcome> {
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = command.spawn()?;
    let pid = child.id();

    registry.insert(pid);
    let _guard = RegistryGuard { registry, pid };

    let input = child.stdin.take();
    let output = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("拿不到子进程 stdout"))?;
    let errors = child
        .stderr
        .take()
        .ok_or_else(|| io::Error::other("拿不到子进程 stderr"))?;

    // 三个方向各一个线程：写 stdin 与读两个管道都不能互相阻塞
    let writer = input.map(|mut pipe| {
        thread::spawn(move || {
            let _ = pipe.write_all(&stdin);
            let _ = pipe.flush();
        })
    });

    // 读端设为非阻塞：收尾时能被停止位叫停，不被逃出进程组的孙进程拖住
    #[cfg(unix)]
    {
        use std::os::fd::AsRawFd;

        set_nonblocking(output.as_raw_fd());
        set_nonblocking(errors.as_raw_fd());
    }

    let stdout = Capture::spawn(output, output_limit);
    let stderr = Capture::spawn(errors, output_limit);

    let (status, timed_out) = wait_with_timeout(&mut child, timeout)?;

    let stdout = stdout.finish()?;
    let stderr = stderr.finish()?;

    // stdin 写线程不 join：子进程已回收，管道对端关闭后它会自己结束；
    // 若孤儿进程不读 stdin，join 会像读线程一样被拖住，得不偿失。
    drop(writer);

    Ok(RawOutcome {
        status,
        stdout,
        stderr,
        timed_out,
    })
}

/// 等子进程结束；超时则杀进程组后回收。
fn wait_with_timeout(child: &mut Child, timeout: Duration) -> io::Result<(ExitStatus, bool)> {
    let deadline = Instant::now()
        .checked_add(timeout)
        .unwrap_or_else(Instant::now);

    loop {
        if let Some(status) = child.try_wait()? {
            return Ok((status, false));
        }

        if Instant::now() >= deadline {
            terminate(child);
            let status = child.wait()?;

            return Ok((status, true));
        }

        thread::sleep(Duration::from_millis(5));
    }
}

/// 杀子进程组（Linux）；其它平台退化成杀单个进程（当前只有 Linux 会走到这里）。
fn terminate(child: &mut Child) {
    #[cfg(target_os = "linux")]
    {
        kill_group(child.id());
    }

    #[cfg(not(target_os = "linux"))]
    {
        let _ = child.kill();
    }
}

/// 向进程组发 SIGKILL。`pgid == pid` 由 [`command`] 的 `process_group(0)` 保证。
#[cfg(target_os = "linux")]
pub fn kill_group(pid: u32) {
    // 进程可能已经退出：ESRCH 是正常竞态，忽略返回值
    unsafe {
        libc::kill(-(pid as i32), libc::SIGKILL);
    }
}

#[cfg(not(target_os = "linux"))]
pub fn kill_group(_pid: u32) {}

/// 一个输出管道的读线程 + 停止位。
struct Capture {
    handle: thread::JoinHandle<io::Result<TruncatedOutput>>,
    stop: Arc<AtomicBool>,
}

impl Capture {
    /// 起一个读线程：边读边截断，空读时检查停止位。
    fn spawn(reader: impl Read + Send + 'static, limit: usize) -> Self {
        let stop = Arc::new(AtomicBool::new(false));
        let signal = Arc::clone(&stop);
        let handle = thread::spawn(move || capture_until(reader, limit, Some(&signal)));

        Self { handle, stop }
    }

    /// 有界收尾：最多等 [`CAPTURE_GRACE`]，然后交回已收内容。
    ///
    /// Unix 的读端是非阻塞的，置停止位后线程会在一个轮询间隔内返回；
    /// 其它平台的读是阻塞的，超时后放弃等待 —— `exec` 的返回时间由自己的
    /// timeout 决定，而不是由孤儿进程决定。
    fn finish(self) -> io::Result<TruncatedOutput> {
        let deadline = Instant::now() + CAPTURE_GRACE;

        while !self.handle.is_finished() && Instant::now() < deadline {
            thread::sleep(CAPTURE_POLL);
        }

        self.stop.store(true, Ordering::Relaxed);

        self.collect()
    }

    /// Unix：读端非阻塞，置停止位后线程必然收尾，join 是安全的。
    #[cfg(unix)]
    fn collect(self) -> io::Result<TruncatedOutput> {
        match self.handle.join() {
            Ok(result) => result,
            // 线程 panic：不把它变成静默丢数据
            Err(_) => Err(io::Error::other("输出读取线程 panic")),
        }
    }

    /// 其它平台：读是阻塞的，join 可能一直等到孤儿进程关闭管道 —— 放弃等待。
    #[cfg(not(unix))]
    fn collect(self) -> io::Result<TruncatedOutput> {
        if !self.handle.is_finished() {
            return Ok(TruncatedOutput::default());
        }

        match self.handle.join() {
            Ok(result) => result,
            Err(_) => Err(io::Error::other("输出读取线程 panic")),
        }
    }
}

/// 读一个管道，`stop` 给出时在空读后检查停止位（配合非阻塞读）。
fn capture_until(
    mut reader: impl Read,
    limit: usize,
    stop: Option<&AtomicBool>,
) -> io::Result<TruncatedOutput> {
    let mut kept = Vec::new();
    let mut truncated = false;
    let mut buffer = [0u8; 8192];

    loop {
        match reader.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => {
                let remaining = limit.saturating_sub(kept.len());
                let keep = read.min(remaining);

                if keep > 0 {
                    kept.extend_from_slice(&buffer[..keep]);
                }

                if read > keep {
                    truncated = true;
                }
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => match stop {
                // 父进程已经等够了：把已收内容交回去，不等管道 EOF
                Some(stop) if stop.load(Ordering::Relaxed) => break,
                _ => thread::sleep(CAPTURE_POLL),
            },
            Err(error) => return Err(error),
        }
    }

    Ok(TruncatedOutput {
        bytes: kept,
        truncated,
    })
}

/// 把管道置为非阻塞：读线程才能在"有孤儿持有写端"时被停止位叫停。
///
/// 设不上也不致命（退化成阻塞读，收尾靠宽限期后放弃等待），所以失败静默。
#[cfg(unix)]
fn set_nonblocking(fd: std::os::fd::RawFd) {
    // SAFETY: fd 是本进程刚 spawn 出来的管道端，生命周期由调用方的 reader 持有；
    // fcntl 只读写文件状态标志，不涉及内存。
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };

    if flags < 0 {
        return;
    }

    // SAFETY: 同上的 fd 有效，F_SETFL 只写文件状态标志。
    unsafe {
        libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK);
    }
}

/// 无论走哪条路径，都从登记表里撤掉这个 pid。
struct RegistryGuard<'a> {
    registry: &'a ChildRegistry,
    pid: u32,
}

impl Drop for RegistryGuard<'_> {
    fn drop(&mut self) {
        self.registry.remove(self.pid);
    }
}
