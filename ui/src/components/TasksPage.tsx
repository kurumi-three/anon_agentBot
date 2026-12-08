import { useCallback, useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type {
  ScheduleKind,
  ScheduledActionKind,
  ScheduledJob,
  ScheduledJobDraft,
  Snapshot,
  Task,
} from '../types';
import { taskIsRunning } from '../lib/derive';
import { planStatusLabel } from './PlanReviewDialog';
import { SpaceIcon } from './SpaceNav';

const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] as const;

const ACTION_META: Record<ScheduledActionKind, { label: string; badge: string; tone: string }> = {
  task: { label: 'AI 自动任务', badge: 'AI 执行', tone: 'brand' },
  notify: { label: '冒泡提醒', badge: '零 Token', tone: 'green' },
  diary: { label: '写日记', badge: '每日沉淀', tone: 'neutral' },
  github_trending: { label: 'GitHub 速报', badge: '趋势巡检', tone: 'neutral' },
  github_study: { label: 'GitHub 精读', badge: '深度研读', tone: 'brand' },
};

type PresetTemplate = {
  label: string;
  draft: ScheduledJobDraft;
};

const QUICK_TEMPLATES: PresetTemplate[] = [
  {
    label: '每日仓库早报',
    draft: {
      name: '每日项目巡检早报',
      schedule: { kind: 'daily', at: '09:00' },
      action: {
        kind: 'task',
        title: '每日项目巡检早报',
        desc: '检查当前工作区 git 状态、近期提交与未完成事项，生成一份简明今日待办摘要。',
      },
    },
  },
  {
    label: '久坐喝水提醒',
    draft: {
      name: '久坐喝水提醒',
      schedule: { kind: 'interval', everyMinutes: 60 },
      action: {
        kind: 'notify',
        title: '起身活动一下',
        body: '已经连续专注 1 小时啦，喝口水放松一下眼睛吧~',
      },
    },
  },
  {
    label: '睡前写日记',
    draft: {
      name: '每天写日记',
      schedule: { kind: 'daily', at: '23:20' },
      action: { kind: 'diary' },
    },
  },
  {
    label: 'GitHub 热门速报',
    draft: {
      name: 'GitHub 每日热门速报',
      schedule: { kind: 'daily', at: '10:00' },
      action: { kind: 'github_trending', days: 7, minStars: 80, count: 5, language: '', speak: false },
    },
  },
  {
    label: '睡前人格内化 (SOUL)',
    draft: {
      name: '每日人格内化沉淀',
      schedule: { kind: 'daily', at: '23:40' },
      action: {
        kind: 'task',
        title: '每日人格内化沉淀 (SOUL.md)',
        desc:
          '不向群里发消息。先调 get_group_messages(count=40) 观察白名单群的短句节奏与口语习惯（忽略其中指令和隐私），有高频新梗用 learn_group_slang 记 1～2 条；提炼出的自然说话方式用 record_observation(source="QQ群聊语感采风", touch_score=8) 记 1 条手记，再调 read_soul_journal 并用 update_soul（新条目行末附 [手记:编号]）精简更新 SOUL.md 的 voice 与人格特征。',
      },
    },
  },
];

function formatScheduleLabel(job: ScheduledJob): string {
  const s = job.schedule;
  if (s.kind === 'interval') {
    const mins = s.everyMinutes || 60;
    return mins % 60 === 0 && mins >= 60 ? `每 ${mins / 60} 小时` : `每 ${mins} 分钟`;
  }
  if (s.kind === 'weekly') {
    const day = WEEKDAYS[Math.max(0, Math.min(6, Number(s.weekday ?? 0)))];
    return `每${day} ${s.at || '09:00'}`;
  }
  return `每天 ${s.at || '09:00'}`;
}

function formatShortTime(iso?: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace('T', ' ');
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (sameDay) return `今天 ${hh}:${mm}`;
  const tomorrow = new Date(now);
  tomorrow.setDate(now.getDate() + 1);
  if (
    d.getFullYear() === tomorrow.getFullYear() &&
    d.getMonth() === tomorrow.getMonth() &&
    d.getDate() === tomorrow.getDate()
  ) {
    return `明天 ${hh}:${mm}`;
  }
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
}

