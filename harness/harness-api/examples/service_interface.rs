//! 服务接口的最小示例：定义接口 → 挂接口名 → 按接口取回实现。
//!
//! 运行：`cargo run --manifest-path harness/Cargo.toml -p harness-api --example service_interface`
//!
//! 这里演示的是**类型层语义**（不需要宿主进程）：接口名怎么挂、类型擦除句柄怎么往返。
//! 真正的服务表由宿主维护，插件的 `service::register` 需要宿主环境才生效
//! （见 `plugin_skeleton` 示例与 `docs/service-api.md`）。

use harness_api::NamespacedKey;
use harness_api::RawService;
use harness_api::service::ServiceInterface;

/// 服务接口：长什么样由它决定。
trait UserService {
    fn display_name(&self, id: &str) -> String;
}

/// 身份挂在 `dyn` 类型上：命名空间（插件名）+ 接口名 —— 实现类型不参与。
impl ServiceInterface for dyn UserService + 'static {
    const NAME: NamespacedKey = NamespacedKey::new("example", "user");
}

/// 实现：只写业务逻辑，不需要实现任何服务框架的 trait。
struct SimpleUsers;

impl UserService for SimpleUsers {
    fn display_name(&self, id: &str) -> String {
        format!("用户 {id}")
    }
}

/// 必须是 `'static`：句柄会跨 dylib 长期存活。
static USERS: SimpleUsers = SimpleUsers;

fn main() {
    let name = <dyn UserService as ServiceInterface>::NAME;
    // 实现了 Display，所以可以直接放进格式化参数（`to_string()` 由 ToString 提供）
    println!(
        "接口身份：{name}（命名空间 {}，名字 {}）",
        name.key(),
        name.name()
    );

    // 类型擦除句柄的往返 —— 宿主注册表内部走的就是这一层
    let handle = RawService::store::<dyn UserService>(&USERS);
    let users = unsafe { handle.load::<dyn UserService>() }.expect("句柄应当取回实现");

    println!("按接口取回：{}", users.display_name("42"));

    assert_eq!(users.display_name("42"), "用户 42");
    assert!(RawService::NULL.is_null(), "空句柄应当取不到服务");
    println!("类型擦除往返正常；换成别的实现，取用方代码不需要改。");
}
