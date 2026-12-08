// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { VectorModelPage, type VectorModelSnapshot } from './VectorModelPage';

describe('VectorModelPage', () => {
  it('switches between off / local / remote without requiring a provider display name, fills preset, probes, and saves', async () => {
    const client = new AdminClient('fixture');
    let snapshot: VectorModelSnapshot = {
      revision: 'r'.repeat(64),
      mode: 'local',
      baseUrl: '',
      model: '',
      hasCredential: false,
      vectorBackend: 'auto',
      similarityThreshold: 0.55,
      status: '语义检索可用；向量保存在本机。',
      localEmbedding: {
        ready: true,
        model: 'BAAI/bge-small-zh-v1.5',
        dimensions: 512,
        sizeMb: 33,
      },
      memory: {
        episodes: 119,
        embedded: 119,
        pending: 0,
        summaries: 2,
        faissAvailable: true,
        backend: 'faiss-hnsw',
      },
    };

    const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
      if (path === '/vector-model' && (!method || method === 'GET')) return snapshot as never;
      if (path === '/vector-model/probe' && method === 'POST') {
        return {
          ok: true,
          dimensions: 1024,
          related: 0.918,
          unrelated: 0.302,
          signal: true,
          message: '连接正常 · 1024 维向量（相关句相似度 0.918 / 无关句 0.302）',
        } as never;
      }
      if (path === '/vector-model' && method === 'PUT') {
        const edit = body as Record<string, unknown>;
        snapshot = {
          ...snapshot,
          revision: 's'.repeat(64),
          mode: edit.mode as VectorModelSnapshot['mode'],
          baseUrl: String(edit.baseUrl || ''),
          model: String(edit.model || ''),
          hasCredential: Boolean(edit.credential),
        };
        return snapshot as never;
      }
      throw new Error(`Unexpected request: ${method || 'GET'} ${path}`);
    });

    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(<VectorModelPage client={client} />);
      });

      expect(host.textContent).toContain('模型已就绪');
      expect(host.textContent).not.toContain('显示名称');

      // Switch to Remote Embedding API mode
      const remoteCard = [...host.querySelectorAll<HTMLButtonElement>('[role="radio"]')].find(b =>
        b.textContent?.includes('远程 Embedding API'),
      )!;
      await act(async () => {
        remoteCard.click();
      });

      const textInputs = [...host.querySelectorAll<HTMLInputElement>('.dsh-form-grid-2 input')];
      expect(textInputs).toHaveLength(2);
      const [urlInput, modelInput] = textInputs;
      // Starts completely empty with example placeholders only
      expect(urlInput!.value).toBe('');
      expect(modelInput!.value).toBe('');

      // Click SiliconFlow 1-click preset chip
      const sfPreset = [...host.querySelectorAll<HTMLButtonElement>('.dsh-preset-chip')].find(b =>
        b.textContent?.includes('硅基流动'),
      )!;
      await act(async () => {
        sfPreset.click();
      });
      expect(urlInput!.value).toBe('https://api.siliconflow.cn/v1');
      expect(modelInput!.value).toBe('BAAI/bge-m3');

      // Enter API key and probe live before saving
      const keyInput = host.querySelector<HTMLInputElement>('input[type="password"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(
          keyInput,
          'sk-test-vec-key',
        );
        keyInput.dispatchEvent(new Event('input', { bubbles: true }));
      });

      const probeBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
        b.textContent?.includes('测试向量连接'),
      )!;
      await act(async () => {
        probeBtn.click();
      });
      expect(request).toHaveBeenCalledWith('/vector-model/probe', 'POST', {
        mode: 'remote',
        baseUrl: 'https://api.siliconflow.cn/v1',
        model: 'BAAI/bge-m3',
        credential: 'sk-test-vec-key',
      });
      expect(host.textContent).toContain('1024 维向量');

      // Save standalone vector config
      const saveBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b =>
        b.textContent?.includes('保存设置'),
      )!;
      await act(async () => {
        saveBtn.click();
      });
      expect(request).toHaveBeenCalledWith(
        '/vector-model',
        'PUT',
        expect.objectContaining({
          mode: 'remote',
          baseUrl: 'https://api.siliconflow.cn/v1',
          model: 'BAAI/bge-m3',
          credential: 'sk-test-vec-key',
        }),
      );
    } finally {
      await act(async () => {
        root.unmount();
      });
      host.remove();
    }
  });
});