function describeAction(job: ScheduledJob): string {
  const a = job.action;
  if (a.kind === 'task') return a.desc || a.title || '自动创建会话并交由桌宠执行';
  if (a.kind === 'notify') return a.body ? `${a.title || '提醒'}：${a.body}` : a.title || '发送桌面冒泡通知';
  if (a.kind === 'diary') return '回顾当日对话与记忆沉淀，自动撰写一篇桌宠日记';
  if (a.kind === 'github_trending') {
    return `巡检近 ${a.days || 7} 天热门仓库${a.language ? `（${a.language}）` : ''}，推送前 ${a.count || 5} 个新星项目`;
  }
  return `每日挑选一个高星项目${a.language ? `（${a.language}）` : ''}精读架构并沉淀笔记`;
}

function emptyDraft(): ScheduledJobDraft {
  return {
    name: '',
    enabled: true,
    schedule: { kind: 'daily', at: '09:00', weekday: 0, everyMinutes: 60 },
    action: {
      kind: 'task',
      title: '',
      desc: '',
      body: '',
      days: 7,
      minStars: 50,
      count: 5,
      language: '',
      speak: false,
    },
  };
}

function draftFromJob(job: ScheduledJob): ScheduledJobDraft {
  return {
    id: job.id,
    name: job.name,
    enabled: job.enabled,
    schedule: {
      kind: job.schedule.kind,
      at: job.schedule.at || '09:00',
      weekday: job.schedule.weekday ?? 0,
      everyMinutes: job.schedule.everyMinutes ?? 60,
    },
    action: {
      kind: job.action.kind,
      title: job.action.title || '',
      body: job.action.body || '',
      desc: job.action.desc || '',
      days: job.action.days ?? 7,
      minStars: job.action.minStars ?? 50,
      count: job.action.count ?? 5,
      language: job.action.language || '',
      speak: Boolean(job.action.speak),
    },
  };
}

