import { useEffect, useState } from 'react';
import type { AgentSessionCard, Artifact, SessionEvaluation, TaskContract } from '../types';
import { artifactStatus } from '../lib/artifacts';
import {
  acceptanceLabel,
  acceptanceState,
  acceptanceTone,
  compact,
  sessionTime,
} from '../lib/derive';

// 右栏 · 验收区：只在执行已完成的会话上出现。
// 执行状态(completed)与验收结论(accepted/rejected/blocked)分开；
// 会话再跑一轮后旧结论会被后端标成 stale，这里只负责如实展示并引导重新验收。
export type EvaluationVerdict = 'accepted' | 'rejected' | 'blocked';

type ResultDraft = { id: string; label: string; passed: boolean | null; note: string; artifactIds: string[] };

const verdictLabels: Record<EvaluationVerdict, string> = {
  accepted: '通过',
  rejected: '未通过',
  blocked: '受阻',
};

function resultsFor(evaluation: SessionEvaluation): ResultDraft[] {
  const byId = new Map(
    evaluation.results.map((item) => [String(item.id || ''), item]),
  );
  return evaluation.criteria.map((criterion) => {
    const saved = byId.get(criterion.id);
    return {
      id: criterion.id,
      label: criterion.label,
      passed: typeof saved?.passed === 'boolean' ? saved.passed : null,
      note: String(saved?.note || ''),
      artifactIds: Array.isArray(saved?.artifactIds) ? saved.artifactIds.filter((id): id is string => typeof id === 'string') : [],
    };
  });
}

function versionLabel(evaluation: SessionEvaluation): string {
  return evaluation.execution_version >= 0
    ? `第 ${evaluation.execution_version} 版产出`
    : '旧版记录';
}

function knownState(status: string): 'evaluating' | 'accepted' | 'rejected' | 'blocked' | 'pending' {
  return status === 'evaluating' || status === 'accepted' ||
    status === 'rejected' || status === 'blocked'
    ? status
    : 'pending';
}

