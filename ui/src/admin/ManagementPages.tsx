import { useEffect, useId, useRef, useState, type ReactElement, type ReactNode } from 'react';
import { PopoverSelect } from '../components/PopoverSelect';
import { ApiError, type AdminClient } from './api';
import { updateConfig } from './resources';
import { Empty, Notice, ResourceStatus, useResource, useToast } from './common';
import { ActionStatus, useAdminAction } from './actions';
import { VoicePreview } from './VoicePreview';
import { QQEmojiLibrary } from './QQEmojiLibrary';
import { Live2DLibrary } from './Live2DLibrary';
import { serviceStatusText } from './serviceStatus';
import { MemoryHealth, type MemoryHealthData } from './MemoryHealth';
import { Icon } from './icons';
import { ExcludedApplications } from './PrivacyControls';

type Field = { key:string; label:string; default:any; kind:string; choices?: any[]; minimum?:number; maximum?:number; hint?:string; advanced?:boolean; linePattern?:string; lineHint?:string };

function lineError(field: Field, lines: string[]) {
  if (!field.linePattern) return '';
  const pattern = new RegExp('^(?:' + field.linePattern + ')$');
  const index = lines.findIndex(line => line.trim() && !pattern.test(line.trim()));
  return index < 0 ? '' : '第 ' + (index + 1) + ' 行：' + field.lineHint;
}

function splitFieldHint(rawHint: string): { leadHint: string; extraHint: string } {
  if (rawHint.length <= 52) return { leadHint: rawHint, extraHint: '' };
  const periodIdx = rawHint.indexOf('。');
  if (periodIdx >= 6 && periodIdx < rawHint.length - 1) {
    return {
      leadHint: rawHint.slice(0, periodIdx + 1),
      extraHint: rawHint.slice(periodIdx + 1).trim(),
    };
  }
  if (rawHint.length > 72) {
    const semiIdx = rawHint.indexOf('；');
    if (semiIdx >= 10 && semiIdx < rawHint.length - 1) {
      return {
        leadHint: rawHint.slice(0, semiIdx + 1),
        extraHint: rawHint.slice(semiIdx + 1).trim(),
      };
    }
  }
  return { leadHint: rawHint, extraHint: '' };
}


const toolChoiceLabels: Record<string, string> = {
  web_search: '联网搜索',
  fetch_url: '读取网页',
  recall_memory: '回忆过往对话',
  search_knowledge: '查询知识包',
  get_group_members: '查询本群成员',
  get_group_messages: '翻阅本群聊天记录',
  send_emoji: '发送表情包',
  get_time: '获取当前时间',
  get_weather: '查询天气',
  calculator: '计算器',
};

/**
 * 外部渠道工具权限：默认提供「仅纯聊天 / 全部安全工具」一键预设，
 * 将逐个工具复选框折叠进高级微调，避免每次新增安全工具都手动打勾。
 */
