//! `page_render`：把本地 HTML / SVG 页面离屏渲染成 PNG 截图。
//!
//! 行为对齐 dsh 的 `office_render`：工具只做参数校验、输入读取与结果整理，渲染交给
//! 浏览器自己完成（页面 JS 真实执行、SVG 真实渲染），全程无窗口、不抢焦点 ——
//! 静默离屏截图，不打扰用户当前的操作。
//!
//! 产物落到工作区 `renders/<源主名>/`，并默认用系统默认程序打开，给人看效果证据；
//! 模型拿到的是路径与尺寸，不是像素（多模态契约是另一条任务）。
//!
//! # 边界纪律
//!
//! - 文件读 / 写一律走 `harness:fs`（围栏、读拒绝名单、审计都在那里）；
//! - 进程一律走 `harness:exec`（chromium 与默认程序打开同一个入口）；
//! - 页面 JS 不是宿主代码：它只在浏览器进程里跑，沙箱后端照常约束它。

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use harness_api::context::{ImageMediaType, ImagePart};
use harness_api::sandbox::SandboxMode;
use harness_api::sandbox::SandboxPolicy;
use harness_api::sandbox::exec::{ExecRequest, ExecStatus, SandboxRunner};
use harness_api::sandbox::fs::FileSystem;
use harness_api::tool::{Tool, ToolContext, ToolOutcome};
use serde::Deserialize;

use super::support;

/// 模型可见名。
pub const NAME: &str = "page_render";

/// 单次调用最多渲染的视口数（对齐 dsh 的 `maxImages` 语义：超限报错，不截断）。
const MAX_IMAGES: usize = 6;
/// 单张产物的像素上限。
const MAX_PIXELS: u64 = 8_388_608;
/// 单张产物的边长上限（设备像素）。
const MAX_DIMENSION: u32 = 8192;
/// 单张产物的字节上限。
const MAX_BYTES: u64 = 32 * 1024 * 1024;
/// 源文件读取上限。
const MAX_SOURCE_BYTES: u64 = 16 * 1024 * 1024;

/// 视口宽 / 高的合法区间。
const MIN_SIDE: u32 = 200;
const MAX_WIDTH: u32 = 4096;
const MAX_HEIGHT: u32 = 8192;
/// 设备像素比上限。
const MAX_SCALE: u32 = 3;
/// 动画定格时刻上限（毫秒）。
const MAX_FREEZE_MS: u64 = 60_000;

const DEFAULT_WIDTH: u32 = 1280;
const DEFAULT_HEIGHT: u32 = 800;

/// 页面落定等待（虚拟时间，毫秒）：给字体、首帧与定时器一点余地。
const SETTLE_MS: u64 = 500;
/// 单次 chromium 超时。
const SHOT_TIMEOUT: Duration = Duration::from_secs(20);
/// 默认程序打开的超时。
const OPEN_TIMEOUT: Duration = Duration::from_secs(5);
/// chromium stdout / stderr 各自的上限。
const OUTPUT_LIMIT: usize = 64 * 1024;

/// 一次随结果带给模型的图片上限：张数 / 单张字节 / 总字节。
const MAX_IMAGE_PARTS: usize = 4;
const MAX_IMAGE_BYTES: u64 = 8 * 1024 * 1024;
const MAX_IMAGE_TOTAL_BYTES: u64 = 16 * 1024 * 1024;

/// 浏览器可执行文件的环境变量覆盖。
const BROWSER_ENV: &str = "HARNESS_CHROMIUM";

/// 临时目录与临时渲染页的进程内序号（避免同进程内多次调用撞名）。
static TEMP_SEQ: AtomicUsize = AtomicUsize::new(0);

/// 浏览器发现结果：进程内只探测一次。
static BROWSER: OnceLock<Result<PathBuf, String>> = OnceLock::new();

/// 内置工具实例（登记进 `harness:tool`）。
pub static TOOL: PageRender = PageRender;

/// 离屏渲染工具。
pub struct PageRender;

#[derive(Debug, Deserialize)]
struct Args {
    /// 要渲染的页面；相对路径按会话工作区解析。
    input: String,
    /// 要截的视口；省略时只截 1280x800。
    viewports: Option<Vec<Viewport>>,
    /// 设备像素比（1..=3），默认 1。
    scale: Option<u32>,
    /// 强制 `prefers-reduced-motion: reduce`。
    reduced_motion: Option<bool>,
    /// 把动画 / 过渡定格到该毫秒时刻；省略则不干预。
    at_ms: Option<u64>,
    /// 渲染完成后用系统默认程序打开产物，默认 true。
    open: Option<bool>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Deserialize)]
struct Viewport {
    width: u32,
    height: u32,
}

