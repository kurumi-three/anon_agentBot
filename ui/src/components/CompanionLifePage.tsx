import { useCallback, useEffect, useMemo, useState } from 'react';
import Markdown from 'react-markdown';
import type { TaskBridgeClient } from '../bridge';
import { confirmAction } from './ConfirmDialog';
import type {
  CompanionCommentItem,
  CompanionLifeReply,
  CompanionLifeSettingsPatch,
  CompanionObservationItem,
  CompanionTimelineItem,
  Snapshot,
} from '../types';

type StageTab = 'footprints' | 'diary' | 'soul';
type FeedFilter = 'all' | 'notes' | 'comments';

function formatRelativeOrShort(iso?: string): string {
  if (!iso) return '';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso.slice(0, 16).replace('T', ' ');
  const now = new Date();
  const sameDay =
    dt.getFullYear() === now.getFullYear() &&
    dt.getMonth() === now.getMonth() &&
    dt.getDate() === now.getDate();
  const hhmm = `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
  if (sameDay) return `今天 ${hhmm}`;
  const mmdd = `${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
  return `${mmdd} ${hhmm}`;
}

function formatDiaryDayParts(dayStr: string): { monthDay: string; year: string } {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dayStr.trim());
  if (!m) return { monthDay: dayStr, year: '' };
  return { monthDay: `${Number(m[2])}月${Number(m[3])}日`, year: m[1]! };
}

function formatCompactCount(n?: number): string {
  const val = Number(n || 0);
  if (!val) return '';
  if (val >= 10000) return `${(val / 10000).toFixed(1)}万`;
  return String(val);
}