function ToolChoiceList({ disabled, field, values, onChange, ...control }: {
  id: string; disabled?: boolean; 'aria-invalid'?: boolean; 'aria-describedby'?: string; field: Field; values: string[]; onChange: (value: string[]) => void;
}) {
  const choices: { id: string; label: string; disabled?: boolean }[] = field.choices || [];
  const selected = new Set(values);
  const available = choices.filter(choice => !choice.disabled);
  const unavailable = choices.filter(choice => choice.disabled);
  const labelFor = (choice: { id: string; label: string }) =>
    choice.label && choice.label !== choice.id ? choice.label : (toolChoiceLabels[choice.id] || choice.id);
  const selectedItems = available.filter(choice => selected.has(choice.id));
  const availableIds = new Set(available.map(choice => choice.id));
  const inactive = values.filter(name => !availableIds.has(name));
  const inactiveNote = inactive.length > 0 && <p className="muted">
    当前不可用的已选工具：{inactive.join('、')}。保存其他设置会保留这些选择。
    <button type="button" disabled={disabled} onClick={() => onChange(values.filter(name => availableIds.has(name)))}>移除不可用项</button>
  </p>;
  const selectedCount = selectedItems.length;
  const mode: 'chat-only' | 'all-safe' | 'custom' =
    selectedCount === 0 ? 'chat-only' : selectedCount === available.length ? 'all-safe' : 'custom';
  const toggle = (name: string, checked: boolean) => {
    const next = new Set(selected);
    if (checked) next.add(name); else next.delete(name);
    onChange([...next]);
  };
  if (!available.length) return <div {...control} tabIndex={-1} role="group" aria-label={field.label}><p className="muted">当前没有可开放的工具。</p>{inactiveNote}</div>;
  return <div {...control} tabIndex={-1} role="group" aria-label={field.label} className="tool-choice-control">
    <div className="tool-preset-bar" role="group" aria-label={field.label + '快捷预设'}>
      <button type="button" className={'tool-preset-btn' + (mode === 'chat-only' ? ' active' : '')}
        aria-pressed={mode === 'chat-only'} disabled={disabled}
        onClick={() => onChange([])}>仅纯聊天</button>
      <button type="button" className={'tool-preset-btn' + (mode === 'all-safe' ? ' active' : '')}
        aria-pressed={mode === 'all-safe'} disabled={disabled}
        onClick={() => onChange(available.map(c => c.id))}>全部安全工具</button>
      {mode === 'custom' && <span className="tool-preset-pill" aria-live="polite">自定义 · {selectedCount}/{available.length}</span>}
    </div>
    <p className="muted tool-preset-summary">
      {mode === 'chat-only'
        ? '当前仅纯聊天，不调用外部工具。'
        : mode === 'all-safe'
          ? `已开放全部 ${available.length} 项安全工具，无需逐个勾选。`
          : `已开放：${selectedItems.map(labelFor).join('、')}`}
    </p>
    {inactiveNote}
    <details className="tool-choice-advanced">
      <summary>高级：按单个工具微调（已选 {selectedCount}/{available.length}）</summary>
      <div className="tool-choice-list" role="group" aria-label={field.label}>
        {available.map(choice => {
          const checked = selected.has(choice.id);
          const displayLabel = labelFor(choice);
          return <label key={choice.id} className="check tool-choice" title={choice.id}>
            <input type="checkbox" checked={checked} disabled={disabled}
              onChange={event => toggle(choice.id, event.target.checked)} />
            <span>{displayLabel}</span>
          </label>;
        })}
      </div>
      {unavailable.length > 0 && <small className="muted tool-choice-unavailable">
        另有 {unavailable.length} 个工具涉及本地文件、命令或屏幕，已自动屏蔽，不对外部渠道开放。
      </small>}
    </details>
  </div>;
}
type LocalModel = { key:string; label:string; sizeHint:number; purpose:'asr'|'kws'; ready:boolean; downloading:boolean; downloaded:number; total:number; error:string };
type LocalEmbeddingInfo = { ready: boolean; model: string; dimensions: number; sizeMb: number };
type Config = { section:string; revision:string; fields:Field[]; values:Record<string,any>; applyHint?:string; memory?:MemoryHealthData; localEmbedding?: LocalEmbeddingInfo; status?:string | { state?: string; error?: string }; localModels?: Record<string, LocalModel> };

/**
 * Panels a plugin page may name (decision 0017): the core draws them, the plugin
 * only declares which. A name not listed here draws nothing.
 */
const PLUGIN_PANELS: Record<string, (props: { client: AdminClient; revision: string; dirty: boolean }) => ReactElement> = {
  'qq-emoji': ({ client, revision, dirty }) => <QQEmojiLibrary client={client} settingsRevision={revision} settingsDirty={dirty} />,
};

type ApprovalEffect = 'allow' | 'ask' | 'deny';
type ApprovalRule = {
  id: number;
  revision: number;
  session_id: string | null;
  session_title: string | null;
  root: string;
  directory: string;
  tool: string;
  effect: ApprovalEffect;
};
const approvalEffects: Record<ApprovalEffect, string> = { allow: '自动允许', ask: '每次确认', deny: '拒绝' };
const approvalTools: Record<string, string> = { save_document: '保存文档', write_file: '写入文件（含覆盖）', edit_file: '编辑文件' };