/// 一次调用的执行计划（参数已经校验过，后面不再检查）。
#[derive(Debug, Clone)]
struct Plan {
    shots: Vec<Shot>,
    scale: u32,
    open: bool,
}

#[derive(Debug, Clone, Copy)]
struct Shot {
    viewport: Viewport,
    scale: u32,
    reduced_motion: bool,
    at_ms: Option<u64>,
}

/// 页面类型：决定注入方式与直接渲染的路径。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PageKind {
    Html,
    Svg,
}

/// 一张渲染完成、已落盘的产物。
struct ShotResult {
    shot: Shot,
    path: PathBuf,
}

impl Tool for PageRender {
    fn name(&self) -> &'static str {
        NAME
    }

    fn description(&self) -> &'static str {
        "把本地 HTML / SVG 页面离屏渲染成 PNG 截图，供人查看效果；全程无窗口，不打扰当前桌面。"
    }

    fn parameters(&self) -> &'static str {
        r#"{"type":"object","properties":{"input":{"type":"string","description":"要渲染的 .html / .htm / .svg；相对路径按会话工作区解析"},"viewports":{"type":"array","maxItems":6,"description":"要截的视口；省略时只截 1280x800","items":{"type":"object","properties":{"width":{"type":"integer","minimum":200,"maximum":4096},"height":{"type":"integer","minimum":200,"maximum":8192}},"required":["width","height"]}},"scale":{"type":"integer","minimum":1,"maximum":3,"description":"设备像素比，默认 1"},"reduced_motion":{"type":"boolean","description":"强制 prefers-reduced-motion: reduce，默认 false"},"at_ms":{"type":"integer","minimum":0,"maximum":60000,"description":"把动画 / 过渡定格到该毫秒时刻；省略则不干预"},"open":{"type":"boolean","description":"渲染完成后用系统默认程序打开产物，默认 true"}},"required":["input"]}"#
    }

    fn execute(&self, arguments: &str, context: &ToolContext) -> ToolOutcome {
        match self.run(arguments, context) {
            Ok((content, images)) => ToolOutcome::ok_with_images(content, images),
            Err(error) => ToolOutcome::failed(error),
        }
    }
}

impl PageRender {
    fn run(
        &self,
        arguments: &str,
        context: &ToolContext,
    ) -> Result<(String, Vec<ImagePart>), String> {
        let args: Args = support::parse_args(arguments)?;
        let plan = validate(&args)?;

        let input = support::resolve_path(context.policy, &args.input)?;
        let fs = support::fs()?;

        // 只读沙箱没有可写根：产物无处可落，提前说清楚
        if context.policy.mode == SandboxMode::ReadOnly {
            return Err("只读沙箱不能写 renders/：请把沙箱切到 workspace-write".to_string());
        }

        let metadata = fs.stat(&input).map_err(|error| error.to_string())?;

        if metadata.is_dir {
            return Err(format!("目标是目录，不能渲染：{}", input.display()));
        }

        if !metadata.is_file {
            return Err(format!("目标不是普通文件：{}", input.display()));
        }

        if metadata.len > MAX_SOURCE_BYTES {
            return Err(format!(
                "文件过大（{} 字节，上限 {MAX_SOURCE_BYTES} 字节）：{}",
                metadata.len,
                input.display()
            ));
        }

        let kind = page_kind(&input)?;
        let source = fs
            .read_bytes(&input, Some(context.policy))
            .map_err(|error| error.to_string())?;

        let browser = browser()?;
        let exec = support::exec()?;

        let temp = TempDir::create(context.policy)?;
        let page = prepare_page(
            fs,
            &input,
            kind,
            &source,
            plan.shots[0].at_ms,
            &temp,
            context.policy,
        )?;

        let renders = renders_dir(context.policy, &input);

        fs.create_dir(&renders, Some(context.policy))
            .map_err(|error| format!("产物目录不可用：{error}"))?;

        let mut results = Vec::with_capacity(plan.shots.len());

        for shot in &plan.shots {
            results.push(render_one(
                fs, exec, context, &input, browser, &page.url, &temp, &renders, shot,
            )?);
        }

        let mut warnings = Vec::new();

        if plan.open {
            for result in &results {
                if let Some(warning) = open_artifact(exec, context.policy, &result.path) {
                    warnings.push(warning);
                }
            }
        }

        // 模型收图时把产物读回内存随结果返回；收不到图时连读都省掉
        let images = if context.accepts_images {
            collect_images(fs, context, &results, &mut warnings)?
        } else {
            Vec::new()
        };

        Ok((envelope(&input, plan.scale, &results, &warnings), images))
    }
}

