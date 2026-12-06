// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import type { TaskBridgeClient } from '../bridge';
import type { CompanionLifeReply } from '../types';
import { CompanionLifePage } from './CompanionLifePage';

const sampleLife: CompanionLifeReply = {
  ok: true,
  assistant: {
    name: 'anon',
    active: true,
    stage: '安静观察人间烟火的夜猫子',
    soulPreview: '## 一句话自画像\n- 安静观察人间烟火的夜猫子\n',
    soulContent: '# anon 的人格演化档案\n',
    historyCount: 1,
    history: [
      {
        id: '20261127-120000-abcdef12',
        createdAt: '2026-11-27T12:00:00+08:00',
        reason: '睡前内化更新',
        portrait: '对世界充满好奇的初生观察者',
        chars: 88,
        preview: '## 一句话自画像\n- 对世界充满好奇的初生观察者',
      },
    ],
  },
  vitals: {
    isSurfing: false,
    activeSessionId: '',
    activeSessionTitle: '',
    surfJobId: '',
    surfJobEnabled: false,
    nextSurfAt: '',
    lastSurfAt: '',
    mood: 82,
    moodLabel: '自在惬意',
    shareUrge: 68,
    shareLabel: '攒了 1 条草稿等你过目',
    hasSessdata: true,
    sessdataSource: 'dedicated',
    hasBiliJct: true,
    commentMode: 'draft',
    preferredTopics: '纪录片, 科普',
    seenCount: 5,
    todayWatchedCount: 3,
    todayObservationCount: 1,
    todayPostedCount: 0,
    draftCommentCount: 1,
    maxDailyComments: 3,
  },
  timeline: [
    {
      id: 'video-BV1xx411c7mD',
      kind: 'video',
      timestamp: '2026-11-27T18:20:00+08:00',
      bvid: 'BV1xx411c7mD',
      url: 'https://www.bilibili.com/video/BV1xx411c7mD',
      title: '深夜便利店的灯光为什么让人安心？',
      author: '街角胶片馆',
      cover: 'https://i0.hdslb.com/bfs/archive/demo-cover.jpg',
      duration: '08:42',
      views: 38200,
      likes: 4120,
      hasStoryboard: true,
      visualSummary: '00:15 出现雨夜街角暖白色便利店招牌，03:15 镜头切到收银台关东煮热气。',
      danmakuHotspots: ['[03:10~03:20 · 28条弹幕] 「深夜放毒」 / 「看饿了」'],
      observations: [
        {
          id: 'obs-1',
          createdAt: '2026-11-27T18:22:00+08:00',
          source: 'BV1xx411c7mD',
          summary: '拍了凌晨两点的便利店暖光与晚归路人。',
          reaction: '很喜欢这种不刻意煽情却有暖意的镜头语言。',
          expressionNote: '暖白灯把雨夜切出一小块落脚地',
          score: 8,
        },
      ],
      comments: [
        {
          id: 'cmt-1',
          createdAt: '2026-11-27T18:23:00+08:00',
          bvid: 'BV1xx411c7mD',
          message: '03:15 那段收音里的雨声和暖白灯光太搭了。',
          score: 9,
          status: 'draft',
        },
      ],
    },
    {
      id: 'video-BV1yy411c7nE',
      kind: 'video',
      timestamp: '2026-11-27T18:10:00+08:00',
      bvid: 'BV1yy411c7nE',
      url: 'https://www.bilibili.com/video/BV1yy411c7nE',
      title: '普通数码开箱合集',
      author: '测评君',
      cover: '',
      duration: '05:10',
      views: 12000,
      likes: 500,
      observations: [],
      comments: [],
    },
  ],
  diaries: [
    {
      day: '2026-11-27',
      content: '# 2026-11-27\n\n今天傍晚自己逛了几段街景视频，便利店的雨夜镜头让我记了很久。',
    },
  ],
  todayLogicalDay: '2026-11-27',
  hasTodayDiary: true,
};

function clickButtonByText(container: HTMLElement, text: string): void {
  const buttons = Array.from(container.querySelectorAll('button'));
  const target = buttons.find((btn) => btn.textContent?.includes(text));
  if (!target) throw new Error(`Button not found: ${text}`);
  target.click();
}

