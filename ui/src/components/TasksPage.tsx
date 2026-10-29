import { useState } from 'react';
import type { Task } from '../types';
import { taskIsRunning } from '../lib/derive';
import { planStatusLabel } from './PlanReviewDialog';
import { SpaceIcon } from './SpaceNav';

export function TasksPage({ tasks, ready, onStart, onStop, onRemove, onCreate }: {
  tasks: Task[]; ready: boolean; onStart: (id: string) => void; onStop: (id: string) => void;
  onRemove: (id: string) => void; onCreate: () => void;
}) {
  const [filter, setFilter] = useState<'pending' | 'running' | 'done' | 'all'>('pending');
  const [query, setQuery] = useState('');
  const category = (task: Task) => taskIsRunning(task) ? 'running' : task.status === 'done' ? 'done' : 'pending';
  const visible = tasks.filter(task => (filter === 'all' || category(task) === filter) &&
    `${task.title}\n${task.desc}`.toLowerCase().includes(query.trim().toLowerCase()));
  return <section className="tasks-page page-scroll" aria-label="任务计划">
    <div className="page-intro"><div><span className="section-eyebrow">安排工作</span><h2>每个委托，都有自己的进度</h2><p>先整理要求，再开始执行；需要确认的计划也会留在这里。</p></div>
      <button className="toolbar-btn primary" onClick={onCreate} disabled={!ready}><SpaceIcon name="plus" size={16} />发起委托</button></div>
    <div className="page-toolbar"><div className="page-tabs" aria-label="委托筛选">
      {(['pending', 'running', 'done', 'all'] as const).map(key => <button key={key} type="button"
        className={filter === key ? 'active' : ''} aria-pressed={filter === key} onClick={() => setFilter(key)}>
        {{ pending: '待处理', running: '进行中', done: '已完成', all: '全部' }[key]}
        <span>{tasks.filter(task => key === 'all' || category(task) === key).length}</span>
      </button>)}</div><input aria-label="搜索委托" placeholder="搜索委托…" value={query} onChange={event => setQuery(event.target.value)} /></div>
    <div className="task-card-grid">{visible.map(task => {
      const running = taskIsRunning(task);
      return <article className="space-task-card" key={task.id}>
        <div className="space-task-top"><span className="section-icon"><SpaceIcon name="tasks" /></span>
          <span className={`state-pill ${running ? 'live' : task.status === 'error' ? 'failed' : ''}`}>
            {task.planReview ? planStatusLabel(task.planReview.status) : running ? '进行中' : task.status === 'done' ? '已完成' : task.status === 'error' ? '执行失败' : '待开始'}</span></div>
        <h3>{task.title || '未命名委托'}</h3><p>{task.desc || '暂无补充说明'}</p>
        {task.result && <details className="task-result"><summary>查看执行结果</summary><div>{task.result}</div></details>}
        <div className="space-task-actions">
          <button className="toolbar-btn" disabled={!ready || running} onClick={() => onRemove(task.id)}>删除</button>
          {task.status !== 'done' && <button className={`toolbar-btn ${running ? '' : 'primary'}`} disabled={!ready}
            onClick={() => running ? onStop(task.id) : onStart(task.id)}>{running ? '停止' : task.planReview ? '查看计划' : '开始执行'}</button>}
        </div>
      </article>;
    })}</div>
    {!visible.length && <div className="space-empty"><SpaceIcon name="tasks" size={34} /><h3>{query ? '没有找到这个委托' : '这里暂时没有委托'}</h3><p>{query ? '换个关键词试试。' : '把想做的事告诉桌宠，工作会从这里开始。'}</p>
      {!query && <button className="toolbar-btn" disabled={!ready} onClick={onCreate}>发起一个委托</button>}</div>}
  </section>;
}
