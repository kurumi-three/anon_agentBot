// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AdminClient, SoulDocument } from './api';
import { SoulPage } from './SoulPage';

const cleanups: Array<() => void> = [];
afterEach(() => {
  while (cleanups.length) cleanups.pop()?.();
});

function makeDoc(overrides: Partial<SoulDocument> = {}): SoulDocument {
  return {
    exists: false,
    path: 'E:/demo/.personai/memory/SOUL.md',
    content: '# anon 的人格演化档案\n',
    preview: '',
    template: '# anon 的人格演化档案\n',
    revision: 'a'.repeat(64),
    chars: 0,
    rawChars: 14,
    promptBudget: 2400,
    maxChars: 8000,
    truncated: false,
    active: false,
    stage: '初生白纸',
    historyCount: 0,
    history: [],
    observations: [],
    observerSkillInstalled: false,
    ...overrides,
  };
}

describe('SoulPage', () => {
  it('renders blank-slate state and installs the Bilibili observer skill on click', async () => {
    let state = makeDoc();
    const request = vi.fn(async (path: string, method = 'GET') => {
      if (path === '/soul' && method === 'GET') return state;
      if (path === '/soul/install-skill' && method === 'POST') {
        state = makeDoc({ observerSkillInstalled: true });
        return state;
      }
      throw new Error(`unexpected ${method} ${path}`);
    });
    const client = { request } as unknown as AdminClient;
    const container = document.body.appendChild(document.createElement('div'));
    const root = createRoot(container);
    cleanups.push(() => { root.unmount(); container.remove(); });

    await act(async () => {
      root.render(<SoulPage client={client} onNavigate={() => undefined} />);
    });

    expect(container.textContent).toContain('初生白纸');
    const installBtn = Array.from(container.querySelectorAll('button'))
      .find(b => b.textContent?.includes('一键启用「B站看片养成」Skill'))!;
    expect(installBtn).toBeTruthy();

    await act(async () => {
      installBtn.click();
    });
    expect(request).toHaveBeenCalledWith('/soul/install-skill', 'POST');
    expect(container.textContent).toContain('已启用养成 Skill');
  });

  it('displays evolved SOUL.md, observation cards, and rolls back to a historical snapshot', async () => {
    const origConfirm = window.confirm;
    window.confirm = vi.fn(() => true);
    cleanups.push(() => { window.confirm = origConfirm; });

    const initial = makeDoc({
      exists: true,
      active: true,
      chars: 48,
      stage: '偏爱冷门科普的安静观察者',
      preview: '## 一句话自画像\n- 偏爱冷门科普的安静观察者',
      observerSkillInstalled: true,
      observations: [
        {
          id: 'obs-1',
          createdAt: '2026-11-26T20:00:00+08:00',
          source: 'B站 BV1xx《深海生物图鉴》',
          summary: '介绍了深海发光鱼类，弹幕都在感叹生命奇妙',
          reaction: '很喜欢评论区认真的科普补充，不喜欢乱刷恐怖梗的人',
          expressionNote: '',
        },
      ],
      evidence: [
        { section: '兴趣与审美偏好', trait: '喜欢严谨的讲解', id: '012345abcdef', source: '深海观察手记', reaction: '喜欢有实证的补充' },
      ],
      history: [
        {
          id: '20261125-230000-12345678',
          createdAt: '2026-11-25T23:00:00+08:00',
          reason: '首次演化备份',
          portrait: '刚睁眼看世界的好奇观察者',
          chars: 32,
          preview: '## 一句话自画像\n- 刚睁眼看世界的好奇观察者',
        },
      ],
    });

    const request = vi.fn(async (path: string, method = 'GET', body?: unknown) => {
      if (path === '/soul' && method === 'GET') return initial;
      if (path === '/soul/rollback' && method === 'POST') {
        expect(body).toEqual({ snapshotId: '20261125-230000-12345678' });
        return makeDoc({ active: true, stage: '刚睁眼看世界的好奇观察者', preview: '刚睁眼看世界的好奇观察者' });
      }
      throw new Error(`unexpected ${method} ${path}`);
    });
    const client = { request } as unknown as AdminClient;
    const container = document.body.appendChild(document.createElement('div'));
    const root = createRoot(container);
    cleanups.push(() => { root.unmount(); container.remove(); });

    await act(async () => {
      root.render(<SoulPage client={client} onNavigate={() => undefined} />);
    });

    expect(container.textContent).toContain('偏爱冷门科普的安静观察者');
    expect(container.textContent).toContain('深海生物图鉴');
    const sources = [...container.querySelectorAll('details')].find(el => el.querySelector('summary')?.textContent === '这些特征来自哪些手记');
    expect(sources?.textContent).toContain('喜欢严谨的讲解');
    expect(sources?.textContent).toContain('深海观察手记');
    expect(sources?.textContent).toContain('喜欢有实证的补充');
    const rollbackBtn = Array.from(container.querySelectorAll('button'))
      .find(b => b.textContent?.includes('回档至此版本'))!;
    await act(async () => {
      rollbackBtn.click();
    });
    expect(request).toHaveBeenCalledWith('/soul/rollback', 'POST', { snapshotId: '20261125-230000-12345678' });
    expect(container.textContent).toContain('刚睁眼看世界的好奇观察者');
  });
});
