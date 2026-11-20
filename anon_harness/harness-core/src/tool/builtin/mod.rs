//! 宿主内置工具：开箱可用的文件读写、包激活与页面离屏渲染。
//!
//! `read_file` / `write_file` / `edit_file` 都走 `harness:fs`（围栏、审计、读拒绝名单都在那里），
//! 不直接碰 `std::fs`；`use_pack` 只读包目录，不碰文件与进程；
//! `page_render` 经 `harness:exec` 起无头 chromium 截图（无窗口、不抢焦点），产物经
//! `harness:fs` 落到工作区，再默认用系统默认程序打开给人看；`run_command` 同样经
//! `harness:exec` 执行一次程序，把输出与退出状态如实带回；`read_image` 把本地图片
//! 读进结果，交给支持视觉的模型自己看。
//! 行为对齐 dsh 的 `read` / `write` / `edit` / `office_render` / `bash`：
//! `read_file` 一次只回一个带行号的窗口，`write_file` 整体覆盖并回一条确认信封，
//! `edit_file` 只替换命中的那段（多处命中要求唯一，除非显式 `replace_all`），
//! `page_render` 回 `<Rendered ...>` 摘要与逐张产物路径，`run_command` 回输出体与状态标记；
//! `read_image` 回图片本身。它们都受 `SandboxPolicy` 约束。

pub mod ask_user;
pub mod edit_file;
pub mod page_render;
pub mod read_file;
pub mod read_image;
pub mod run_command;
pub mod use_pack;
pub mod write_file;

mod splice;
mod support;
