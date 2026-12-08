import { useEffect, useState } from 'react';
import Markdown from 'react-markdown';
import { PopoverSelect } from '../components/PopoverSelect';
import type { AdminClient, SoulDocument } from './api';
import { Empty, Notice, ResourceStatus, number, useResource, useToast } from './common';
import { confirmAction } from '../components/ConfirmDialog';

export function SoulPage({ client, onNavigate }: { client: AdminClient; onNavigate: (page: string) => void }) {
  const resource = useResource<SoulDocument>(client, '/soul');
  const [draft, setDraft] = useState('');
  const [editRevision, setEditRevision] = useState<string | null>(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const { toast, show } = useToast();

  // Bilibili surf & anti-ban config form state
  const [commentMode, setCommentMode] = useState<'draft' | 'auto'>('draft');
  const [maxDaily, setMaxDaily] = useState(3);
  const [topics, setTopics] = useState('');
  const [sessdataInput, setSessdataInput] = useState('');
  const [biliJctInput, setBiliJctInput] = useState('');
  const [showCreds, setShowCreds] = useState(false);

  const doc = resource.data;
  const surf = doc?.biliSurf;
  const editing = editRevision !== null;
  const dirty = editing && draft !== doc?.content;

  useEffect(() => {
    if (!surf) return;
    setCommentMode(surf.commentMode);
    setMaxDaily(surf.maxDailyComments);
    setTopics(surf.preferredTopics || '');
  }, [surf?.commentMode, surf?.maxDailyComments, surf?.preferredTopics]);

  const startEditing = () => {
    if (!doc) return;
    setDraft(doc.content);
    setEditRevision(doc.revision);
  };

  const save = async () => {
    if (!doc || editRevision === null || busy) return;
    setBusy('save'); setError('');
    try {
      const updated = await client.request<SoulDocument>('/soul', 'PUT', {
        revision: editRevision,
        content: draft,
      });
      resource.setData(updated);
      setEditRevision(null);
      show('SOUL.md 已保存（旧版本已自动留存快照），下一轮对话立即生效');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存 SOUL.md 失败');
    } finally {
      setBusy('');
    }
  };

  const saveBiliSettings = async () => {
    if (busy) return;
    setBusy('bili'); setError('');
    try {
      const payload: Record<string, unknown> = {
        commentMode,
        maxDailyComments: maxDaily,
        preferredTopics: topics.trim(),
      };
      if (sessdataInput.trim()) payload.sessdata = sessdataInput.trim();
      if (biliJctInput.trim()) payload.biliJct = biliJctInput.trim();
      const updated = await client.request<SoulDocument>('/soul/bili-settings', 'PUT', payload);
      resource.setData(updated);
      setSessdataInput('');
      setBiliJctInput('');
      setShowCreds(false);
      show('B站冲浪与评论防风控设置已保存');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存 B 站冲浪设置失败');
    } finally {
      setBusy('');
    }
  };

  const clearSeen = async () => {
    if (busy) return;
    const ok = await confirmAction({
      title: '清空已看视频去重账本？',
      description: '清空后允许再次刷到之前看过的 B 站视频。',
      confirmLabel: '清空',
      tone: 'danger',
    });
    if (!ok) return;
    setBusy('clear-seen'); setError('');
    try {
      const updated = await client.request<SoulDocument>('/soul/bili-clear-seen', 'POST');
      resource.setData(updated);
      show('已清空已看视频去重记录');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '清空失败');
    } finally {
      setBusy('');
    }
  };

  const resetBlank = async () => {
    if (!doc || busy) return;
    const ok = await confirmAction({
      title: '重置 SOUL.md 回「初生白纸」？',
      description: '当前已演化的人格会自动存入下方历史快照，随时可一键回档；已有观察手记保留。',
      confirmLabel: '重置',
      tone: 'danger',
    });
    if (!ok) return;
    setBusy('reset'); setError('');
    try {
      const updated = await client.request<SoulDocument>('/soul/reset', 'POST', { clearObservations: false });
      resource.setData(updated);
      setEditRevision(null);
      show('已重置回初生白纸状态（原人格已备份至历史快照）');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '重置失败');
    } finally {
      setBusy('');
    }
  };

  const rollback = async (snapshotId: string, label: string) => {
    if (busy) return;
    const ok = await confirmAction({
      title: `回档性格至「${label}」？`,
      description: '回档前的当前版本也会自动存入历史快照。',
      confirmLabel: '确认回档',
      tone: 'primary',
    });
    if (!ok) return;
    setBusy('rollback:' + snapshotId); setError('');
    try {
      const updated = await client.request<SoulDocument>('/soul/rollback', 'POST', { snapshotId });
      resource.setData(updated);
      setEditRevision(null);
      show('已回档至所选历史人格快照，下一轮对话立即生效');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '回档失败');
    } finally {
      setBusy('');
    }
  };

  const removeObservation = async (obsId: string) => {
    if (busy) return;
    setBusy('obs:' + obsId); setError('');
    try {
      const updated = await client.request<SoulDocument>('/soul/observations', 'DELETE', { id: obsId });
      resource.setData(updated);
      show('已移除该条观察手记');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '删除观察手记失败');
    } finally {
      setBusy('');
    }
  };

  const installSkill = async () => {
    if (busy) return;
    setBusy('skill'); setError('');
    try {
      const updated = await client.request<SoulDocument>('/soul/install-skill', 'POST');
      resource.setData(updated);
      show('已安装并启用「bili-soul-observer」养成技能！现在去左侧「定时委托」开启任务或点立即运行，anon 就会自己逛 B 站看片了');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '安装养成技能失败');
    } finally {
      setBusy('');
    }
  };

  const sessSourceText = surf?.hasSessdata
    ? (surf.sessdataSource === 'mcp'
      ? '已自动复用 MCP 插件中的 SESSDATA'
      : surf.sessdataSource === 'env'
        ? '已读取环境变量 BILI_SESSDATA'
        : '已保存独立 SESSDATA')
    : '未配置 SESSDATA（仅可免登录刷热门，字幕需配置后解锁）';

  return <>
    <div className="panel-heading">
      <div>
        <h1>人格演化（SOUL.md）</h1>
        <p className="muted">
          anon 出厂为无固定剧本的「初生白纸」，通过自主逛 B 站视频、观察评论区众生相记下观察手记，再定期内化结晶出自己的性格与语气。
        </p>
      </div>
      <div className="row-actions">
        {editing ? <>
          <button type="button" disabled={!!busy} onClick={() => { setEditRevision(null); setError(''); }}>取消</button>
          <button type="button" className="primary" disabled={!dirty || !!busy} onClick={() => void save()}>
            {busy === 'save' ? '保存中…' : '保存修改'}
          </button>
        </> : <>
          {doc?.observerSkillInstalled
            ? <button type="button" onClick={() => onNavigate('skills')}>已启用养成 Skill →</button>
            : <button type="button" className="primary" disabled={!!busy || !doc} onClick={() => void installSkill()}>
              {busy === 'skill' ? '正在配置…' : '一键启用「B站看片养成」Skill'}
            </button>}
          <button type="button" disabled={resource.loading || !!busy} onClick={resource.reload}>刷新</button>
          <button type="button" disabled={!doc || !!busy} onClick={startEditing}>手动编辑</button>
          {doc?.active && <button type="button" disabled={!!busy} onClick={() => void resetBlank()}>
            {busy === 'reset' ? '重置中…' : '重置回初生白纸'}
          </button>}
        </>}
      </div>
    </div>

    <ResourceStatus {...resource} />
    {error && <Notice error>{error}</Notice>}
    {toast && <Notice>{toast}</Notice>}

    {doc && <>
      <section className="panel memory-md-panel" aria-label="当前自我演化人格">
        <div className="instruction-title" style={{ marginBottom: 10 }}>
          <span className="tag">{doc.active ? '已演化生效' : '初生白纸'}</span>
          <strong>{doc.stage}</strong>
          <small className="muted">
            {doc.active ? `${number(doc.chars)} / ${number(doc.promptBudget)} 字注入预算` : '尚未写入特征，保持清澈自然的初生口吻'}
          </small>
        </div>

        {editing ? <>
          <textarea
            className="memory-md-editor"
            aria-label="SOUL.md 内容"
            value={draft}
            onChange={e => setDraft(e.target.value)}
            onKeyDown={e => {
              if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
                e.preventDefault();
                if (dirty && !busy) void save();
              }
            }}
            rows={15}
            maxLength={doc.maxChars}
            placeholder={doc.template}
            spellCheck={false}
          />
          <div className="memory-md-footer">
            <small className="muted">{number(draft.length)} / {number(doc.maxChars)} 字（自动注入预算 {number(doc.promptBudget)} 字）</small>
          </div>
        </> : doc.active ? (
          <Markdown
            allowedElements={['p', 'h1', 'h2', 'h3', 'h4', 'ul', 'ol', 'li', 'strong', 'em', 'blockquote', 'pre', 'code', 'br']}
            unwrapDisallowed
          >
            {doc.preview ?? doc.content}
          </Markdown>
        ) : (
          <p className="muted">
            当前 anon 是一张白纸：已内置 <code>bili_discover</code>（刷首页推荐/热门/搜索找片去重）与 <code>bili_watch_video</code>（读字幕与热评）。点右上角启用养成 Skill 后，去主界面「更多 → 定时委托」点「+ B站看片观察与学习」并点「立即运行」，就能看它自己去逛 B 站挑视频看了！
          </p>
        )}
        {!editing && !!doc.evidence?.length && (
          <details className="instruction-preview">
            <summary>这些特征来自哪些手记</summary>
            <ul>{doc.evidence.map(item => (
              <li key={JSON.stringify([item.section, item.trait, item.id])}>
                <strong>{item.trait}</strong> · {item.source || '原手记已移除'}（#{item.id}）
                {item.reaction && <p>{item.reaction}</p>}
              </li>
            ))}</ul>
          </details>
        )}
        {!editing && doc.truncated && (
          <small className="memory-budget-warn">超出 {number(doc.promptBudget)} 字的部分不会随每轮系统提示词注入。</small>
        )}
      </section>

      {surf && (
        <section className="panel" aria-label="B站自主冲浪与评论防风控">
          <div className="panel-heading">
            <div>
              <h2>B站自主冲浪与评论防风控</h2>
              <p className="muted">
                控制 anon 自主逛 B 站时的选题方向与评论保护锁（强制同一视频不重评、发评间隔 ≥ 30 分钟、拦截万金油水评）。
              </p>
            </div>
            <div className="row-actions">
              <button type="button" disabled={!!busy} onClick={() => setShowCreds(v => !v)}>
                {showCreds ? '收起凭据填写' : '配置 SESSDATA / bili_jct'}
              </button>
              <button type="button" className="primary" disabled={!!busy} onClick={() => void saveBiliSettings()}>
                {busy === 'bili' ? '保存中…' : '保存冲浪设置'}
              </button>
            </div>
          </div>

          <div className="instruction-title" style={{ marginBottom: 14 }}>
            <span className="tag">{surf.hasSessdata ? '登录态就绪' : '访客热门模式'}</span>
            <small className="muted">{sessSourceText}</small>
            <span className="tag">{surf.hasBiliJct ? '已配 bili_jct' : '未配 bili_jct（仅可看片/存草稿）'}</span>
            <small className="muted">
              已看去重：{number(surf.seenCount)} 个视频 · 今日实发评论：{surf.todayPostedCount} / {surf.maxDailyComments} 条
            </small>
            {surf.seenCount > 0 && (
              <button type="button" style={{ minHeight: 24, padding: '2px 8px', fontSize: 11.5 }} disabled={!!busy} onClick={() => void clearSeen()}>
                清空去重记录
              </button>
            )}
          </div>

          <div className="form-grid" style={{ marginBottom: 12 }}>
            <label>
              评论执行模式
              <PopoverSelect
                ariaLabel="评论执行模式"
                searchable={false}
                value={commentMode}
                options={[
                  { value: 'auto', label: '放养直发（推荐）', sublabel: '自动发评 · 每日限额+冷却期保护' },
                  { value: 'draft', label: '草稿观察期', sublabel: '仅存本地草稿 · 人工批准后发出' },
                ]}
                onChange={next => setCommentMode(next as 'draft' | 'auto')}
              />
            </label>
            <label>
              每日自动发评上限（1～10 条）
              <input
                type="number"
                min={1}
                max={10}
                value={maxDaily}
                onChange={e => setMaxDaily(Math.max(1, Math.min(10, Number(e.target.value) || 3)))}
              />
            </label>
          </div>

          <label style={{ display: 'grid', gap: 6, fontSize: 13, fontWeight: 500 }}>
            初始探索话题提示（可选，逗号分隔；留空则直接刷首页推荐流 / 全站热门）
            <input
              type="text"
              value={topics}
              onChange={e => setTopics(e.target.value)}
              placeholder="例如：独立游戏, 冷门科普, 纪录片, 编程架构"
            />
          </label>

          {showCreds && (
            <div className="form-grid" style={{ marginTop: 12 }}>
              <label>
                更新 SESSDATA（留空则保留现有值）
                <input
                  type="password"
                  value={sessdataInput}
                  onChange={e => setSessdataInput(e.target.value)}
                  placeholder={surf.hasSessdata ? '已配置，留空保持不变' : '粘贴 B 站 Cookie 中的 SESSDATA'}
                  autoComplete="off"
                />
              </label>
              <label>
                更新 bili_jct（开启「自动发评」必填，留空保留现有值）
                <input
                  type="password"
                  value={biliJctInput}
                  onChange={e => setBiliJctInput(e.target.value)}
                  placeholder={surf.hasBiliJct ? '已配置，留空保持不变' : '粘贴 B 站 Cookie 中的 bili_jct'}
                  autoComplete="off"
                />
              </label>
            </div>
          )}

          {surf.recentComments.length > 0 && (
            <div style={{ marginTop: 16 }}>
              <h3 style={{ marginBottom: 8 }}>最近评论草稿与发送记录（{surf.recentComments.length}）</h3>
              <div className="instruction-list">
                {surf.recentComments.slice(0, 6).map(item => (
                  <article className="instruction-row" key={item.id}>
                    <div className="instruction-main">
                      <div className="instruction-title">
                        <span className="tag">{item.status === 'posted' ? '已发出' : '拟评草稿'}</span>
                        <strong>{item.bvid}</strong>
                        <small className="muted">共鸣分 {item.score}/10 · {item.createdAt.replace('T', ' ').slice(0, 16)}</small>
                      </div>
                      <p style={{ margin: '4px 0 0', fontSize: 13 }}>{item.message}</p>
                    </div>
                  </article>
                ))}
              </div>
            </div>
          )}
        </section>
      )}

      <section className="panel" aria-label="近期观察手记">
        <div className="panel-heading">
          <div>
            <h2>近期观察手记（{doc.observations.length}）</h2>
            <p className="muted">anon 观看视频、浏览评论区后通过 <code>record_observation</code> 记下的真实好恶与表达采风，作为性格内化的原始养分。</p>
          </div>
        </div>
        {doc.observations.length ? (
          <div className="instruction-list">
            {doc.observations.map(obs => (
              <article className="instruction-row" key={obs.id}>
                <div className="instruction-main">
                  <div className="instruction-title">
                    <span className="tag">观察</span>
                    <strong>{obs.source}</strong>
                    <small className="muted">{obs.createdAt.replace('T', ' ').slice(0, 16)}</small>
                  </div>
                  <p style={{ margin: '6px 0 4px', fontSize: 13 }}><strong>内容与众生相：</strong>{obs.summary}</p>
                  <p style={{ margin: '0 0 4px', fontSize: 13 }}><strong>我的好恶与共鸣：</strong>{obs.reaction}</p>
                  {obs.expressionNote && (
                    <small className="muted">表达采风：{obs.expressionNote}</small>
                  )}
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    disabled={!!busy}
                    onClick={() => void removeObservation(obs.id)}
                  >
                    {busy === 'obs:' + obs.id ? '移除中…' : '移除'}
                  </button>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <Empty>暂无观察手记。当 anon 看完视频并阅读评论后会自动记录在这里。</Empty>
        )}
      </section>

      <section className="panel" aria-label="人格演化历史快照">
        <div className="panel-heading">
          <div>
            <h2>历史演化快照（{doc.history.length}）</h2>
            <p className="muted">每次 anon 自主调用 <code>update_soul</code> 或你手动修改/重置时，都会自动保留上一版人格快照；如果哪天觉得它长歪了，随时一键回档。</p>
          </div>
        </div>
        {doc.history.length ? (
          <div className="instruction-list">
            {doc.history.map(snap => (
              <article className="instruction-row" key={snap.id}>
                <div className="instruction-main">
                  <div className="instruction-title">
                    <span className="tag">{snap.createdAt.replace('T', ' ').slice(0, 16)}</span>
                    <strong>{snap.portrait || snap.id}</strong>
                    <small className="muted">{number(snap.chars)} 字 · {snap.reason}</small>
                  </div>
                  {snap.preview && (
                    <details className="instruction-preview">
                      <summary>查看此快照内容</summary>
                      <pre>{snap.preview}</pre>
                    </details>
                  )}
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    disabled={!!busy}
                    onClick={() => void rollback(snap.id, snap.portrait || snap.id)}
                  >
                    {busy === 'rollback:' + snap.id ? '回档中…' : '回档至此版本'}
                  </button>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <Empty>还没有历史快照。首次完成人格演化更新后将自动在此归档版本轨迹。</Empty>
        )}
      </section>
    </>}
  </>;
}
