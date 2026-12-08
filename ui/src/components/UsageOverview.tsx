/**
 * 用量概览：一条四格数字条和按天的堆叠柱状图，样式参照 magpie 的用量页
 * （yetone/magpie internal/gui/assets/app.css 的 .stats / .kpi / .chart）。
 * 空间页和管理后台共用，只吃数字，不取数据。
 */
import { formatHitRate, formatPercent } from '../lib/usage';
import './UsageOverview.css';

type Totals = {
  calls: number; promptTokens: number; completionTokens: number; cachedTokens: number;
  reasoningTokens?: number; cacheInputTokens?: number;
};
type Day = { day: string; promptTokens: number; completionTokens: number; cachedTokens: number };
type Unit = 'hour' | 'day' | 'week';

/** 时间范围按钮，和 magpie 一样：今天 / 7 天 / 30 天 / 全部。值是传给后端的 days，0 = 全部。 */
export const USAGE_RANGES = [
  { days: 1, label: '今天' }, { days: 7, label: '7 天' }, { days: 30, label: '30 天' }, { days: 0, label: '全部' },
] as const;

/** magpie 式的紧凑数字：1234 → 1.2K，23 000 000 → 23M。 */
export function compactCount(value: number | null | undefined): string {
  const n = Number(value ?? 0);
  if (!Number.isFinite(n) || n <= 0) return '0';
  const units: [number, string][] = [[1e9, 'B'], [1e6, 'M'], [1e3, 'K']];
  for (const [size, unit] of units) {
    if (n >= size) {
      const v = n / size;
      return `${v >= 100 ? Math.round(v) : Number(v.toFixed(1))}${unit}`;
    }
  }
  return String(Math.round(n));
}

export function UsageKpis({ totals, loading }: { totals: Totals | null | undefined; loading?: boolean }) {
  if (!totals || !totals.calls) {
    return <div className="uo-stats empty"><div className="uo-none">{loading ? '读取中…' : '这段时间还没有模型调用'}</div></div>;
  }
  const input = totals.promptTokens, output = totals.completionTokens;
  const reasoning = Number(totals.reasoningTokens || 0);
  const hit = formatHitRate(totals);
  return <div className="uo-stats">
    <div className="uo-kpi"><b>{compactCount(input + output)}</b><span>Token</span>
      <small>输入 {compactCount(input)} · 输出 {compactCount(output)}</small></div>
    <div className="uo-kpi"><b>{compactCount(totals.cachedTokens)}</b><span>缓存读取</span>
      <small>{hit === '未报告' ? '服务商未报告缓存' : `命中率 ${hit}`}</small></div>
    <div className="uo-kpi"><b>{compactCount(reasoning)}</b><span>推理</span>
      <small>{reasoning ? `占输出 ${formatPercent(reasoning / Math.max(1, output))}` : '计入输出'}</small></div>
    <div className="uo-kpi"><b>{totals.calls.toLocaleString('zh-CN')}</b><span>次调用</span>
      <small>一句话可能触发多次调用</small></div>
  </div>;
}

/** 每天一根柱，和 magpie 一样：下层是输入（含缓存，淡），输出叠在上面（实）。 */
export function UsageBars({ series, loading, bucket = 'day' }: { series: Day[]; loading?: boolean; bucket?: Unit }) {
  const totals = series.map(d => d.promptTokens + d.completionTokens);
  const peak = Math.max(0, ...totals);
  if (!series.length || peak <= 0) {
    return <div className="uo-chart"><div className="uo-chart-empty">{loading ? '读取中…' : '这段时间还没有调用'}</div></div>;
  }
  const marks = labelSlots(series.length);
  return <div className="uo-chart">
    <div className="uo-peak">{compactCount(peak)}</div>
    <div className="uo-bars" role="img" aria-label={`每日 Token，最高 ${compactCount(peak)}`}>
      {series.map(d => {
        const cached = Math.min(d.cachedTokens, d.promptTokens);
        const title = `${whenOf(d.day, bucket)}：输入 ${d.promptTokens.toLocaleString('zh-CN')}（缓存 ${cached.toLocaleString('zh-CN')}）· 输出 ${d.completionTokens.toLocaleString('zh-CN')}`;
        return <div className="uo-bar" key={d.day} title={title}>
          <i className="solid" style={{ height: `${(100 * d.completionTokens) / peak}%` }} />
          <i className="in" style={{ height: `${(100 * d.promptTokens) / peak}%` }} />
        </div>;
      })}
    </div>
    <div className="uo-labels">{series.map((d, i) => <span key={d.day}>{marks.has(i) ? labelOf(d.day, bucket) : ''}</span>)}</div>
    <div className="uo-legend"><span><i className="in" />输入（含缓存）</span><span><i className="solid" />输出</span></div>
  </div>;
}

function labelSlots(count: number, wanted = 7): Set<number> {
  if (count <= wanted) return new Set(Array.from({ length: count }, (_, i) => i));
  const step = (count - 1) / (wanted - 1);
  return new Set(Array.from({ length: wanted }, (_, slot) => Math.round(slot * step)));
}

function shortDay(day: string): string {
  const [, month, date] = day.slice(0, 10).split('-');
  return month && date ? `${Number(month)}/${Number(date)}` : day;
}

/** 轴上的字：按小时写「14 时」，按天写「11/16」，按周写周一的日期。 */
function labelOf(key: string, bucket: Unit): string {
  return bucket === 'hour' ? `${Number(key.slice(11, 13))} 时` : shortDay(key);
}

function whenOf(key: string, bucket: Unit): string {
  if (bucket === 'hour') return `${shortDay(key)} ${key.slice(11, 13)}:00`;
  return bucket === 'week' ? `${shortDay(key)} 起一周` : key;
}