export function ApprovalRulesSection({ client, standalone = false, onChanged }: {
  client: AdminClient; standalone?: boolean; onChanged?: () => void;
}) {
  const resource = useResource<{ items: ApprovalRule[] }>(client, '/approval-rules');
  const [busy, setBusy] = useState(false);
  const [issue, setIssue] = useState('');
  const items = resource.data?.items || [];
  async function update(rule: ApprovalRule, effect: ApprovalEffect | 'revoke') {
    if (busy) return;
    setBusy(true);
    setIssue('');
    try {
      const updated = await client.request<{ items: ApprovalRule[] }>('/approval-rules/' + rule.id, 'PUT', {
        revision: rule.revision, effect,
      });
      resource.setData(updated);
      onChanged?.();
    } catch (error) {
      setIssue(error instanceof Error ? error.message : '更新权限规则失败');
    } finally {
      setBusy(false);
    }
  }
  if (!standalone && resource.data && items.length === 0 && !issue) {
    return null;
  }
  const inner = <section className={'panel approval-rules-panel' + (standalone ? '' : ' embedded')} aria-label="已保存的目录授权">
    <div className="panel-heading">
      <div>
        {standalone
          ? <h1>权限规则</h1>
          : <h2>已保存的目录授权{resource.data && <span className="count-badge">{items.length}</span>}</h2>}
        <p className="muted">在对话写入确认卡中勾选记住授权后，可在这里统一修改或撤销。冲突时按拒绝、每次确认、自动允许处理。</p>
      </div>
      <button type="button" onClick={resource.reload} disabled={busy}>刷新</button>
    </div>
    <ResourceStatus {...resource} />
    {issue && <Notice error>{issue}</Notice>}
    {resource.data && items.length === 0 && <Empty>暂无已保存的权限规则。</Empty>}
    {items.map(rule => <div className="approval-rule-row" key={rule.id}>
      <div className="approval-rule-meta">
        <strong>{approvalTools[rule.tool] || rule.tool}</strong>
        <small>{rule.session_id ? '会话 · ' + (rule.session_title || '未命名会话') : '工作区 · ' + rule.root}</small>
        <small className="approval-rule-dir">{rule.directory}</small>
      </div>
      <div className="approval-rule-controls">
        <label className="approval-rule-select"><span>策略</span><select value={rule.effect} disabled={busy} onChange={e => {
          const effect = e.target.value;
          if (effect === 'allow' || effect === 'ask' || effect === 'deny') void update(rule, effect);
        }}>
          {(Object.keys(approvalEffects) as ApprovalEffect[]).map(effect =>
            <option value={effect} key={effect}>{approvalEffects[effect]}</option>)}
        </select></label>
        <button type="button" className="danger" onClick={() => void update(rule, 'revoke')} disabled={busy}>撤销</button>
      </div>
    </div>)}
  </section>;
  if (!standalone) {
    return <details className="memory-advanced">
      <summary>已保存的目录授权（{items.length}）</summary>
      {inner}
    </details>;
  }
  return inner;
}

export function ApprovalRulesPage({ client }: { client: AdminClient }) {
  return <ApprovalRulesSection client={client} standalone />;
}