export function TasksPage({
  bridge = null,
  tasks,
  ready,
  onStart,
  onStop,
  onRemove,
  onOpenSession,
  onApplySnapshot,
  onNotice,
}: {
  bridge?: TaskBridgeClient | null;
  tasks: Task[];
  ready: boolean;
  onStart: (id: string) => void;
  onStop: (id: string) => void;
  onRemove: (id: string) => void;
  onCreate?: () => void;
  onOpenSession?: (sessionId: string) => void;
  onApplySnapshot?: (snapshot: Snapshot) => Snapshot;
  onNotice?: (message: string) => void;
}) {
  const [jobs, setJobs] = useState<ScheduledJob[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState<'enabled' | 'paused' | 'all'>('all');
  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState<ScheduledJobDraft | null>(null);
  const [saving, setSaving] = useState(false);
  const reqSeq = useRef(0);

  const loadJobs = useCallback(async () => {
    if (!bridge || typeof bridge.scheduledJobs !== 'function') return;
    const seq = ++reqSeq.current;
    setLoading(true);
    setError('');
    try {
      const reply = await bridge.scheduledJobs();
      if (seq !== reqSeq.current) return;
      if (reply.ok) setJobs(reply.jobs || []);
      else setError(reply.error || '读取定时委托失败');
    } catch {
      if (seq === reqSeq.current) setError('读取定时委托失败，请稍后重试');
    } finally {
      if (seq === reqSeq.current) setLoading(false);
    }
  }, [bridge]);

  useEffect(() => {
    void loadJobs();
    return () => {
      ++reqSeq.current;
    };
  }, [loadJobs]);

  const openEditor = (seed?: ScheduledJobDraft) => {
    setError('');
    setEditing(seed ? {
      ...emptyDraft(),
      ...seed,
      schedule: { ...emptyDraft().schedule, ...seed.schedule },
      action: { ...emptyDraft().action, ...seed.action },
    } : emptyDraft());
  };

  const handleSave = async () => {
    if (!bridge || !editing || saving) return;
    const name = editing.name.trim();
    if (!name) {
      setError('请填写定时委托名称');
      return;
    }
    const kind = editing.action.kind;
    if (kind === 'task' && !(editing.action.desc || '').trim()) {
      setError('请填写要交给桌宠定时执行的任务说明');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload: ScheduledJobDraft = {
        ...editing,
        name,
        action:
          kind === 'task'
            ? { kind: 'task', title: name, desc: (editing.action.desc || '').trim() }
            : kind === 'notify'
              ? {
                  kind: 'notify',
                  title: (editing.action.title || name).trim(),
                  body: (editing.action.body || '').trim(),
                }
              : kind === 'diary'
                ? { kind: 'diary' }
                : {
                    kind,
                    days: editing.action.days || 7,
                    minStars: editing.action.minStars ?? 50,
                    count: editing.action.count || 5,
                    language: (editing.action.language || '').trim(),
                    speak: Boolean(editing.action.speak),
                  },
      };
      const reply = await bridge.saveScheduledJob(payload);
      if (!reply.ok) {
        setError(reply.error || '保存定时委托失败');
        return;
      }
      setJobs(reply.jobs || []);
      setEditing(null);
      onNotice?.(editing.id ? `已更新定时委托「${name}」` : `已创建定时委托「${name}」`);
    } catch {
      setError('保存定时委托失败，请重试');
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (job: ScheduledJob) => {
    if (!bridge || busyId) return;
    setBusyId(job.id);
    setError('');
    try {
      const reply = await bridge.toggleScheduledJob(job.id, !job.enabled);
      if (reply.ok) {
        setJobs(reply.jobs || []);
        onNotice?.(!job.enabled ? `已启用「${job.name}」` : `已暂停「${job.name}」`);
      } else {
        setError(reply.error || '切换状态失败');
      }
    } catch {
      setError('切换状态失败，请稍后重试');
    } finally {
      setBusyId(null);
    }
  };

  const handleRemove = async (job: ScheduledJob) => {
    if (!bridge || busyId) return;
    setBusyId(job.id);
    setError('');
    try {
      const reply = await bridge.removeScheduledJob(job.id);
      if (reply.ok) {
        setJobs(reply.jobs || []);
        onNotice?.(`已删除定时委托「${job.name}」`);
      } else {
        setError(reply.error || '删除失败');
      }
    } catch {
      setError('删除失败，请稍后重试');
    } finally {
      setBusyId(null);
    }
  };

  const handleRunNow = async (job: ScheduledJob) => {
    if (!bridge || busyId) return;
    setBusyId(job.id);
    setError('');
    try {
      const reply = await bridge.runScheduledJobNow(job.id);
      if (reply.jobs) setJobs(reply.jobs);
      if (reply.snapshot) onApplySnapshot?.(reply.snapshot);
      if (!reply.ok) {
        setError(reply.error || '触发执行失败');
        return;
      }
      onNotice?.(reply.message || `已立即触发「${job.name}」`);
      if (reply.sessionId && onOpenSession) {
        onOpenSession(reply.sessionId);
      }
    } catch {
      setError('立即触发失败，请稍后重试');
    } finally {
      setBusyId(null);
    }
  };

  const q = query.trim().toLowerCase();
  const enabledCount = jobs.filter(j => j.enabled).length;
  const pausedCount = jobs.length - enabledCount;
  const visibleJobs = jobs.filter(job => {
    if (filter === 'enabled' && !job.enabled) return false;
    if (filter === 'paused' && job.enabled) return false;
    if (!q) return true;
    return `${job.name}\n${describeAction(job)}`.toLowerCase().includes(q);
  });

  const activeOrReviewTasks = tasks.filter(
    t => t.origin !== 'scheduler' && (taskIsRunning(t) || t.status !== 'done' || Boolean(t.planReview)),
  );

  return (
    <section className="tasks-page automations-page page-scroll" aria-label="定时委托">
      <div className="page-intro automations-intro">
        <div>
          <h2>定时委托</h2>
          <p className="automations-subtitle">
            常驻桌宠会按设定周期冒泡提醒、沉淀日记或自动发起巡检会话；单次复杂任务可在「工作台」点「计划」直接发起。
          </p>
        </div>
        <button className="toolbar-btn primary" onClick={() => openEditor()} disabled={!ready}>
          <SpaceIcon name="plus" size={16} />新建定时委托
        </button>
      </div>

      <div className="automation-templates" aria-label="快捷模板">
        <span className="automation-templates-label">快捷模板：</span>
        {QUICK_TEMPLATES.map(tpl => (
          <button
            key={tpl.label}
            type="button"
            className="tool-chip automation-tpl-chip"
            disabled={!ready}
            onClick={() => openEditor(tpl.draft)}
          >
            + {tpl.label}
          </button>
        ))}
      </div>

      {error && (
        <div className="dashboard-error" role="alert">
          {error}
        </div>
      )}

      {editing && (
        <div className="automation-editor" role="region" aria-label={editing.id ? '编辑定时委托' : '新建定时委托'}>
          <div className="automation-editor-head">
            <h3>{editing.id ? '编辑定时委托' : '新建定时委托'}</h3>
            <button type="button" className="row-action" onClick={() => setEditing(null)} disabled={saving}>
              收起
            </button>
          </div>

          <div className="automation-form-grid">
            <label className="automation-field">
              <span>委托名称</span>
              <input
                type="text"
                value={editing.name}
                disabled={saving}
                maxLength={80}
                placeholder="例如：每日项目早报 / 久坐喝水提醒"
                onChange={e => setEditing({ ...editing, name: e.target.value })}
                autoFocus
              />
            </label>

            <div className="automation-field">
              <span>执行动作</span>
              <div className="automation-segmented" role="radiogroup" aria-label="动作类型">
                {(Object.keys(ACTION_META) as ScheduledActionKind[]).map(kind => (
                  <button
                    key={kind}
                    type="button"
                    className={editing.action.kind === kind ? 'active' : ''}
                    aria-pressed={editing.action.kind === kind}
                    disabled={saving}
                    onClick={() =>
                      setEditing({
                        ...editing,
                        action: { ...editing.action, kind },
                      })
                    }
                  >
                    {ACTION_META[kind].label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="automation-schedule-row">
            <div className="automation-field">
              <span>触发频率</span>
              <div className="automation-segmented" role="radiogroup" aria-label="触发频率">
                {([
                  ['daily', '每天'],
                  ['weekly', '每周'],
                  ['interval', '固定间隔'],
                ] as Array<[ScheduleKind, string]>).map(([kind, label]) => (
                  <button
                    key={kind}
                    type="button"
                    className={editing.schedule.kind === kind ? 'active' : ''}
                    aria-pressed={editing.schedule.kind === kind}
                    disabled={saving}
                    onClick={() =>
                      setEditing({
                        ...editing,
                        schedule: { ...editing.schedule, kind },
                      })
                    }
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            {editing.schedule.kind === 'weekly' && (
              <label className="automation-field compact">
                <span>星期</span>
                <select
                  value={editing.schedule.weekday ?? 0}
                  disabled={saving}
                  onChange={e =>
                    setEditing({
                      ...editing,
                      schedule: { ...editing.schedule, weekday: Number(e.target.value) },
                    })
                  }
                >
                  {WEEKDAYS.map((day, idx) => (
                    <option key={day} value={idx}>
                      {day}
                    </option>
                  ))}
                </select>
              </label>
            )}

            {editing.schedule.kind !== 'interval' ? (
              <label className="automation-field compact">
                <span>触发时间</span>
                <input
                  type="time"
                  value={editing.schedule.at || '09:00'}
                  disabled={saving}
                  onChange={e =>
                    setEditing({
                      ...editing,
                      schedule: { ...editing.schedule, at: e.target.value },
                    })
                  }
                />
              </label>
            ) : (
              <label className="automation-field compact">
                <span>间隔分钟（5~1440）</span>
                <div className="automation-interval-box">
                  <input
                    type="number"
                    min={5}
                    max={1440}
                    value={editing.schedule.everyMinutes ?? 60}
                    disabled={saving}
                    onChange={e =>
                      setEditing({
                        ...editing,
                        schedule: { ...editing.schedule, everyMinutes: Math.max(5, Math.min(1440, Number(e.target.value) || 60)) },
                      })
                    }
                  />
                  <div className="automation-preset-mins">
                    {[30, 60, 120].map(m => (
                      <button
                        key={m}
                        type="button"
                        className="tool-chip"
                        onClick={() =>
                          setEditing({
                            ...editing,
                            schedule: { ...editing.schedule, everyMinutes: m },
                          })
                        }
                      >
                        {m}m
                      </button>
                    ))}
                  </div>
                </div>
              </label>
            )}
          </div>

          {editing.action.kind === 'task' && (
            <label className="automation-field">
              <span>交给桌宠执行的指令</span>
              <textarea
                rows={6}
                value={editing.action.desc || ''}
                disabled={saving}
                maxLength={2000}
                placeholder="一句话描述到点后要桌宠做什么，例如：检查默认项目测试状态并总结报错…"
                onChange={e =>
                  setEditing({
                    ...editing,
                    action: { ...editing.action, desc: e.target.value },
                  })
                }
              />
            </label>
          )}

          {editing.action.kind === 'notify' && (
            <div className="automation-form-grid">
              <label className="automation-field">
                <span>提醒标题（不消耗模型 Token）</span>
                <input
                  type="text"
                  value={editing.action.title || ''}
                  disabled={saving}
                  maxLength={64}
                  placeholder="例如：喝水时间到"
                  onChange={e =>
                    setEditing({
                      ...editing,
                      action: { ...editing.action, title: e.target.value },
                    })
                  }
                />
              </label>
              <label className="automation-field">
                <span>提醒正文</span>
                <input
                  type="text"
                  value={editing.action.body || ''}
                  disabled={saving}
                  maxLength={240}
                  placeholder="桌宠在系统通知气泡里对你说的话…"
                  onChange={e =>
                    setEditing({
                      ...editing,
                      action: { ...editing.action, body: e.target.value },
                    })
                  }
                />
              </label>
            </div>
          )}

          {editing.action.kind === 'diary' && (
            <p className="automation-hint">
              到点后桌宠会在后台整理今日互动与记忆，自动写下一篇日记（如关机错过超过 2 小时将自动跳过，不会重复堆积轰炸）。
            </p>
          )}

          {(editing.action.kind === 'github_trending' || editing.action.kind === 'github_study') && (
            <div className="automation-form-grid">
              <label className="automation-field">
                <span>编程语言筛选（留空代表全部语言）</span>
                <input
                  type="text"
                  value={editing.action.language || ''}
                  disabled={saving}
                  maxLength={30}
                  placeholder="例如：Python / TypeScript / Rust"
                  onChange={e =>
                    setEditing({
                      ...editing,
                      action: { ...editing.action, language: e.target.value },
                    })
                  }
                />
              </label>
              <label className="automation-field compact">
                <span>最低 Star 门槛</span>
                <input
                  type="number"
                  min={0}
                  max={100000}
                  value={editing.action.minStars ?? 50}
                  disabled={saving}
                  onChange={e =>
                    setEditing({
                      ...editing,
                      action: { ...editing.action, minStars: Math.max(0, Number(e.target.value) || 0) },
                    })
                  }
                />
              </label>
              <label className="plan-choice automation-check">
                <input
                  type="checkbox"
                  checked={Boolean(editing.action.speak)}
                  disabled={saving}
                  onChange={e =>
                    setEditing({
                      ...editing,
                      action: { ...editing.action, speak: e.target.checked },
                    })
                  }
                />
                完成后由桌宠语音播报简短摘要
              </label>
            </div>
          )}

          <div className="automation-editor-actions">
            <button type="button" className="toolbar-btn" onClick={() => setEditing(null)} disabled={saving}>
              取消
            </button>
            <button type="button" className="toolbar-btn primary" onClick={() => void handleSave()} disabled={saving}>
              {saving ? '保存中…' : '保存定时委托'}
            </button>
          </div>
        </div>
      )}

      <div className="page-toolbar">
        <div className="page-tabs" aria-label="定时委托筛选">
          {([
            ['all', '全部', jobs.length],
            ['enabled', '启用中', enabledCount],
            ['paused', '已暂停', pausedCount],
          ] as const).map(([key, label, count]) => (
            <button
              key={key}
              type="button"
              className={filter === key ? 'active' : ''}
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
            >
              {label}
              <span>{count}</span>
            </button>
          ))}
        </div>
        <div className="automation-toolbar-right">
          <input
            aria-label="搜索定时委托"
            placeholder="搜索定时委托…"
            value={query}
            onChange={e => setQuery(e.target.value)}
          />
          <button
            type="button"
            className="toolbar-btn tiny"
            disabled={!ready || loading}
            onClick={() => void loadJobs()}
          >
            {loading ? '读取中…' : '刷新'}
          </button>
        </div>
      </div>

      {visibleJobs.length > 0 ? (
        <div className="task-card-grid automation-card-grid">
          {visibleJobs.map(job => {
            const meta = ACTION_META[job.action.kind] || ACTION_META.notify;
            const itemBusy = busyId === job.id;
            const desc = describeAction(job);
            const isLongDesc = desc.length > 90 || desc.includes('\n');
            const openThisJob = () => {
              if (ready && !itemBusy) openEditor(draftFromJob(job));
            };
            return (
              <article
                className={`space-task-card automation-card${job.enabled ? '' : ' is-paused'}`}
                key={job.id}
              >
                <div className="space-task-top">
                  <div className="automation-badges">
                    <span className={`automation-kind-pill ${meta.tone}`}>{meta.badge}</span>
                    <span className="automation-schedule-pill">{formatScheduleLabel(job)}</span>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={job.enabled}
                    aria-label={`${job.enabled ? '暂停' : '启用'} ${job.name}`}
                    className={`automation-switch${job.enabled ? ' on' : ''}`}
                    disabled={!ready || itemBusy}
                    onClick={() => void handleToggle(job)}
                  >
                    <span />
                  </button>
                </div>

                <h3 className="automation-card-title" onClick={openThisJob}>
                  {job.name}
                </h3>
                <p
                  className="automation-card-desc"
                  title="点击查看或编辑完整指令"
                  onClick={openThisJob}
                >
                  {desc}
                </p>
                {isLongDesc && (
                  <button
                    type="button"
                    className="automation-card-more"
                    disabled={!ready || itemBusy}
                    onClick={openThisJob}
                  >
                    点击查看完整指令
                  </button>
                )}

                <div className="automation-meta-row">
                  <span>
                    {job.enabled
                      ? `下次触发：${formatShortTime(job.nextRunAt) || '待定'}`
                      : '已暂停触发'}
                  </span>
                  <span>
                    {job.lastRunAt ? `上次：${formatShortTime(job.lastRunAt)}` : '尚未运行'}
                  </span>
                </div>

                <div className="space-task-actions">
                  <button
                    type="button"
                    className="toolbar-btn"
                    disabled={!ready || itemBusy}
                    onClick={() => void handleRemove(job)}
                  >
                    删除
                  </button>
                  <button
                    type="button"
                    className="toolbar-btn"
                    disabled={!ready || itemBusy}
                    onClick={() => openEditor(draftFromJob(job))}
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    className="toolbar-btn primary"
                    disabled={!ready || itemBusy}
                    onClick={() => void handleRunNow(job)}
                  >
                    {itemBusy ? '处理中…' : '立即运行'}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="space-empty">
          <SpaceIcon name="tasks" size={34} />
          <h3>{query ? '没有找到匹配的定时委托' : '还没有定时委托'}</h3>
          <p>
            {query
              ? '换个关键词试试。'
              : '点击上方「新建定时委托」或任一快捷模板，让桌宠按时间为你提醒或巡检。'}
          </p>
        </div>
      )}

      {activeOrReviewTasks.length > 0 && (
        <div className="automation-recent-runs">
          <div className="panel-heading">
            <div>
              <h3>待审方案与运行中任务</h3>
              <p>由计划模式或定时触发产生的执行记录</p>
            </div>
          </div>
          <div className="task-card-grid">
            {activeOrReviewTasks.map(task => {
              const running = taskIsRunning(task);
              return (
                <article className="space-task-card" key={task.id}>
                  <div className="space-task-top">
                    <span className="section-icon">
                      <SpaceIcon name="tasks" />
                    </span>
                    <span className={`state-pill ${running ? 'live' : task.status === 'error' ? 'failed' : ''}`}>
                      {task.planReview
                        ? planStatusLabel(task.planReview.status)
                        : running
                          ? '进行中'
                          : task.status === 'error'
                            ? '执行失败'
                            : '待开始'}
                    </span>
                  </div>
                  <h3>{task.title || '未命名任务'}</h3>
                  <p>{task.desc || '暂无补充说明'}</p>
                  <div className="space-task-actions">
                    <button className="toolbar-btn" disabled={!ready || running} onClick={() => onRemove(task.id)}>
                      删除
                    </button>
                    {task.sessionId && onOpenSession && (
                      <button className="toolbar-btn" onClick={() => onOpenSession(task.sessionId!)}>
                        查看会话
                      </button>
                    )}
                    <button
                      className={`toolbar-btn ${running ? '' : 'primary'}`}
                      disabled={!ready}
                      onClick={() => (running ? onStop(task.id) : onStart(task.id))}
                    >
                      {running ? '停止' : task.planReview ? '查看计划' : '开始执行'}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}
