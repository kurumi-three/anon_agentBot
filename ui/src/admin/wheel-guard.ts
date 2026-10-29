/**
 * 阻止滚轮意外改动未聚焦的 <select>。
 *
 * 背景是设置页的一连串连锁反应：滚轮悬停未展开的 select → 浏览器默认行为
 * 直接改选中项 → onChange 触发 PUT /settings → 整页 reload → 控件短暂
 * disabled、「正在读取…」闪一下。用户只是想滚动页面，却被当成了改设置。
 *
 * 修复策略是「已聚焦的 select 才允许滚轮改值」：
 * - React 17+ 在 root 上以 passive 方式挂 wheel 监听，合成 onWheel 里的
 *   preventDefault() 无效，所以必须用原生 addEventListener + {passive:false}；
 * - 用 document 级 capture 委托，一次监听覆盖所有 select（包括之后渲染的）；
 * - 只拦 select，input/textarea/其他滚动容器不受影响；
 * - 已聚焦（用户明确点开过）的 select 不拦——那时滚轮改值是预期行为。
 */
import { useEffect } from 'react';

/** 是否应该拦截这次滚轮（导出便于单测）。 */
export function shouldGuardWheel(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const element = target;
  // 只关心 select 本体；label/option 冒泡上来的事件 target 已是 select。
  if (element.tagName !== 'SELECT') return false;
  // 用户已经聚焦、明确要操作它：滚轮改值是预期行为，放行。
  if (element === document.activeElement) return false;
  return true;
}

/**
 * 在 document 上挂原生 wheel 守卫（capture + 非 passive）。
 * 挂载期间有效，卸载时移除；幂等，多个组件同时用也只关心同一份语义。
 */
export function useWheelSelectGuard(): void {
  useEffect(() => {
    const onWheel = (event: WheelEvent) => {
      if (!shouldGuardWheel(event.target)) return;
      event.preventDefault();
    };
    document.addEventListener('wheel', onWheel, { capture: true, passive: false });
    return () => document.removeEventListener('wheel', onWheel, { capture: true } as EventListenerOptions);
  }, []);
}