function stripDiaryHeading(md: string): string {
  return String(md || '').replace(/^#\s+\d{4}-\d{2}-\d{2}\s*\n+/, '').trim();
}

function formatActionBadge(tag: string): string {
  if (tag === 'liked') return '👍 已点赞';
  if (tag.startsWith('coined:')) return `🪙 已投 ${tag.split(':')[1] || '1'} 币`;
  if (tag === 'favorited') return '⭐ 已收藏';
  if (tag === 'toview') return '🕒 稍后再看';
  if (tag === 'followed') return '➕ 已关注 UP';
  if (tag === 'shared_dynamic') return '📝 已发动态分享';
  return tag;
}

function VideoCover({
  cover,
  title,
  bvid,
  duration,
  compact = false,
}: {
  cover?: string;
  title: string;
  bvid?: string;
  duration?: string;
  compact?: boolean;
}) {
  const [failed, setFailed] = useState(false);
  const showImg = Boolean(cover && !failed);
  return (
    <div className={`life-video-cover${compact ? ' is-compact' : ''}`}>
      {showImg ? (
        <img
          src={cover}
          alt={title}
          referrerPolicy="no-referrer"
          loading="lazy"
          onError={() => setFailed(true)}
        />
      ) : (
        <div className="life-video-cover-fallback" aria-hidden="true">
          <span className="life-video-play-icon">▶</span>
          {!compact && <span className="life-video-bv-watermark">{bvid || 'BILIBILI'}</span>}
        </div>
      )}
      {!compact && duration && duration !== '未知' && (
        <span className="life-video-duration">{duration}</span>
      )}
    </div>
  );
}

export function CompanionLifePage({
  bridge,
  assistantName,
  ready,
  onOpenSession,
  onOpenSettings,
  onApplySnapshot,
  onNotice,
}: {
  bridge: TaskBridgeClient | null;
  assistantName: string;
  ready: boolean;
  onOpenSession: (sessionId: string) => void;
  onOpenSettings: (page?: string) => void;
  onApplySnapshot?: (snapshot: Snapshot) => Snapshot;
  onNotice?: (message: string) => void;
}) {
  const [data, setData] = useState<CompanionLifeReply | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState('');
  const [error, setError] = useState('');
  const [stageTab, setStageTab] = useState<StageTab>('footprints');
  const [filter, setFilter] = useState<FeedFilter>('all');
  const [diaryIdx, setDiaryIdx] = useState(0);
  const [diaryPolling, setDiaryPolling] = useState(false);
  const [expandedSnapId, setExpandedSnapId] = useState<string | null>(null);
  const [openStoryboards, setOpenStoryboards] = useState<Record<string, boolean>>({});
  const [storyboardUrls, setStoryboardUrls] = useState<Record<string, string>>({});
  const [bioDrawerOpen, setBioDrawerOpen] = useState(false);
  const [bioEnabledDraft, setBioEnabledDraft] = useState(true);
  const [activeStartDraft, setActiveStartDraft] = useState('09:30');
  const [activeEndDraft, setActiveEndDraft] = useState('23:30');
  const [minIntervalDraft, setMinIntervalDraft] = useState(90);
  const [maxIntervalDraft, setMaxIntervalDraft] = useState(200);
  const [maxDailySurfsDraft, setMaxDailySurfsDraft] = useState(4);
  const [maxDailyCommentsDraft, setMaxDailyCommentsDraft] = useState(3);

  const load = useCallback(async (silent = false) => {
    if (!bridge?.companionLife) return;
    if (!silent) setLoading(true);
    try {
      const reply = await bridge.companionLife();
      if (!reply.ok) {
        setError(reply.error || '读取日常观察数据失败');
        return;
      }
      setData(reply);
      setError('');
    } catch {
      if (!silent) setError('读取日常观察数据失败，请稍后重试');
    } finally {
      if (!silent) setLoading(false);
    }
  }, [bridge]);

  useEffect(() => {
    void load(false);
  }, [load]);

  const isSurfing = Boolean(data?.vitals?.isSurfing);
  useEffect(() => {
    if (!bridge || (!isSurfing && !diaryPolling)) return;
    const timer = window.setInterval(() => {
      void load(true);
    }, isSurfing ? 6000 : 5000);
    return () => window.clearInterval(timer);
  }, [bridge, diaryPolling, isSurfing, load]);

  useEffect(() => {
    if (diaryPolling && data?.hasTodayDiary) {
      setDiaryPolling(false);
      setDiaryIdx(0);
    }
  }, [data?.hasTodayDiary, diaryPolling]);

  const name = data?.assistant?.name || assistantName || 'anon';
  const vitals = data?.vitals;
  const bio = vitals?.bioClock;
  const timeline = data?.timeline || [];
  const diaries = data?.diaries || [];
  const history = data?.assistant?.history || [];

  useEffect(() => {
    if (!vitals) return;
    if (bio) {
      setBioEnabledDraft(bio.enabled);
      setActiveStartDraft(bio.activeStart || '09:30');
      setActiveEndDraft(bio.activeEnd || '23:30');
      setMinIntervalDraft(bio.minIntervalMinutes || 90);
      setMaxIntervalDraft(bio.maxIntervalMinutes || 200);
      setMaxDailySurfsDraft(bio.maxDailySurfs || 4);
    }
    setMaxDailyCommentsDraft(vitals.maxDailyComments || 3);
  }, [bio, vitals]);

  const noteItemsCount = useMemo(
    () => timeline.filter((item) => item.observations.length > 0).length,
    [timeline],
  );
  const commentItemsCount = useMemo(
    () => timeline.filter((item) => item.comments.length > 0).length,
    [timeline],
  );

  const filteredTimeline = useMemo(() => {
    if (filter === 'notes') return timeline.filter((item) => item.observations.length > 0);
    if (filter === 'comments') return timeline.filter((item) => item.comments.length > 0);
    return timeline;
  }, [filter, timeline]);

  const safeDiaryIdx = Math.min(diaryIdx, Math.max(0, diaries.length - 1));
  const activeDiary = diaries[safeDiaryIdx] || null;

  const triggerSurf = async () => {
    if (!bridge || busyKey) return;
    if (vitals?.isSurfing && vitals.activeSessionId) {
      onOpenSession(vitals.activeSessionId);
      return;
    }
    setBusyKey('surf');
    setError('');
    try {
      const reply = await bridge.triggerBiliSurfNow();
      if (reply.snapshot && onApplySnapshot) onApplySnapshot(reply.snapshot);
      if (reply.life?.ok) setData(reply.life);
      if (!reply.ok) {
        setError(reply.error || '启动自主逛 B 站失败');
        return;
      }
      onNotice?.(reply.message || `已派 ${name} 去逛一轮 B 站`);
      if (reply.alreadyRunning && reply.sessionId) {
        onOpenSession(reply.sessionId);
      } else {
        void load(true);
      }
    } catch {
      setError('触发自主冲浪失败，请检查连接后重试');
    } finally {
      setBusyKey('');
    }
  };

  const enableAutoSurf = async () => {
    if (!bridge || busyKey) return;
    setBusyKey('auto-surf');
    setError('');
    try {
      const reply = await bridge.enableAutoBiliSurf(180);
      if (reply.life?.ok) setData(reply.life);
      if (!reply.ok) {
        setError(reply.error || '开启生物钟冲浪失败');
        return;
      }
      onNotice?.(reply.message || '已开启拟人生物钟自动冲浪');
    } catch {
      setError('开启自动冲浪失败');
    } finally {
      setBusyKey('');
    }
  };

  const applyLifeSettings = async (patch: CompanionLifeSettingsPatch, busyLabel = 'bio-save') => {
    if (!bridge?.saveCompanionLifeSettings || busyKey) return;
    setBusyKey(busyLabel);
    setError('');
    try {
      const reply = await bridge.saveCompanionLifeSettings(patch);
      if (reply.life?.ok) setData(reply.life);
      if (!reply.ok) {
        setError(reply.error || '保存设置失败');
        return;
      }
      onNotice?.(reply.message || '设置已生效');
    } catch {
      setError('保存设置请求失败');
    } finally {
      setBusyKey('');
    }
  };

  const toggleCommentModeQuick = () => {
    const nextMode = vitals?.commentMode === 'auto' ? 'draft' : 'auto';
    void applyLifeSettings({ commentMode: nextMode }, 'comment-mode');
  };

  const applyBioPreset = (preset: 'balanced' | 'active' | 'chill') => {
    if (preset === 'balanced') {
      setBioEnabledDraft(true);
      setActiveStartDraft('09:30');
      setActiveEndDraft('23:30');
      setMinIntervalDraft(90);
      setMaxIntervalDraft(200);
      setMaxDailySurfsDraft(4);
    } else if (preset === 'active') {
      setBioEnabledDraft(true);
      setActiveStartDraft('09:00');
      setActiveEndDraft('23:30');
      setMinIntervalDraft(45);
      setMaxIntervalDraft(95);
      setMaxDailySurfsDraft(6);
    } else {
      setBioEnabledDraft(true);
      setActiveStartDraft('11:00');
      setActiveEndDraft('23:00');
      setMinIntervalDraft(160);
      setMaxIntervalDraft(280);
      setMaxDailySurfsDraft(2);
    }
  };

  const handleCommentAction = async (comment: CompanionCommentItem, action: 'publish' | 'delete') => {
    if (!bridge || busyKey) return;
    if (action === 'delete') {
      const ok = await confirmAction({
        title: '丢弃这条评论记录？',
        description: '删除后该评论草稿/记录将不再显示。',
        confirmLabel: '丢弃',
        tone: 'danger',
      });
      if (!ok) return;
    }
    setBusyKey(`cmt:${comment.id}:${action}`);
    setError('');
    try {
      const reply = await bridge.actCompanionComment(comment.id, action);
      if (reply.life?.ok) setData(reply.life);
      if (!reply.ok) {
        setError(reply.error || '操作评论失败');
        return;
      }
      onNotice?.(reply.message || (action === 'publish' ? '评论已发出' : '评论记录已删除'));
    } catch {
      setError('操作评论请求失败');
    } finally {
      setBusyKey('');
    }
  };

  const handleDeleteObservation = async (obs: CompanionObservationItem) => {
    if (!bridge || busyKey) return;
    const ok = await confirmAction({
      title: '移除这条冲浪随笔？',
      description: '移除后该条观察手记将从列表清除。',
      confirmLabel: '移除',
      tone: 'danger',
    });
    if (!ok) return;
    setBusyKey(`obs:${obs.id}`);
    setError('');
    try {
      const reply = await bridge.deleteCompanionObservation(obs.id);
      if (reply.life?.ok) setData(reply.life);
      if (!reply.ok) {
        setError(reply.error || '移除随笔失败');
        return;
      }
      onNotice?.(reply.message || '已移除随笔');
    } catch {
      setError('移除随笔请求失败');
    } finally {
      setBusyKey('');
    }
  };

  const handleWriteDiary = async () => {
    if (!bridge || busyKey) return;
    setBusyKey('diary');
    setError('');
    try {
      const reply = await bridge.writeCompanionDiaryNow();
      if (reply.life?.ok) setData(reply.life);
      if (!reply.ok) {
        setError(reply.error || '写日记失败');
        return;
      }
      onNotice?.(reply.message || `${name} 正在写今天的日记~`);
      if (reply.started) {
        setDiaryPolling(true);
        window.setTimeout(() => setDiaryPolling(false), 32000);
      }
    } catch {
      setError('触发写日记失败');
    } finally {
      setBusyKey('');
    }
  };

  const toggleStoryboard = async (bvid: string, hasImage?: boolean) => {
    if (!bvid) return;
    const nextOpen = !openStoryboards[bvid];
    setOpenStoryboards((prev) => ({ ...prev, [bvid]: nextOpen }));
    if (nextOpen && hasImage && !storyboardUrls[bvid] && bridge?.companionStoryboard) {
      try {
        const reply = await bridge.companionStoryboard(bvid);
        if (reply.ok && reply.dataUrl) {
          setStoryboardUrls((prev) => ({ ...prev, [bvid]: reply.dataUrl! }));
        }
      } catch {
        // Ignore preview load error; text summary still renders cleanly.
      }
    }
  };

  const renderObservationNote = (obs: CompanionObservationItem) => (
    <div key={obs.id} className="life-monologue">
      <div className="life-monologue-head">
        <span className="life-monologue-tag">
          内心独白{obs.score ? ` · 触动 ${obs.score}/10` : ''}
        </span>
        <div className="life-monologue-meta">
          {obs.createdAt && <span>{formatRelativeOrShort(obs.createdAt)}</span>}
          <button
            type="button"
            className="life-link-btn muted"
            disabled={busyKey === `obs:${obs.id}`}
            onClick={() => void handleDeleteObservation(obs)}
          >
            抹去
          </button>
        </div>
      </div>
      {obs.summary && <p className="life-monologue-context">{obs.summary}</p>}
      <p className="life-monologue-text">{obs.reaction}</p>
      {obs.expressionNote && (
        <div className="life-monologue-phrase">拾得表达 · 「{obs.expressionNote}」</div>
      )}
    </div>
  );

  const renderCommentBubble = (cmt: CompanionCommentItem) => {
    const isDraft = cmt.status === 'draft';
    const pubBusy = busyKey === `cmt:${cmt.id}:publish`;
    const delBusy = busyKey === `cmt:${cmt.id}:delete`;
    return (
      <div key={cmt.id} className={`life-comment-card ${isDraft ? 'is-draft' : 'is-posted'}`}>
        <div className="life-comment-head">
          <span className={`life-comment-badge ${isDraft ? 'draft' : 'posted'}`}>
            {isDraft ? '待审阅评论草稿' : '已发往 B 站评论区'}
          </span>
          <span className="life-comment-score">
            共鸣 {cmt.score}/10 · {formatRelativeOrShort(cmt.createdAt)}
          </span>
        </div>
        <blockquote className="life-comment-quote">「{cmt.message}」</blockquote>
        {isDraft && (
          <div className="life-comment-actions">
            <button
              type="button"
              className="primary-btn tiny"
              disabled={!ready || Boolean(busyKey)}
              onClick={() => void handleCommentAction(cmt, 'publish')}
            >
              {pubBusy ? '正在发出…' : '批准发往 B 站'}
            </button>
            <button
              type="button"
              className="toolbar-btn tiny"
              disabled={!ready || Boolean(busyKey)}
              onClick={() => void handleCommentAction(cmt, 'delete')}
            >
              {delBusy ? '移除中…' : '丢弃草稿'}
            </button>
          </div>
        )}
      </div>
    );
  };

  const renderTimelineCard = (item: CompanionTimelineItem) => {
    if (item.kind === 'dynamic') {
      return (
        <article key={item.id} className="life-entry is-touched">
          <div className="life-entry-rail" aria-hidden="true">
            <span className="life-entry-dot touched" />
          </div>
          <div className="life-entry-card">
            <div className="life-standalone-title">
              <strong>📝 {item.title || '发布了 B 站个人动态'}</strong>
              <span>{formatRelativeOrShort(item.timestamp)}</span>
            </div>
            <blockquote className="life-comment-quote">{item.dynamicText}</blockquote>
          </div>
        </article>
      );
    }

    if (item.kind === 'observation') {
      return (
        <article key={item.id} className="life-entry is-touched">
          <div className="life-entry-rail" aria-hidden="true">
            <span className="life-entry-dot touched" />
          </div>
          <div className="life-entry-card">
            <div className="life-standalone-title">
              <strong>{item.title}</strong>
              <span>{formatRelativeOrShort(item.timestamp)}</span>
            </div>
            {item.observations.map(renderObservationNote)}
          </div>
        </article>
      );
    }

    const myActions = item.myActions || [];
    const touched = item.observations.length > 0 || item.comments.length > 0 || myActions.length > 0;
    const viewsLabel = formatCompactCount(item.views);
    const likesLabel = formatCompactCount(item.likes);
    const storyboardOpen = Boolean(item.bvid && openStoryboards[item.bvid]);

    // Skimmed video with no notes/comments: sleek 1-line quiet pass-by row
    if (!touched && !storyboardOpen) {
      return (
        <article key={item.id} className="life-entry is-skimmed">
          <div className="life-entry-rail" aria-hidden="true">
            <span className="life-entry-dot skimmed" />
          </div>
          <div className="life-skimmed-row">
            <a
              href={item.url || `https://www.bilibili.com/video/${item.bvid}`}
              target="_blank"
              rel="noreferrer"
              className="life-skimmed-thumb"
              aria-label={`在浏览器打开 ${item.title}`}
            >
              <VideoCover cover={item.cover} title={item.title} bvid={item.bvid} compact />
            </a>
            <div className="life-skimmed-copy">
              <a
                href={item.url || `https://www.bilibili.com/video/${item.bvid}`}
                target="_blank"
                rel="noreferrer"
                className="life-skimmed-title"
              >
                {item.title}
              </a>
              <span className="life-skimmed-sub">
                {item.author && <>{item.author} · </>}
                看完划走
                {(item.hasStoryboard || item.visualSummary) && item.bvid && (
                  <>
                    {' · '}
                    <button
                      type="button"
                      className="life-link-btn muted"
                      onClick={() => void toggleStoryboard(item.bvid!, item.hasStoryboard)}
                    >
                      分镜画面
                    </button>
                  </>
                )}
              </span>
            </div>
            {item.timestamp && (
              <time className="life-skimmed-time">{formatRelativeOrShort(item.timestamp)}</time>
            )}
          </div>
        </article>
      );
    }

    return (
      <article key={item.id} className="life-entry is-touched">
        <div className="life-entry-rail" aria-hidden="true">
          <span className="life-entry-dot touched" />
        </div>
        <div className="life-entry-card">
          <div className="life-video-row">
            <a
              href={item.url || `https://www.bilibili.com/video/${item.bvid}`}
              target="_blank"
              rel="noreferrer"
              className="life-video-cover-link"
              aria-label={`在浏览器打开 ${item.title}`}
            >
              <VideoCover
                cover={item.cover}
                title={item.title}
                bvid={item.bvid}
                duration={item.duration}
              />
            </a>
            <div className="life-video-meta">
              <div className="life-video-top-tags">
                <span className="life-touch-pill touched">
                  {touched ? '有所触动' : '看完划走'}
                </span>
                {myActions.map((act) => (
                  <span key={act} className="life-action-chip">
                    {formatActionBadge(act)}
                  </span>
                ))}
                {item.author && <span className="life-up-name">UP · {item.author}</span>}
                {item.timestamp && (
                  <time className="life-watch-time">{formatRelativeOrShort(item.timestamp)}</time>
                )}
              </div>
              <h4 className="life-video-title">
                <a
                  href={item.url || `https://www.bilibili.com/video/${item.bvid}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  {item.title}
                </a>
              </h4>
              <div className="life-video-sub">
                {viewsLabel && <span>{viewsLabel}播放</span>}
                {likesLabel && <span>{likesLabel}赞</span>}
                {(item.hasStoryboard || item.visualSummary) && item.bvid && (
                  <button
                    type="button"
                    className="life-link-btn"
                    onClick={() => void toggleStoryboard(item.bvid!, item.hasStoryboard)}
                  >
                    {openStoryboards[item.bvid] ? '收起分镜画面' : '查看 12 宫格分镜与画面观察'}
                  </button>
                )}
              </div>
              {item.danmakuHotspots && item.danmakuHotspots.length > 0 && (
                <div className="life-danmaku-hotspots">
                  {item.danmakuHotspots.slice(0, 2).map((hs, idx) => (
                    <span key={idx} className="life-danmaku-chip">{hs}</span>
                  ))}
                </div>
              )}
            </div>
          </div>

          {item.bvid && openStoryboards[item.bvid] && (
            <div className="life-storyboard-drawer">
              {storyboardUrls[item.bvid] && (
                <img
                  src={storyboardUrls[item.bvid]}
                  alt={`${item.title} 12宫格分镜故事板`}
                  className="life-storyboard-img"
                />
              )}
              {item.visualSummary && (
                <p className="life-visual-summary">{item.visualSummary}</p>
              )}
            </div>
          )}

          {item.observations.length > 0 && (
            <div className="life-card-notes">{item.observations.map(renderObservationNote)}</div>
          )}
          {item.comments.length > 0 && (
            <div className="life-card-comments">{item.comments.map(renderCommentBubble)}</div>
          )}
        </div>
      </article>
    );
  };

  const initialChar = (name.trim()[0] || 'A').toUpperCase();
  const needsCookieHint = vitals && (!vitals.hasSessdata || !vitals.hasBiliJct);

  return (
    <main className="page-scroll companion-life-page theme-companion" aria-label="日常观察">
      <div className="life-journal-shell">
        {/* ── Calm Editorial Masthead ── */}
        <header className="life-masthead" aria-label="生命状态抬头卡">
          <div className="life-masthead-left">
            <div className={`life-monogram${vitals?.isSurfing ? ' is-surfing' : ''}`} aria-hidden="true">
              <span>{initialChar}</span>
              <i className={`life-presence-dot ${vitals?.isSurfing ? 'surfing' : 'resting'}`} />
            </div>
            <div className="life-masthead-copy">
              <div className="life-masthead-title-line">
                <h1>{name} 的日常</h1>
                <span className="life-mood-whisper">
                  心情 {vitals?.mood ?? 74} · {vitals?.moodLabel || '自在惬意'}
                </span>
              </div>
              <p className="life-persona-quote">
                {data?.assistant?.active
                  ? `“${data.assistant.stage}”`
                  : '初生白纸 · 正在每一次自己看过的风景里慢慢长出性格'}
              </p>
              <div className="life-rhythm-line">
                {vitals?.isSurfing ? (
                  <>
                    <strong>正在 B 站自主逛片中…</strong>
                    {vitals.activeSessionId && (
                      <button
                        type="button"
                        className="life-link-btn"
                        onClick={() => onOpenSession(vitals.activeSessionId)}
                      >
                        围观实时过程 →
                      </button>
                    )}
                  </>
                ) : vitals?.surfJobEnabled ? (
                  <>
                    {bio?.isSleepingNow ? (
                      <span>
                        深夜休息中（清醒 {bio.activeStart}–{bio.activeEnd}）· 预计{' '}
                        <strong>{formatRelativeOrShort(vitals.nextSurfAt)}</strong> 醒来再逛
                      </span>
                    ) : bio && bio.todaySurfCount >= bio.maxDailySurfs ? (
                      <span>
                        今日已逛满 {bio.todaySurfCount}/{bio.maxDailySurfs} 轮 · 明日{' '}
                        <strong>{formatRelativeOrShort(vitals.nextSurfAt)}</strong> 再出门
                      </span>
                    ) : bio?.deferredReason === 'busy_with_user' ? (
                      <span>
                        刚刚在陪你忙，已顺延至 <strong>{formatRelativeOrShort(vitals.nextSurfAt)}</strong> 再去逛站
                      </span>
                    ) : (
                      <span>
                        自由作息 {bio?.activeStart || '09:30'}–{bio?.activeEnd || '23:30'}（今日{' '}
                        {bio?.todaySurfCount ?? 0}/{bio?.maxDailySurfs ?? 4} 轮 · 累计看片 {vitals.seenCount}）· 下次约{' '}
                        <strong>{formatRelativeOrShort(vitals.nextSurfAt)}</strong> 出门
                      </span>
                    )}
                    <button
                      type="button"
                      className="life-link-btn muted"
                      disabled={!ready}
                      onClick={() => setBioDrawerOpen((v) => !v)}
                    >
                      {bioDrawerOpen ? '收起作息' : '作息设置'}
                    </button>
                  </>
                ) : (
                  <>
                    <span>安静休息中 · 累计看片 {vitals?.seenCount ?? 0}</span>
                    <button
                      type="button"
                      className="life-link-btn"
                      disabled={!ready || Boolean(busyKey)}
                      onClick={() => void enableAutoSurf()}
                    >
                      {busyKey === 'auto-surf' ? '开启中…' : '开启生物钟自动冲浪'}
                    </button>
                    <button
                      type="button"
                      className="life-link-btn muted"
                      disabled={!ready}
                      onClick={() => setBioDrawerOpen((v) => !v)}
                    >
                      {bioDrawerOpen ? '收起' : '作息设置'}
                    </button>
                  </>
                )}
              </div>
            </div>
          </div>

          <div className="life-masthead-actions">
            <button
              type="button"
              className={`life-mode-pill ${vitals?.commentMode === 'auto' ? 'is-auto' : 'is-draft'}`}
              disabled={!ready || Boolean(busyKey)}
              title="点击切换『放养自动直发』与『草稿审阅模式』"
              onClick={toggleCommentModeQuick}
            >
              <span className="life-mode-dot" />
              {busyKey === 'comment-mode'
                ? '切换中…'
                : vitals?.commentMode === 'auto'
                  ? `放养直发中 · 今日 ${vitals.todayPostedCount}/${vitals.maxDailyComments}`
                  : `草稿审阅${vitals?.draftCommentCount ? ` · ${vitals.draftCommentCount} 待批` : ''}（点击切放养直发）`}
            </button>
            <div className="life-action-row">
              <button
                type="button"
                className="primary-btn"
                disabled={!ready || busyKey === 'surf'}
                onClick={() => void triggerSurf()}
              >
                {busyKey === 'surf'
                  ? '正在出发…'
                  : vitals?.isSurfing
                    ? '正在逛片 · 围观'
                    : '去逛一轮 B 站'}
              </button>
              <button
                type="button"
                className="toolbar-btn"
                disabled={!ready}
                onClick={() => onOpenSettings('soul')}
              >
                冲浪与人格设置
              </button>
              <button
                type="button"
                className="toolbar-btn"
                disabled={!ready || loading}
                onClick={() => void load(false)}
                title="刷新"
              >
                {loading ? '刷新中…' : '刷新'}
              </button>
            </div>
          </div>
        </header>

        {needsCookieHint && (
          <div className="life-cookie-banner">
            <span>
              当前尚未完整配置 B 站登录凭证（{!vitals.hasSessdata ? '缺少 SESSDATA' : '缺少 bili_jct'}），仅能浏览公开热门且无法同步观看历史或发评。
            </span>
            <button type="button" className="life-link-btn" onClick={() => onOpenSettings('soul')}>
              前往填写凭证 →
            </button>
          </div>
        )}

        {bioDrawerOpen && (
          <section className="life-bioclock-panel" aria-label="生物钟与放养节奏设置">
            <div className="life-bioclock-head">
              <div>
                <h3>拟人生物钟与放养节奏</h3>
                <p>仅在清醒时段随机挑时刻出门逛站，深夜自动休息，正在陪你对话时自动顺延。</p>
              </div>
              <div className="life-bioclock-presets">
                <button type="button" className="toolbar-btn tiny" onClick={() => applyBioPreset('balanced')}>
                  标准作息（90~200分）
                </button>
                <button type="button" className="toolbar-btn tiny" onClick={() => applyBioPreset('active')}>
                  活跃摸鱼（45~95分）
                </button>
                <button type="button" className="toolbar-btn tiny" onClick={() => applyBioPreset('chill')}>
                  佛系慢养（每日2轮）
                </button>
              </div>
            </div>

            <div className="life-bioclock-grid">
              <label className="life-bio-field">
                <span>自动冲浪生物钟</span>
                <div className="plan-runner-segmented">
                  <button
                    type="button"
                    className={`plan-runner-tab${bioEnabledDraft ? ' active' : ''}`}
                    onClick={() => setBioEnabledDraft(true)}
                  >
                    开启放养
                  </button>
                  <button
                    type="button"
                    className={`plan-runner-tab${!bioEnabledDraft ? ' active' : ''}`}
                    onClick={() => setBioEnabledDraft(false)}
                  >
                    暂停自动
                  </button>
                </div>
              </label>

              <label className="life-bio-field">
                <span>清醒时间段</span>
                <div className="life-bio-inline">
                  <input
                    type="time"
                    aria-label="起床时间"
                    value={activeStartDraft}
                    onChange={(e) => setActiveStartDraft(e.target.value)}
                  />
                  <span>至</span>
                  <input
                    type="time"
                    aria-label="入睡时间"
                    value={activeEndDraft}
                    onChange={(e) => setActiveEndDraft(e.target.value)}
                  />
                </div>
              </label>

              <label className="life-bio-field">
                <span>随机间隔（分钟）</span>
                <div className="life-bio-inline">
                  <input
                    type="number"
                    min={20}
                    max={480}
                    aria-label="最小间隔分钟"
                    value={minIntervalDraft}
                    onChange={(e) => setMinIntervalDraft(Math.max(20, Number(e.target.value) || 60))}
                  />
                  <span>～</span>
                  <input
                    type="number"
                    min={30}
                    max={720}
                    aria-label="最大间隔分钟"
                    value={maxIntervalDraft}
                    onChange={(e) => setMaxIntervalDraft(Math.max(minIntervalDraft + 10, Number(e.target.value) || 180))}
                  />
                </div>
              </label>

              <label className="life-bio-field">
                <span>每日冲浪上限（轮）</span>
                <input
                  type="number"
                  min={1}
                  max={12}
                  value={maxDailySurfsDraft}
                  onChange={(e) => setMaxDailySurfsDraft(Math.max(1, Math.min(12, Number(e.target.value) || 4)))}
                />
              </label>

              <label className="life-bio-field">
                <span>每日发评上限（条）</span>
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={maxDailyCommentsDraft}
                  onChange={(e) => setMaxDailyCommentsDraft(Math.max(1, Math.min(10, Number(e.target.value) || 3)))}
                />
              </label>
            </div>

            <div className="life-bioclock-actions">
              <button type="button" className="toolbar-btn tiny" onClick={() => setBioDrawerOpen(false)}>
                收起
              </button>
              <button
                type="button"
                className="primary-btn tiny"
                disabled={!ready || busyKey === 'bio-save'}
                onClick={() =>
                  void applyLifeSettings(
                    {
                      bioEnabled: bioEnabledDraft,
                      activeStart: activeStartDraft,
                      activeEnd: activeEndDraft,
                      minIntervalMinutes: minIntervalDraft,
                      maxIntervalMinutes: Math.max(minIntervalDraft + 10, maxIntervalDraft),
                      maxDailySurfs: maxDailySurfsDraft,
                      maxDailyComments: maxDailyCommentsDraft,
                      rerollNext: true,
                    },
                    'bio-save',
                  ).then(() => setBioDrawerOpen(false))
                }
              >
                {busyKey === 'bio-save' ? '保存中…' : '保存作息并重摇下次时间'}
              </button>
            </div>
          </section>
        )}

        {error && <p className="inline-error" style={{ marginBottom: 14 }}>{error}</p>}

        {/* ── Clean Editorial Chapter Bar ── */}
        <div className="life-chapter-bar">
          <div className="life-chapter-tabs" role="tablist" aria-label="观察日常章节切换">
            <button
              type="button"
              role="tab"
              aria-selected={stageTab === 'footprints'}
              className={`life-chapter-tab${stageTab === 'footprints' ? ' active' : ''}`}
              onClick={() => setStageTab('footprints')}
            >
              见闻足迹
              <span className="life-chapter-count">{timeline.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={stageTab === 'diary'}
              className={`life-chapter-tab${stageTab === 'diary' ? ' active' : ''}`}
              onClick={() => setStageTab('diary')}
            >
              观察日记
              <span className="life-chapter-count">{diaries.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={stageTab === 'soul'}
              className={`life-chapter-tab${stageTab === 'soul' ? ' active' : ''}`}
              onClick={() => setStageTab('soul')}
            >
              灵魂轨迹
              <span className="life-chapter-count">{data?.assistant?.active ? '已演化' : '白纸'}</span>
            </button>
          </div>

          {stageTab === 'footprints' && (
            <div className="life-subfilter" role="tablist" aria-label="足迹筛选">
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'all'}
                className={`life-subfilter-btn${filter === 'all' ? ' active' : ''}`}
                onClick={() => setFilter('all')}
              >
                全部
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'notes'}
                className={`life-subfilter-btn${filter === 'notes' ? ' active' : ''}`}
                onClick={() => setFilter('notes')}
              >
                有随笔 ({noteItemsCount})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={filter === 'comments'}
                className={`life-subfilter-btn${filter === 'comments' ? ' active' : ''}`}
                onClick={() => setFilter('comments')}
              >
                评论{vitals?.draftCommentCount ? ` (${vitals.draftCommentCount}待批)` : ` (${commentItemsCount})`}
              </button>
            </div>
          )}

          {stageTab === 'diary' && (
            <button
              type="button"
              className="toolbar-btn tiny"
              disabled={!ready || busyKey === 'diary' || diaryPolling}
              onClick={() => void handleWriteDiary()}
            >
              {busyKey === 'diary' || diaryPolling
                ? '正在动笔写日记…'
                : data?.hasTodayDiary
                  ? '重写今日日记'
                  : '动笔写今日日记'}
            </button>
          )}

          {stageTab === 'soul' && (
            <button
              type="button"
              className="toolbar-btn tiny"
              disabled={!ready}
              onClick={() => onOpenSettings('soul')}
            >
              编辑与回档设置 →
            </button>
          )}
        </div>

        {/* ── Stage 1: Footprints Timeline ── */}
        {stageTab === 'footprints' && (
          <section className="life-stage-section" aria-label="冲浪足迹与随笔">
            {filteredTimeline.length === 0 ? (
              <div className="life-empty-card">
                <strong>
                  {filter === 'all'
                    ? `${name} 还没有留下看片足迹`
                    : filter === 'notes'
                      ? '暂时还没有高触动内心独白'
                      : '暂时还没有评论或草稿记录'}
                </strong>
                <p>
                  {filter === 'all'
                    ? `点击右上角「去逛一轮 B 站」，${name} 会自己挑感兴趣的视频看画面、字幕与弹幕，并把触动的片段记在这里。`
                    : '平淡的视频看完会安静划走，遇到真正触动或产生共鸣的内容才会记下随笔与评论。'}
                </p>
                {filter === 'all' && (
                  <button
                    type="button"
                    className="primary-btn"
                    disabled={!ready || Boolean(busyKey)}
                    onClick={() => void triggerSurf()}
                  >
                    派 {name} 去逛第一轮
                  </button>
                )}
              </div>
            ) : (
              <div className="life-timeline-stream">{filteredTimeline.map(renderTimelineCard)}</div>
            )}
          </section>
        )}

        {/* ── Stage 2: Full-Spread Stationery Diary ── */}
        {stageTab === 'diary' && (
          <section className="life-stage-section" aria-label="观察手账">
            {diaryPolling && (
              <p className="life-diary-writing-tip">
                {name} 正在翻看今天的见闻撰写手账，写完后会自动翻开最新一页…
              </p>
            )}
            {diaries.length === 0 ? (
              <div className="life-empty-card">
                <strong>手账本还是干净的第一页</strong>
                <p>
                  每天睡前（或点击上方「动笔写今日日记」），{name} 会用第一人称把当天看过的视频、想过的心事写进这本私密日记里。
                </p>
                <button
                  type="button"
                  className="primary-btn"
                  disabled={!ready || busyKey === 'diary' || diaryPolling}
                  onClick={() => void handleWriteDiary()}
                >
                  {diaryPolling ? '正在翻看素材动笔…' : '写下第一篇日记'}
                </button>
              </div>
            ) : (
              <div className="life-notebook-spread">
                <nav className="life-notebook-index" aria-label="日记日期目录">
                  {diaries.map((d, idx) => {
                    const { monthDay, year } = formatDiaryDayParts(d.day);
                    const isToday = d.day === data?.todayLogicalDay;
                    const active = idx === safeDiaryIdx;
                    return (
                      <button
                        key={d.day}
                        type="button"
                        className={`life-notebook-date-item${active ? ' active' : ''}`}
                        onClick={() => setDiaryIdx(idx)}
                      >
                        <span className="life-date-main">{monthDay}</span>
                        <small>{isToday ? '今日' : year}</small>
                      </button>
                    );
                  })}
                </nav>

                {activeDiary && (
                  <article className="life-stationery-sheet">
                    <header className="life-stationery-head">
                      <div>
                        <span className="life-stationery-kicker">{name} · 观察手记</span>
                        <h2>{formatDiaryDayParts(activeDiary.day).monthDay}</h2>
                      </div>
                      <time className="life-stationery-iso">{activeDiary.day}</time>
                    </header>
                    <div className="life-stationery-body markdown-body">
                      <Markdown>{stripDiaryHeading(activeDiary.content)}</Markdown>
                    </div>
                  </article>
                )}
              </div>
            )}
          </section>
        )}

        {/* ── Stage 3: Soul Portrait & Evolution Milestones ── */}
        {stageTab === 'soul' && (
          <section className="life-stage-section life-soul-spread" aria-label="灵魂轨迹">
            <div className="life-soul-card">
              <div className="life-soul-card-head">
                <span>当前性格自画像 · SOUL.md</span>
                {data?.assistant?.active && <span className="life-soul-badge">自然演化中</span>}
              </div>
              {data?.assistant?.active && data.assistant.soulPreview ? (
                <div className="life-soul-prose markdown-body">
                  <Markdown>{data.assistant.soulPreview}</Markdown>
                </div>
              ) : (
                <div className="life-soul-blank">
                  <strong>当前处于「初生白纸」状态</strong>
                  <p>
                    没有预设任何生硬的客服口癖。等 {name} 多逛几次视频、攒下几条有触动的独白后，会在睡前内化沉淀出属于她自己的第一版性格画像。
                  </p>
                </div>
              )}
            </div>

            <div className="life-soul-milestones">
              <h3>过往蜕变留痕 ({history.length})</h3>
              {history.length === 0 ? (
                <p className="life-muted-note">
                  每次性格档案演化更新前都会自动封存一份旧快照，方便回看她一路是怎么变过来的。
                </p>
              ) : (
                <div className="life-soul-timeline">
                  {history.map((snap) => {
                    const expanded = expandedSnapId === snap.id;
                    return (
                      <div key={snap.id} className="life-soul-snap">
                        <div className="life-soul-snap-head">
                          <strong>{snap.portrait || '历史人格快照'}</strong>
                          <span>{formatRelativeOrShort(snap.createdAt)}</span>
                        </div>
                        {snap.reason && <p className="life-soul-snap-reason">{snap.reason}</p>}
                        <button
                          type="button"
                          className="life-link-btn"
                          onClick={() => setExpandedSnapId(expanded ? null : snap.id)}
                        >
                          {expanded ? '收起当时画像' : '展开当时画像'}
                        </button>
                        {expanded && snap.preview && (
                          <div className="life-soul-snap-body markdown-body">
                            <Markdown>{snap.preview}</Markdown>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </section>
        )}
      </div>
    </main>
  );
}