/// 渲染一个视口，并校验产物确实落盘。
#[allow(clippy::too_many_arguments, reason = "渲染上下文本来就是一组平铺事实")]
fn render_one(
    fs: &'static dyn FileSystem,
    exec: &'static dyn SandboxRunner,
    context: &ToolContext,
    input: &Path,
    browser: &Path,
    page_url: &str,
    temp: &TempDir,
    renders: &Path,
    shot: &Shot,
) -> Result<ShotResult, String> {
    let path = renders.join(artifact_name(shot));
    let mut args = vec![
        "--headless=new".to_string(),
        "--no-sandbox".to_string(),
        "--disable-gpu".to_string(),
        "--disable-dev-shm-usage".to_string(),
        "--hide-scrollbars".to_string(),
        "--no-first-run".to_string(),
        "--no-default-browser-check".to_string(),
        "--disable-extensions".to_string(),
        "--disable-sync".to_string(),
        "--mute-audio".to_string(),
    ];

    args.push(format!(
        "--user-data-dir={}",
        temp.path().join("profile").display()
    ));
    args.push(format!(
        "--window-size={},{}",
        shot.viewport.width, shot.viewport.height
    ));

    if shot.scale != 1 {
        args.push(format!("--force-device-scale-factor={}", shot.scale));
    }

    if shot.reduced_motion {
        args.push("--force-prefers-reduced-motion".to_string());
    }

    // 定格时刻也要让定时器等虚拟时间走到同一个点，否则 CSS 与 JS 状态会错位
    args.push(format!(
        "--virtual-time-budget={}",
        shot.at_ms.unwrap_or(0) + SETTLE_MS
    ));
    args.push(format!("--screenshot={}", path.display()));
    args.push(page_url.to_string());

    let request = ExecRequest {
        program: browser.to_path_buf(),
        args,
        cwd: temp.path().to_path_buf(),
        env: chromium_env(temp.path()),
        stdin: Vec::new(),
        timeout: SHOT_TIMEOUT,
        output_limit: OUTPUT_LIMIT,
        label: Some("tool:page_render".to_string()),
    };

    let outcome = exec
        .exec(&request, context.policy)
        .map_err(|error| format!("执行沙箱失败：{error}"))?;

    match outcome.status {
        ExecStatus::Exited(0) => {}
        ExecStatus::Exited(code) => {
            return Err(format!(
                "chromium 退出码 {code}：{}",
                stderr_tail(&outcome.stderr)
            ));
        }
        ExecStatus::Signaled(signal) => {
            return Err(format!(
                "chromium 被信号 {signal} 终止：{}",
                stderr_tail(&outcome.stderr)
            ));
        }
        ExecStatus::TimedOut => {
            return Err(format!(
                "渲染超时（{} 秒）：{}",
                SHOT_TIMEOUT.as_secs(),
                input.display()
            ));
        }
        ExecStatus::Unavailable { reason } => return Err(format!("执行沙箱不可用：{reason}")),
    }

    let artifact = fs
        .stat(&path)
        .map_err(|error| format!("chromium 没有写出产物（{}）：{error}", path.display()))?;

    if artifact.len == 0 {
        return Err(format!("chromium 写出的产物是空文件：{}", path.display()));
    }

    if artifact.len > MAX_BYTES {
        let _ = fs.remove_file(&path, Some(context.policy));

        return Err(format!(
            "产物超过 {} MiB（{} 字节）：请调小视口或 scale",
            MAX_BYTES / 1024 / 1024,
            artifact.len
        ));
    }

    Ok(ShotResult { shot: *shot, path })
}

/// 把渲染产物读回成随结果发给模型的图片。
///
/// 上限按张数 / 单张 / 总量三道卡：超限的图跳过并在结果里说明，不静默丢弃。
fn collect_images(
    fs: &'static dyn FileSystem,
    context: &ToolContext,
    results: &[ShotResult],
    warnings: &mut Vec<String>,
) -> Result<Vec<ImagePart>, String> {
    let mut images = Vec::new();
    let mut total = 0u64;

    for result in results {
        if images.len() >= MAX_IMAGE_PARTS {
            warnings.push(format!(
                "Warning: 随结果带的图片最多 {MAX_IMAGE_PARTS} 张，其余已跳过"
            ));
            break;
        }

        let metadata = fs
            .stat(&result.path)
            .map_err(|error| format!("读取产物元数据失败：{error}"))?;

        if metadata.len > MAX_IMAGE_BYTES {
            warnings.push(format!(
                "Warning: 跳过图片（{} 字节，超过 {} MiB）：{}",
                metadata.len,
                MAX_IMAGE_BYTES / 1024 / 1024,
                result.path.display()
            ));
            continue;
        }

        if total + metadata.len > MAX_IMAGE_TOTAL_BYTES {
            warnings.push(format!(
                "Warning: 随结果带的图片累计超过 {} MiB，其余已跳过",
                MAX_IMAGE_TOTAL_BYTES / 1024 / 1024
            ));
            break;
        }

        let data = fs
            .read_bytes(&result.path, Some(context.policy))
            .map_err(|error| format!("读取产物失败：{error}"))?;
        total += data.len() as u64;

        let label = result
            .path
            .file_name()
            .map(|name| name.to_string_lossy().into_owned())
            .unwrap_or_else(|| "image.png".to_string());

        images.push(ImagePart::new(ImageMediaType::Png, data).with_label(label));
    }

    Ok(images)
}