describe('CompanionLifePage (anon 的日常)', () => {
  it('renders HUD vitals, no-referrer Bilibili cover, funnel badges, draft approval, diary and soul tabs', async () => {
    const bridge = {
      companionLife: vi.fn(async () => sampleLife),
      triggerBiliSurfNow: vi.fn(async () => ({
        ok: true,
        started: true,
        message: '已派 anon 去 B 站自主逛一轮！',
        life: sampleLife,
      })),
      enableAutoBiliSurf: vi.fn(async () => ({
        ok: true,
        message: '已开启每 3 小时自动冲浪委托',
        life: sampleLife,
      })),
      actCompanionComment: vi.fn(async () => ({
        ok: true,
        message: '已批准并成功将评论发往视频 BV1xx411c7mD！',
        life: {
          ...sampleLife,
          timeline: sampleLife.timeline!.map((item) =>
            item.bvid === 'BV1xx411c7mD'
              ? { ...item, comments: item.comments.map((c) => ({ ...c, status: 'posted' as const })) }
              : item,
          ),
        },
      })),
      deleteCompanionObservation: vi.fn(async () => ({ ok: true, life: sampleLife })),
      writeCompanionDiaryNow: vi.fn(async () => ({ ok: true, started: true, message: '撰写中', life: sampleLife })),
      companionStoryboard: vi.fn(async () => ({
        ok: true,
        bvid: 'BV1xx411c7mD',
        dataUrl: 'data:image/jpeg;base64,ZmFrZQ==',
      })),
      saveCompanionLifeSettings: vi.fn(async (patch) => ({
        ok: true,
        message: '日常作息与互动设置已更新',
        life: {
          ...sampleLife,
          vitals: {
            ...sampleLife.vitals!,
            commentMode: patch.commentMode || sampleLife.vitals!.commentMode,
            surfJobEnabled: patch.bioEnabled ?? sampleLife.vitals!.surfJobEnabled,
          },
        },
      })),
    } as unknown as TaskBridgeClient;

    const onNotice = vi.fn();
    const onOpenSettings = vi.fn();
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);

    try {
      await act(async () => {
        root.render(
          <CompanionLifePage
            bridge={bridge}
            assistantName="anon"
            ready={true}
            onOpenSession={vi.fn()}
            onOpenSettings={onOpenSettings}
            onNotice={onNotice}
          />,
        );
      });

      expect(host.textContent).toContain('anon 的日常');
      expect(host.textContent).toContain('安静观察人间烟火的夜猫子');
      expect(host.textContent).toContain('心情 82 · 自在惬意');
      expect(host.querySelector('.life-cookie-banner')).toBeNull();

      // Verify anti-hotlink referrerPolicy="no-referrer" on Bilibili cover <img>
      const coverImg = host.querySelector('img[alt="深夜便利店的灯光为什么让人安心？"]') as HTMLImageElement | null;
      expect(coverImg).not.toBeNull();
      expect(coverImg?.getAttribute('referrerpolicy')).toBe('no-referrer');

      // Funnel distinction: rich touched card vs quiet compact skimmed row
      expect(host.textContent).toContain('有所触动');
      expect(host.textContent).toContain('看完划走');
      expect(host.querySelector('.life-skimmed-row')).not.toBeNull();
      expect(host.textContent).toContain('很喜欢这种不刻意煽情却有暖意的镜头语言');
      expect(host.textContent).toContain('深夜放毒');

      // Expand 12-grid storyboard drawer & verify image + visual summary
      await act(async () => {
        clickButtonByText(host, '查看 12 宫格分镜与画面观察');
      });
      expect(bridge.companionStoryboard).toHaveBeenCalledWith('BV1xx411c7mD');
      expect(host.textContent).toContain('03:15 镜头切到收银台关东煮热气');
      expect(host.querySelector('img.life-storyboard-img')).not.toBeNull();

      // Approve & publish draft comment in 1 click
      await act(async () => {
        clickButtonByText(host, '批准发往 B 站');
      });
      expect(bridge.actCompanionComment).toHaveBeenCalledWith('cmt-1', 'publish');
      expect(host.textContent).toContain('已发往 B 站评论区');

      // 1-click toggle from draft to free-range auto comment mode right from masthead
      await act(async () => {
        clickButtonByText(host, '点击切放养直发');
      });
      expect(bridge.saveCompanionLifeSettings).toHaveBeenCalledWith({ commentMode: 'auto' });
      expect(host.textContent).toContain('放养直发中');

      // Open Bio-Clock settings drawer and save custom schedule
      await act(async () => {
        clickButtonByText(host, '作息设置');
      });
      expect(host.textContent).toContain('拟人生物钟与放养节奏');
      await act(async () => {
        clickButtonByText(host, '保存作息并重摇下次时间');
      });
      expect(bridge.saveCompanionLifeSettings).toHaveBeenCalledWith(
        expect.objectContaining({ bioEnabled: true, rerollNext: true }),
      );

      // Switch to full-spread Stationery Diary chapter & Soul chapter
      await act(async () => {
        clickButtonByText(host, '观察日记');
      });
      expect(host.textContent).toContain('便利店的雨夜镜头让我记了很久');

      await act(async () => {
        clickButtonByText(host, '灵魂轨迹');
      });
      expect(host.textContent).toContain('对世界充满好奇的初生观察者');

      // Trigger 1-click surf & open Soul settings
      await act(async () => {
        clickButtonByText(host, '去逛一轮 B 站');
      });
      expect(bridge.triggerBiliSurfNow).toHaveBeenCalledTimes(1);

      await act(async () => {
        clickButtonByText(host, '冲浪与人格设置');
      });
      expect(onOpenSettings).toHaveBeenCalledWith('soul');
    } finally {
      await act(async () => {
        root.unmount();
      });
      host.remove();
    }
  });
});
