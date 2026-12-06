import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { ConversationsMemoryPanel, MarkdownMemoryPage, WorkspaceInstructionsPanel } from './MemoryPage';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({
    data: fixture.values[path],
    loading: false,
    error: '',
    reload: vi.fn(),
  }),
}));

const client = new AdminClient('test-only');

describe('MarkdownMemoryPage', () => {
  beforeEach(() => { fixture.values = {}; });

  it('keeps personal memory and workspace instructions in separate destinations', () => {
    fixture.values['/memories/markdown'] = {
      exists: false,
      path: 'E:/demo/.personai/memory/MEMORY.md',
      content: '',
      template: '# 我的长期记忆\n\n## 长期偏好与习惯\n',
      revision: '0'.repeat(64),
      chars: 0,
      rawChars: 0,
      promptBudget: 4000,
      maxChars: 16000,
      truncated: false,
      active: false,
    };
    fixture.values['/memories/instructions'] = {
      globalFile: { path: 'E:/demo/.personai/AGENTS.md', exists: false, chars: 0, preview: '' },
      workspaces: [{
        id: 'ws-1',
        name: 'PersonAI',
        path: 'E:/demo/project',
        isActive: true,
        files: [{
          scope: 'workspace',
          name: 'AGENTS.md',
          path: 'E:/demo/project/AGENTS.md',
          relativePath: 'AGENTS.md',
          chars: 120,
          truncated: false,
          preview: '使用 uv 跑测试',
        }],
      }],
      budgetChars: 12000,
      supportedNames: ['AGENTS.md', 'CLAUDE.md', 'AGENTS.local.md'],
    };

    const html = renderToStaticMarkup(<MarkdownMemoryPage client={client} onNavigate={vi.fn()} />);
    expect(html).toContain('编辑内容');
    expect(html).not.toContain('<textarea');
    expect(html).not.toContain('项目工作区指令');
    expect(renderToStaticMarkup(<WorkspaceInstructionsPanel client={client} />)).toContain('使用 uv 跑测试');
    expect(html).not.toContain('旧版结构化记忆');
    expect(html).not.toContain('一键导入到 MEMORY.md');
  });

  it('renders conversations memory panel with recall button', () => {
    fixture.values['/memories?category=conversations&q=&before=0&limit=50'] = {
      items: [{
        locator: { turnId: 't-1' },
        title: '怎么跑单测',
        text: '用 uv run python -m unittest',
        revision: 'r1',
        label: '过往对话',
      }],
      total: 1,
    };
    const html = renderToStaticMarkup(<ConversationsMemoryPanel client={client} onSettings={vi.fn()} />);
    expect(html).toContain('过往对话');
    expect(html).toContain('召回试搜');
    expect(html).toContain('怎么跑单测');
  });
});