/// 校验参数并归一成执行计划。
fn validate(args: &Args) -> Result<Plan, String> {
    let viewports = match args.viewports.as_ref() {
        Some(viewports) => viewports.clone(),
        None => vec![Viewport {
            width: DEFAULT_WIDTH,
            height: DEFAULT_HEIGHT,
        }],
    };

    if viewports.is_empty() {
        return Err("viewports 不能为空；省略时默认 1280x800".to_string());
    }

    if viewports.len() > MAX_IMAGES {
        return Err(format!("viewports 最多 {MAX_IMAGES} 个"));
    }

    let scale = args.scale.unwrap_or(1);

    if !(1..=MAX_SCALE).contains(&scale) {
        return Err(format!("scale 必须在 1..={MAX_SCALE} 之间"));
    }

    if let Some(at) = args.at_ms
        && at > MAX_FREEZE_MS
    {
        return Err(format!("at_ms 不能超过 {MAX_FREEZE_MS}"));
    }

    let reduced_motion = args.reduced_motion.unwrap_or(false);
    let mut seen = HashSet::with_capacity(viewports.len());
    let mut shots = Vec::with_capacity(viewports.len());

    for viewport in viewports {
        if viewport.width < MIN_SIDE || viewport.width > MAX_WIDTH {
            return Err(format!(
                "width 必须在 {MIN_SIDE}..={MAX_WIDTH} 之间（收到 {}）",
                viewport.width
            ));
        }

        if viewport.height < MIN_SIDE || viewport.height > MAX_HEIGHT {
            return Err(format!(
                "height 必须在 {MIN_SIDE}..={MAX_HEIGHT} 之间（收到 {}）",
                viewport.height
            ));
        }

        // 同名产物会互相覆盖：重复视口直接拒绝，不猜调用方的意思
        if !seen.insert((viewport.width, viewport.height)) {
            return Err(format!(
                "viewports 里 {}x{} 重复",
                viewport.width, viewport.height
            ));
        }

        let pixels = u64::from(viewport.width)
            * u64::from(viewport.height)
            * u64::from(scale)
            * u64::from(scale);

        if pixels > MAX_PIXELS {
            return Err(format!(
                "{}x{}@{scale}x 超过 {MAX_PIXELS} 像素上限",
                viewport.width, viewport.height
            ));
        }

        let width = viewport.width.saturating_mul(scale);
        let height = viewport.height.saturating_mul(scale);

        if width > MAX_DIMENSION || height > MAX_DIMENSION {
            return Err(format!(
                "产物尺寸 {width}x{height} 超过 {MAX_DIMENSION} 像素上限"
            ));
        }

        shots.push(Shot {
            viewport,
            scale,
            reduced_motion,
            at_ms: args.at_ms,
        });
    }

    Ok(Plan {
        shots,
        scale,
        open: args.open.unwrap_or(true),
    })
}

/// 页面类型：只认 HTML 与 SVG。
fn page_kind(path: &Path) -> Result<PageKind, String> {
    let Some(extension) = path.extension() else {
        return Err(format!(
            "只能渲染 .html / .htm / .svg（没有扩展名）：{}",
            path.display()
        ));
    };

    match extension.to_string_lossy().to_ascii_lowercase().as_str() {
        "html" | "htm" => Ok(PageKind::Html),
        "svg" => Ok(PageKind::Svg),
        other => Err(format!(
            "只能渲染 .html / .htm / .svg（收到 .{other}）：{}",
            path.display()
        )),
    }
}

/// 产物文件名：`<宽>x<高>[-s<scale>][-rm][-t<at_ms>].png`。
fn artifact_name(shot: &Shot) -> String {
    let mut name = format!("{}x{}", shot.viewport.width, shot.viewport.height);

    if shot.scale != 1 {
        name.push_str(&format!("-s{}", shot.scale));
    }

    if shot.reduced_motion {
        name.push_str("-rm");
    }

    if let Some(at) = shot.at_ms {
        name.push_str(&format!("-t{at}"));
    }

    name.push_str(".png");

    name
}

