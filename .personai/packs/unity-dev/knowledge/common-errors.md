# Unity 常见错误

## NullReferenceException（空引用）

### 现象
运行时报 `NullReferenceException: Object reference not set to an instance of an object`，
点击日志能跳到具体脚本行。

### 常见根因
- Inspector 里序列化字段忘了拖引用，运行时为 null。
- `GetComponent<T>()` 没拿到组件（对象上没挂、或在 Awake 顺序问题里还没初始化）。
- 协程或事件回调里访问了已被 `Destroy` 的对象。

### 排查套路
1. 看日志的行号，定位是哪个变量为 null。
2. 在该行前打印或断点确认到底哪个引用是 null。
3. 检查 Inspector 引用是否拖好、对象是否真的有该组件。
4. 涉及生命周期时，把初始化从 `Awake` 移到 `Start`，或显式控制执行顺序。

## 脚本改了没生效

- 确认没有编译错误（Console 有红色报错时整个程序集不会更新）。
- 确认改的脚本挂在场景里那个对象上，而不是另一个同名 Prefab。
- Prefab 实例上的覆盖（override）会盖掉 Prefab 本体的改动。

## 协程不执行

- `StartCoroutine` 的宿主 GameObject 被禁用或销毁后协程会停。
- 忘了 `yield return`，或在非 MonoBehaviour 里写协程。