export function ConfigPage({
  client,
  section,
  title,
  description = '调整配置后点击保存。',
  panels = [],
  statusText = {},
  embedded = false,
  compactHeader = false,
  onOpenStandalone,
  reloadSignal = 0,
  onChanged,
  hideFields = [],
  hideLive2D = false,
  afterPanels,
}: {
  client: AdminClient; section: string; title: string; description?: string;
  /** A plugin page's core panels, by name (decision 0017). */
  panels?: string[];
  /** A plugin's own status and error codes -> text. */
  statusText?: Record<string, string>;
  /** Render as a secondary stacked section card (h2 heading) inside a composite tab. */
  embedded?: boolean;
  /** Omit duplicate title/description when rendered inside an expandable DSH PluginCard. */
  compactHeader?: boolean;
  /** Optional callback to open this plugin config as a standalone full-width page. */
  onOpenStandalone?: () => void;
  /** Increment to trigger an external reload (e.g. after a sibling control saves). */
  reloadSignal?: number;
  /** Notify parent container when this section's config or embedded rules changed. */
  onChanged?: () => void;
  /** Field keys rendered elsewhere (kept in draft on save so no values are dropped). */
  hideFields?: string[];
  /** Omit the Live2D library panel when rendered above this form. */
  hideLive2D?: boolean;
  /** Optional trailing card content (e.g. plugin uninstall strip) rendered above the bottom Save footer. */
  afterPanels?: ReactNode;
}) {
  const resource = useResource<Config>(client, '/config/' + section);
  const [draft, setDraft] = useState<Record<string, any>>({});
  const { toast, show } = useToast();
  const formId = useId();
  // 后台刷新（操作完成后的 reload）拿回新 values 时，只有本地没有未保存
  // 修改才覆盖草稿。旧实现无条件覆盖：用户正在编辑、恰好一个后台 job 完成
  // 触发 reload，表单值瞬间跳回服务器版本再被 dirty 判定刷成「已同步」，
  // 看起来就是输入框闪了一下。
  const draftRef = useRef<Record<string, any>>({});
  draftRef.current = draft;
  const lastServerJsonRef = useRef<string>('');
  const draftSectionRef = useRef(section);
  const saveScopeRef = useRef({ client, section });
  if (saveScopeRef.current.client !== client || saveScopeRef.current.section !== section) {
    saveScopeRef.current = { client, section };
  }
  useEffect(() => {
    if (!resource.data) return;
    const nextJson = JSON.stringify(resource.data.values);
    const draftJson = JSON.stringify(draftRef.current);
    if (draftSectionRef.current !== section || !lastServerJsonRef.current || draftJson === lastServerJsonRef.current || draftJson === nextJson) {
      draftSectionRef.current = section;
      draftRef.current = resource.data.values;
      setDraft(resource.data.values);
      lastServerJsonRef.current = nextJson;
    }
  }, [resource.data, section]);
  const reloadRef = useRef(resource.reload);
  reloadRef.current = resource.reload;
  useEffect(() => {
    if (reloadSignal > 0) reloadRef.current();
  }, [reloadSignal]);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [saveError, setSaveError] = useState<{ field?: string; message: string } | null>(null);
  useEffect(() => { savingRef.current = false; setSaving(false); setSaveError(null); }, [client, section]);
  useEffect(() => {
    if (!saveError?.field) return;
    const target = document.getElementById(formId + '-' + saveError.field);
    if (!target) return;
    for (let parent = target.parentElement; parent; parent = parent.parentElement) {
      if (parent instanceof HTMLDetailsElement) parent.open = true;
    }
    target.focus({ preventScroll: true });
    target.scrollIntoView?.({ block: 'center' });
  }, [formId, saveError]);
  const dirty = !resource.data || JSON.stringify(draft) !== JSON.stringify(resource.data.values);
  const operation = useAdminAction(client, 'config-' + section, resource.reload);
  // Saving owns the submitted snapshot. New edits remain available for the next save.
  const busy = saving || !resource.data || operation.busy;
  const anyModelDownloading = !!resource.data?.localModels && Object.values(resource.data.localModels).some(model => model.downloading);
  const renderField = (field: Field) => {
    const id = formId + '-' + field.key;
    const multiline = field.kind === 'multiline' || field.kind === 'lines';
    const issue = lineError(field, draft[field.key] || []) || (saveError?.field === field.key ? saveError.message : '');
    const describedBy = [issue && id + '-error', field.hint && id + '-hint'].filter(Boolean).join(' ');
    const controlProps = { id, disabled: !resource.data || operation.busy, 'aria-invalid': !!issue || undefined, 'aria-describedby': describedBy || undefined };
    const feedback = issue && <p id={id + '-error'} className="config-field-error">{issue}</p>;
    const update = (value: unknown) => {
      if (saveError?.field === field.key) setSaveError(null);
      setDraft(previous => ({ ...previous, [field.key]: value }));
    };
    const wide = multiline || field.kind === 'tool-choices';
    const { leadHint, extraHint } = splitFieldHint(field.hint || '');
    if (compactHeader) {
      const compactHint = leadHint && (
        <div id={id + '-hint'} className="dsh-field-hint-block">
          <p className="dsh-field-hint">{leadHint}</p>
          {extraHint && (
            <details className="dsh-hint-more">
              <summary>
                <span>详细说明</span>
                <Icon name="chevron" size={11} />
              </summary>
              <div className="dsh-hint-more-body">{extraHint}</div>
            </details>
          )}
        </div>
      );
      if (field.kind === 'boolean') {
        return <div key={field.key} className="dsh-field dsh-field-switch">
          <div className="dsh-field-switch-row">
            <label className="dsh-field-label" htmlFor={id}>{field.label}</label>
            <input {...controlProps} className="toggle" type="checkbox" role="switch" checked={!!draft[field.key]} onChange={event => update(event.target.checked)} />
          </div>
          {feedback}
          {compactHint}
        </div>;
      }
      return <div key={field.key} className="dsh-field">
        <div className="dsh-field-head">
          <label className="dsh-field-label" htmlFor={id}>{field.label}</label>
        </div>
        <div className="dsh-field-control">
          {field.key === 'privacy.excludedProcesses'
            ? <ExcludedApplications client={client} id={id} disabled={controlProps.disabled} value={draft[field.key] || []} onChange={update} />
            : field.kind === 'tool-choices'
              ? <ToolChoiceList {...controlProps} field={field} values={(draft[field.key] || []) as string[]} onChange={update} />
              : multiline
              ? <textarea {...controlProps} rows={field.kind === 'lines' ? 3 : 5} value={field.kind === 'lines' ? (draft[field.key] || []).join('\n') : (draft[field.key] || '')} onChange={event => update(field.kind === 'lines' ? event.target.value.split('\n') : event.target.value)} />
              : field.kind === 'provider' || field.choices
                ? <PopoverSelect
                    id={id}
                    ariaLabel={field.label}
                    disabled={controlProps.disabled}
                    searchable={(field.choices || []).length >= 6}
                    value={String(draft[field.key] ?? '')}
                    options={(field.choices || []).map(choice => ({
                      value: String(choice.id ?? choice),
                      label: String(choice.label ?? choice),
                      disabled: Boolean(choice.disabled),
                    }))}
                    onChange={nextVal => update(nextVal)}
                  />
                : <input {...controlProps} type={field.kind === 'password' ? 'password' : field.kind === 'number' ? 'number' : 'text'} autoComplete={field.kind === 'password' ? 'new-password' : undefined} min={field.minimum} max={field.maximum} step={field.kind === 'number' ? 'any' : undefined} value={draft[field.key] ?? ''} onChange={event => update(field.kind === 'number' ? Number(event.target.value) : event.target.value)} />
          }
        </div>
        {feedback}
        {compactHint}
      </div>;
    }
    return <div key={field.key} className={'config-row' + (field.kind === 'boolean' ? ' boolean' : wide ? ' multiline' : '')}>
      <div className="config-label">
        <label htmlFor={id}>{field.label}</label>
        {leadHint && <small id={id + '-hint'}>
          {leadHint}
          {extraHint && <details className="config-hint-more"><summary>查看详细说明</summary><span>{extraHint}</span></details>}
        </small>}
      </div>
      <div className="config-control">{field.key === 'privacy.excludedProcesses'
        ? <ExcludedApplications client={client} id={id} disabled={controlProps.disabled} value={draft[field.key] || []} onChange={update} />
        : field.kind === 'boolean'
        ? <input {...controlProps} className="toggle" type="checkbox" role="switch" checked={!!draft[field.key]} onChange={event => update(event.target.checked)} />
        : field.kind === 'tool-choices'
          ? <ToolChoiceList {...controlProps} field={field} values={(draft[field.key] || []) as string[]} onChange={update} />
          : multiline
          ? <textarea {...controlProps} rows={field.kind === 'lines' ? 4 : 7} value={field.kind === 'lines' ? (draft[field.key] || []).join('\n') : (draft[field.key] || '')} onChange={event => update(field.kind === 'lines' ? event.target.value.split('\n') : event.target.value)} />
          : field.kind === 'provider' || field.choices
            ? <PopoverSelect
                id={id}
                ariaLabel={field.label}
                disabled={controlProps.disabled}
                searchable={(field.choices || []).length >= 6}
                value={String(draft[field.key] ?? '')}
                options={(field.choices || []).map(choice => ({
                  value: String(choice.id ?? choice),
                  label: String(choice.label ?? choice),
                  disabled: Boolean(choice.disabled),
                }))}
                onChange={nextVal => update(nextVal)}
              />
            : <input {...controlProps} type={field.kind === 'password' ? 'password' : field.kind === 'number' ? 'number' : 'text'} autoComplete={field.kind === 'password' ? 'new-password' : undefined} min={field.minimum} max={field.maximum} step={field.kind === 'number' ? 'any' : undefined} value={draft[field.key] ?? ''} onChange={event => update(field.kind === 'number' ? Number(event.target.value) : event.target.value)} />
      }{feedback}</div>
    </div>;
  };
  useEffect(() => {
    if (!anyModelDownloading) return;
    const timer = setInterval(() => resource.reload(), 1500);
    return () => clearInterval(timer);
  }, [anyModelDownloading, resource.reload]);
  const save = async () => {
    if (!resource.data || busy || savingRef.current || !dirty) return;
    const scope = saveScopeRef.current;
    const submitted = structuredClone(draftRef.current);
    show('');
    for (const field of resource.data.fields) {
      const message = lineError(field, submitted[field.key] || []);
      if (message) {
        setSaveError({ field: field.key, message: field.label + '：' + message });
        return;
      }
    }
    savingRef.current = true;
    setSaving(true); setSaveError(null);
    try {
      const values = { ...submitted };
      resource.data.fields.filter(field => field.kind === 'lines').forEach(field => {
        values[field.key] = (values[field.key] || []).map((line: string) => line.trim()).filter(Boolean);
      });
      const saved = await updateConfig<Config>(client, '/config/' + section, values, resource.data.revision);
      if (saveScopeRef.current !== scope) return;
      const nextDraft = { ...saved.values };
      for (const [key, value] of Object.entries(draftRef.current)) {
        if (JSON.stringify(value) !== JSON.stringify(submitted[key])) nextDraft[key] = value;
      }
      lastServerJsonRef.current = JSON.stringify(saved.values);
      draftRef.current = nextDraft;
      setDraft(nextDraft);
      show('已保存' + (saved.applyHint ? ' · ' + saved.applyHint : '')); onChanged?.();
    } catch (error) {
      if (saveScopeRef.current === scope) {
        setSaveError({ field: error instanceof ApiError ? error.field : undefined,
          message: error instanceof Error ? error.message : '保存失败，请重试。' });
      }
    } finally {
      if (saveScopeRef.current === scope) { savingRef.current = false; setSaving(false); }
    }
  };
  const discard = () => {
    if (!resource.data || busy) return;
    draftRef.current = resource.data.values;
    setDraft(resource.data.values);
    setSaveError(null);
  };
  const run = (action: string, label: string, confirmed = false) => { void operation.run({ action, confirmed }, label); };
  const hiddenSet = new Set(hideFields);
  const activeFields = (resource.data?.fields || []).filter(({ key }) => {
    if (hiddenSet.has(key)) return false;
    if (section === 'execution' && key === 'tools.codexRunner.executable') return !!draft['tools.codexRunner.enabled'];
    if (section === 'recall' && (key === 'providerId' || key === 'model')) return draft.embeddingMode === 'remote';
    if (section === 'conversation-memory' && key === 'summaryProviderId') return !!draft.summaryEnabled;
    if (section === 'vision' && ['vision_provider_id', 'ocr_fallback_enabled', 'interval_seconds', 'min_change_threshold'].includes(key)) {
      return !!draft.enabled;
    }
    if (section === 'gal' && key === 'tools.uiAutomation.allowedProcesses') {
      return !!draft['tools.uiAutomation.enabled'];
    }
    if (section === 'qq' && ['group_chime_every_messages', 'group_chime_cooldown_minutes', 'group_chime_keywords'].includes(key)) {
      return !!draft.group_chime_enabled;
    }
    if (section === 'speech') {
      if (['speechAlwaysListeningEnabled', 'speechWakeWordRequired'].includes(key)) return !!draft.speechInputEnabled;
      if (key === 'speechWakeWords') return !!draft.speechInputEnabled && !!draft.speechWakeWordRequired;
      if (['ttsEngine', 'voiceName', 'voiceRate'].includes(key) || key.startsWith('ttsGptSovits')) {
        if (!draft.voiceEnabled) return false;
      }
      if (key === 'voiceName' || key === 'voiceRate') return draft.ttsEngine === 'edge';
      if (key.startsWith('ttsGptSovits')) return draft.ttsEngine === 'gpt-sovits';
      if (['speechProviderId', 'speechModel', 'speechLanguage'].includes(key)) return draft.speechBackend === 'openai-api';
    }
    return true;
  });
  const visibleBasicFields = activeFields.filter(field => !field.advanced);
  const visibleAdvancedFields = activeFields.filter(field =>
    field.advanced && !(section === 'recall' && field.key.startsWith('summary')),
  );
  const directFields = visibleBasicFields.length > 0 ? visibleBasicFields : visibleAdvancedFields;
  const nestedAdvancedFields = visibleBasicFields.length > 0 ? visibleAdvancedFields : [];
  const useQqGroups = section === 'qq' && directFields.length > 6;
  const qqRosterKeys = new Set([
    'friend_ids', 'group_ids', 'group_at_only', 'group_cooldown_seconds',
    'group_chime_enabled', 'group_chime_provider_id', 'group_chime_every_messages',
    'group_chime_cooldown_minutes', 'group_chime_keywords',
  ]);
  const qqToolKeys = new Set(['emoji_enabled', 'friend_tools', 'group_tools']);
  const primaryFields = useQqGroups
    ? directFields.filter(f => !qqRosterKeys.has(f.key) && !qqToolKeys.has(f.key))
    : directFields;
  const qqRosterFields = useQqGroups ? directFields.filter(f => qqRosterKeys.has(f.key)) : [];
  const qqToolFields = useQqGroups ? directFields.filter(f => qqToolKeys.has(f.key)) : [];
  const statusObj = resource.data?.status && typeof resource.data.status === 'object'
    ? (resource.data.status as { state?: string; error?: string })
    : null;
  const statusIsError = statusObj?.state === 'failed';
  const statusIsNeutral = Boolean(statusObj && statusObj.state !== 'running' && statusObj.state !== 'failed');
  const statusLabel = resource.data?.status
    ? (typeof resource.data.status === 'string' ? resource.data.status : serviceStatusText(resource.data.status, statusText))
    : '';
  const showStatusBanner = Boolean(statusLabel) && (!compactHeader || statusIsError);
  const renderedPanels = resource.data
    ? panels.map(name => {
        const Panel = Object.prototype.hasOwnProperty.call(PLUGIN_PANELS, name) ? PLUGIN_PANELS[name] : null;
        return Panel ? <Panel key={name} client={client} revision={resource.data!.revision} dirty={dirty} /> : null;
      }).filter(Boolean)
    : [];

  const content = <>
    {!compactHeader && (
      <div className={'panel-heading' + (embedded ? ' config-embedded-head' : '')}>
        <div>{embedded ? <h2>{title}</h2> : <h1>{title}</h1>}<p className="muted">{description}</p></div>
        <div className="row-actions">
          {resource.data && <span className={'save-state' + (dirty ? ' is-dirty' : '')} role="status">{dirty ? '有未保存的修改' : '已同步'}</span>}
          {dirty && <button type="button" disabled={busy} onClick={discard}>放弃修改</button>}
          <button type="button" disabled={busy} onClick={resource.reload}><Icon name="refresh" size={15} />刷新</button>
          <button type="submit" form={formId} className="primary" disabled={!resource.data || busy || !dirty}><Icon name="check" size={15} />{saving ? '保存中…' : '保存设置'}</button>
        </div>
      </div>
    )}
    <div className="config-feedback-slot"><ResourceStatus {...resource} /></div>
    {!compactHeader && resource.data?.applyHint && <p className="settings-note">{resource.data.applyHint}</p>}
    {showStatusBanner && (
      statusIsNeutral
        ? <div className="notice neutral" role="status">{statusLabel}</div>
        : <Notice error={statusIsError}>{statusLabel}</Notice>
    )}
    <ActionStatus action={operation} />
    {toast && (
      <div className="admin-floating-toast" role="status" aria-live="polite">
        <span className="admin-floating-toast-icon" aria-hidden="true">
          <Icon name="check" size={13} />
        </span>
        <span>{toast}</span>
      </div>
    )}
    {resource.data && <form id={formId} className={compactHeader ? 'dsh-card-form' : 'panel config-fields'} onSubmit={event => { event.preventDefault(); void save(); }}>
      {primaryFields.map(renderField)}
      {qqRosterFields.length > 0 && <details className={compactHeader ? 'dsh-card-fold' : 'memory-advanced dsh-config-fold'}>
        <summary>好友、群聊与潜水插话（{qqRosterFields.length} 项）</summary>
        <div className="dsh-card-fold-body">{qqRosterFields.map(renderField)}</div>
      </details>}
      {qqToolFields.length > 0 && <details className={compactHeader ? 'dsh-card-fold' : 'memory-advanced dsh-config-fold'}>
        <summary>工具与表情发送授权（{qqToolFields.length} 项）</summary>
        <div className="dsh-card-fold-body">{qqToolFields.map(renderField)}</div>
      </details>}
      {(nestedAdvancedFields.length > 0 || section === 'recall') && <details className={compactHeader ? 'dsh-card-fold' : 'memory-advanced'}>
        <summary>{section === 'recall' ? '高级设置与诊断' : '高级设置'}</summary>
        <div className="dsh-card-fold-body">{nestedAdvancedFields.map(renderField)}</div>
        {section === 'recall' && <div className="form-actions"><button type="button" disabled={busy || dirty} onClick={() => run('recall.import', '导入对话', true)}>导入已有对话</button></div>}
        {section === 'recall' && resource.data.memory && <MemoryHealth data={resource.data.memory} />}
      </details>}
      {section === 'speech' && resource.data?.localModels && <section className="local-models" aria-label="本地语音模型">
        <div className="settings-section-heading"><div><h2>本地语音模型</h2><small>首次使用本地语音输入会自动下载；也可提前下载，之后离线可用。</small></div></div>
        {Object.values(resource.data.localModels).map(model => {
          const pct = model.total ? Math.min(100, Math.round(model.downloaded * 100 / model.total)) : 0;
          const downloading = model.downloading;
          const failed = !model.ready && !downloading && !!model.error;
          return <div key={model.key} className="local-model-row">
            <div className="local-model-copy"><strong>{model.label}</strong><small>{model.ready ? '已就绪，本地识别可用。' : downloading ? `正在下载 ${pct}%` : failed ? `下载失败：${model.error}` : `未下载 · 约 ${Math.round(model.sizeHint / 1048576)} MB`}</small></div>
            {model.ready
              ? <span className="local-model-ready"><Icon name="check" size={14} />已就绪</span>
              : <button type="button" disabled={busy || dirty || downloading} onClick={() => { void operation.run({ action: 'speech.model_download', id: model.key }, '下载' + model.label); }}>{downloading ? '下载中…' : failed ? '重试' : '下载'}</button>}
          </div>;
        })}
      </section>}
      {section === 'speech' && <div className="form-actions"><button type="button" disabled={busy || dirty} onClick={() => run('speech.probe', '检查语音服务')}>检查语音服务</button></div>}
    </form>}
    {renderedPanels.length > 0 && (useQqGroups
      ? <details className={compactHeader ? 'dsh-card-fold' : 'memory-advanced dsh-config-fold'}><summary>QQ 表情包库管理</summary><div className="dsh-card-fold-body">{renderedPanels}</div></details>
      : renderedPanels)}
    {afterPanels}
    {resource.data && saveError && <Notice error>保存失败。{saveError.message}</Notice>}
    {resource.data && (compactHeader || dirty) && <div
      className="dsh-pcard-footer"
      data-dirty={dirty ? 'true' : undefined}
      data-saved={!dirty && !!toast ? 'true' : undefined}
    >
      <div className="dsh-pcard-footer-meta">
        {dirty ? (
          <span className="dsh-dirty-indicator"><i aria-hidden="true" />有未保存的修改</span>
        ) : toast ? (
          <span className="dsh-saved-inline"><Icon name="check" size={13} />{toast}</span>
        ) : (
          <span>{resource.data.applyHint || ''}</span>
        )}
        {compactHeader && onOpenStandalone && <button type="button" className="dsh-link-btn" onClick={onOpenStandalone}>独立页面打开</button>}
      </div>
      <div className="dsh-pcard-footer-btns">
        <button type="button" className="dsh-discard-btn" disabled={!dirty || busy} onClick={discard}>放弃修改</button>
        <button type="submit" form={formId} className="dsh-save-btn" disabled={!resource.data || busy || !dirty}>
          {saving ? '保存中…' : !dirty && toast ? <><Icon name="check" size={13} />已保存</> : '保存'}
        </button>
      </div>
    </div>}
    {section === 'appearance' && !hideLive2D && <Live2DLibrary client={client} settingsDirty={!!resource.data && dirty} onChanged={resource.reload} />}
    {section === 'speech' && <VoicePreview client={client} disabled={dirty || busy} />}
    {section === 'execution' && <ApprovalRulesSection client={client} onChanged={onChanged} />}
  </>;
  return embedded ? <div className="config-embedded-section">{content}</div> : content;
}
