import { useEffect, useState } from 'react';
import type { AdminClient } from './api';
import { Modal, Notice, ResourceStatus, useResource } from './common';
import { Icon } from './icons';
import './privacy.css';

type Application = { process: string; name: string };
type ApplicationList = { available: boolean; items: Application[] };
type CaptureStatus = { state: 'disabled' | 'unavailable' | 'paused' | 'error' | 'running'; label: string; detail: string };
const processKey = (name: string) => name.trim().toLowerCase().replace(/\.exe$/, '');
const settingsVisible = () => document.visibilityState !== 'hidden' && document.documentElement.dataset.settingsVisible !== 'false';

export function CaptureStatusPanel({ client }: { client: AdminClient }) {
  const status = useResource<CaptureStatus>(client, '/privacy/status');
  useEffect(() => {
    const refresh = () => { if (settingsVisible()) status.reload(); };
    const timer = window.setInterval(refresh, 10000);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('personai:admin-visibility', refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('personai:admin-visibility', refresh);
    };
  }, [status.reload]);
  return <div className="capture-status" role="status">
    <span className={'capture-status-dot ' + (status.error ? 'error' : status.data?.state || '')} aria-hidden="true" />
    <div><strong>{status.error ? '暂时无法读取感知状态' : status.data?.label || '正在读取感知状态…'}</strong>
      <small>{status.error || status.data?.detail}</small></div>
  </div>;
}

function ApplicationPicker({ client, selected, onAdd, onClose }: {
  client: AdminClient; selected: string[]; onAdd: (process: string) => void; onClose: () => void;
}) {
  const applications = useResource<ApplicationList>(client, '/privacy/applications');
  const [query, setQuery] = useState('');
  const [countdown, setCountdown] = useState<number | null>(null);
  const [candidate, setCandidate] = useState<Application | null>(null);
  const [error, setError] = useState('');
  const selectedKeys = new Set(selected.map(processKey));
  useEffect(() => {
    if (countdown === null) return;
    if (countdown > 0) {
      const timer = window.setTimeout(() => setCountdown(countdown - 1), 1000);
      return () => window.clearTimeout(timer);
    }
    let active = true;
    client.request<Application>('/privacy/foreground').then(value => {
      if (active) { setCandidate(value); setCountdown(null); }
    }).catch(reason => {
      if (active) { setError(reason instanceof Error ? reason.message : '无法识别当前应用'); setCountdown(null); }
    });
    return () => { active = false; };
  }, [client, countdown]);
  useEffect(() => {
    const hidden = () => { if (document.documentElement.dataset.settingsVisible === 'false') onClose(); };
    window.addEventListener('personai:admin-visibility', hidden);
    return () => window.removeEventListener('personai:admin-visibility', hidden);
  }, [onClose]);
  const rows = applications.data?.items.filter(app => (app.name + ' ' + app.process).toLowerCase().includes(query.trim().toLowerCase())) || [];
  const application = (app: Application) => <div className="privacy-app-row" key={app.process}>
    <Icon name="monitor" /><div className="privacy-app-name"><strong>{app.name}</strong><small>{app.process}</small></div>
    <button type="button" disabled={selectedKeys.has(processKey(app.process)) || selected.filter(name => name.trim()).length >= 30}
      onClick={() => onAdd(app.process)}>{selectedKeys.has(processKey(app.process)) ? '已添加' : '添加'}</button>
  </div>;
  return <Modal title="添加截图排除应用" onClose={onClose}>
    <p className="muted">选择已打开窗口的应用。添加后，点击页面上的“保存设置”生效。</p>
    <div className="privacy-picker-actions">
      <input type="search" aria-label="搜索应用" placeholder="搜索应用或进程名" value={query} onChange={event => setQuery(event.target.value)} />
      <button type="button" onClick={applications.reload} aria-label="刷新应用列表"><Icon name="refresh" />刷新</button>
    </div>
    <ResourceStatus {...applications} />
    {applications.data?.available === false && <Notice>当前系统无法列出应用，可以在高级选项中填写进程名。</Notice>}
    <div className="privacy-app-list">{rows.map(application)}</div>
    {applications.data?.available && !rows.length && <p className="muted">没有匹配的应用。打开目标应用后刷新列表。</p>}
    <div className="privacy-foreground">
      {countdown === null
        ? <button type="button" onClick={() => { setCandidate(null); setError(''); setCountdown(3); }}>识别当前应用</button>
        : <><span role="status">{countdown > 0 ? `请切换到目标应用，${countdown} 秒后识别` : '正在识别…'}</span><button type="button" onClick={() => setCountdown(null)}>取消识别</button></>}
      {candidate && application(candidate)}
      {error && <Notice error>{error}</Notice>}
    </div>
  </Modal>;
}

export function ExcludedApplications({ client, id, disabled, value, onChange }: {
  client: AdminClient; id: string; disabled?: boolean; value: string[]; onChange: (value: string[]) => void;
}) {
  const [picking, setPicking] = useState(false);
  const names = value.filter(name => name.trim());
  const add = (process: string) => {
    if (disabled || names.length >= 30) return;
    if (!names.some(name => processKey(name) === processKey(process))) onChange([...names, process]);
    setPicking(false);
  };
  return <div className="privacy-applications">
    {names.length > 0 ? <ul className="privacy-excluded-list">{names.map((name, index) => <li className="privacy-app-row" key={name + index}>
      <Icon name="monitor" /><div className="privacy-app-name"><strong>{name.trim().replace(/\.exe$/i, '')}</strong><small>{name.trim()}</small></div>
      <button type="button" className="icon-button" disabled={disabled} aria-label={'移除 ' + name.trim()}
        onClick={() => onChange(value.filter(item => processKey(item) !== processKey(name)))}><Icon name="close" /></button>
    </li>)}</ul> : <p className="muted">尚未排除任何应用。</p>}
    <button id={id} type="button" disabled={disabled || names.length >= 30} onClick={() => setPicking(true)}><Icon name="plus" />添加应用</button>
    {names.length >= 30 && <p className="muted">最多可排除 30 个应用。</p>}
    <details className="privacy-advanced"><summary>手动填写与规则说明</summary>
      <label htmlFor={id + '-manual'}>进程名，每行一个</label>
      <textarea id={id + '-manual'} rows={3} disabled={disabled} value={value.join('\n')} placeholder="例如 notes.exe"
        onChange={event => onChange(event.target.value.split('\n'))} />
      <p className="muted">忽略大小写和 .exe 后缀，精确匹配进程名，不支持通配符。按前台应用暂停后台截图，并拒绝被排除应用的窗口截图；其他截图中可见的窗口不会逐个遮罩。已发出的分析请求无法撤回。</p>
    </details>
    {picking && <ApplicationPicker client={client} selected={value} onAdd={add} onClose={() => setPicking(false)} />}
  </div>;
}
