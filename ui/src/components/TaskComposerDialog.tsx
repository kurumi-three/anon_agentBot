import { useEffect, useRef, useState } from 'react';
import type { Helper } from '../types';
import { PetAvatar } from './PetAvatar';

// 发起委托：标题 + 内容 + 能力帮手多选 + 开始。
// (createTask → attach×n → startTask,顺序复用现有 bridge)
export function TaskComposerDialog(props: {
  open: boolean;
  helpers: Helper[];
  initialMemberIds?: string[];
  busy: boolean;
  onClose: () => void;
  onSubmit: (title: string, desc: string, memberIds: string[]) => void;
}) {
  const {
    open,
    helpers,
    initialMemberIds = [],
    busy,
    onClose,
    onSubmit,
  } = props;
  const [title, setTitle] = useState('');
  const [desc, setDesc] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const initialMemberKey = initialMemberIds.join('|');
  const previousOpenRef = useRef(false);
  const previousInitialMemberKeyRef = useRef('');

  // 只在真正打开或切换单独委派对象时重置草稿；快照刷新不能打断输入。
  useEffect(() => {
    if (!open) {
      previousOpenRef.current = false;
      return;
    }
    const shouldReset =
      !previousOpenRef.current ||
      previousInitialMemberKeyRef.current !== initialMemberKey;
    if (shouldReset) {
      setTitle('');
      setDesc('');
      setSelected(initialMemberIds);
    }
    previousOpenRef.current = true;
    previousInitialMemberKeyRef.current = initialMemberKey;
  }, [initialMemberIds, initialMemberKey, open]);

  if (!open) return null;

  const toggle = (id: string) => {
    setSelected((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  };

  const availableSelected = selected.filter((id) =>
    helpers.some((helper) => helper.id === id),
  );
  const canStart = Boolean(
    (title.trim() || desc.trim()) && availableSelected.length && !busy,
  );
  const soloHelper =
    initialMemberIds.length === 1
      ? helpers.find((helper) => helper.id === initialMemberIds[0])
      : null;

  return (
    <div className="dialog-mask" onClick={busy ? undefined : onClose}>
      <div className="dialog" onClick={(e) => e.stopPropagation()}>
        <div className="dialog-head">
          <span>
            {soloHelper ? `交给 ${soloHelper.name} 单独处理` : '＋ 发起委托'}
          </span>
          <button className="row-action" onClick={onClose} disabled={busy}>
            关闭
          </button>
        </div>
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="委托标题,例如:整理本地模型接入方案"
          autoFocus
        />
        <textarea
          value={desc}
          onChange={(e) => setDesc(e.target.value)}
          placeholder="委托内容、边界、期望结果。写给帮手看。"
        />
        <div className="dialog-label">选择能力帮手（{selected.length}）</div>
        <div className="member-chips">
          {helpers.map((h) => (
            <button
              key={h.id}
              type="button"
              className={`member-chip ${selected.includes(h.id) ? 'selected' : ''}`.trim()}
              onClick={() => toggle(h.id)}
            >
              <PetAvatar helper={h} helpers={helpers} />
              <span>{h.name}</span>
            </button>
          ))}
          {!helpers.length && (
            <div className="empty-copy compact-empty">还没有帮手,先在顶栏新增一个。</div>
          )}
        </div>
        <div className="dialog-actions">
          <button
            className="toolbar-btn primary full"
            disabled={!canStart}
            onClick={() => onSubmit(title.trim(), desc.trim(), availableSelected)}
          >
            {busy
              ? '正在开始…'
              : selected.length > 1
                ? '开始多 Agent 协作'
                : soloHelper
                  ? '开始单独执行'
                  : '开始'}
          </button>
        </div>
      </div>
    </div>
  );
}