/// 产物目录：`<workspace>/renders/<源主名>/`。
fn renders_dir(policy: &SandboxPolicy, input: &Path) -> PathBuf {
    let stem = input
        .file_stem()
        .map(|stem| stem.to_string_lossy().into_owned())
        .filter(|stem| !stem.is_empty())
        .unwrap_or_else(|| "page".to_string());

    policy.workspace_root.join("renders").join(stem)
}

/// 浏览器发现：环境变量优先，其次常见安装路径，最后 PATH。
fn browser() -> Result<&'static Path, String> {
    match BROWSER.get_or_init(discover) {
        Ok(path) => Ok(path.as_path()),
        Err(reason) => Err(reason.clone()),
    }
}

fn discover() -> Result<PathBuf, String> {
    if let Some(value) = std::env::var_os(BROWSER_ENV) {
        let path = PathBuf::from(value);

        if is_file(&path) {
            return Ok(path);
        }

        return Err(format!(
            "{BROWSER_ENV} 指向的文件不存在：{}",
            path.display()
        ));
    }

    candidate_paths()
        .into_iter()
        .find(|path| is_file(path))
        .ok_or_else(|| {
            format!(
                "找不到可用的 Chromium：请安装 chromium / Google Chrome，\
                 或设置 {BROWSER_ENV} 指向可执行文件"
            )
        })
}

/// 候选路径：常见安装位置在前，PATH 探测在后。
fn candidate_paths() -> Vec<PathBuf> {
    let mut paths = Vec::new();

    #[cfg(target_os = "linux")]
    {
        for path in [
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/google-chrome",
            "/usr/bin/microsoft-edge-stable",
            "/usr/bin/microsoft-edge",
            "/snap/bin/chromium",
            "/var/lib/flatpak/exports/bin/org.chromium.Chromium",
        ] {
            paths.push(PathBuf::from(path));
        }
    }

    #[cfg(target_os = "macos")]
    {
        for path in [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ] {
            paths.push(PathBuf::from(path));
        }
    }

    #[cfg(windows)]
    {
        for base in ["ProgramFiles", "ProgramFiles(x86)", "LocalAppData"] {
            let Some(root) = std::env::var_os(base) else {
                continue;
            };

            let root = PathBuf::from(root);

            for suffix in [
                "Google/Chrome/Application/chrome.exe",
                "Chromium/Application/chrome.exe",
                "Microsoft/Edge/Application/msedge.exe",
            ] {
                paths.push(root.join(suffix));
            }
        }
    }

    if let Some(value) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&value) {
            #[cfg(windows)]
            for name in ["chrome.exe", "msedge.exe", "chromium.exe"] {
                paths.push(dir.join(name));
            }

            #[cfg(not(windows))]
            for name in [
                "chromium",
                "chromium-browser",
                "google-chrome-stable",
                "google-chrome",
                "chrome",
                "microsoft-edge-stable",
                "microsoft-edge",
            ] {
                paths.push(dir.join(name));
            }
        }
    }

    paths
}

fn is_file(path: &Path) -> bool {
    support::fs()
        .ok()
        .and_then(|fs| fs.stat(path).ok())
        .is_some_and(|metadata| metadata.is_file)
}

/// chromium 的环境：全量给出，不继承宿主环境。
///
/// `HOME` 与 `XDG_*` 一律指到临时目录，渲染过程不碰用户自己的浏览器数据。
fn chromium_env(temp: &Path) -> Vec<(String, String)> {
    let home = temp.join("home");
    let mut env = vec![
        ("HOME".to_string(), home.display().to_string()),
        (
            "XDG_CONFIG_HOME".to_string(),
            home.join(".config").display().to_string(),
        ),
        (
            "XDG_CACHE_HOME".to_string(),
            home.join(".cache").display().to_string(),
        ),
        (
            "XDG_DATA_HOME".to_string(),
            home.join(".local/share").display().to_string(),
        ),
        ("TMPDIR".to_string(), temp.join("tmp").display().to_string()),
        ("NO_AT_BRIDGE".to_string(), "1".to_string()),
    ];

    for key in ["PATH", "LANG", "LC_ALL"] {
        if let Ok(value) = std::env::var(key) {
            env.push((key.to_string(), value));
        }
    }

    env
}

/// 打开产物：只传桌面环境需要的那几个变量。
fn open_artifact(exec: &dyn SandboxRunner, policy: &SandboxPolicy, path: &Path) -> Option<String> {
    let Some((program, args)) = opener(path) else {
        return Some(format!(
            "Warning: 当前平台不支持自动打开 {}",
            path.display()
        ));
    };

    let request = ExecRequest {
        program,
        args,
        cwd: policy.workspace_root.clone(),
        env: desktop_env(),
        stdin: Vec::new(),
        timeout: OPEN_TIMEOUT,
        output_limit: 4096,
        label: Some("tool:page_render".to_string()),
    };

    match exec.exec(&request, policy) {
        Ok(outcome) if matches!(outcome.status, ExecStatus::Exited(0)) => None,
        Ok(outcome) => Some(format!(
            "Warning: 无法用默认程序打开 {}（{}）",
            path.display(),
            outcome.status
        )),
        Err(error) => Some(format!(
            "Warning: 无法用默认程序打开 {}（{error}）",
            path.display()
        )),
    }
}

