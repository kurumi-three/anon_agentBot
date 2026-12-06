import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { Live2DLibrary } from './Live2DLibrary';

const fixture = vi.hoisted(() => ({ data: undefined as unknown }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: () => ({
    data: fixture.data,
    loading: false,
    error: '',
    reload: vi.fn(),
    setData: vi.fn(),
  }),
}));

const client = new AdminClient('test-only');

describe('Live2DLibrary', () => {
  beforeEach(() => {
    fixture.data = undefined;
  });

  it('renders delete actions for current, inactive, and broken imported models', () => {
    fixture.data = {
      current: {
        path: 'E:\\data\\live2d-models\\Hero\\Hero.model3.json',
        status: 'ok',
        message: '文件齐全，重启桌宠后加载。',
        missing: [],
      },
      items: [
        {
          id: 'Hero/Hero.model3.json',
          name: 'Hero',
          path: 'E:\\data\\live2d-models\\Hero\\Hero.model3.json',
          current: true,
          status: 'ok',
          message: '文件齐全，重启桌宠后加载。',
          missing: [],
        },
        {
          id: 'Backup/Backup.model3.json',
          name: 'Backup',
          path: 'E:\\data\\live2d-models\\Backup\\Backup.model3.json',
          current: false,
          status: 'warning',
          message: '有 1 个附属文件缺失。',
          missing: ['motions/idle.motion3.json'],
        },
        {
          id: 'Legacy/old.model.json',
          name: 'Legacy',
          path: 'E:\\data\\live2d-models\\Legacy\\old.model.json',
          current: false,
          status: 'error',
          message: '这是 Cubism 2 模型，当前只支持 Cubism 3 及以上（.model3.json）。',
          missing: [],
        },
      ],
      modelsDir: 'E:\\data\\live2d-models',
      maxArchiveBytes: 512 * 1024 * 1024,
    };

    const html = renderToStaticMarkup(<Live2DLibrary client={client} />);
    expect(html).toContain('Hero');
    expect(html).toContain('Backup');
    expect(html).toContain('Legacy');
    expect(html).toContain('使用中');
    expect(html).toContain('设为桌宠形象');
    expect(html.match(/>删除</g)).toHaveLength(3);
  });

  it('renders avatar thumbnail, capability chips, and live stage outfit controls without duplicate current row', () => {
    fixture.data = {
      current: {
        path: 'E:\\data\\live2d-models\\悠小喵\\悠小喵.model3.json',
        status: 'ok',
        message: '模型文件完整，切换后立即生效。',
        missing: [],
      },
      items: [
        {
          id: '悠小喵/悠小喵.model3.json',
          name: '悠小喵',
          path: 'E:\\data\\live2d-models\\悠小喵\\悠小喵.model3.json',
          current: true,
          status: 'ok',
          message: '模型文件完整，切换后立即生效。',
          missing: [],
          iconUrl: 'data:image/png;base64,iVBORw0KGgo=',
          caps: {
            motionGroups: 1,
            motions: 7,
            expressions: 16,
            emotions: 7,
            toggles: 7,
            unadapted: [],
            mouth: true,
            gaze: true,
            verified: true,
          },
        },
      ],
      modelsDir: 'E:\\data\\live2d-models',
      maxArchiveBytes: 512 * 1024 * 1024,
      companion: {
        available: true,
        live2d: true,
        model_name: '悠小喵',
        toggles: ['隐藏外套', '看手机'],
        active_toggles: ['隐藏外套'],
        scale: 1.25,
        half_body_dock: true,
      },
    };

    const html = renderToStaticMarkup(<Live2DLibrary client={client} />);
    expect(html).toContain('data:image/png;base64,iVBORw0KGgo=');
    expect(html).toContain('7 项换装');
    expect(html).toContain('口型同步');
    expect(html).toContain('半身贴任务栏');
    expect(html).toContain('隐藏外套');
    expect(html).toContain('恢复默认装扮');
    expect(html.match(/恢复默认外观/g)).toHaveLength(1);
  });
});