export function EvaluationPanel(props: {
  taskContract?: TaskContract;
  artifacts?: Artifact[];
  card: AgentSessionCard;
  evaluation: SessionEvaluation | null;
  history: SessionEvaluation[];
  deliverable: string;
  busy: string | null;
  bridgeReady: boolean;
  onBegin: (criteria: string[]) => void;
  onSubmit: (
    verdict: EvaluationVerdict,
    results: Array<Record<string, unknown>>,
    summary: string,
  ) => void;
  onRework: (note: string) => void;
  onAutoReview: () => void;
}) {
  const {
    card, evaluation, history, deliverable, busy, bridgeReady, onBegin, onSubmit, onRework, onAutoReview,
  } = props;
  const state = acceptanceState(card);
  const [expanded, setExpanded] = useState(state === 'evaluating' || state === 'rejected' || state === 'blocked' || state === 'stale');
  useEffect(() => {
    setExpanded(state === 'evaluating' || state === 'rejected' || state === 'blocked' || state === 'stale');
  }, [card.id, state]);
  const [criteriaDraft, setCriteriaDraft] = useState('');
  const [results, setResults] = useState<ResultDraft[]>([]);
  const [summary, setSummary] = useState('');
  const [reworkNote, setReworkNote] = useState('');
  const [showDeliverable, setShowDeliverable] = useState(false);
  const [showHistory, setShowHistory] = useState(false);

  // 切换会话或验收记录时重置草稿；快照刷新（同一记录）不打断输入。
  useEffect(() => {
    setCriteriaDraft('');
    setSummary(evaluation?.status === 'evaluating' ? '' : evaluation?.summary || '');
    setResults(evaluation ? resultsFor(evaluation) : []);
    setReworkNote('');
  }, [card.id, evaluation?.id, evaluation?.status]);

  if (!state) return null;

  const isEvaluating = state === 'evaluating';
  const isFinal = state === 'accepted' || state === 'rejected' || state === 'blocked';
  const canStart = state === 'pending' || state === 'stale';
  const autoJudged = Boolean(evaluation && evaluation.evaluator_id === 'auto-reviewer');
  const autoInFlight = isEvaluating && autoJudged;
  const requiredMissing = results.filter((item) => item.passed === null);
  const failedResults = results.filter((item) => item.passed === false);

  const submit = (verdict: EvaluationVerdict) => {
    onSubmit(
      verdict,
      results.map((item) => ({
        id: item.id,
        label: item.label,
        passed: item.passed,
        note: item.note.trim(),
        artifactIds: item.artifactIds,
      })),
      summary.trim(),
    );
  };

  return (
    <details className={`rail-section eval-card ${state}`} aria-label="任务验收" open={expanded}
      onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary className="rail-head">
        <span>结果验收（可选）</span>
        <span className={`state-pill ${acceptanceTone(state)}`}>{acceptanceLabel(state)}</span>
      </summary>
      <div className="eval-content">
      <p className="muted">仅用于核对任务交付，不影响继续发送消息。</p>

      {state === 'stale' && evaluation && (
        <div className="eval-stale">
          这场会话在上次验收（{acceptanceLabel(knownState(evaluation.status))}，{versionLabel(evaluation)}）之后又产生了新产出，
          旧结论不再代表当前结果。请重新开始验收。
        </div>
      )}

      {deliverable && (
        <div className="eval-block">
          <button className="eval-toggle" onClick={() => setShowDeliverable((v) => !v)}>
            交付结果 {showDeliverable ? '▾' : '▸'}
          </button>
          <div className={`eval-deliverable ${showDeliverable ? 'open' : ''}`.trim()}>
            {showDeliverable ? deliverable : compact(deliverable, 90)}
          </div>
        </div>
      )}
      {!deliverable && canStart && (
        <div className="warn-copy">这场会话没有可核对的交付文本，可以直接给出结论。</div>
      )}

      {canStart && (
        <>
          {!!props.taskContract?.acceptanceCriteria?.length && <div className="eval-block">
            <strong>执行前确认的验收条件</strong>
            <ul>{props.taskContract.acceptanceCriteria.map((label, i) => <li key={i}>{label}</li>)}</ul>
            <small>这些条件将保留。下面可追加本次检查项，不会替换原条件。</small>
          </div>}
          <textarea
            className="interaction-note"
            value={criteriaDraft}
            onChange={(event) => setCriteriaDraft(event.target.value)}
            placeholder={props.taskContract?.acceptanceCriteria?.length ? '补充验收条件，一行一条（可留空）' : '验收条件，一行一条（可留空，直接凭结果判断）'}
            disabled={Boolean(busy)}
          />
          <div className="interaction-actions">
            <button
              className="toolbar-btn tiny primary"
              disabled={Boolean(busy) || !bridgeReady}
              onClick={() =>
                onBegin(
                  criteriaDraft
                    .split(/\n+/)
                    .map((line) => line.trim())
                    .filter(Boolean),
                )
              }
            >
              {busy === 'begin' ? '开始中…' : state === 'stale' ? '重新开始验收' : '开始验收'}
            </button>
            <button
              className="toolbar-btn tiny"
              disabled={Boolean(busy) || !bridgeReady || !deliverable}
              title="自动检查交付结果并记录结论，之后仍可人工复核"
              onClick={onAutoReview}
            >
              {busy === 'auto' ? '提交中…' : '自动检查'}
            </button>
          </div>
        </>
      )}

      {autoInFlight && (
        <div className="eval-stale">独立评审节点正在核对这份产出，结论稍后写入；你也可以直接给结论。</div>
      )}
      {isFinal && autoJudged && (
        <div className="eval-auto-tag">
          这是自动验收给出的结论，仅供参考。
          <button
            className="row-action"
            disabled={Boolean(busy) || !bridgeReady}
            onClick={() => onBegin(evaluation ? evaluation.criteria.map((c) => c.label) : [])}
            title="重新开始验收，由你给出结论"
          >
            我来改判
          </button>
        </div>
      )}

      {(isEvaluating || isFinal) && evaluation && (
        <div className="eval-block">
          {results.length > 0 && (
            <div className="eval-criteria">
              {results.map((item, index) => (
                <div key={item.id} className={`eval-criterion ${item.passed === false ? 'failed' : item.passed ? 'passed' : ''}`.trim()}>
                  <div className="eval-criterion-head">
                    <span className="eval-criterion-label">{item.label}</span>
                    {isEvaluating ? (
                      <span className="eval-criterion-actions">
                        <button
                          className={`row-action ${item.passed === true ? 'primary' : ''}`.trim()}
                          disabled={Boolean(busy)}
                          onClick={() =>
                            setResults((current) =>
                              current.map((entry, i) => (i === index ? { ...entry, passed: true } : entry)),
                            )
                          }
                        >
                          满足
                        </button>
                        <button
                          className={`row-action ${item.passed === false ? 'danger' : ''}`.trim()}
                          disabled={Boolean(busy)}
                          onClick={() =>
                            setResults((current) =>
                              current.map((entry, i) => (i === index ? { ...entry, passed: false } : entry)),
                            )
                          }
                        >
                          不满足
                        </button>
                      </span>
                    ) : (
                      <span className={`state-pill ${item.passed === false ? 'error' : item.passed ? 'done' : 'pending'}`}>
                        {item.passed === false ? '不满足' : item.passed ? '满足' : '未判定'}
                      </span>
                    )}
                  </div>
                  {isEvaluating && item.passed === false && (
                    <input
                      className="eval-note"
                      value={item.note}
                      placeholder="哪里不满足？会带进返工要求"
                      disabled={Boolean(busy)}
                      onChange={(event) =>
                        setResults((current) =>
                          current.map((entry, i) =>
                            i === index ? { ...entry, note: event.target.value } : entry,
                          ),
                        )
                      }
                    />
                  )}
                  {!isEvaluating && item.note && (
                    <div className="eval-criterion-note">{item.note}</div>
                  )}
                  {isEvaluating && !!props.artifacts?.length && <details className="eval-artifact-links">
                    <summary>关联交付成果 · {item.artifactIds.length} 项</summary>
                    <small>只关联证据，不会自动把此条件判为满足。较早成果可在中栏加载。</small>
                    {props.artifacts.map(artifact => <label key={artifact.id}>
                      <input type="checkbox" disabled={Boolean(busy) || (!item.artifactIds.includes(artifact.id) && item.artifactIds.length >= 20)}
                        checked={item.artifactIds.includes(artifact.id)} onChange={event => setResults(current => current.map((entry, i) => i !== index ? entry : {
                          ...entry, artifactIds: event.target.checked ? [...entry.artifactIds, artifact.id] : entry.artifactIds.filter(id => id !== artifact.id),
                        }))} />{artifact.path} · {artifactStatus(artifact)}
                    </label>)}
                  </details>}
                  {!isEvaluating && <EvidenceLinks result={evaluation.results.find(saved => saved.id === item.id)} />}
                </div>
              ))}
            </div>
          )}

          {isEvaluating ? (
            <>
              <textarea
                className="interaction-note"
                value={summary}
                onChange={(event) => setSummary(event.target.value)}
                placeholder="检查结论和原因（未通过 / 受阻时建议写清楚，会带进返工要求）"
                disabled={Boolean(busy)}
              />
              {requiredMissing.length > 0 && (
                <div className="warn-copy">还有 {requiredMissing.length} 条条件没有判定；也可以直接给出总体结论。</div>
              )}
              <div className="interaction-actions">
                <button
                  className="toolbar-btn tiny primary"
                  disabled={Boolean(busy) || !bridgeReady || failedResults.length > 0}
                  title={failedResults.length ? '有条件标为不满足，不能判为通过' : '确认交付可用'}
                  onClick={() => submit('accepted')}
                >
                  {busy === 'accepted' ? '记录中…' : '通过'}
                </button>
                <button
                  className="toolbar-btn tiny danger"
                  disabled={Boolean(busy) || !bridgeReady}
                  onClick={() => submit('rejected')}
                >
                  {busy === 'rejected' ? '记录中…' : '未通过'}
                </button>
                <button
                  className="toolbar-btn tiny"
                  disabled={Boolean(busy) || !bridgeReady}
                  title="缺少条件或外部依赖，暂时无法判定"
                  onClick={() => submit('blocked')}
                >
                  {busy === 'blocked' ? '记录中…' : '受阻'}
                </button>
              </div>
            </>
          ) : (
            <div className="eval-verdict">
              <div className="eval-verdict-head">
                结论：{verdictLabels[evaluation.status as EvaluationVerdict] || evaluation.status}
                <small> · {evaluation.evaluator_id === 'auto-reviewer' ? '自动验收' : '人工验收'} · {sessionTime(evaluation.completed_at || evaluation.updated_at)} · {versionLabel(evaluation)}</small>
              </div>
              {evaluation.summary ? (
                <div className="eval-verdict-body">{evaluation.summary}</div>
              ) : (
                <div className="warn-copy">没有填写原因。</div>
              )}
            </div>
          )}
        </div>
      )}

      {(state === 'rejected' || state === 'blocked') && (
        <div className="eval-block eval-rework">
          <div className="warn-title">带着验收意见重新委托</div>
          <div className="warn-copy">
            会把原要求、上次结果和这次的验收意见一起放进新委托；这条记录保留不变。后续任务放进任务计划，由你点开始。
          </div>
          <textarea
            className="interaction-note"
            value={reworkNote}
            onChange={(event) => setReworkNote(event.target.value)}
            placeholder="补充这次返工要特别注意的点（可选）"
            disabled={Boolean(busy)}
          />
          <div className="interaction-actions">
            <button
              className="toolbar-btn tiny primary"
              disabled={Boolean(busy) || !bridgeReady}
              onClick={() => onRework(reworkNote.trim())}
            >
              {busy === 'rework' ? '生成中…' : '生成返工委托'}
            </button>
          </div>
        </div>
      )}

      {history.length > 1 && (
        <div className="eval-block">
          <button className="eval-toggle" onClick={() => setShowHistory((v) => !v)}>
            历史验收 · {history.length - 1} 条 {showHistory ? '▾' : '▸'}
          </button>
          {showHistory && (
            <div className="eval-history">
              {history.slice(1).map((item) => (
                <div key={item.id} className="eval-history-row">
                  <span className={`state-pill ${acceptanceTone(knownState(item.status))}`}>
                    {acceptanceLabel(knownState(item.status))}
                  </span>
                  <span className="eval-history-main">
                    <strong>{versionLabel(item)} · {sessionTime(item.completed_at || item.updated_at)}</strong>
                    {item.summary && <small>{compact(item.summary, 60)}</small>}
                    {item.results.map((result, index) => <EvidenceLinks key={index} result={result} />)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      </div>
    </details>
  );
}

function EvidenceLinks({ result }: { result?: Record<string, unknown> }) {
  if (!Array.isArray(result?.evidence) || !result.evidence.length) return null;
  return <details className="eval-artifact-links"><summary>验收时关联的历史证据 · {result.evidence.length} 项</summary>
    {result.evidence.map((raw, index) => {
      const item = raw as Partial<Artifact>;
      return <p key={index}>{item.path}<br />工具记录：{item.execution_id}<br />SHA-256：{item.sha256}
        <br />核实状态：{item.verification?.status || '未核实'} · {item.verification?.checkedAt || '未核实'}
        <br />历史快照，不代表文件当前状态。</p>;
    })}
  </details>;
}