#[cfg(target_os = "linux")]
fn opener(path: &Path) -> Option<(PathBuf, Vec<String>)> {
    Some((PathBuf::from("xdg-open"), vec![path.display().to_string()]))
}

#[cfg(target_os = "macos")]
fn opener(path: &Path) -> Option<(PathBuf, Vec<String>)> {
    Some((PathBuf::from("open"), vec![path.display().to_string()]))
}

#[cfg(windows)]
fn opener(path: &Path) -> Option<(PathBuf, Vec<String>)> {
    Some((
        PathBuf::from("cmd"),
        vec![
            "/c".to_string(),
            "start".to_string(),
            String::new(),
            path.display().to_string(),
        ],
    ))
}

#[cfg(not(any(target_os = "linux", target_os = "macos", windows)))]
fn opener(_path: &Path) -> Option<(PathBuf, Vec<String>)> {
    None
}

fn desktop_env() -> Vec<(String, String)> {
    const KEYS: [&str; 10] = [
        "PATH",
        "HOME",
        "XDG_RUNTIME_DIR",
        "WAYLAND_DISPLAY",
        "DISPLAY",
        "DBUS_SESSION_BUS_ADDRESS",
        "XDG_CURRENT_DESKTOP",
        "LANG",
        "LC_ALL",
        "TMPDIR",
    ];

    KEYS.iter()
        .filter_map(|key| {
            std::env::var(key)
                .ok()
                .map(|value| (key.to_string(), value))
        })
        .collect()
}

/// 生成临时渲染页：把定格脚本（以及 HTML 的 base href）拼进页面副本。
fn prepare_page(
    fs: &'static dyn FileSystem,
    input: &Path,
    kind: PageKind,
    source: &[u8],
    at_ms: Option<u64>,
    temp: &TempDir,
    policy: &SandboxPolicy,
) -> Result<PreparedPage, String> {
    let Some(at) = at_ms else {
        // 不需要注入：直接渲染源文件，相对资源天然按源目录解析
        return Ok(PreparedPage {
            url: file_url(input),
            _copy: None,
        });
    };

    let chunk = freeze_chunk(at);

    match kind {
        // 页面自带 <base> 时，副本必须留在源目录，否则它的相对解析会跟着变
        PageKind::Html if !has_base_tag(source) => {
            let base = dir_url(input.parent().unwrap_or_else(|| Path::new(".")));
            let injected = inject_html(source, Some(base.as_bytes()), Some(chunk.as_bytes()));
            let path = temp.path().join("page.html");

            fs.write_bytes(&path, &injected, Some(policy))
                .map_err(|error| format!("临时渲染页不可用：{error}"))?;

            Ok(PreparedPage {
                url: file_url(&path),
                _copy: None,
            })
        }
        PageKind::Html => {
            let injected = inject_html(source, None, Some(chunk.as_bytes()));
            let copy = write_neighbor_copy(fs, input, ".html", &injected, policy)?;

            Ok(PreparedPage {
                url: file_url(&copy.path),
                _copy: Some(copy),
            })
        }
        PageKind::Svg => {
            let injected = inject_svg(source, chunk.as_bytes())?;
            let copy = write_neighbor_copy(fs, input, ".svg", &injected, policy)?;

            Ok(PreparedPage {
                url: file_url(&copy.path),
                _copy: Some(copy),
            })
        }
    }
}

/// 组装好的可渲染页面。
struct PreparedPage {
    /// 交给 chromium 的 `file://` URL。
    url: String,
    /// 源目录副本的守卫（临时目录里的副本随 [`TempDir`] 一起清理）。
    _copy: Option<TempFile>,
}

/// 在源文件目录写一份注入副本，渲染结束后删除。
fn write_neighbor_copy(
    fs: &'static dyn FileSystem,
    input: &Path,
    extension: &str,
    content: &[u8],
    policy: &SandboxPolicy,
) -> Result<TempFile, String> {
    let dir = input.parent().unwrap_or_else(|| Path::new("."));
    let seq = TEMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let path = dir.join(format!(
        ".page-render-{}-{seq}{extension}",
        std::process::id()
    ));

    fs.write_bytes(&path, content, Some(policy))
        .map_err(|error| format!("无法在源文件目录生成临时渲染页：{error}"))?;

    Ok(TempFile {
        fs,
        path,
        policy: policy.clone(),
    })
}

