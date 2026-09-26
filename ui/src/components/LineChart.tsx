/**
 * 内联 SVG 折线图。
 *
 * 刻意不引入 recharts 一类的图表库：ui/dist 要打进安装包，而整个 ui/ 是
 * 零运行时依赖 + 手写 CSS 的设计，为一个折线图多背 ~500KB 不划算。
 *
 * 坐标计算全部来自 lib/stats.ts 的纯函数（可测），这里只负责画。
 */
import { axisTicks, normalizeSeries, toAreaPath, toPath, type ChartPoint } from '../lib/stats';

export type ChartSeries = {
  label: string;
  values: number[];
  /** CSS 颜色值，通常传 var(--green) 这类 token。 */
  color: string;
  /** 是否填充渐变面积（主线用，辅助线不用）。 */
  area?: boolean;
  /**
   * 独立缩放。用于量级差异悬殊的序列——例如失败数只有 0~1，
   * 与 0~15 的消息数共用刻度时会被压成贴底的锯齿，看不出形状。
   * 独立缩放的线不参与共用刻度的最大值计算。
   */
  ownScale?: boolean;
};

type Props = {
  series: ChartSeries[];
  labels?: Array<{ index: number; label: string }>;
  height?: number;
  /** 无数据时的提示。 */
  emptyHint?: string;
  /**
   * 纵轴刻度文案。默认直接写数字；token 这类六位数会撑破左侧留白，
   * 由调用方传「30万」这种紧凑写法。
   */
  formatTick?: (value: number) => string;
};

const WIDTH = 640;
const PADDING_LEFT = 42;
const PADDING_BOTTOM = 20;
const PADDING_TOP = 8;

export function LineChart({ series, labels = [], height = 180, emptyHint = '暂无数据', formatTick }: Props) {
  const plotWidth = WIDTH - PADDING_LEFT;
  const plotHeight = height - PADDING_BOTTOM - PADDING_TOP;

  const allValues = series.filter((item) => !item.ownScale).flatMap((item) => item.values);
  const hasData = series.some((item) => item.values.some((value) => value > 0));
  if (!hasData) {
    return <div className="chart-empty">{emptyHint}</div>;
  }

  const maxValue = allValues.length > 0 ? Math.max(...allValues) : 0;
  const ticks = axisTicks(maxValue);
  const tickMax = Math.max(...ticks, 1);

  // 主序列共用同一个刻度（否则多条线不可比）；ownScale 的序列各自归一化
  const scaled = (item: ChartSeries): ChartPoint[] => {
    if (item.ownScale) return normalizeSeries(item.values);
    return normalizeSeries(item.values.map((value) => value / tickMax));
  };

  return (
    <div className="line-chart">
      <svg viewBox={`0 0 ${WIDTH} ${height}`} preserveAspectRatio="none" role="img">
        <g transform={`translate(${PADDING_LEFT}, ${PADDING_TOP})`}>
          {ticks.map((tick) => {
            const y = plotHeight - (tick / tickMax) * plotHeight;
            return (
              <g key={tick}>
                <line
                  className="chart-grid"
                  x1={0}
                  x2={plotWidth}
                  y1={y}
                  y2={y}
                />
                <text className="chart-axis-text" x={-6} y={y + 3} textAnchor="end">
                  {formatTick ? formatTick(tick) : tick}
                </text>
              </g>
            );
          })}
          {series.map((item) => {
            const points = scaled(item);
            return (
              <g key={item.label}>
                {item.area && (
                  <path
                    d={toAreaPath(points, plotWidth, plotHeight)}
                    fill={item.color}
                    opacity={0.12}
                  />
                )}
                <path
                  d={toPath(points, plotWidth, plotHeight)}
                  fill="none"
                  stroke={item.color}
                  strokeWidth={1.8}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                  vectorEffect="non-scaling-stroke"
                />
              </g>
            );
          })}
        </g>
      </svg>
      <div className="chart-legend">
        {series.map((item) => (
          <span key={item.label} className="chart-legend-item">
            <span className="chart-legend-dot" style={{ background: item.color }} />
            {item.label}
          </span>
        ))}
      </div>
      {labels.length > 0 && (
        <div className="chart-axis-labels">
          {labels.map((item) => (
            <span key={`${item.index}-${item.label}`}>{item.label}</span>
          ))}
        </div>
      )}
    </div>
  );
}
