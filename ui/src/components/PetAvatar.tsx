import type { CSSProperties } from 'react';
import type { Helper } from '../types';
import { charIndexFor, hashString } from '../lib/derive';

// emoji + tint 色环头像;有 avatarUrl 用图。AI 生成二次元头像列入后续。
const EMOJIS = ['🐱', '🦊', '🐰', '🐻', '🐼', '🐸', '🐤', '🐨', '🐯', '🦄', '🐶', '🐹'];

export function emojiFor(id: string, helpers: Helper[]): string {
  const idx = charIndexFor(id, helpers);
  return EMOJIS[((idx % EMOJIS.length) + EMOJIS.length) % EMOJIS.length];
}

export function emojiForId(id: string): string {
  return EMOJIS[Math.abs(hashString(id)) % EMOJIS.length];
}

export function PetAvatar({
  helper,
  helpers,
  large,
}: {
  helper: Helper;
  helpers: Helper[];
  large?: boolean;
}) {
  const style = { '--pet-color': helper.tint || '#e7a9c4' } as CSSProperties;
  if (helper.avatarUrl) {
    return (
      <span className={`pet-avatar with-image ${large ? 'large' : ''}`.trim()} style={style}>
        <img src={helper.avatarUrl} alt="" />
      </span>
    );
  }
  return (
    <span className={`pet-avatar ${large ? 'large' : ''}`.trim()} style={style}>
      {emojiFor(helper.id, helpers)}
    </span>
  );
}

// 通用头像(聊天气泡/成员栏):不要求存在于 helpers 名单
export function BubbleAvatar({
  id,
  tint,
  avatarUrl,
  emoji,
  large,
}: {
  id: string;
  tint?: string;
  avatarUrl?: string;
  emoji?: string;
  large?: boolean;
}) {
  const style = { '--pet-color': tint || '#e7a9c4' } as CSSProperties;
  if (avatarUrl) {
    return (
      <span className={`pet-avatar with-image ${large ? 'large' : ''}`.trim()} style={style}>
        <img src={avatarUrl} alt="" />
      </span>
    );
  }
  return (
    <span className={`pet-avatar ${large ? 'large' : ''}`.trim()} style={style}>
      {emoji || emojiForId(id)}
    </span>
  );
}