/// 定格脚本：暂停全部动画 / 过渡，并把它们的当前时间对齐到同一时刻。
///
/// 比单纯改 `animation-delay` 忠实：不会覆盖每个动画自己声明的延迟；
/// SMIL 动画走 `pauseAnimations` / `setCurrentTime`。
fn freeze_chunk(at_ms: u64) -> String {
    let mut chunk =
        String::from("<style>*,*::before,*::after{animation-play-state:paused!important}</style>");
    chunk.push_str("<script>(()=>{const at=");
    chunk.push_str(&at_ms.to_string());
    chunk.push_str(
        ";try{document.getAnimations().forEach(a=>{try{a.pause();a.currentTime=at}catch(e){}})}catch(e){}document.querySelectorAll('svg').forEach(s=>{try{s.pauseAnimations();s.setCurrentTime(at/1000)}catch(e){}})})()</script>",
    );

    chunk
}

fn has_base_tag(source: &[u8]) -> bool {
    find_tag(source, b"<base").is_some()
}

/// HTML 注入：`<head>` 后放 `<base>`，`</body>` 前放定格块。
///
/// 注入在**字节层**完成：源文件可能不是 UTF-8（页面自己声明编码），
/// 先转成 UTF-8 再写回会把非 ASCII 内容改坏。
fn inject_html(source: &[u8], base: Option<&[u8]>, extra: Option<&[u8]>) -> Vec<u8> {
    let mut out = source.to_vec();

    if let Some(href) = base {
        let mut tag = Vec::with_capacity(href.len() + 14);
        tag.extend_from_slice(b"<base href=\"");
        tag.extend_from_slice(href);
        tag.extend_from_slice(b"\">");

        out = insert_after_tag(&out, b"<head", &tag)
            .or_else(|| {
                let mut wrapped = Vec::with_capacity(tag.len() + 13);
                wrapped.extend_from_slice(b"<head>");
                wrapped.extend_from_slice(&tag);
                wrapped.extend_from_slice(b"</head>");

                insert_after_tag(&out, b"<html", &wrapped)
            })
            .unwrap_or_else(|| {
                let mut prepended = Vec::with_capacity(tag.len() + 13 + out.len());
                prepended.extend_from_slice(b"<head>");
                prepended.extend_from_slice(&tag);
                prepended.extend_from_slice(b"</head>");
                prepended.extend_from_slice(&out);

                prepended
            });
    }

    if let Some(extra) = extra {
        out = match rfind_tag(&out, b"</body") {
            Some(index) => {
                let mut joined = Vec::with_capacity(out.len() + extra.len());
                joined.extend_from_slice(&out[..index]);
                joined.extend_from_slice(extra);
                joined.extend_from_slice(&out[index..]);

                joined
            }
            None => {
                let mut appended = out;
                appended.extend_from_slice(extra);

                appended
            }
        };
    }

    out
}

/// SVG 注入：定格块放在最后一个 `</svg>` 之前。
fn inject_svg(source: &[u8], extra: &[u8]) -> Result<Vec<u8>, String> {
    let Some(index) = rfind_tag(source, b"</svg") else {
        return Err("SVG 里找不到 </svg>，无法注入定格脚本".to_string());
    };

    let mut joined = Vec::with_capacity(source.len() + extra.len());
    joined.extend_from_slice(&source[..index]);
    joined.extend_from_slice(extra);
    joined.extend_from_slice(&source[index..]);

    Ok(joined)
}

fn insert_after_tag(source: &[u8], tag: &[u8], insert: &[u8]) -> Option<Vec<u8>> {
    let start = find_tag(source, tag)?;
    let end = source[start..].iter().position(|byte| *byte == b'>')? + start + 1;
    let mut out = Vec::with_capacity(source.len() + insert.len());
    out.extend_from_slice(&source[..end]);
    out.extend_from_slice(insert);
    out.extend_from_slice(&source[end..]);

    Some(out)
}

/// 找一个标签名（大小写不敏感），并检查名字后面确实是标签边界：
/// 否则 `<head` 会命中 `<header`。
fn find_tag(source: &[u8], needle: &[u8]) -> Option<usize> {
    let mut from = 0;

    while let Some(index) = find_ci(&source[from..], needle) {
        let index = from + index;

        if is_tag_boundary(source.get(index + needle.len()).copied()) {
            return Some(index);
        }

        from = index + 1;
    }

    None
}

fn rfind_tag(source: &[u8], needle: &[u8]) -> Option<usize> {
    let mut from = source.len();

    while from > 0 {
        let index = rfind_ci(&source[..from], needle)?;

        if is_tag_boundary(source.get(index + needle.len()).copied()) {
            return Some(index);
        }

        from = index;
    }

    None
}

fn is_tag_boundary(byte: Option<u8>) -> bool {
    matches!(
        byte,
        Some(b' ' | b'\t' | b'\n' | b'\r' | b'>' | b'/') | None
    )
}

fn find_ci(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }

    haystack
        .windows(needle.len())
        .position(|window| window.eq_ignore_ascii_case(needle))
}

fn rfind_ci(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }

    haystack
        .windows(needle.len())
        .rposition(|window| window.eq_ignore_ascii_case(needle))
}

/// 源路径的 `file://` URL：路径段百分号编码，非 ASCII 按 UTF-8 字节编码。
fn file_url(path: &Path) -> String {
    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(path))
            .unwrap_or_else(|_| path.to_path_buf())
    };

    let text = absolute.to_string_lossy().replace('\\', "/");
    let mut url = String::from("file://");

    if !text.starts_with('/') {
        url.push('/');
    }

    for byte in text.bytes() {
        let keep =
            byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~' | b'/' | b':');

        if keep {
            url.push(byte as char);
        } else {
            url.push_str(&format!("%{byte:02X}"));
        }
    }

    url
}

/// 目录的 `file://` URL（带结尾斜杠，供 `<base href>` 用）。
fn dir_url(dir: &Path) -> String {
    let mut url = file_url(dir);

    if !url.ends_with('/') {
        url.push('/');
    }

    url
}

fn stderr_tail(stderr: &[u8]) -> String {
    let text = String::from_utf8_lossy(stderr);
    let lines: Vec<&str> = text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .collect();

    if lines.is_empty() {
        return "（无 stderr）".to_string();
    }

    let start = lines.len().saturating_sub(8);

    lines[start..]
        .iter()
        .map(|line| {
            if line.chars().count() > 300 {
                line.chars().take(300).collect::<String>()
            } else {
                (*line).to_string()
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn envelope(input: &Path, scale: u32, results: &[ShotResult], warnings: &[String]) -> String {
    let mut text = format!(
        "Rendered {} image(s) of {} at scale {scale}.",
        results.len(),
        input.display()
    );

    for result in results {
        let shot = result.shot;
        text.push('\n');
        text.push_str(&format!(
            "Viewport {}x{}",
            shot.viewport.width, shot.viewport.height
        ));

        let mut notes = Vec::new();

        if shot.reduced_motion {
            notes.push("reduced motion".to_string());
        }

        if let Some(at) = shot.at_ms {
            notes.push(format!("frozen at {at} ms"));
        }

        if shot.scale != 1 {
            notes.push(format!("scale {}", shot.scale));
        }

        if !notes.is_empty() {
            text.push_str(&format!(" ({})", notes.join(", ")));
        }

        let width = shot.viewport.width.saturating_mul(scale);
        let height = shot.viewport.height.saturating_mul(scale);

        text.push_str(&format!(
            ": {width}x{height} px -> {}",
            result.path.display()
        ));
    }

    for warning in warnings {
        text.push('\n');
        text.push_str(warning);
    }

    text
}

/// 一次调用独占的临时目录（`profile`、`page.html`、`tmp` 都在里面），Drop 时递归删除。
struct TempDir {
    fs: &'static dyn FileSystem,
    path: PathBuf,
    policy: SandboxPolicy,
}

impl TempDir {
    fn create(policy: &SandboxPolicy) -> Result<Self, String> {
        let fs = support::fs()?;
        let seq = TEMP_SEQ.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("harness-page-render-{}-{seq}", std::process::id()));

        fs.create_dir(&path, Some(policy))
            .map_err(|error| format!("临时目录不可用（{}）：{error}", path.display()))?;
        fs.create_dir(&path.join("tmp"), Some(policy))
            .map_err(|error| format!("临时目录不可用（{}）：{error}", path.display()))?;

        Ok(Self {
            fs,
            path,
            policy: policy.clone(),
        })
    }

    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        remove_tree(self.fs, &self.path, &self.policy);
    }
}

/// 源目录里的临时渲染页，Drop 时删除。
struct TempFile {
    fs: &'static dyn FileSystem,
    path: PathBuf,
    policy: SandboxPolicy,
}

impl Drop for TempFile {
    fn drop(&mut self) {
        let _ = self.fs.remove_file(&self.path, Some(&self.policy));
    }
}

fn remove_tree(fs: &dyn FileSystem, root: &Path, policy: &SandboxPolicy) {
    if let Ok(entries) = fs.list(root) {
        for entry in entries {
            if entry.is_dir {
                remove_tree(fs, &entry.path, policy);
            } else {
                let _ = fs.remove_file(&entry.path, Some(policy));
            }
        }
    }

    let _ = fs.remove_dir(root, Some(policy));
}
